import asyncio
import builtins
import importlib
import os
import sys
import tempfile
import types
import unittest
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import httpx
from fastapi import HTTPException
from fastapi import FastAPI
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from sqlalchemy import text
from sqlalchemy.engine import URL
from jose import JWTError

from backend.app import auth as auth_module, integrations, main
from backend.app.auth import AuthStore
from backend.app.database import get_engine
from backend.app.finance import FinanceSession, SessionStore, parse_transaction_lines


class FinanceValidationCoverageTests(unittest.TestCase):
    def test_transaction_budget_and_goal_validation_and_budget_update(self):
        finance = FinanceSession()
        invalid_transactions = (
            {"description": " ", "amount": 1},
            {"description": "x" * 161, "amount": 1},
            {"description": "Thing", "amount": 1, "transaction_type": "transfer"},
            {"description": "Thing", "amount": 1, "category": "Invalid"},
            {"description": "Pay", "amount": 1, "transaction_type": "income"},
            {
                "description": "Pay",
                "amount": 1,
                "transaction_type": "income",
                "income_type": "x" * 51,
            },
        )
        for values in invalid_transactions:
            with self.subTest(values=values), self.assertRaises(ValueError):
                finance.add_transaction(**values)

        with self.assertRaises(ValueError):
            finance.set_budget("Invalid", 10, "2026-01")
        with self.assertRaisesRegex(ValueError, "YYYY-MM"):
            finance.set_budget("Food", 10, "2026-13")
        with self.assertRaises(ValueError):
            finance.set_budget("Food", 10, "2026-01", "x" * 161)

        budget = finance.set_budget("Food", 10, "2026-01", "first")
        updated = finance.set_budget("Food", 20, "2026-01", "updated")
        self.assertIs(updated, budget)
        self.assertEqual(updated["amount"], 20)
        self.assertEqual(updated["description"], "updated")

        with self.assertRaises(ValueError):
            finance.add_goal(" ", 10)
        with self.assertRaises(ValueError):
            finance.add_goal("Goal", 10, -1)
        with self.assertRaises(ValueError):
            finance.add_goal("Goal", 10, 11)

    def test_dashboard_income_budget_and_transaction_line_edges(self):
        finance = FinanceSession(monthly_income=80)
        finance.set_budget("Housing", 10, "2000-01")
        finance.set_budget("Food", 10, date.today().strftime("%Y-%m"))
        finance.add_transaction("Groceries", 90, category="Food")
        finance.add_transaction(
            "Pay",
            1,
            transaction_type="income",
            income_type="Salary",
        )
        dashboard = finance.dashboard()
        self.assertTrue(any("above your monthly income" in alert["message"] for alert in dashboard["alerts"]))
        self.assertTrue(any("over its monthly budget" in alert["message"] for alert in dashboard["alerts"]))
        self.assertEqual(parse_transaction_lines("Zero 0\nCoffee 2")[0]["description"], "Coffee")


class SessionStoreCoverageTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.database_url = URL.create(
            "sqlite", database=os.path.join(self.directory.name, "sessions.sqlite3")
        ).render_as_string(hide_password=False)

    def tearDown(self):
        get_engine(self.database_url).dispose()
        self.directory.cleanup()

    def test_database_store_initializes_saves_restores_and_checks_owner(self):
        store = SessionStore(database_url=self.database_url)
        store.initialize()
        store.initialize()
        session = FinanceSession(monthly_income=123)
        store.save("persisted-session", session, "owner-a")

        restored_store = SessionStore(database_url=self.database_url)
        self.assertEqual(restored_store.get("persisted-session", "owner-a").monthly_income, 123)
        with self.assertRaises(PermissionError):
            SessionStore(database_url=self.database_url).get("persisted-session", "owner-b")

    def test_expired_persisted_anonymous_session_is_deleted(self):
        store = SessionStore(database_url=self.database_url, ttl_seconds=1)
        store.initialize()
        with get_engine(self.database_url).begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO sessions (session_id, owner, last_access, data) "
                    "VALUES (:id, NULL, :last_access, :data)"
                ),
                {
                    "id": "expired-session",
                    "last_access": 1,
                    "data": '{"monthly_income": 900}',
                },
            )

        self.assertEqual(store.get("expired-session").monthly_income, 0)
        with get_engine(self.database_url).begin() as connection:
            count = connection.execute(
                text("SELECT COUNT(*) FROM sessions WHERE session_id = 'expired-session'")
            ).scalar_one()
        self.assertEqual(count, 0)

    def test_initialization_rechecks_schema_state_after_lock_acquisition(self):
        class ConcurrentInitializer:
            def __init__(self, instance):
                self.instance = instance

            def __enter__(self):
                self.instance._schema_initialized = True
                return self

            def __exit__(self, *_args):
                return False

        store = SessionStore(database_url=self.database_url)
        store._schema_lock = ConcurrentInitializer(store)
        store.initialize()
        self.assertTrue(store._schema_initialized)


