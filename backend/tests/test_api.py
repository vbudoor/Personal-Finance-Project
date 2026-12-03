import unittest
import os
import tempfile
from io import BytesIO
from datetime import date
from http.cookies import SimpleCookie
from unittest.mock import AsyncMock, patch

from openpyxl import Workbook, load_workbook
from fastapi.testclient import TestClient
from sqlalchemy.engine import URL

from backend.app.database import get_engine

_ORIGINAL_DATABASE_URL = os.environ.get("DATABASE_URL")
_TEST_DATABASE_DIRECTORY = tempfile.TemporaryDirectory()
_TEST_DATABASE_URL = URL.create(
    "sqlite",
    database=os.path.join(_TEST_DATABASE_DIRECTORY.name, "test.sqlite3"),
).render_as_string(hide_password=False)
os.environ["DATABASE_URL"] = _TEST_DATABASE_URL

from backend.app import auth as auth_module, main
from backend.app.auth import AuthStore
from backend.app.finance import SessionStore


class FinanceApiTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls):
        get_engine(_TEST_DATABASE_URL).dispose()
        if _ORIGINAL_DATABASE_URL is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = _ORIGINAL_DATABASE_URL
        _TEST_DATABASE_DIRECTORY.cleanup()

    def setUp(self):
        self._auth_enabled = os.environ.pop("AUTH0_ENABLED", None)
        self._auth_domain = os.environ.pop("AUTH0_DOMAIN", None)
        self._auth_audience = os.environ.pop("AUTH0_AUDIENCE", None)
        self._gemini_key = os.environ.pop("GEMINI_API_KEY", None)
        self._langfuse_secret = os.environ.pop("LANGFUSE_SECRET_KEY", None)
        self._langfuse_public = os.environ.pop("LANGFUSE_PUBLIC_KEY", None)
        self._main_langfuse = main.langfuse
        self._main_store = main.store
        self._main_auth_store = main.auth_store
        self._module_auth_store = auth_module.auth_store
        main.store = SessionStore()
        main.langfuse = None
        main.store.sessions.clear()
        main.store.owners.clear()
        main.app.dependency_overrides[main.require_auth] = lambda: None
        self.client = TestClient(main.app)
        self.session_id = "api-test-session"

    def tearDown(self):
        main.langfuse = self._main_langfuse
        main.store = self._main_store
        main.auth_store = self._main_auth_store
        auth_module.auth_store = self._module_auth_store
        main.app.dependency_overrides.clear()
        if self._auth_enabled is not None:
            os.environ["AUTH0_ENABLED"] = self._auth_enabled
        if self._auth_domain is not None:
            os.environ["AUTH0_DOMAIN"] = self._auth_domain
        if self._auth_audience is not None:
            os.environ["AUTH0_AUDIENCE"] = self._auth_audience
        if self._gemini_key is not None:
            os.environ["GEMINI_API_KEY"] = self._gemini_key
        if self._langfuse_secret is not None:
            os.environ["LANGFUSE_SECRET_KEY"] = self._langfuse_secret
        if self._langfuse_public is not None:
            os.environ["LANGFUSE_PUBLIC_KEY"] = self._langfuse_public

    def test_registration_login_and_account_data_persistence(self):
        with tempfile.TemporaryDirectory() as directory:
            database = os.path.join(directory, "test.sqlite3")
            database_url = URL.create("sqlite", database=database).render_as_string(hide_password=False)
            auth_store = AuthStore(database_url)
            main.auth_store = auth_store
            auth_module.auth_store = auth_store
            main.store = SessionStore(database_url=database_url)
            main.app.dependency_overrides.pop(main.require_auth)

            registered = self.client.post(
                "/api/auth/register",
                json={
                    "name": "Penny User",
                    "email": "person@example.com",
                    "password": "safe-password-123",
                },
            )
            self.assertEqual(registered.status_code, 201)
            account = registered.json()
            session_id = account["user"]["session_id"]
            cookie = SimpleCookie()
            cookie.load(registered.headers["set-cookie"])
            token = cookie["penny_access_token"].value
            headers = {"Authorization": f"Bearer {token}"}

            profile = self.client.put(
                "/api/profile",
                headers=headers,
                json={"session_id": session_id, "monthly_income": 50000, "currency": "INR"},
            )
            self.assertEqual(profile.status_code, 200)

            duplicate = self.client.post(
                "/api/auth/register",
                json={
                    "name": "Another User",
                    "email": "PERSON@example.com",
                    "password": "safe-password-123",
                },
            )
            self.assertEqual(duplicate.status_code, 409)

            login = self.client.post(
                "/api/auth/login",
                json={"email": "person@example.com", "password": "safe-password-123"},
            )
            self.assertEqual(login.status_code, 200)
            self.assertEqual(login.json()["user"]["session_id"], session_id)

            second = self.client.post(
                "/api/auth/register",
                json={
                    "name": "Other User",
                    "email": "other@example.com",
                    "password": "another-password-123",
                },
            )
            self.assertEqual(second.status_code, 201)
            second_cookie = SimpleCookie()
            second_cookie.load(second.headers["set-cookie"])
            second_headers = {"Authorization": f"Bearer {second_cookie['penny_access_token'].value}"}

            main.store = SessionStore(database_url=database_url)
            restored = self.client.get(f"/api/session/{session_id}", headers=headers)
            self.assertEqual(restored.status_code, 200)
            self.assertEqual(restored.json()["dashboard"]["monthly_income"], 50000)
            forbidden = self.client.get(f"/api/session/{session_id}", headers=second_headers)
            self.assertEqual(forbidden.status_code, 403)

            self.client.post("/api/auth/logout", headers=headers)
            expired = self.client.get(f"/api/session/{session_id}", headers=headers)
            self.assertEqual(expired.status_code, 401)
            get_engine(database_url).dispose()

    def test_profile_transactions_goals_and_conversation(self):
        profile = self.client.put(
            "/api/profile",
            json={"session_id": self.session_id, "monthly_income": 50000, "currency": "INR"},
        )
        self.assertEqual(profile.status_code, 200)

        with patch.object(main, "_convert_amount", new=AsyncMock(return_value=(84, 1.0))):
            transaction = self.client.post(
                "/api/transactions",
                json={
                    "session_id": self.session_id,
                    "transactions": [
                        {
                            "description": "Groceries",
                            "amount": 84,
                            "currency": "INR",
                            "date": date.today().isoformat(),
                        }
                    ],
                },
            )
        self.assertEqual(transaction.status_code, 200)
        self.assertEqual(transaction.json()["dashboard"]["spent_this_month"], 84)
        self.assertEqual(transaction.json()["created"][0]["category"], "Food")
        currency_change = self.client.put(
            "/api/profile",
            json={"session_id": self.session_id, "monthly_income": 50000, "currency": "EUR"},
        )
        self.assertEqual(currency_change.status_code, 422)

        goal = self.client.post(
            "/api/goals",
            json={"session_id": self.session_id, "name": "Emergency fund", "target": 2000},
        )
        self.assertEqual(goal.status_code, 200)
        self.assertEqual(goal.json()["dashboard"]["goals"][0]["progress"], 0)
        goal_id = goal.json()["goal"]["id"]
        contribution = self.client.post(
            f"/api/goals/{goal_id}/contributions",
            json={"session_id": self.session_id, "amount": 500},
        )
        self.assertEqual(contribution.status_code, 200)
        self.assertEqual(contribution.json()["dashboard"]["goals"][0]["progress"], 25)
        too_much = self.client.post(
            f"/api/goals/{goal_id}/contributions",
            json={"session_id": self.session_id, "amount": 2000},
        )
        self.assertEqual(too_much.status_code, 422)

        chat = self.client.post(
            "/api/chat",
            json={"session_id": self.session_id, "message": "How am I doing this month?"},
        )
        self.assertEqual(chat.status_code, 200)
        self.assertIn("Food", chat.json()["reply"])

        cleared = self.client.delete(f"/api/session/{self.session_id}/conversation")
        self.assertEqual(cleared.status_code, 200)
        self.assertEqual(
            self.client.get(f"/api/session/{self.session_id}").json()["conversation"],
            [],
        )

    def test_chat_income_is_not_recorded_as_an_expense(self):
        response = self.client.post(
            "/api/chat",
            json={"session_id": self.session_id, "message": "My monthly income is ₹50,000"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["dashboard"]["monthly_income"], 50000)
        self.assertEqual(response.json()["dashboard"]["transaction_count"], 0)

        earned = self.client.post(
            "/api/chat",
            json={"session_id": self.session_id, "message": "I earn ₹30,000"},
        )
        self.assertEqual(earned.status_code, 200)
        self.assertEqual(earned.json()["dashboard"]["monthly_income"], 30000)
        self.assertEqual(earned.json()["dashboard"]["transaction_count"], 0)

    def test_manual_income_and_budget_endpoints_update_dashboard(self):
        self.client.put(
            "/api/profile",
            json={"session_id": self.session_id, "monthly_income": 50000, "currency": "INR"},
        )
        income = self.client.post(
            "/api/transactions",
            json={
                "session_id": self.session_id,
                "transactions": [{
                    "description": "Monthly salary",
                    "amount": 45000,
                    "currency": "INR",
                    "date": date.today().isoformat(),
                    "type": "income",
                    "income_type": "Salary",
                }],
            },
        )
        expense = self.client.post(
            "/api/transactions",
            json={
                "session_id": self.session_id,
                "transactions": [{
                    "description": "Groceries",
                    "amount": 450,
                    "currency": "INR",
                    "date": date.today().isoformat(),
                    "type": "expense",
                    "category": "Food",
                }],
            },
        )
        budget = self.client.put(
            "/api/budgets",
            json={
                "session_id": self.session_id,
                "category": "Food",
                "amount": 500,
                "month": date.today().strftime("%Y-%m"),
                "description": "Weekly groceries",
            },
        )

        self.assertEqual(income.status_code, 200)
        self.assertEqual(expense.status_code, 200)
        self.assertEqual(budget.status_code, 200)
        dashboard = budget.json()["dashboard"]
        self.assertEqual(dashboard["income_this_month"], 45000)
        self.assertEqual(dashboard["spent_this_month"], 450)
        self.assertEqual(dashboard["budget_summary"][0]["remaining"], 50)
        self.assertEqual(dashboard["transaction_count"], 2)

    def test_excel_import_skips_duplicates_and_export_creates_workbook(self):
        workbook = Workbook()
        worksheet = workbook.active
        worksheet.append(["date", "type", "description", "category", "income_type", "amount", "currency"])
        transaction = [
            date.today().isoformat(),
            "expense",
            "Groceries",
            "Food",
            "",
            120,
            "INR",
        ]
        worksheet.append(transaction)
        worksheet.append(transaction)
        file_buffer = BytesIO()
        workbook.save(file_buffer)

        imported = self.client.post(
            "/api/transactions/import",
            data={"session_id": self.session_id},
            files={
                "file": (
                    "transactions.xlsx",
                    file_buffer.getvalue(),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        exported = self.client.get(f"/api/transactions/export?session_id={self.session_id}")

        self.assertEqual(imported.status_code, 200)
        self.assertEqual(imported.json()["imported"], 1)
        self.assertEqual(imported.json()["skipped"], 1)
        self.assertEqual(exported.status_code, 200)
        exported_workbook = load_workbook(BytesIO(exported.content), read_only=True, data_only=True)
        exported_sheet = exported_workbook.active
        self.assertEqual(exported_sheet["A1"].value, "date")
        self.assertEqual(exported_sheet["C2"].value, "Groceries")

    def test_chat_fallback_answers_the_asked_topic(self):
        self.client.put(
            "/api/profile",
            json={"session_id": self.session_id, "monthly_income": 50000, "currency": "INR"},
        )
        with patch.object(main, "_convert_amount", new=AsyncMock(return_value=(84, 1.0))):
            self.client.post(
                "/api/transactions",
                json={
                    "session_id": self.session_id,
                    "transactions": [
                        {"description": "Groceries", "amount": 84, "currency": "INR"}
                    ],
                },
            )

        budget = self.client.post(
            "/api/chat",
            json={"session_id": self.session_id, "message": "Help me make a budget"},
        )
        self.assertEqual(budget.status_code, 200)
        self.assertIn("Housing", budget.json()["reply"])
        self.assertIn("INR", budget.json()["reply"])

        category = self.client.post(
            "/api/chat",
            json={"session_id": self.session_id, "message": "Show my category breakdown"},
        )
        self.assertEqual(category.status_code, 200)
        self.assertIn("Food", category.json()["reply"])

        weekly = self.client.post(
            "/api/chat",
            json={"session_id": self.session_id, "message": "How much did I spend this week?"},
        )
        self.assertEqual(weekly.status_code, 200)
        self.assertIn("84", weekly.json()["reply"])

    def test_chat_fallback_keeps_greetings_separate_from_monthly_summary(self):
        current = main.store.get(self.session_id)
        current.add_transaction("Rent", 12000, date.today(), "Housing")

        with patch.object(main, "_llm_reply", new=AsyncMock(return_value=None)):
            monthly = self.client.post(
                "/api/chat",
                json={"session_id": self.session_id, "message": "How am I doing this month?"},
            )
            greeting = self.client.post(
                "/api/chat",
                json={"session_id": self.session_id, "message": "hi"},
            )
            identity = self.client.post(
                "/api/chat",
                json={"session_id": self.session_id, "message": "what are you doing"},
            )
            name = self.client.post(
                "/api/chat",
                json={"session_id": self.session_id, "message": "what is your name"},
            )
            city_cost = self.client.post(
                "/api/chat",
                json={
                    "session_id": self.session_id,
                    "message": "what is the cost to live in Mumbai",
                },
            )
            unrelated = self.client.post(
                "/api/chat",
                json={"session_id": self.session_id, "message": "What is up?"},
            )

        self.assertIn("12,000.00 INR", monthly.json()["reply"])
        self.assertIn("Housing", monthly.json()["reply"])
        self.assertIn("Set your monthly income", monthly.json()["reply"])
        self.assertNotIn("leaves -12,000.00", monthly.json()["reply"])
        self.assertIn("Hi!", greeting.json()["reply"])
        self.assertNotIn("12,000.00", greeting.json()["reply"])
        self.assertIn("I’m Alexa", identity.json()["reply"])
        self.assertIn("I’m Alexa", name.json()["reply"])
        self.assertNotIn("12,000.00", identity.json()["reply"])
        self.assertIn("city-specific cost-of-living data", city_cost.json()["reply"])
        self.assertNotIn("12,000.00", city_cost.json()["reply"])
        self.assertIn("What would you like to know?", unrelated.json()["reply"])
        self.assertNotIn("12,000.00", unrelated.json()["reply"])

    def test_foreign_currency_transactions_are_normalized_to_home_currency(self):
        self.client.put(
            "/api/profile",
            json={"session_id": self.session_id, "monthly_income": 50000, "currency": "INR"},
        )
        with patch.object(main, "_convert_amount", new=AsyncMock(return_value=(108, 1.08))):
            response = self.client.post(
                "/api/transactions",
                json={
                    "session_id": self.session_id,
                    "transactions": [
                        {"description": "Museum", "amount": 100, "currency": "EUR"}
                    ],
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["created"][0]["amount_base"], 108)
        self.assertEqual(response.json()["dashboard"]["currency"], "INR")

    def test_chat_clarifies_an_uncategorized_transaction(self):
        unknown = self.client.post(
            "/api/chat",
            json={"session_id": self.session_id, "message": "Mystery shop ₹17"},
        )
        self.assertEqual(unknown.status_code, 200)
        self.assertIn("Which category", unknown.json()["reply"])

        clarified = self.client.post(
            "/api/chat",
            json={"session_id": self.session_id, "message": "Food"},
        )
        self.assertEqual(clarified.status_code, 200)
        self.assertEqual(
            clarified.json()["dashboard"]["spending_by_category"],
            [{"category": "Food", "amount": 17}],
        )

    def test_auth0_current_user_has_a_stable_owned_session(self):
        main.app.dependency_overrides.pop(main.require_auth)
        token = "test-auth0-access-token"
        with (
            patch.dict(
                os.environ,
                {
                    "AUTH0_ENABLED": "true",
                    "AUTH0_DOMAIN": "penny.example.auth0.com",
                    "AUTH0_AUDIENCE": "https://penny.example/api",
                },
            ),
            patch.object(
                auth_module,
                "_get_jwks",
                new=AsyncMock(return_value=[{"kid": "test-key"}]),
            ) as get_jwks,
            patch.object(auth_module.jwt, "get_unverified_header", return_value={"kid": "test-key"}),
            patch.object(auth_module.jwt, "decode", return_value={"sub": "auth0|penny-user"}),
        ):
            first = self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
            second = self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})

        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["auth_provider"], "auth0")
        self.assertEqual(first.json()["id"], "auth0|penny-user")
        self.assertEqual(first.json()["session_id"], second.json()["session_id"])
        self.assertTrue(first.json()["session_id"].startswith("auth0-"))
        self.assertEqual(get_jwks.await_count, 2)


if __name__ == "__main__":
    unittest.main()
