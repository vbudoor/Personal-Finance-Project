from __future__ import annotations

import hashlib
import io
import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import date as Date, datetime as DateTime
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4
from zipfile import BadZipFile

import httpx
from openpyxl import Workbook, load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from dotenv import load_dotenv
from fastapi import (
    Cookie,
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Path as PathParam,
    Query,
    Request,
    UploadFile,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from .auth import auth_enabled, auth_store, bearer, require_auth
from .finance import CATEGORIES, FinanceSession, SessionStore, categorize, parse_amount, parse_transaction_lines
from .integrations import convert_amount, geocode_location

load_dotenv()
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
logger = logging.getLogger("finance-advisor")
ROOT = Path(__file__).resolve().parents[2]
store = SessionStore(database_url=os.getenv("DATABASE_URL"))
FRONTEND = ROOT / "frontend"
MAX_EXCEL_BYTES = 5 * 1024 * 1024
MAX_EXCEL_ROWS = 1000

try:
    if os.getenv("LANGFUSE_SECRET_KEY") and os.getenv("LANGFUSE_PUBLIC_KEY"):
        from langfuse import get_client

        if os.getenv("LANGFUSE_HOST") and not os.getenv("LANGFUSE_BASE_URL"):
            os.environ["LANGFUSE_BASE_URL"] = os.environ["LANGFUSE_HOST"]
        langfuse = get_client()
    else:
        langfuse = None
except ImportError as error:
    raise RuntimeError("Install the Langfuse dependency to enable configured tracing.") from error


@asynccontextmanager
async def lifespan(_: FastAPI):
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        raise RuntimeError("DATABASE_URL must be set to your Neon PostgreSQL connection string.")
    if store.database_url is None:
        store.database_url = database_url
    auth_store.initialize()
    store.initialize()
    if auth_enabled() and not os.getenv("AUTH0_AUDIENCE"):
        raise RuntimeError("AUTH0_AUDIENCE must be configured when AUTH0_DOMAIN is set.")
    yield
    if langfuse:
        langfuse.flush()


app = FastAPI(title="Alexa — Personal Finance Advisor", version="1.0.0", lifespan=lifespan)
cors_origins = [
    origin.strip().rstrip("/")
    for origin in os.getenv("FRONTEND_ORIGINS", "").split(",")
    if origin.strip()
]
if cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )


class SessionRequest(BaseModel):
    session_id: str = Field(min_length=8, max_length=80)


class RegisterRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=8, max_length=128)


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)


class ChatRequest(SessionRequest):
    message: str = Field(min_length=1, max_length=4000)


class TransactionInput(BaseModel):
    description: str = Field(min_length=1, max_length=160)
    amount: float = Field(gt=0, le=1_000_000_000, allow_inf_nan=False)
    currency: str = Field(default="INR", pattern=r"^[A-Za-z]{3}$")
    category: str | None = None
    date: Date | None = None
    type: Literal["income", "expense"] = "expense"
    income_type: str | None = Field(default=None, max_length=50)


class TransactionsRequest(SessionRequest):
    transactions: list[TransactionInput] = Field(min_length=1, max_length=200)


class ProfileRequest(SessionRequest):
    monthly_income: float = Field(ge=0, le=1_000_000_000, allow_inf_nan=False)
    currency: str = Field(pattern=r"^[A-Za-z]{3}$")


class BudgetInput(SessionRequest):
    category: str = Field(min_length=1, max_length=40)
    amount: float = Field(gt=0, le=1_000_000_000, allow_inf_nan=False)
    month: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    description: str = Field(default="", max_length=160)


class GoalRequest(SessionRequest):
    name: str = Field(min_length=1, max_length=100)
    target: float = Field(gt=0, le=1_000_000_000, allow_inf_nan=False)
    saved: float = Field(default=0, ge=0, allow_inf_nan=False)
    target_date: Date | None = None


class GoalContributionRequest(SessionRequest):
    amount: float = Field(gt=0, le=1_000_000_000, allow_inf_nan=False)


