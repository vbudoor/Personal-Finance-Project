from __future__ import annotations

import math
import re
import json
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from threading import Lock
from typing import Any
from uuid import uuid4

from sqlalchemy import text

from .database import get_engine


CATEGORIES = (
    "Housing",
    "Food",
    "Transport",
    "Utilities",
    "Shopping",
    "Health",
    "Entertainment",
    "Travel",
    "Education",
    "Other",
)

CATEGORY_KEYWORDS = {
    "Housing": ("rent", "mortgage", "landlord", "housing"),
    "Food": (
        "grocery",
        "groceries",
        "supermarket",
        "restaurant",
        "cafe",
        "coffee",
        "food",
        "lunch",
        "dinner",
        "breakfast",
        "takeout",
    ),
    "Transport": ("uber", "lyft", "taxi", "bus", "train", "metro", "fuel", "gas", "parking"),
    "Utilities": ("electric", "electricity", "water bill", "internet", "phone bill", "utility"),
    "Shopping": ("shopping", "clothes", "clothing", "amazon", "store", "retail"),
    "Health": ("doctor", "pharmacy", "medical", "health", "dentist", "gym"),
    "Entertainment": ("movie", "cinema", "concert", "subscription", "game", "entertainment"),
    "Travel": ("flight", "hotel", "airbnb", "travel", "vacation"),
    "Education": ("tuition", "course", "school", "book", "education"),
}

def categorize(description: str) -> str:
    lowered = description.lower()
    for category, keywords in CATEGORY_KEYWORDS.items():
        if any(keyword in lowered for keyword in keywords):
            return category
    return "Other"


def parse_amount(value: Any) -> float:
    amount = float(value)
    if not math.isfinite(amount) or amount <= 0 or amount > 1_000_000_000:
        raise ValueError("Amount must be greater than zero and no more than 1 billion.")
    return round(amount, 2)