class DatabaseCoverageTests(unittest.TestCase):
    def test_legacy_postgres_scheme_is_normalized(self):
        engine = get_engine("postgres://user:password@localhost/penny")
        self.assertEqual(engine.dialect.name, "postgresql")
        self.assertEqual(engine.dialect.driver, "psycopg")


class AuthCoverageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.database_url = URL.create(
            "sqlite", database=os.path.join(self.directory.name, "auth.sqlite3")
        ).render_as_string(hide_password=False)
        self.store = AuthStore(self.database_url)

    def tearDown(self):
        get_engine(self.database_url).dispose()
        self.directory.cleanup()
        auth_module._jwks_cache.update(keys=[], expires_at=0, domain="")

    def test_registration_login_and_validation_errors(self):
        invalid = (
            ("bad-email", "Name", "password-123"),
            ("person@example.com", " ", "password-123"),
            ("person@example.com", "Name", "short"),
            ("person@example.com", "Name", "x" * 129),
        )
        for email, name, password in invalid:
            with self.subTest(email=email, name=name), self.assertRaises(ValueError):
                self.store.register(email, name, password)

        user, token = self.store.register("Person@example.com", " Person ", "password-123")
        self.store.initialize()
        self.assertEqual(user["email"], "person@example.com")
        self.assertEqual(self.store.get_user(token)["id"], user["id"])
        with self.assertRaisesRegex(ValueError, "incorrect"):
            self.store.login("missing@example.com", "password-123")
        with self.assertRaisesRegex(ValueError, "incorrect"):
            self.store.login("person@example.com", "wrong-password")

    def test_initialization_rechecks_schema_state_after_lock_acquisition(self):
        class ConcurrentInitializer:
            def __init__(self, instance):
                self.instance = instance

            def __enter__(self):
                self.instance._schema_initialized = True
                return self

            def __exit__(self, *_args):
                return False

        store = AuthStore(self.database_url)
        store._schema_lock = ConcurrentInitializer(store)
        store.initialize()
        self.assertTrue(store._schema_initialized)

    async def test_authentication_missing_expired_and_auth0_failures(self):
        with self.assertRaises(HTTPException) as missing:
            await auth_module.require_auth(None, None)
        self.assertEqual(missing.exception.status_code, 401)

        with (
            patch.object(auth_module.auth_store, "get_user", return_value=None),
            patch.dict(os.environ, {"AUTH0_ENABLED": "false"}, clear=False),
        ):
            with self.assertRaises(HTTPException) as expired:
                await auth_module.require_auth(
                    HTTPAuthorizationCredentials(scheme="Bearer", credentials="expired"),
                    None,
                )
        self.assertEqual(expired.exception.status_code, 401)

        with (
            patch.object(auth_module.auth_store, "get_user", return_value=None),
            patch.dict(
                os.environ,
                {
                    "AUTH0_ENABLED": "true",
                    "AUTH0_DOMAIN": "example.auth0.com",
                    "AUTH0_AUDIENCE": "",
                },
                clear=False,
            ),
        ):
            with self.assertRaises(HTTPException) as no_audience:
                await auth_module.require_auth(
                    HTTPAuthorizationCredentials(scheme="Bearer", credentials="token"),
                    None,
                )
        self.assertEqual(no_audience.exception.status_code, 503)

        with (
            patch.object(auth_module.auth_store, "get_user", return_value=None),
            patch.dict(
                os.environ,
                {
                    "AUTH0_ENABLED": "true",
                    "AUTH0_DOMAIN": "example.auth0.com",
                    "AUTH0_AUDIENCE": "api",
                },
                clear=False,
            ),
            patch.object(auth_module, "_get_jwks", new=AsyncMock(side_effect=ValueError("offline"))),
        ):
            with self.assertRaises(HTTPException) as unavailable:
                await auth_module.require_auth(
                    HTTPAuthorizationCredentials(scheme="Bearer", credentials="token"),
                    None,
                )
        self.assertEqual(unavailable.exception.status_code, 503)

    async def test_auth0_rejects_missing_signing_key_and_invalid_claims(self):
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="token")
        environment = {
            "AUTH0_ENABLED": "true",
            "AUTH0_DOMAIN": "example.auth0.com",
            "AUTH0_AUDIENCE": "api",
        }
        with (
            patch.object(auth_module.auth_store, "get_user", return_value=None),
            patch.dict(os.environ, environment, clear=False),
            patch.object(auth_module, "_get_jwks", new=AsyncMock(return_value=[])),
            patch.object(auth_module.jwt, "get_unverified_header", return_value={"kid": "missing"}),
        ):
            with self.assertRaises(HTTPException) as missing_key:
                await auth_module.require_auth(credentials, None)
        self.assertEqual(missing_key.exception.status_code, 401)

        with (
            patch.object(auth_module.auth_store, "get_user", return_value=None),
            patch.dict(os.environ, environment, clear=False),
            patch.object(auth_module, "_get_jwks", new=AsyncMock(return_value=[{"kid": "key"}])),
            patch.object(auth_module.jwt, "get_unverified_header", return_value={"kid": "key"}),
            patch.object(auth_module.jwt, "decode", side_effect=JWTError("bad token")),
        ):
            with self.assertRaises(HTTPException) as invalid:
                await auth_module.require_auth(credentials, None)
        self.assertEqual(invalid.exception.status_code, 401)

    async def test_jwks_fetch_cache_empty_keys_and_http_error(self):
        response = httpx.Response(
            200,
            json={"keys": [{"kid": "a"}]},
            request=httpx.Request("GET", "https://example.com/jwks"),
        )

        class FakeClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return None

            async def get(self, _url):
                return response

        with patch.object(auth_module.httpx, "AsyncClient", return_value=FakeClient()):
            keys = await auth_module._get_jwks("cache.example.com")
            self.assertEqual(keys, [{"kid": "a"}])
            self.assertIs(await auth_module._get_jwks("cache.example.com"), keys)

        auth_module._jwks_cache.update(keys=[], expires_at=0, domain="")
        response = httpx.Response(
            200,
            json={"keys": []},
            request=httpx.Request("GET", "https://example.com/jwks"),
        )
        with patch.object(auth_module.httpx, "AsyncClient", return_value=FakeClient()):
            with self.assertRaises(ValueError):
                await auth_module._get_jwks("empty.example.com")

        class FailingClient(FakeClient):
            async def get(self, _url):
                raise httpx.ConnectError("offline")

        with patch.object(auth_module.httpx, "AsyncClient", return_value=FailingClient()):
            with self.assertRaises(httpx.HTTPError):
                await auth_module._get_jwks("offline.example.com")