class LocationRequest(SessionRequest):
    query: str = Field(min_length=2, max_length=100)


def _session(session_id: str, owner: str | None) -> FinanceSession:
    try:
        return store.get(session_id, owner)
    except PermissionError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error


def _transaction_key(item: dict[str, Any]) -> tuple[Any, ...]:
    transaction_type = item.get("type", "expense")
    category = item.get("category") or (
        categorize(item["description"]) if transaction_type == "expense" else ""
    )
    return (
        item["date"].isoformat() if isinstance(item["date"], Date) else str(item["date"]),
        transaction_type,
        item["description"].strip().casefold(),
        category,
        round(float(item["amount"]), 2),
        item.get("currency", "INR").upper(),
        (item.get("income_type") or "").strip().casefold(),
    )


def _excel_date(value: Any) -> Date:
    if isinstance(value, DateTime):
        return value.date()
    if isinstance(value, Date):
        return value
    return Date.fromisoformat(str(value).strip())


def _span(name: str, input_data: dict[str, Any]) -> Any:
    if not langfuse:
        return None
    return langfuse.start_as_current_observation(as_type="span", name=name, input=input_data)


def _update_span(span: Any, output: Any) -> None:
    if span is not None and hasattr(span, "update"):
        span.update(output=output)


async def _convert_amount(amount: float, source: str, target: str) -> tuple[float, float]:
    span = _span("tool.exchange_rate", {"source": source, "target": target})
    if span:
        with span:
            result = await convert_amount(amount, source, target)
            _update_span(span, {"converted": source.upper() != target.upper()})
            return result
    return await convert_amount(amount, source, target)


async def _lookup_location(query: str) -> dict[str, Any]:
    span = _span("tool.open_meteo_geolocation", {"query_length": len(query)})
    if span:
        with span:
            result = await geocode_location(query)
            _update_span(span, {"location_found": True})
            return result
    return await geocode_location(query)


def _money(amount: float, currency: str) -> str:
    return f"{amount:,.2f} {currency}"


def _direct_reply(message: str) -> str | None:
    lowered = message.lower().strip()
    if re.search(
        r"\b(?:what(?:['’]s| is) your name|who are you|what are you doing|what do you do|what can you do)\b",
        lowered,
    ):
        return (
            "I’m Alexa, your personal finance assistant. I can help track expenses, review budgets, "
            "plan savings goals, and answer questions about your recorded finances."
        )
    if re.search(r"\bcost\s+(?:of\s+living|to\s+live)\b|\bliving costs?\b", lowered):
        return (
            "I don’t have current city-specific cost-of-living data, so I shouldn’t guess at an estimate. "
            "If you share your rent, household size, and commute, I can help you build a budget, or I can "
            "summarize expenses you’ve recorded."
        )
    return None