@dataclass
class FinanceSession:
    monthly_income: float = 0
    currency: str = "INR"
    transactions: list[dict[str, Any]] = field(default_factory=list)
    budgets: list[dict[str, Any]] = field(default_factory=list)
    goals: list[dict[str, Any]] = field(default_factory=list)
    location: dict[str, Any] | None = None
    conversation: list[dict[str, str]] = field(default_factory=list)
    pending_transaction_ids: list[str] = field(default_factory=list)
    last_access: float = field(default_factory=time.monotonic)

    def add_transaction(
        self,
        description: str,
        amount: float,
        transaction_date: date | None = None,
        category: str | None = None,
        currency: str | None = None,
        amount_base: float | None = None,
        transaction_type: str = "expense",
        income_type: str | None = None,
    ) -> dict[str, Any]:
        clean_description = description.strip()
        if not clean_description or len(clean_description) > 160:
            raise ValueError("Description must contain between 1 and 160 characters.")
        if transaction_type not in {"income", "expense"}:
            raise ValueError("Transaction type must be income or expense.")
        if transaction_type == "expense" and category and category not in CATEGORIES:
            raise ValueError(f"Category must be one of: {', '.join(CATEGORIES)}.")
        clean_income_type = (income_type or "").strip()
        if transaction_type == "income" and (not clean_income_type or len(clean_income_type) > 50):
            raise ValueError("Income type must contain between 1 and 50 characters.")
        transaction = {
            "id": str(uuid4()),
            "description": clean_description,
            "amount": parse_amount(amount),
            "currency": (currency or self.currency).upper(),
            "amount_base": parse_amount(amount_base if amount_base is not None else amount),
            "date": (transaction_date or date.today()).isoformat(),
            "type": transaction_type,
            "category": (category or categorize(clean_description)) if transaction_type == "expense" else None,
            "income_type": clean_income_type if transaction_type == "income" else None,
        }
        self.transactions.append(transaction)
        return transaction

    def set_budget(self, category: str, amount: float, month: str, description: str = "") -> dict[str, Any]:
        if category not in CATEGORIES:
            raise ValueError(f"Category must be one of: {', '.join(CATEGORIES)}.")
        try:
            date.fromisoformat(f"{month}-01")
        except ValueError as error:
            raise ValueError("Budget month must use YYYY-MM format.") from error
        clean_description = description.strip()
        if len(clean_description) > 160:
            raise ValueError("Budget description must be no more than 160 characters.")
        budget = {
            "category": category,
            "amount": parse_amount(amount),
            "month": month,
            "description": clean_description,
        }
        existing = next(
            (item for item in self.budgets if item["category"] == category and item["month"] == month),
            None,
        )
        if existing:
            existing.update(budget)
            return existing
        self.budgets.append(budget)
        return budget

    def add_goal(
        self, name: str, target: float, saved: float = 0, target_date: date | None = None
    ) -> dict[str, Any]:
        clean_name = name.strip()
        if not clean_name or len(clean_name) > 100:
            raise ValueError("Goal name must contain between 1 and 100 characters.")
        target_amount = parse_amount(target)
        saved_amount = round(float(saved), 2)
        if not math.isfinite(saved_amount) or saved_amount < 0 or saved_amount > target_amount:
            raise ValueError("Saved amount must be between zero and the goal target.")
        goal = {
            "id": str(uuid4()),
            "name": clean_name,
            "target": target_amount,
            "saved": saved_amount,
            "target_date": target_date.isoformat() if target_date else None,
        }
        self.goals.append(goal)
        return goal

    def dashboard(self) -> dict[str, Any]:
        today = date.today()
        month_start = today.replace(day=1)
        previous_month_end = month_start - timedelta(days=1)
        previous_month_start = previous_month_end.replace(day=1)
        previous_month_cutoff = min(
            previous_month_end,
            previous_month_start + timedelta(days=today.day - 1),
        )
        week_start = today - timedelta(days=today.weekday())
        month_transactions = [
            item
            for item in self.transactions
            if month_start <= date.fromisoformat(item["date"]) <= today
        ]
        month_expenses = [item for item in month_transactions if item.get("type", "expense") == "expense"]
        month_income = [item for item in month_transactions if item.get("type") == "income"]
        week_transactions = [
            item
            for item in self.transactions
            if item.get("type", "expense") == "expense"
            and week_start <= date.fromisoformat(item["date"]) <= today
        ]
        month_total = round(sum(item["amount_base"] for item in month_expenses), 2)
        income_total = round(sum(item["amount_base"] for item in month_income), 2)
        previous_month_total = round(
            sum(
                item["amount_base"]
                for item in self.transactions
                if item.get("type", "expense") == "expense"
                and previous_month_start <= date.fromisoformat(item["date"]) <= previous_month_cutoff
            ),
            2,
        )
        week_total = round(sum(item["amount_base"] for item in week_transactions), 2)
        by_category: dict[str, float] = defaultdict(float)
        for item in month_expenses:
            by_category[item["category"] or "Other"] += item["amount_base"]
        spending = [
            {"category": category, "amount": round(amount, 2)}
            for category, amount in sorted(by_category.items(), key=lambda pair: pair[1], reverse=True)
        ]
        alerts = []
        if self.monthly_income and month_total > self.monthly_income:
            alerts.append(
                {
                    "type": "danger",
                    "message": "Your recorded spending is above your monthly income baseline.",
                }
            )
        elif self.monthly_income and month_total > self.monthly_income * 0.8:
            alerts.append(
                {
                    "type": "warning",
                    "message": "Your recorded spending has used more than 80% of your monthly income baseline.",
                }
            )
        current_month = today.strftime("%Y-%m")
        budget_summary = []
        for budget in self.budgets:
            if budget["month"] != current_month:
                continue
            spent = round(by_category.get(budget["category"], 0), 2)
            amount = budget["amount"]
            budget_summary.append(
                {
                    **budget,
                    "spent": spent,
                    "remaining": round(amount - spent, 2),
                    "percent": round(spent / amount * 100, 1),
                }
            )
            if spent > amount:
                alerts.append(
                    {
                        "type": "danger",
                        "message": f"{budget['category']} spending is over its monthly budget.",
                    }
                )
            elif spent >= amount * 0.8:
                alerts.append(
                    {
                        "type": "warning",
                        "message": f"{budget['category']} spending has used at least 80% of its monthly budget.",
                    }
                )
        budget_total = round(sum(item["amount"] for item in budget_summary), 2)
        budget_spent = round(sum(item["spent"] for item in budget_summary), 2)
        budget = self.monthly_income * 0.5
        budget_categories = (
            [
                {"category": category, "budget": round(budget * share, 2)}
                for category, share in (
                    ("Housing", 0.55),
                    ("Food", 0.15),
                    ("Transport", 0.1),
                    ("Utilities", 0.1),
                    ("Other", 0.1),
                )
            ]
            if self.monthly_income
            else []
        )
        return {
            "monthly_income": self.monthly_income,
            "income_this_month": income_total,
            "net_cashflow_this_month": round(income_total - month_total, 2),
            "currency": self.currency,
            "spent_this_month": month_total,
            "spent_previous_month_to_date": previous_month_total,
            "monthly_change_percent": (
                round((month_total - previous_month_total) / previous_month_total * 100, 1)
                if previous_month_total
                else None
            ),
            "spent_this_week": week_total,
            "remaining": round(self.monthly_income - month_total, 2),
            "savings_rate": (
                round(max(0, (self.monthly_income - month_total) / self.monthly_income) * 100, 1)
                if self.monthly_income
                else 0
            ),
            "spending_by_category": spending,
            "weekly_breakdown": self._weekly_breakdown(today),
            "budget_summary": budget_summary,
            "budget_total": budget_total,
            "budget_remaining": round(budget_total - budget_spent, 2),
            "budget_recommendations": budget_categories,
            "alerts": alerts,
            "goals": self._goals_progress(),
            "recent_transactions": sorted(
                self.transactions, key=lambda item: item["date"], reverse=True
            )[:8],
            "transaction_count": len(self.transactions),
            "expense_count": sum(1 for item in self.transactions if item.get("type", "expense") == "expense"),
            "income_count": sum(1 for item in self.transactions if item.get("type") == "income"),
            "location": self.location,
        }

    def _weekly_breakdown(self, today: date) -> list[dict[str, Any]]:
        buckets: dict[str, float] = defaultdict(float)
        for item in self.transactions:
            if item.get("type", "expense") != "expense":
                continue
            transaction_date = date.fromisoformat(item["date"])
            if transaction_date < today - timedelta(days=27) or transaction_date > today:
                continue
            monday = transaction_date - timedelta(days=transaction_date.weekday())
            buckets[monday.isoformat()] += item["amount_base"]
        return [
            {"week": key, "amount": round(amount, 2)}
            for key, amount in sorted(buckets.items())
        ]

    def _goals_progress(self) -> list[dict[str, Any]]:
        goals = []
        for goal in self.goals:
            remaining = max(0, goal["target"] - goal["saved"])
            monthly_saving = (
                min(max(0, self.monthly_income * 0.2), remaining) if self.monthly_income else 0
            )
            target_date = date.fromisoformat(goal["target_date"]) if goal["target_date"] else None
            months_to_deadline = (
                max(1, math.ceil((target_date - date.today()).days / 30.44))
                if target_date and target_date > date.today()
                else None
            )
            goals.append(
                {
                    **goal,
                    "progress": round(min(100, goal["saved"] / goal["target"] * 100), 1),
                    "remaining": round(remaining, 2),
                    "estimated_months": (
                        math.ceil(remaining / monthly_saving) if monthly_saving else None
                    ),
                    "months_to_deadline": months_to_deadline,
                    "deadline_passed": bool(target_date and target_date < date.today()),
                    "required_monthly_saving": (
                        round(remaining / months_to_deadline, 2) if months_to_deadline else None
                    ),
                }
            )
        return goals