class IntegrationCoverageTests(unittest.IsolatedAsyncioTestCase):
    async def test_currency_conversion_success_and_missing_rate(self):
        original_client = httpx.AsyncClient

        def client_for(payload):
            async def handler(_request):
                return httpx.Response(200, json=payload)

            return original_client(transport=httpx.MockTransport(handler))

        self.assertEqual(await integrations.convert_amount(4.567, "usd", "USD"), (4.57, 1.0))
        with patch.object(
            integrations.httpx,
            "AsyncClient",
            side_effect=lambda **_kwargs: client_for({"result": "success", "rates": {"EUR": 0.9}}),
        ):
            self.assertEqual(await integrations.convert_amount(10, "usd", "eur"), (9.0, 0.9))
        for payload in ({"result": "error", "rates": {"EUR": 0.9}}, {"result": "success", "rates": {}}):
            with patch.object(
                integrations.httpx,
                "AsyncClient",
                side_effect=lambda payload=payload, **_kwargs: client_for(payload),
            ):
                with self.assertRaises(ValueError):
                    await integrations.convert_amount(10, "USD", "EUR")

    async def test_location_not_found_and_weather_lookup(self):
        original_client = httpx.AsyncClient

        def make_client(iterator):
            async def handler(_request):
                return httpx.Response(200, json=next(iterator))

            return original_client(transport=httpx.MockTransport(handler))

        with patch.object(
            integrations.httpx,
            "AsyncClient",
            side_effect=lambda **_kwargs: make_client(iter([{"results": []}])),
        ):
            with self.assertRaisesRegex(ValueError, "No location found"):
                await integrations.geocode_location("Nowhere")

        weather_results = iter(
            [
                {
                    "results": [
                        {
                            "name": "Pune",
                            "country": "India",
                            "latitude": 18.5,
                            "longitude": 73.8,
                            "timezone": "Asia/Kolkata",
                        }
                    ]
                },
                {"current": {"temperature_2m": 27.5}},
            ]
        )
        with (
            patch.dict(os.environ, {"OPEN_METEO_FORECAST_URL": "https://weather.example/forecast"}),
            patch.object(
                integrations.httpx,
                "AsyncClient",
                side_effect=lambda **_kwargs: make_client(
                    weather_results
                ),
            ),
        ):
            result = await integrations.geocode_location("Pune")
        self.assertEqual(result["name"], "Pune")
        self.assertEqual(result["temperature_c"], 27.5)