def _fallback_reply(session: FinanceSession, message: str, dashboard: dict[str, Any]) -> str:
    lowered = message.lower()
    direct_reply = _direct_reply(message)
    if direct_reply is not None:
        return direct_reply
    if re.fullmatch(
        r"(?:hi|hello|hey|howdy|good morning|good afternoon|good evening)[!?.\s]*",
        lowered.strip(),
    ):
        return (
            "Hi! I can help with your monthly spending, weekly totals, income, budgets, "
            "category breakdowns, savings goals, or alerts. What would you like to know?"
        )
    if any(word in lowered for word in ("income", "salary")) or re.search(
        r"\b(?:earn|paid|take[- ]home pay)\b", lowered
    ):
        if session.monthly_income:
            return (
                f"Your monthly take-home income is {_money(session.monthly_income, session.currency)}."
            )
        return (
            "What is your monthly take-home income? "
            "Share it as “My monthly income is ₹50,000,” and I’ll personalize the budget."
        )
    if "goal" in lowered or "save" in lowered or "saving" in lowered:
        if session.goals:
            goal = dashboard["goals"][-1]
            return (
                f"Your {goal['name']} goal is {goal['progress']}% funded. "
                f"You need {_money(goal['remaining'], session.currency)} more. "
                f"{'The target date passed.' if goal.get('deadline_passed') else 'Saving about 20% of your income each month is one possible pace.'}"
            )
        return "Tell me your savings goal and target amount, or use Add goal to create a savings plan."
    if any(word in lowered for word in ("week", "weekly")):
        return (
            f"You’ve logged {_money(dashboard['spent_this_week'], session.currency)} this week. "
            f"This month’s total is {_money(dashboard['spent_this_month'], session.currency)}."
        )
    if any(word in lowered for word in ("budget", "allocate", "allocation")):
        if not session.monthly_income:
            return "What is your monthly take-home income? I’ll build a category-wise starting budget once I have that."
        recommendations = ", ".join(
            f"{item['category']} {_money(item['budget'], session.currency)}"
            for item in dashboard["budget_recommendations"]
        )
        return (
            f"Here is a flexible starting budget based on {_money(session.monthly_income, session.currency)} "
            f"of monthly income: {recommendations}. Adjust the amounts to fit your actual lifestyle."
        )
    if any(word in lowered for word in ("overspend", "overspending", "over budget", "unusual", "alert")):
        if dashboard["alerts"]:
            return " ".join(alert["message"] for alert in dashboard["alerts"])
        if dashboard["spent_this_month"] > 0:
            return (
                f"You have no overspending alert yet. Your recorded spending is "
                f"{_money(dashboard['spent_this_month'], session.currency)} this month."
            )
        return "No overspending alert yet because no expenses have been recorded this month."
    if any(word in lowered for word in ("location", "city", "weather", "country")):
        if session.location:
            place = session.location
            weather = (
                f" It is currently {place['temperature_c']}°C."
                if place.get("temperature_c") is not None
                else ""
            )
            return f"Your session location is {place['name']}, {place['country']}.{weather}"
        return "Use Add your location below the dashboard to add a city or place for local weather context."
    if any(word in lowered for word in ("category", "categories", "breakdown", "where")):
        if dashboard["spending_by_category"]:
            breakdown = ", ".join(
                f"{item['category']} {_money(item['amount'], session.currency)}"
                for item in dashboard["spending_by_category"]
            )
            return f"Your spending breakdown this month is: {breakdown}."
        return "No expenses are categorized yet. Add transactions or list them in chat to see a breakdown."
    monthly_question = any(
        word in lowered for word in ("month", "monthly", "overview", "summary", "spend")
    ) or bool(re.search(r"\bhow\s+am\s+i\s+doing\b", lowered))
    if monthly_question:
        if not dashboard["spent_this_month"]:
            if session.monthly_income:
                return (
                    f"You haven’t logged any expenses this month. Your monthly income is "
                    f"{_money(session.monthly_income, session.currency)}."
                )
            return "You haven’t logged any expenses this month. Add transactions to get a spending summary."
        top = dashboard["spending_by_category"][0]
        summary = (
            f"You’ve logged {_money(dashboard['spent_this_month'], session.currency)} this month. "
            f"Your biggest category is {top['category']} at {_money(top['amount'], session.currency)}."
        )
        if session.monthly_income:
            return f"{summary} That leaves {_money(dashboard['remaining'], session.currency)} from your income."
        return f"{summary} Set your monthly income to see how this compares with it."
    if not session.monthly_income and not dashboard["transaction_count"]:
        return (
            "I’m ready to help. Set your monthly income, add an expense, or create a savings goal "
            "to get a personalized answer."
        )
    return (
        "I can help with your monthly spending, weekly totals, income, category breakdowns, "
        "budgets, savings goals, or alerts. What would you like to know?"
    )