@dataclass
class SessionStore:
    sessions: dict[str, FinanceSession] = field(default_factory=dict)
    owners: dict[str, str | None] = field(default_factory=dict)
    ttl_seconds: int = 60 * 60 * 12
    database_url: str | None = None
    _schema_initialized: bool = field(default=False, init=False, repr=False)
    _schema_lock: Lock = field(default_factory=Lock, init=False, repr=False)

    def initialize(self) -> None:
        if self.database_url is None or self._schema_initialized:
            return
        with self._schema_lock:
            if self._schema_initialized:
                return
            with get_engine(self.database_url).begin() as connection:
                connection.execute(
                    text(
                        """
                        CREATE TABLE IF NOT EXISTS sessions (
                            session_id TEXT PRIMARY KEY,
                            owner TEXT,
                            last_access DOUBLE PRECISION NOT NULL,
                            data TEXT NOT NULL
                        )
                        """
                    )
                )
            self._schema_initialized = True

    def save(self, session_id: str, session: FinanceSession, owner: str | None = None) -> None:
        if self.database_url is None:
            return
        self.initialize()
        session.last_access = time.monotonic()
        persisted_access = time.time()
        with get_engine(self.database_url).begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO sessions (session_id, owner, last_access, data)
                    VALUES (:session_id, :owner, :last_access, :data)
                    ON CONFLICT(session_id) DO UPDATE SET
                        owner = excluded.owner,
                        last_access = excluded.last_access,
                        data = excluded.data
                    """
                ),
                {
                    "session_id": session_id,
                    "owner": owner,
                    "last_access": persisted_access,
                    "data": json.dumps(
                        {
                            "monthly_income": session.monthly_income,
                            "currency": session.currency,
                            "transactions": session.transactions,
                            "budgets": session.budgets,
                            "goals": session.goals,
                            "location": session.location,
                            "conversation": session.conversation,
                            "pending_transaction_ids": session.pending_transaction_ids,
                        },
                        ensure_ascii=False,
                    ),
                },
            )

    def get(self, session_id: str, owner: str | None = None) -> FinanceSession:
        now = time.monotonic()
        expired = [
            key
            for key, session in self.sessions.items()
            if self.owners.get(key) is None and now - session.last_access > self.ttl_seconds
        ]
        for key in expired:
            self.sessions.pop(key, None)
            self.owners.pop(key, None)
        if session_id in self.sessions and self.owners.get(session_id) != owner:
            raise PermissionError("This session belongs to another authenticated user.")
        if session_id not in self.sessions:
            restored = self._load(session_id)
            if restored is not None:
                stored_owner, session = restored
                if stored_owner != owner:
                    raise PermissionError("This session belongs to another authenticated user.")
                self.sessions[session_id] = session
                self.owners[session_id] = owner
            else:
                self.sessions[session_id] = FinanceSession()
                self.owners[session_id] = owner
        self.sessions[session_id].last_access = now
        if self.database_url is not None:
            self.initialize()
            with get_engine(self.database_url).begin() as connection:
                connection.execute(
                    text("UPDATE sessions SET last_access = :last_access WHERE session_id = :session_id"),
                    {"last_access": time.time(), "session_id": session_id},
                )
        return self.sessions[session_id]

    def _load(self, session_id: str) -> tuple[str | None, FinanceSession] | None:
        if self.database_url is None:
            return None
        self.initialize()
        with get_engine(self.database_url).begin() as connection:
            row = connection.execute(
                text("SELECT owner, last_access, data FROM sessions WHERE session_id = :session_id"),
                {"session_id": session_id},
            ).fetchone()
        if row is None:
            return None
        owner, last_access, raw_data = row
        if owner is None and time.time() - last_access > self.ttl_seconds:
            with get_engine(self.database_url).begin() as connection:
                connection.execute(
                    text("DELETE FROM sessions WHERE session_id = :session_id"),
                    {"session_id": session_id},
                )
            return None
        data = json.loads(raw_data)
        session = FinanceSession(
            monthly_income=data.get("monthly_income", 0),
            currency=data.get("currency", "INR"),
            transactions=data.get("transactions", []),
            budgets=data.get("budgets", []),
            goals=data.get("goals", []),
            location=data.get("location"),
            conversation=data.get("conversation", []),
            pending_transaction_ids=data.get("pending_transaction_ids", []),
        )
        return owner, session


TRANSACTION_LINE = re.compile(
    r"(?P<label>[A-Za-z][A-Za-z0-9 &'.-]{1,70}?)\s*[:,-]?\s*"
    r"(?:(?P<symbol>[$€£₹])\s*)?(?P<amount>\d+(?:,\d{3})*(?:\.\d{1,2})?)"
)

CURRENCY_SYMBOLS = {"$": "USD", "€": "EUR", "£": "GBP", "₹": "INR"}


def parse_transaction_lines(message: str) -> list[dict[str, Any]]:
    entries = []
    for line in message.splitlines():
        if re.search(r"\b(?:income|salary|goal|save|saving)\b", line, re.IGNORECASE) or re.match(
            r"\s*(?:I\s+)?(?:earn|make)\b", line, re.IGNORECASE
        ):
            continue
        for match in TRANSACTION_LINE.finditer(line.strip()):
            amount = float(match.group("amount").replace(",", ""))
            if amount <= 0:
                continue
            entries.append(
                {
                    "description": match.group("label").strip(" -:,"),
                    "amount": amount,
                    "currency": CURRENCY_SYMBOLS.get(match.group("symbol"), None),
                }
            )
    return entries
