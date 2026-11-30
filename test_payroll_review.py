from decimal import Decimal
import unittest

from payroll_review import build_payroll_review


class PayrollReviewTests(unittest.TestCase):
    def setUp(self):
        self.sheet = {
            "year": 2026,
            "month": 1,
            "rows": [],
            "groups": [{"id": 1, "name": "Участок № 1"}, {"id": 2, "name": "Участок № 2"}],
        }
        self.inputs = {
            "rate": "100",
            "tax_mode": "flat",
            "tax_pct": "0",
            "insurance_mode": "flat",
            "insurance_pct": "0",
            "injury_pct": "0",
        }
        self.inputs_by_person = {}

    def add_employee(self, row_id, *, group_id=1, days=None, **changes):
        self.sheet["rows"].append({
            "id": row_id,
            "name": f"Сотрудник {row_id}",
            "number": str(row_id),
            "group_id": group_id,
            "days": {21: {"regular": 480}} if days is None else days,
        })
        self.inputs_by_person[row_id] = self.inputs | changes

    def report(self, **scope):
        return build_payroll_review(self.sheet, self.inputs_by_person.__getitem__, **scope)

    def rows(self, report):
        return {row["employee"]["id"]: row for row in report["rows"]}

    def test_missing_rate_is_blocked_but_a_calculated_zero_is_ready(self):
        self.add_employee(1, rate="")
        self.add_employee(2, rate="0")
        report = self.report()
        rows = self.rows(report)
        self.assertEqual(rows[1]["status"], "blocked")
        self.assertIsNone(rows[1]["amount"])
        self.assertTrue(any(issue["severity"] == "blocked" and issue["action"] == "payroll"
                            for issue in rows[1]["issues"]))
        self.assertEqual(rows[2]["status"], "ready")
        self.assertEqual(rows[2]["amount"], Decimal("0"))
        self.assertEqual(report["counts"], {"blocked": 1, "review": 0, "ready": 1})
        self.assertEqual(report["total_count"], 2)

    def test_invalid_day_can_be_opened_even_when_rate_is_missing(self):
        self.add_employee(1, days={17: {"regular": 1200, "night": 300}}, rate="")
        row = self.report()["rows"][0]
        self.assertEqual(row["status"], "blocked")
        self.assertTrue(any(issue["severity"] == "blocked" and issue["action"] == "day" and issue["day"] == 17
                            for issue in row["issues"]))

    def test_withholding_without_proof_leaves_a_calculation_but_blocks_document(self):
        self.add_employee(1, withholding="50")
        row = self.report()["rows"][0]
        self.assertEqual(row["result"]["due"], Decimal("750.00"))
        self.assertEqual(row["status"], "blocked")
        self.assertTrue(any(issue["severity"] == "blocked" and issue["action"] == "payroll"
                            and "основан" in issue["text"].casefold() for issue in row["issues"]))

    def test_withholding_above_earnings_is_blocked_even_with_proof(self):
        self.add_employee(1, withholding="810", withholding_basis="Документ для проверки")
        row = self.report()["rows"][0]
        self.assertEqual(row["result"]["take_home"], Decimal("-10.00"))
        self.assertEqual(row["status"], "blocked")
        self.assertTrue(any(issue["severity"] == "blocked" and issue["action"] == "payroll"
                            for issue in row["issues"]))

    def test_advance_overpayment_is_advisory_and_does_not_offset_other_wages(self):
        self.add_employee(1, advance="900")
        self.add_employee(2)
        report = self.report()
        rows = self.rows(report)
        self.assertEqual(rows[1]["result"]["due"], Decimal("-100.00"))
        self.assertEqual(rows[1]["status"], "review")
        self.assertTrue(any(issue["severity"] == "review" and issue["action"] == "payroll"
                            for issue in rows[1]["issues"]))
        self.assertEqual(rows[2]["status"], "ready")
        self.assertEqual(report["totals"]["calculated_count"], 2)
        self.assertEqual(report["totals"]["payable"], Decimal("800.00"))
        self.assertEqual(report["totals"]["clean_payable"], Decimal("800.00"))

    def test_missing_benefit_opens_benefits_and_blocks_payment(self):
        note = "Укажите подтверждённый заработок за 2024 год."
        self.add_employee(1, days={21: {"regular": 480}, 22: {"code": "Б"}}, benefit_missing=[note])
        row = self.report()["rows"][0]
        self.assertEqual(row["status"], "blocked")
        self.assertIsNone(row["amount"])
        self.assertTrue(any(issue["severity"] == "blocked" and issue["action"] == "benefits"
                            and note in issue["text"] for issue in row["issues"]))

    def test_missing_employer_contribution_data_keeps_calculated_payment_visible(self):
        self.add_employee(1, injury_pct="")
        report = self.report()
        row = report["rows"][0]
        self.assertIsNone(row["result"]["injury"])
        self.assertEqual(row["amount"], Decimal("800.00"))
        self.assertEqual(row["status"], "review")
        self.assertTrue(any(issue["severity"] == "review" and issue["action"] == "payroll"
                            for issue in row["issues"]))
        self.assertEqual(report["totals"]["payable"], Decimal("800.00"))

    def test_group_scope_keeps_its_own_counts_and_totals(self):
        self.add_employee(1)
        self.add_employee(2, rate="")
        self.add_employee(3, group_id=2, rate="200")
        report = self.report(scope="group", group_id=1)
        self.assertEqual(set(self.rows(report)), {1, 2})
        self.assertEqual(report["total_count"], 2)
        self.assertEqual(report["counts"], {"blocked": 1, "review": 0, "ready": 1})
        self.assertIn("Участок № 1", report["scope"])
        self.assertEqual(report["totals"]["calculated_count"], 1)
        self.assertEqual(report["totals"]["payable"], Decimal("800.00"))
        self.assertEqual(report["totals"]["clean_payable"], Decimal("800.00"))


if __name__ == "__main__":
    unittest.main()