async def _llm_reply(session: FinanceSession, message: str, dashboard: dict[str, Any]) -> str | None:
    if not os.getenv("GEMINI_API_KEY"):
        return None
    direct_reply = _direct_reply(message)
    if direct_reply is not None:
        return direct_reply
    try:
        from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder
        from langchain_google_genai import ChatGoogleGenerativeAI
    except ImportError as error:
        raise RuntimeError("Install langchain-google-genai to use the configured Gemini model.") from error
    model_name = os.getenv("GEMINI_MODEL_NAME", "gemini-2.5-flash")
    model = ChatGoogleGenerativeAI(
        model=model_name,
        google_api_key=os.environ["GEMINI_API_KEY"],
        temperature=0.2,
    )
    prompt = ChatPromptTemplate.from_messages(
        [
            (
                "system",
                "You are Alexa, a supportive personal budgeting assistant. Give concise, practical "
                "budgeting education, not investment, tax, or legal advice. Never claim to be a "
                "licensed financial adviser. Answer the user's specific question directly, using "
                "prior messages for context. Use only this user's supplied financial context. "
                "Ask one clarifying question when needed. Do not invent transaction data. "
                "If asked your name or role, identify yourself as Alexa, a personal finance assistant. "
                "Do not answer general city cost-of-living questions using the user's own transaction data; "
                "if no reliable city-price data is available, say so instead of guessing. "
                "Only provide a personal spending summary when the user asks about their finances. "
                "User context: income={income} {currency}; month spend={spend}; "
                "categories={categories}; goals={goals}.",
            ),
            MessagesPlaceholder("history"),
            ("human", "{message}"),
        ]
    )
    chain = prompt | model
    prior_messages = session.conversation
    if (
        prior_messages
        and prior_messages[-1].get("role") == "user"
        and prior_messages[-1].get("content") == message
    ):
        prior_messages = prior_messages[:-1]
    history = [
        ("human" if turn.get("role") == "user" else "ai", turn["content"])
        for turn in prior_messages[-8:]
        if turn.get("role") in {"user", "assistant"} and turn.get("content")
    ]
    result = await chain.ainvoke(
        {
            "income": session.monthly_income,
            "currency": session.currency,
            "spend": dashboard["spent_this_month"],
            "categories": dashboard["spending_by_category"],
            "goals": dashboard["goals"],
            "history": history,
            "message": message,
        }
    )
    content = result.content
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
        if parts:
            return "\n".join(parts).strip()
    return str(content).strip()


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "alexa-finance-advisor"}


@app.post("/api/auth/register", status_code=201)
async def register(body: RegisterRequest, request: Request, response: Response) -> dict[str, Any]:
    try:
        user, token = auth_store.register(body.email, body.name, body.password)
    except ValueError as error:
        status_code = 409 if "already exists" in str(error) else 422
        raise HTTPException(status_code=status_code, detail=str(error)) from error
    response.set_cookie(
        "penny_access_token",
        token,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="lax",
        max_age=60 * 60 * 24 * 30,
        path="/api",
    )
    return {"user": user}


@app.post("/api/auth/login")
async def login(body: LoginRequest, request: Request, response: Response) -> dict[str, Any]:
    try:
        user, token = auth_store.login(body.email, body.password)
    except ValueError as error:
        raise HTTPException(status_code=401, detail=str(error)) from error
    response.set_cookie(
        "penny_access_token",
        token,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="lax",
        max_age=60 * 60 * 24 * 30,
        path="/api",
    )
    return {"user": user}


@app.get("/api/auth/me")
async def current_user(
    user_id: str | None = Depends(require_auth),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    auth_cookie: str | None = Cookie(default=None, alias="penny_access_token"),
) -> dict[str, str]:
    token = credentials.credentials if credentials and credentials.scheme.lower() == "bearer" else auth_cookie
    user = auth_store.get_user(token) if token else None
    if user is not None:
        return user
    if user_id is None:
        raise HTTPException(status_code=401, detail="Please log in to continue.")
    return {
        "id": user_id,
        "email": "",
        "name": "Auth0 account",
        "session_id": f"auth0-{hashlib.sha256(user_id.encode('utf-8')).hexdigest()}",
        "auth_provider": "auth0",
    }