class MainHelperCoverageTests(unittest.IsolatedAsyncioTestCase):
    async def test_date_span_and_integration_helpers(self):
        original_langfuse = main.langfuse
        self.addCleanup(setattr, main, "langfuse", original_langfuse)
        main.langfuse = None
        self.assertEqual(main._excel_date(datetime(2025, 1, 2, 12)), date(2025, 1, 2))
        self.assertEqual(main._excel_date(date(2025, 1, 2)), date(2025, 1, 2))
        self.assertEqual(main._excel_date("2025-01-02"), date(2025, 1, 2))

        self.assertIsNone(main._span("test", {}))
        main.langfuse = SimpleNamespace(
            start_as_current_observation=Mock(return_value="span")
        )
        self.assertEqual(main._span("test", {"safe": True}), "span")
        main._update_span(None, {})
        main._update_span(SimpleNamespace(), {})
        span = SimpleNamespace(update=Mock())
        main._update_span(span, {"count": 1})
        span.update.assert_called_once_with(output={"count": 1})

        span_context = MagicMock()
        span_context.__enter__ = Mock(return_value=span_context)
        span_context.__exit__ = Mock(return_value=False)
        main.langfuse.start_as_current_observation.return_value = span_context
        with patch.object(main, "convert_amount", new=AsyncMock(return_value=(4.0, 2.0))):
            self.assertEqual(await main._convert_amount(2, "usd", "eur"), (4.0, 2.0))
        with patch.object(
            main, "geocode_location", new=AsyncMock(return_value={"name": "Pune"})
        ):
            self.assertEqual(await main._lookup_location("Pune"), {"name": "Pune"})

        main.langfuse = None
        with patch.object(main, "convert_amount", new=AsyncMock(return_value=(5.0, 1.0))):
            self.assertEqual(await main._convert_amount(5, "INR", "INR"), (5.0, 1.0))
        with patch.object(
            main, "geocode_location", new=AsyncMock(return_value={"name": "Pune"})
        ):
            self.assertEqual(await main._lookup_location("Pune"), {"name": "Pune"})

    def test_fallback_reply_covers_finance_topics_and_empty_states(self):
        def reply(message, session=None):
            current = session or FinanceSession()
            return main._fallback_reply(current, message, current.dashboard())

        self.assertIn("What is your monthly", reply("salary?"))
        with_income = FinanceSession(monthly_income=1000)
        self.assertIn("1,000.00", reply("income?", with_income))

        self.assertIn("Tell me your savings goal", reply("goal"))
        goal = FinanceSession(monthly_income=1000)
        goal.add_goal("Trip", 500, 100, date.today() - timedelta(days=1))
        self.assertIn("target date passed", reply("goal", goal))
        self.assertIn("logged", reply("weekly"))

        self.assertIn("What is your monthly", reply("budget"))
        self.assertIn("Housing", reply("budget", with_income))

        self.assertIn("no expenses have been recorded", reply("alert"))
        spent = FinanceSession(monthly_income=1000)
        spent.add_transaction("Groceries", 10)
        self.assertIn("no overspending alert", reply("alert", spent))
        over = FinanceSession(monthly_income=10)
        over.add_transaction("Groceries", 20)
        self.assertIn("above your monthly income", reply("alert", over))

        self.assertIn("Use Add your location", reply("weather"))
        located = FinanceSession(location={"name": "Pune", "country": "India"})
        self.assertIn("Pune, India", reply("location", located))
        located.location["temperature_c"] = 25
        self.assertIn("25°C", reply("location", located))

        self.assertIn("No expenses are categorized", reply("category"))
        categorized = FinanceSession()
        categorized.add_transaction("Groceries", 5)
        self.assertIn("Food", reply("breakdown", categorized))
        self.assertIn("I’m ready to help", reply("unrecognized"))
        self.assertIn("Hi!", reply("hello", categorized))
        self.assertIn("Hi!", reply("hello", with_income))
        self.assertIn("What would you like to know", reply("unrecognized", categorized))
        self.assertIn("I’m Alexa", reply("what are you doing", categorized))
        self.assertIn(
            "city-specific cost-of-living data",
            reply("what is the cost of living in Mumbai", categorized),
        )
        self.assertIn("spending summary", reply("month", FinanceSession()))
        self.assertIn("monthly income is", reply("month", with_income))
        self.assertIn("Set your monthly income", reply("month", categorized))
        income_and_spending = FinanceSession(monthly_income=1000)
        income_and_spending.add_transaction("Groceries", 5)
        self.assertIn("That leaves 995.00 INR", reply("month summary", income_and_spending))

    async def test_llm_reply_without_key_and_supported_content_shapes(self):
        session = FinanceSession()
        dashboard = session.dashboard()
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GEMINI_API_KEY", None)
            self.assertIsNone(await main._llm_reply(session, "hello", dashboard))

        content = {"value": "unused"}
        captured_context = {}

        class FakeChain:
            async def ainvoke(self, context):
                captured_context.update(context)
                return SimpleNamespace(content=content)

        class FakePrompt:
            @classmethod
            def from_messages(cls, messages):
                self = cls()
                self.messages = messages
                return self

            def __or__(self, _model):
                return FakeChain()

        class FakeModel:
            def __init__(self, **_kwargs):
                pass

        prompt_module = types.ModuleType("langchain_core.prompts")
        prompt_module.ChatPromptTemplate = FakePrompt
        prompt_module.MessagesPlaceholder = lambda variable_name: ("placeholder", variable_name)
        model_module = types.ModuleType("langchain_google_genai")
        model_module.ChatGoogleGenerativeAI = FakeModel
        core_module = types.ModuleType("langchain_core")
        core_module.prompts = prompt_module
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=False),
            patch.dict(
                sys.modules,
                {
                    "langchain_core": core_module,
                    "langchain_core.prompts": prompt_module,
                    "langchain_google_genai": model_module,
                },
            ),
        ):
            for value, expected in (
                ("  direct reply  ", "direct reply"),
                (["one", {"text": "two"}, {"text": 4}, 3], "one\ntwo"),
                ([], "[]"),
            ):
                content = value
                self.assertEqual(await main._llm_reply(session, "hello", dashboard), expected)

            identity_reply = await main._llm_reply(session, "what is your name", dashboard)
            city_cost_reply = await main._llm_reply(
                session, "what is the cost to live in Mumbai", dashboard
            )
            self.assertIn("I’m Alexa", identity_reply)
            self.assertIn("city-specific cost-of-living data", city_cost_reply)

            session.conversation = [
                {"role": "user", "content": "My income is 50,000"},
                {"role": "assistant", "content": "I’ll use that income for your budget."},
                {"role": "user", "content": "What should I save?"},
            ]
            await main._llm_reply(session, "What should I save?", dashboard)
            self.assertEqual(
                captured_context["history"],
                [
                    ("human", "My income is 50,000"),
                    ("ai", "I’ll use that income for your budget."),
                ],
            )
            self.assertEqual(captured_context["message"], "What should I save?")

    async def test_llm_import_error_is_actionable(self):
        real_import = builtins.__import__

        def unavailable(name, *args, **kwargs):
            if name == "langchain_google_genai":
                raise ImportError("not installed")
            return real_import(name, *args, **kwargs)

        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=False),
            patch("builtins.__import__", side_effect=unavailable),
        ):
            with self.assertRaisesRegex(RuntimeError, "Install langchain-google-genai"):
                await main._llm_reply(FinanceSession(), "hello", FinanceSession().dashboard())

    async def test_lifespan_configuration_and_tracing_flush(self):
        saved_store = main.store
        saved_langfuse = main.langfuse
        store = SessionStore()
        main.store = store
        tracer = SimpleNamespace(flush=Mock())
        main.langfuse = tracer
        try:
            with patch.dict(os.environ, {"DATABASE_URL": ""}, clear=False):
                with self.assertRaisesRegex(RuntimeError, "DATABASE_URL must be set"):
                    async with main.lifespan(None):
                        pass

            with (
                patch.dict(
                    os.environ,
                    {
                        "DATABASE_URL": "sqlite:///tmp/lifespan.sqlite3",
                        "AUTH0_ENABLED": "true",
                        "AUTH0_DOMAIN": "example.auth0.com",
                        "AUTH0_AUDIENCE": "",
                    },
                    clear=False,
                ),
                patch.object(main.auth_store, "initialize"),
                patch.object(store, "initialize"),
            ):
                with self.assertRaisesRegex(RuntimeError, "AUTH0_AUDIENCE must be configured"):
                    async with main.lifespan(None):
                        pass

            with (
                patch.dict(
                    os.environ,
                    {
                        "DATABASE_URL": "sqlite:///tmp/lifespan.sqlite3",
                        "AUTH0_ENABLED": "false",
                        "AUTH0_DOMAIN": "",
                    },
                    clear=False,
                ),
                patch.object(main.auth_store, "initialize"),
                patch.object(store, "initialize"),
            ):
                async with main.lifespan(None):
                    self.assertEqual(store.database_url, "sqlite:///tmp/lifespan.sqlite3")
            tracer.flush.assert_called_once()
        finally:
            main.store = saved_store
            main.langfuse = saved_langfuse

    def test_import_time_optional_tracing_and_cors_configuration(self):
        try:
            with patch.dict(
                os.environ,
                {
                    "LANGFUSE_SECRET_KEY": "",
                    "LANGFUSE_PUBLIC_KEY": "",
                    "FRONTEND_ORIGINS": "",
                },
                clear=False,
            ):
                importlib.reload(main)
                self.assertIsNone(main.langfuse)

            with patch.dict(
                os.environ,
                {
                    "LANGFUSE_SECRET_KEY": "",
                    "LANGFUSE_PUBLIC_KEY": "",
                    "FRONTEND_ORIGINS": "https://example.test, https://other.test/",
                },
                clear=False,
            ):
                importlib.reload(main)
                cors = next(
                    middleware
                    for middleware in main.app.user_middleware
                    if middleware.cls.__name__ == "CORSMiddleware"
                )
                self.assertEqual(
                    cors.kwargs["allow_origins"],
                    ["https://example.test", "https://other.test"],
                )

            real_import = builtins.__import__

            def unavailable(name, *args, **kwargs):
                if name == "langfuse":
                    raise ImportError("not installed")
                return real_import(name, *args, **kwargs)

            with (
                patch.dict(
                    os.environ,
                    {
                        "LANGFUSE_SECRET_KEY": "test-secret",
                        "LANGFUSE_PUBLIC_KEY": "test-public",
                        "FRONTEND_ORIGINS": "",
                    },
                    clear=False,
                ),
                patch("builtins.__import__", side_effect=unavailable),
            ):
                with self.assertRaisesRegex(RuntimeError, "Install the Langfuse dependency"):
                    importlib.reload(main)
        finally:
            importlib.reload(main)

    def test_frontend_mounts_development_redirect_and_built_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dev_frontend = root / "dev"
            dev_frontend.mkdir()
            dev_app = FastAPI()
            main._configure_frontend(dev_app, dev_frontend, dev_frontend / "dist")
            dev_response = TestClient(dev_app).get("/")
            self.assertEqual(dev_response.json()["url"], "http://127.0.0.1:5173")

            dist = root / "built" / "dist"
            assets = dist / "assets"
            assets.mkdir(parents=True)
            (dist / "config.js").write_text("window.config = {};", encoding="utf-8")
            (dist / "index.html").write_text("<html>ready</html>", encoding="utf-8")
            (assets / "app.js").write_text("console.log('ready');", encoding="utf-8")
            built_app = FastAPI()
            main._configure_frontend(built_app, root / "built", dist)
            built_client = TestClient(built_app)
            self.assertEqual(built_client.get("/config.js").text, "window.config = {};")
            self.assertIn("ready", built_client.get("/").text)
            self.assertEqual(built_client.get("/assets/app.js").text, "console.log('ready');")

            empty_app = FastAPI()
            main._configure_frontend(empty_app, root / "missing", root / "missing-dist")
            self.assertEqual(TestClient(empty_app).get("/").status_code, 404)


