import unittest
from datetime import date, timedelta

from backend.app.finance import (
    FinanceSession,
    SessionStore,
    categorize,
    parse_amount,
    parse_transaction_lines,
)


class CategorizationTests(unittest.TestCase):
    def test_categorizes_common_expenses_and_falls_back(self):
        self.assertEqual(categorize("Weekly grocery run"), "Food")
        self.assertEqual(categorize("Monthly apartment rent"), "Housing")
        self.assertEqual(categorize("Unrecognized merchant"), "Other")

    def test_parses_multiple_transactions_and_ignores_income_and_goals(self):
        entries = parse_transaction_lines(
            "Monthly income is ₹50,000\nGroceries ₹84, transit ₹22\nSave for a trip ₹900"
        )

        self.assertEqual(
            entries,
            [
                {"description": "Groceries", "amount": 84.0, "currency": "INR"},
                {"description": "transit", "amount": 22.0, "currency": "INR"},
            ],
        )

    def test_rejects_non_finite_amounts(self):
        for value in (float("nan"), float("inf")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_amount(value)


class DashboardTests(unittest.TestCase):
    def test_dashboard_summarizes_spending_and_alerts(self):
        finance = FinanceSession(monthly_income=800)
        today = date.today()
        previous_month_end = today.replace(day=1) - timedelta(days=1)
        previous_month_start = previous_month_end.replace(day=1)
        comparable_day = min(previous_month_end.day, today.day)
        previous_month_date = previous_month_start.replace(day=comparable_day)
        finance.add_transaction("Rent", 700, date.today(), "Housing")
        finance.add_transaction("Old grocery bill", 200, previous_month_date, "Food")

        dashboard = finance.dashboard()

        self.assertEqual(dashboard["spent_this_month"], 700)
        self.assertEqual(dashboard["spent_this_week"], 700 if date.today().weekday() >= 0 else 0)
        self.assertEqual(dashboard["spending_by_category"], [{"category": "Housing", "amount": 700}])
        self.assertTrue(dashboard["alerts"])
        self.assertEqual(dashboard["spent_previous_month_to_date"], 200)

    def test_dashboard_reports_month_over_month_change(self):
        finance = FinanceSession(monthly_income=3000)
        today = date.today()
        previous_month_end = today.replace(day=1) - timedelta(days=1)
        previous_month_start = previous_month_end.replace(day=1)
        previous_month_date = previous_month_start.replace(day=min(today.day, previous_month_end.day))
        finance.add_transaction("Last month's rent", 1000, previous_month_date, "Housing")
        finance.add_transaction("This month's rent", 500, today.replace(day=1), "Housing")

        dashboard = finance.dashboard()

        self.assertEqual(dashboard["monthly_change_percent"], -50)

    def test_income_entries_and_manual_budgets_are_separate_from_income_baseline(self):
        finance = FinanceSession(monthly_income=3000)
        finance.set_budget("Food", 500, date.today().strftime("%Y-%m"), "Groceries")
        finance.add_transaction(
            "Paycheck",
            2400,
            date.today(),
            currency="INR",
            transaction_type="income",
            income_type="Salary",
        )
        finance.add_transaction("Groceries", 450, date.today(), "Food")

        dashboard = finance.dashboard()

        self.assertEqual(dashboard["income_this_month"], 2400)
        self.assertEqual(dashboard["spent_this_month"], 450)
        self.assertEqual(dashboard["remaining"], 2550)
        self.assertEqual(dashboard["net_cashflow_this_month"], 1950)
        self.assertEqual(dashboard["budget_total"], 500)
        self.assertEqual(dashboard["budget_remaining"], 50)
        self.assertTrue(any("Food spending has used" in alert["message"] for alert in dashboard["alerts"]))

    def test_goal_progress_estimates_months_from_income(self):
        finance = FinanceSession(monthly_income=2000)
        finance.add_goal("Emergency fund", 2500, 500)

        goal = finance.dashboard()["goals"][0]

        self.assertEqual(goal["progress"], 20)
        self.assertEqual(goal["remaining"], 2000)
        self.assertEqual(goal["estimated_months"], 5)

    def test_goal_deadline_calculates_required_monthly_saving(self):
        finance = FinanceSession(monthly_income=3000)
        deadline = date.today() + timedelta(days=60)
        finance.add_goal("Trip", 1200, 200, deadline)

        goal = finance.dashboard()["goals"][0]

        self.assertEqual(goal["required_monthly_saving"], 500)
        self.assertIsNotNone(goal["months_to_deadline"])

    def test_sessions_are_isolated_by_owner_and_expire_after_inactivity(self):
        store = SessionStore(ttl_seconds=60)
        first = store.get("session-123", "user-a")
        first.monthly_income = 2000

        with self.assertRaises(PermissionError):
            store.get("session-123", "user-b")

        first.last_access -= 61
        self.assertEqual(store.get("session-123", "user-a").monthly_income, 2000)

        anonymous = store.get("anonymous-session")
        anonymous.monthly_income = 900
        anonymous.last_access -= 61
        self.assertEqual(store.get("anonymous-session").monthly_income, 0)


if __name__ == "__main__":
    unittest.main()