@app.post("/api/auth/logout")
async def logout(
    response: Response,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    auth_cookie: str | None = Cookie(default=None, alias="penny_access_token"),
) -> dict[str, str]:
    token = credentials.credentials if credentials and credentials.scheme.lower() == "bearer" else auth_cookie
    if token:
        auth_store.revoke(token)
    response.delete_cookie("penny_access_token", path="/api", samesite="lax")
    return {"status": "logged out"}


@app.get("/api/session/{session_id}")
async def get_session(
    session_id: str = PathParam(min_length=8, max_length=80),
    user_id: str | None = Depends(require_auth),
) -> dict[str, Any]:
    current = _session(session_id, user_id)
    return {"session_id": session_id, "dashboard": current.dashboard(), "conversation": current.conversation[-20:]}


@app.put("/api/profile")
async def update_profile(
    body: ProfileRequest, user_id: str | None = Depends(require_auth)
) -> dict[str, Any]:
    current = _session(body.session_id, user_id)
    new_currency = body.currency.upper()
    if current.transactions and current.currency != new_currency:
        raise HTTPException(
            status_code=422,
            detail="Home currency cannot change after transactions are recorded. Start a new session to use another currency.",
        )
    current.monthly_income = round(body.monthly_income, 2)
    current.currency = new_currency
    store.save(body.session_id, current, user_id)
    dashboard = current.dashboard()
    return {"dashboard": dashboard, "reply": "Your income and home currency are saved for this session."}


@app.post("/api/transactions")
async def add_transactions(
    body: TransactionsRequest, user_id: str | None = Depends(require_auth)
) -> dict[str, Any]:
    current = _session(body.session_id, user_id)
    created = []
    try:
        for item in body.transactions:
            source = item.currency.upper()
            converted, _rate = await _convert_amount(item.amount, source, current.currency)
            created.append(
                current.add_transaction(
                    item.description,
                    item.amount,
                    item.date,
                    item.category,
                    source,
                    converted,
                    item.type,
                    item.income_type,
                )
            )
    except ValueError as error:
        for item in created:
            current.transactions.remove(item)
        raise HTTPException(status_code=422, detail=str(error)) from error
    except httpx.HTTPError as error:
        for item in created:
            current.transactions.remove(item)
        raise HTTPException(status_code=502, detail=f"Could not record transactions: {error}") from error
    store.save(body.session_id, current, user_id)
    return {"created": created, "dashboard": current.dashboard()}


