from decimal import Decimal
import unittest

from payroll import calculate_payroll
from payroll_compare import build_payroll_comparison, comparison_candidates, default_comparison


D = Decimal
INPUTS = {"rate": "100", "tax_mode": "fixed", "tax_fixed": "0", "insurance_mode": "flat",
          "insurance_pct": "0", "injury_pct": "0"}


def _sheet(sheet_id, month, rows=(), **fields):
    return dict(id=sheet_id, year=2026, month=month, organization="Объект", department="Участок",
                rows=list(rows), groups=[{"id": 12, "name": "Бригада"}]) | fields


def _row(row_id, person_id, name="Пример", days=None, group_id=None):
    return dict(id=row_id, person_id=person_id, name=name, group_id=group_id,
                days={15: {"regular": 480}} if days is None else days)


class PayrollComparisonTests(unittest.TestCase):
    def test_match_rename_and_reconcile_cents_from_actual_calculation(self):
        before = _sheet(1, 1, [_row(10, 7, "Прежняя фамилия")])
        row = _row(20, 7, "Новая фамилия", {15: {"regular": 480, "night": 120}})
        after = _sheet(2, 2, [row])
        inputs = {
            10: INPUTS | {"tax_fixed": "80", "withholding": "10", "advance": "100",
                          "benefit_sfr": [{"name": "Больничный", "amount": "900.30"}]},
            20: INPUTS | {"rate": "125", "tax_fixed": "149", "withholding": "20", "advance": "200",
                          "extras": [{"name": "Премия", "amount": "100"}],
                          "benefit_extras": [{"name": "Отпускные · 22.02–24.02", "amount": "101.25"}],
                          "benefit_sfr": [{"name": "Больничный", "amount": "1000.30"}]},
        }
        result = build_payroll_comparison(after, before, inputs.__getitem__)
        comparison = result["rows"][0]
        self.assertEqual(comparison["employee"]["name"], "Новая фамилия")
        self.assertEqual((comparison["before"], comparison["after"], comparison["delta"]),
                         (D("610"), D("1132.25"), D("522.25")))
        self.assertEqual([item["effect"] for item in comparison["bridge"]],
                         [D("701.25"), D("-69"), D("-10"), D("-100")])
        self.assertEqual(sum(item["delta"] for item in comparison["accruals"]), D("701.25"))
        values = {item["title"]: item["delta"] for item in comparison["accruals"]}
        self.assertEqual(values["Отпускные"], D("101.25"))
        self.assertEqual(values["Доплата за ночные"], D("50"))
        self.assertEqual(values["Доплата · Премия"], D("100"))
        insurance = next(item for item in comparison["facts"] if "СФР" in item["title"])
        self.assertEqual(insurance["delta"], D("100"))
        calculation = calculate_payroll(after, row, inputs[20])
        self.assertEqual(calculation["lines"], [(item["label"], item["amount"]) for item in calculation["line_details"]])

    def test_missing_calculation_keeps_known_side_and_no_invented_delta(self):
        before = _sheet(1, 1, [_row(10, 7)])
        after = _sheet(2, 2, [_row(20, 7)])
        report = build_payroll_comparison(after, before, {10: {}, 20: INPUTS | {"rate": "0"}}.__getitem__)
        row, = report["rows"]
        self.assertEqual(row["status"], "incomplete")
        self.assertIn("Ставка", row["note"])
        self.assertIsNone(row["before"])
        self.assertEqual(row["after"], D(0))
        self.assertIsNone(row["delta"])
        self.assertFalse(row["bridge"])
        self.assertIsNone(report["payable_after"])

    def test_distinct_people_with_same_name_and_no_overlap(self):
        before = _sheet(1, 1, [_row(10, 7), _row(11, None)])
        after = _sheet(2, 2, [_row(20, 8), _row(21, None)])
        report = build_payroll_comparison(after, before, lambda _row_id: INPUTS)
        self.assertEqual([row["status"] for row in report["rows"]],
                         ["current_only", "current_only", "previous_only", "previous_only"])
        self.assertEqual(report["compared"], 0)
        self.assertTrue(all(row["delta"] is None for row in report["rows"]))

    def test_duplicate_identity_is_ambiguous_even_when_not_all_rows_in_selected_group(self):
        before = _sheet(1, 1, [_row(10, 7)])
        after = _sheet(2, 2, [_row(20, 7, group_id=12), _row(21, 7)])
        report = build_payroll_comparison(after, before, lambda _row_id: INPUTS, scope="group", group_id=12)
        row, = report["rows"]
        self.assertEqual(row["status"], "ambiguous")
        self.assertIsNone(row["delta"])
        self.assertFalse(row["bridge"])

    def test_group_compares_current_members_even_after_group_change(self):
        before = _sheet(1, 1, [_row(10, 7), _row(11, 8)])
        after = _sheet(2, 2, [_row(20, 7, group_id=12), _row(21, 8)])
        inputs = {10: INPUTS, 11: INPUTS, 20: INPUTS, 21: INPUTS | {"rate": "200"}}
        report = build_payroll_comparison(after, before, inputs.__getitem__, scope="group", group_id=12)
        self.assertEqual((report["count"], report["compared"], report["changed"]), (1, 1, 0))
        self.assertEqual((report["payable_before"], report["payable_after"]), (D("800"), D("800")))

    def test_equal_balance_can_have_different_components(self):
        before = _sheet(1, 1, [_row(10, 7)])
        after = _sheet(2, 2, [_row(20, 7)])
        inputs = {10: INPUTS, 20: INPUTS | {"advance": "100",
                                           "extras": [{"name": "Явка · 8 ч", "amount": "100"}]}}
        row, = build_payroll_comparison(after, before, inputs.__getitem__)["rows"]
        self.assertEqual(row["delta"], D(0))
        self.assertEqual(row["status"], "changed")
        self.assertEqual(row["accruals"], [{"title": "Доплата · Явка · 8 ч", "old": D(0), "new": D("100"), "delta": D("100")}])

    def test_overpayment_does_not_reduce_positive_balance_of_another_employee(self):
        before = _sheet(1, 1, [_row(10, 7), _row(11, 8)])
        after = _sheet(2, 2, [_row(20, 7), _row(21, 8)])
        inputs = {10: INPUTS, 11: INPUTS, 20: INPUTS | {"advance": "900"}, 21: INPUTS}
        report = build_payroll_comparison(after, before, inputs.__getitem__)
        self.assertEqual(report["rows"][0]["after"], D("-100"))
        self.assertEqual((report["payable_before"], report["payable_after"]), (D("1600"), D("800")))

    def test_previous_link_and_ambiguous_latest_month(self):
        current = _sheet(9, 4)
        papers = [current, _sheet(1, 1), _sheet(2, 3), _sheet(3, 3, organization="  ОБЪЕКТ "),
                  _sheet(4, 3, department="Другой участок"), _sheet(5, 5)]
        choices = comparison_candidates(current, papers)
        self.assertEqual([item["id"] for item in choices], [3, 2, 1])
        self.assertIsNone(default_comparison(choices))
        self.assertEqual(default_comparison(choices, 1), 1)
        self.assertEqual(default_comparison(choices[1:], 4), 2)