class MainApiCoverageTests(unittest.TestCase):
    headers = ["date", "type", "description", "category", "income_type", "amount", "currency"]

    def setUp(self):
        self.saved_store = main.store
        self.saved_auth_store = main.auth_store
        self.saved_module_auth_store = auth_module.auth_store
        self.saved_langfuse = main.langfuse
        self.saved_overrides = dict(main.app.dependency_overrides)
        main.store = SessionStore()
        main.langfuse = None
        main.app.dependency_overrides[main.require_auth] = lambda: None
        self.session_id = "coverage-api-session"
        self.client = TestClient(main.app)

    def tearDown(self):
        main.store = self.saved_store
        main.auth_store = self.saved_auth_store
        auth_module.auth_store = self.saved_module_auth_store
        main.langfuse = self.saved_langfuse
        main.app.dependency_overrides.clear()
        main.app.dependency_overrides.update(self.saved_overrides)

    @classmethod
    def workbook_bytes(cls, rows=(), headers=None):
        workbook = Workbook()
        worksheet = workbook.active
        worksheet.append(headers or cls.headers)
        for row in rows:
            worksheet.append(row)
        output = BytesIO()
        workbook.save(output)
        return output.getvalue()

    def upload(self, rows=(), filename="transactions.xlsx", headers=None, content=None):
        return self.client.post(
            "/api/transactions/import",
            data={"session_id": self.session_id},
            files={
                "file": (
                    filename,
                    content if content is not None else self.workbook_bytes(rows, headers),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )

    def test_auth_health_and_logout_error_responses(self):
        self.assertEqual(self.client.get("/api/health").json()["status"], "ok")
        with patch.object(main.auth_store, "register", side_effect=ValueError("Invalid account data")):
            response = self.client.post(
                "/api/auth/register",
                json={"name": "User", "email": "user@example.com", "password": "password-123"},
            )
        self.assertEqual(response.status_code, 422)

        with patch.object(main.auth_store, "register", side_effect=ValueError("already exists")):
            response = self.client.post(
                "/api/auth/register",
                json={"name": "User", "email": "user@example.com", "password": "password-123"},
            )
        self.assertEqual(response.status_code, 409)

        with patch.object(main.auth_store, "login", side_effect=ValueError("incorrect")):
            response = self.client.post(
                "/api/auth/login",
                json={"email": "user@example.com", "password": "password-123"},
            )
        self.assertEqual(response.status_code, 401)

        with patch.object(main.auth_store, "revoke") as revoke:
            logged_out = self.client.post(
                "/api/auth/logout", headers={"Authorization": "Bearer token"}
            )
            self.assertEqual(logged_out.status_code, 200)
            revoke.assert_called_once_with("token")
            revoke.reset_mock()
            self.client.post("/api/auth/logout")
            revoke.assert_not_called()

    def test_current_user_local_and_missing_user_paths(self):
        local_user = {"id": "local", "email": "x@example.com", "name": "X"}
        with patch.object(main.auth_store, "get_user", return_value=local_user):
            user = asyncio.run(
                main.current_user(
                    user_id="local",
                    credentials=None,
                    auth_cookie="token",
                )
            )
        self.assertEqual(user, local_user)

        with patch.object(main.auth_store, "get_user", return_value=None):
            with self.assertRaises(HTTPException) as missing:
                asyncio.run(
                    main.current_user(user_id=None, credentials=None, auth_cookie=None)
                )
        self.assertEqual(missing.exception.status_code, 401)

    def test_transaction_batch_rolls_back_on_invalid_row_and_rate_failure(self):
        request = {
            "session_id": self.session_id,
            "transactions": [
                {"description": "First", "amount": 1, "currency": "INR"},
                {"description": "Second", "amount": 2, "currency": "INR", "category": "Invalid"},
            ],
        }
        with patch.object(main, "_convert_amount", new=AsyncMock(return_value=(1, 1))):
            response = self.client.post("/api/transactions", json=request)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(main.store.get(self.session_id).transactions, [])

        request["transactions"][1]["category"] = "Food"
        with patch.object(
            main,
            "_convert_amount",
            new=AsyncMock(side_effect=[(1, 1), httpx.ConnectError("offline")]),
        ):
            response = self.client.post("/api/transactions", json=request)
        self.assertEqual(response.status_code, 502)
        self.assertEqual(main.store.get(self.session_id).transactions, [])

    def test_excel_import_rejects_bad_file_types_sizes_and_headers(self):
        self.assertEqual(self.upload(filename="transactions.csv").status_code, 415)
        oversized = self.upload(content=b"x" * (main.MAX_EXCEL_BYTES + 1))
        self.assertEqual(oversized.status_code, 413)
        self.assertEqual(self.upload(content=b"not a workbook").status_code, 422)
        missing_headers = self.upload(headers=["description"], rows=[["x"]])
        self.assertEqual(missing_headers.status_code, 422)
        self.assertIn("missing required columns", missing_headers.json()["detail"])

    def test_excel_import_validates_rows_and_enforces_row_limit(self):
        invalid_date = self.upload(
            rows=[["not-a-date", "expense", "Coffee", "Food", "", 4, "INR"]]
        )
        self.assertEqual(invalid_date.status_code, 422)
        self.assertIn("Row 2", invalid_date.json()["detail"])

        invalid_amount = self.upload(rows=[["2026-01-01", "expense", "Coffee", "Food", "", "bad", "INR"]])
        self.assertEqual(invalid_amount.status_code, 422)

        no_income_type = self.upload(
            rows=[["2026-01-01", "income", "Pay", "", "", 10, "INR"]]
        )
        self.assertEqual(no_income_type.status_code, 422)
        self.assertIn("income_type is required", no_income_type.json()["detail"])

        with patch.object(main, "MAX_EXCEL_ROWS", 1):
            too_many = self.upload(
                rows=[
                    ["2026-01-01", "expense", "A", "Food", "", 1, "INR"],
                    ["2026-01-02", "expense", "B", "Food", "", 2, "INR"],
                ]
            )
        self.assertEqual(too_many.status_code, 422)
        self.assertIn("at most 1 transaction rows", too_many.json()["detail"])

        ten_invalid = self.upload(
            rows=[
                [f"invalid-{index}", "expense", "Coffee", "Food", "", 4, "INR"]
                for index in range(10)
            ]
        )
        self.assertEqual(ten_invalid.status_code, 422)
        self.assertIn("Row 11", ten_invalid.json()["detail"])

    def test_excel_import_conversion_errors_and_successful_categorization(self):
        foreign_row = ["2026-01-01", "expense", "Museum", "", "", 10, "EUR"]
        with patch.object(main, "_convert_amount", new=AsyncMock(side_effect=ValueError("rate missing"))):
            value_error = self.upload(rows=[foreign_row])
        self.assertEqual(value_error.status_code, 422)

        with patch.object(main, "_convert_amount", new=AsyncMock(side_effect=httpx.ConnectError("offline"))):
            http_error = self.upload(rows=[foreign_row])
        self.assertEqual(http_error.status_code, 502)

        with patch.object(main, "_convert_amount", new=AsyncMock(return_value=(12, 1.2))):
            imported = self.upload(rows=[[""] * len(self.headers), foreign_row])
        self.assertEqual(imported.status_code, 200)
        self.assertEqual(main.store.get(self.session_id).transactions[0]["category"], "Other")

    def test_excel_import_transaction_creation_rolls_back(self):
        rows = [
            ["2026-01-01", "expense", "First", "Food", "", 1, "INR"],
            ["2026-01-02", "expense", "Second", "Food", "", 2, "INR"],
        ]
        original_add = FinanceSession.add_transaction
        calls = 0

        def fail_second(session, *args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise ValueError("invalid imported transaction")
            return original_add(session, *args, **kwargs)

        with patch.object(FinanceSession, "add_transaction", new=fail_second):
            response = self.upload(rows=rows)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(main.store.get(self.session_id).transactions, [])

    def test_miscellaneous_api_error_paths_and_export_sanitization(self):
        budget = self.client.put(
            "/api/budgets",
            json={
                "session_id": self.session_id,
                "category": "NotACategory",
                "amount": 10,
                "month": date.today().strftime("%Y-%m"),
            },
        )
        self.assertEqual(budget.status_code, 422)
        goal = self.client.post(
            "/api/goals",
            json={"session_id": self.session_id, "name": " ", "target": 10},
        )
        self.assertEqual(goal.status_code, 422)
        missing_goal = self.client.post(
            "/api/goals/not-found/contributions",
            json={"session_id": self.session_id, "amount": 1},
        )
        self.assertEqual(missing_goal.status_code, 404)

        with patch.object(main, "_lookup_location", new=AsyncMock(side_effect=ValueError("unknown place"))):
            not_found = self.client.post(
                "/api/location", json={"session_id": self.session_id, "query": "Nowhere"}
            )
        self.assertEqual(not_found.status_code, 404)
        with patch.object(
            main, "_lookup_location", new=AsyncMock(side_effect=httpx.ConnectError("offline"))
        ):
            unavailable = self.client.post(
                "/api/location", json={"session_id": self.session_id, "query": "Nowhere"}
            )
        self.assertEqual(unavailable.status_code, 502)

        current = main.store.get(self.session_id)
        current.transactions.append(
            {
                "date": "2026-01-01",
                "description": "=1+1",
                "amount": 1,
                "currency": "INR",
            }
        )
        exported = self.client.get(f"/api/transactions/export?session_id={self.session_id}")
        sheet = load_workbook(BytesIO(exported.content), read_only=True, data_only=True).active
        self.assertEqual(sheet["C2"].value, "=1+1")
        self.assertEqual(sheet["C2"].data_type, "s")

    def test_chat_error_and_pending_transaction_paths(self):
        current = main.store.get(self.session_id)
        current.add_transaction("Coffee", 1)
        currency_conflict = self.client.post(
            "/api/chat",
            json={"session_id": self.session_id, "message": "My income is $200"},
        )
        self.assertEqual(currency_conflict.status_code, 422)

        current.transactions.clear()
        current.pending_transaction_ids.append("stale-transaction-id")
        awaiting = self.client.post(
            "/api/chat",
            json={"session_id": self.session_id, "message": "Hello"},
        )
        self.assertIn("Which category", awaiting.json()["reply"])

        with patch.object(
            main, "_convert_amount", new=AsyncMock(side_effect=RuntimeError("unexpected"))
        ):
            failed = self.client.post(
                "/api/chat",
                json={"session_id": self.session_id, "message": "Unknown shop 2"},
            )
        self.assertEqual(failed.status_code, 502)

        goal_chat = self.client.post(
            "/api/chat",
            json={"session_id": self.session_id, "message": "goal for Trip 500"},
        )
        self.assertEqual(goal_chat.status_code, 200)

    def test_successful_location_and_traced_chat_fallback(self):
        with patch.object(
            main,
            "_lookup_location",
            new=AsyncMock(return_value={"name": "Pune", "country": "India"}),
        ):
            location = self.client.post(
                "/api/location", json={"session_id": self.session_id, "query": "Pune"}
            )
        self.assertEqual(location.status_code, 200)
        self.assertEqual(location.json()["location"]["name"], "Pune")

        span = MagicMock()
        main.langfuse = SimpleNamespace(
            start_as_current_observation=Mock(return_value=span)
        )
        with patch.object(main, "_llm_reply", new=AsyncMock(return_value=None)):
            response = self.client.post(
                "/api/chat", json={"session_id": self.session_id, "message": "Hello"}
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Hi!", response.json()["reply"])
        span.update.assert_called_once()