@app.post("/api/transactions/import")
async def import_transactions(
    session_id: str = Form(min_length=8, max_length=80),
    file: UploadFile = File(...),
    user_id: str | None = Depends(require_auth),
) -> dict[str, Any]:
    if not file.filename or Path(file.filename).suffix.lower() != ".xlsx":
        raise HTTPException(status_code=415, detail="Choose an Excel .xlsx file.")
    content = await file.read(MAX_EXCEL_BYTES + 1)
    await file.close()
    if len(content) > MAX_EXCEL_BYTES:
        raise HTTPException(status_code=413, detail="Excel files must be 5 MB or smaller.")
    try:
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except (BadZipFile, InvalidFileException, OSError, ValueError) as error:
        raise HTTPException(status_code=422, detail="The uploaded file is not a valid .xlsx workbook.") from error

    required_headers = {"date", "type", "description", "amount", "currency"}
    errors = []
    imported_rows: list[TransactionInput] = []
    try:
        worksheet = workbook.active
        header_values = next(worksheet.iter_rows(min_row=1, max_row=1, values_only=True), ())
        headers = [str(value).strip().lower() if value is not None else "" for value in header_values]
        missing_headers = sorted(required_headers - set(headers))
        if missing_headers:
            raise HTTPException(
                status_code=422,
                detail=f"Excel file is missing required columns: {', '.join(missing_headers)}.",
            )
        header_indexes = {header: index for index, header in enumerate(headers) if header}
        current = _session(session_id, user_id)
        seen = {_transaction_key(item) for item in current.transactions}
        skipped = 0
        processed_rows = 0
        for row_number, values in enumerate(worksheet.iter_rows(min_row=2, values_only=True), start=2):
            row = {
                header: values[index] if index < len(values) else None
                for header, index in header_indexes.items()
            }
            if all(value is None or not str(value).strip() for value in row.values()):
                continue
            processed_rows += 1
            if processed_rows > MAX_EXCEL_ROWS:
                errors.append(f"Excel files may contain at most {MAX_EXCEL_ROWS} transaction rows.")
                break
            try:
                transaction_type = str(row.get("type") or "").strip().lower()
                description = str(row.get("description") or "").strip()
                category = str(row.get("category") or "").strip() or None
                income_type = str(row.get("income_type") or "").strip() or None
                item = TransactionInput(
                    description=description,
                    amount=row.get("amount"),
                    currency=str(row.get("currency") or "").strip().upper(),
                    category=category,
                    date=_excel_date(row.get("date")),
                    type=transaction_type,
                    income_type=income_type,
                )
                if item.type == "income" and not item.income_type:
                    raise ValueError("income_type is required for income rows.")
                if item.type == "expense" and item.category is None:
                    item.category = categorize(item.description)
                key = _transaction_key(
                    {
                        "date": item.date,
                        "type": item.type,
                        "description": item.description,
                        "category": item.category,
                        "amount": item.amount,
                        "currency": item.currency,
                        "income_type": item.income_type,
                    }
                )
                if key in seen:
                    skipped += 1
                    continue
                seen.add(key)
                imported_rows.append(item)
            except (TypeError, ValueError, ValidationError) as error:
                message = str(error)
                if isinstance(error, ValidationError):
                    message = "; ".join(detail["msg"] for detail in error.errors())
                errors.append(f"Row {row_number}: {message}")
                if len(errors) >= 10:
                    break
    finally:
        workbook.close()

    if errors:
        raise HTTPException(status_code=422, detail="Excel import failed. " + " ".join(errors))

    current = _session(session_id, user_id)
    rates: dict[str, float] = {}
    try:
        for item in imported_rows:
            source = item.currency.upper()
            if source not in rates:
                if source == current.currency:
                    rates[source] = 1.0
                else:
                    _, rates[source] = await _convert_amount(1, source, current.currency)
    except httpx.HTTPError as error:
        raise HTTPException(status_code=502, detail="Could not retrieve exchange rates for the Excel import.") from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    created = []
    try:
        for item in imported_rows:
            source = item.currency.upper()
            created.append(
                current.add_transaction(
                    item.description,
                    item.amount,
                    item.date,
                    item.category,
                    source,
                    item.amount * rates[source],
                    item.type,
                    item.income_type,
                )
            )
    except ValueError as error:
        for transaction in created:
            current.transactions.remove(transaction)
        raise HTTPException(status_code=422, detail=str(error)) from error
    store.save(session_id, current, user_id)
    return {"imported": len(created), "skipped": skipped, "dashboard": current.dashboard()}


@app.get("/api/transactions/export")
async def export_transactions(
    session_id: str = Query(min_length=8, max_length=80),
    user_id: str | None = Depends(require_auth),
) -> StreamingResponse:
    current = _session(session_id, user_id)
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "Transactions"
    worksheet.append(["date", "type", "description", "category", "income_type", "amount", "currency"])
    for item in sorted(current.transactions, key=lambda transaction: transaction["date"]):
        row = [
            item["date"],
            item.get("type", "expense"),
            item["description"],
            item.get("category") or "",
            item.get("income_type") or "",
            item["amount"],
            item.get("currency", current.currency),
        ]
        worksheet.append(row)
        for cell in worksheet[worksheet.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"
    worksheet.freeze_panes = "A2"
    worksheet.auto_filter.ref = worksheet.dimensions
    output = io.BytesIO()
    workbook.save(output)
    output.seek(0)
    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="alexa-transactions.xlsx"'},
    )


@app.put("/api/budgets")
async def set_budget(body: BudgetInput, user_id: str | None = Depends(require_auth)) -> dict[str, Any]:
    current = _session(body.session_id, user_id)
    try:
        budget = current.set_budget(body.category, body.amount, body.month, body.description)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    store.save(body.session_id, current, user_id)
    return {"budget": budget, "dashboard": current.dashboard()}


@app.post("/api/goals")
async def add_goal(body: GoalRequest, user_id: str | None = Depends(require_auth)) -> dict[str, Any]:
    current = _session(body.session_id, user_id)
    try:
        goal = current.add_goal(body.name, body.target, body.saved, body.target_date)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    store.save(body.session_id, current, user_id)
    return {"goal": goal, "dashboard": current.dashboard()}


@app.post("/api/goals/{goal_id}/contributions")
async def contribute_to_goal(
    goal_id: str,
    body: GoalContributionRequest,
    user_id: str | None = Depends(require_auth),
) -> dict[str, Any]:
    current = _session(body.session_id, user_id)
    goal = next((item for item in current.goals if item["id"] == goal_id), None)
    if goal is None:
        raise HTTPException(status_code=404, detail="Savings goal not found.")
    new_saved = round(goal["saved"] + body.amount, 2)
    if new_saved > goal["target"]:
        raise HTTPException(status_code=422, detail="Contribution exceeds the remaining goal amount.")
    goal["saved"] = new_saved
    store.save(body.session_id, current, user_id)
    return {"goal": goal, "dashboard": current.dashboard()}


@app.post("/api/location")
async def update_location(
    body: LocationRequest, user_id: str | None = Depends(require_auth)
) -> dict[str, Any]:
    current = _session(body.session_id, user_id)
    try:
        current.location = await _lookup_location(body.query)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except httpx.HTTPError as error:
        raise HTTPException(status_code=502, detail="The Open-Meteo location service is unavailable.") from error
    store.save(body.session_id, current, user_id)
    return {"location": current.location, "dashboard": current.dashboard()}


@app.delete("/api/session/{session_id}/conversation")
async def clear_conversation(
    session_id: str = PathParam(min_length=8, max_length=80),
    user_id: str | None = Depends(require_auth),
) -> dict[str, str]:
    current = _session(session_id, user_id)
    current.conversation.clear()
    store.save(session_id, current, user_id)
    return {"status": "cleared"}


@app.post("/api/chat")
async def chat(body: ChatRequest, user_id: str | None = Depends(require_auth)) -> dict[str, Any]:
    current = _session(body.session_id, user_id)
    message = body.message.strip()
    current.conversation.append({"role": "user", "content": message})
    try:
        clarified_category = next(
            (category for category in CATEGORIES if message.casefold() == category.casefold()),
            None,
        )
        clarified_transaction = None
        if clarified_category and current.pending_transaction_ids:
            transaction_id = current.pending_transaction_ids.pop(0)
            clarified_transaction = next(
                (item for item in current.transactions if item["id"] == transaction_id),
                None,
            )
            if clarified_transaction:
                clarified_transaction["category"] = clarified_category
        income_match = re.search(
            r"(?:(?:monthly\s+)?(?:take[- ]home\s+)?(?:income|salary|pay)"
            r"(?:\s+is|\s+of|\s+is\s+around|[:=])?|\b(?:I\s+)?(?:earn|make|have)\b)\s*"
            r"(?P<symbol>[$€£₹])?\s*(?P<amount>\d[\d,]*(?:\.\d{1,2})?)",
            message,
            re.IGNORECASE,
        )
        if income_match:
            current.monthly_income = parse_amount(income_match.group("amount").replace(",", ""))
            income_currency = {
                "$": "USD",
                "€": "EUR",
                "£": "GBP",
                "₹": "INR",
            }.get(income_match.group("symbol"), current.currency)
            if current.transactions and income_currency != current.currency:
                raise HTTPException(
                    status_code=422,
                    detail="Set your home currency before recording transactions; it cannot change afterward.",
                )
            current.currency = income_currency
        transaction_lines = parse_transaction_lines(message)
        ambiguous_transactions = []
        if transaction_lines:
            converted_entries = []
            for item in transaction_lines:
                source = item["currency"] or current.currency
                converted, _rate = await _convert_amount(item["amount"], source, current.currency)
                converted_entries.append((item, source, converted))
            for item, source, converted in converted_entries:
                current.add_transaction(
                    item["description"],
                    item["amount"],
                    currency=source,
                    amount_base=converted,
                )
                transaction = current.transactions[-1]
                if transaction["category"] == "Other":
                    current.pending_transaction_ids.append(transaction["id"])
                    ambiguous_transactions.append(transaction)
        if "goal" in message.lower() or re.search(r"\bsave\s+for\b", message, re.IGNORECASE):
            goal_match = re.search(
                r"(?:goal(?:\s+to|\s+of|\s+for)?|save\s+for)\s+"
                r"(?P<name>[A-Za-z][A-Za-z &'-]{1,40}?)\s+"
                r"(?:of\s+|target(?:ing)?\s+)?[$€£₹]?\s*(?P<amount>\d[\d,]*(?:\.\d{1,2})?)",
                message,
                re.IGNORECASE,
            )
            if goal_match:
                current.add_goal(
                    goal_match.group("name").strip(),
                    float(goal_match.group("amount").replace(",", "")),
                )
        dashboard = current.dashboard()
        if clarified_transaction:
            reply = (
                f"Got it — I moved “{clarified_transaction['description']}” to "
                f"{clarified_category}. You can add another expense or ask me about your month."
            )
        elif ambiguous_transactions:
            names = ", ".join(f"“{item['description']}”" for item in ambiguous_transactions[:3])
            reply = (
                f"I logged {names} under Other for now. Which category fits best? "
                f"Try {', '.join(CATEGORIES[:-1])}, or Other."
            )
        elif current.pending_transaction_ids:
            reply = "Which category fits the unclassified transaction? Reply with a category such as Food, Transport, or Shopping."
        else:
            span = _span("finance.chat", {"message_length": len(message)})
            if span:
                with span:
                    reply = await _llm_reply(current, message, dashboard)
                    if reply is None:
                        reply = _fallback_reply(current, message, dashboard)
                    _update_span(
                        span,
                        {
                            "reply_length": len(reply),
                            "transaction_count": dashboard["transaction_count"],
                        },
                    )
            else:
                reply = await _llm_reply(current, message, dashboard)
                if reply is None:
                    reply = _fallback_reply(current, message, dashboard)
    except HTTPException:
        raise
    except Exception as error:
        logger.exception("Finance chat request failed")
        raise HTTPException(status_code=502, detail="Unable to process this message. Please try again.") from error
    current.conversation.append({"role": "assistant", "content": reply})
    current.conversation = current.conversation[-40:]
    store.save(body.session_id, current, user_id)
    return {"reply": reply, "dashboard": current.dashboard()}


def _configure_frontend(application: FastAPI, frontend: Path, dist: Path) -> None:
    if (dist / "assets").is_dir():
        application.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @application.get("/config.js", include_in_schema=False)
        async def frontend_config() -> FileResponse:
            return FileResponse(dist / "config.js")

        @application.get("/", include_in_schema=False)
        async def index() -> FileResponse:
            return FileResponse(dist / "index.html")
    elif frontend.is_dir():
        @application.get("/", include_in_schema=False)
        async def react_dev_redirect() -> dict[str, str]:
            return {
                "frontend": "Run React with npm run dev in frontend/",
                "url": "http://127.0.0.1:5173",
            }


DIST = FRONTEND / "dist"
_configure_frontend(app, FRONTEND, DIST)
