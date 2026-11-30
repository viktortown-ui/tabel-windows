from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from payroll import DEFAULT_INPUTS, calculate_payroll
from storage import Store


class PayrollHistoryTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(Path(directory.name) / "history.sqlite3")
        self.addCleanup(self.store.close)
        self.person = self.store.save_person({"name": "Тестовый Сотрудник", "number": "17"})
        self.pay = DEFAULT_INPUTS | {"rate": "100", "injury_pct": "0"}

    def month(self, month, *, year=2027, organization="Компания", department="Отдел", okpo="", person=None,
              regular=480, overtime=0, pay=None, generated=False):
        sheet_id = self.store.create_sheet(dict(year=year, month=month, organization=organization,
                                                department=department, okpo=okpo))
        row_id = self.store.add_person(sheet_id, person or self.person)
        self.store.set_day(row_id, 12, dict(regular=regular, overtime=overtime))
        if pay is not None:
            self.store.save_payroll(row_id, ({"rate": "100"} if generated else self.pay) | pay)
        return sheet_id, row_id

    def test_contiguous_months_follow_person_across_departments(self):
        self.month(1, organization="Компания", department="Первый участок", pay={"regional_pct": "100", "deduction": "100"})
        self.month(2, organization=" компания ", department="Второй участок", pay={"regional_pct": "50"})
        stranger = self.store.save_person({"name": "Тестовый Сотрудник", "number": "18"})
        self.month(1, department="Другой отдел", pay={"rate": "900"}, person=stranger)
        self.month(1, organization="Другая компания", pay={"rate": "900"})
        _, row = self.month(3, pay={})
        effective = self.store.calculation_inputs(row)
        self.assertEqual(tuple(Decimal(effective[key]) for key in ("tax_ytd", "regional_ytd", "insurance_ytd")),
                         (Decimal(1500), Decimal(1200), Decimal(2800)))
        self.assertEqual(effective["ot_ytd_hours"], "0")
        self.assertFalse(effective["history_issues"])
        self.assertEqual(self.store.load_payroll(row)["tax_ytd"], "")
        self.assertEqual(self.store.load_payroll(row)["insurance_ytd"], "")

    def test_same_okpo_follows_renamed_organization_and_excludes_other_okpo(self):
        self.month(1, organization="Старое название", okpo="12345678", pay={})
        self.month(1, organization="Новое название", okpo="87654321", pay={"rate": "900"})
        _, current = self.month(2, organization="Новое название", okpo="12345678", pay={})
        effective = self.store.calculation_inputs(current)
        self.assertEqual(Decimal(effective["tax_ytd"]), Decimal(800))
        self.assertEqual(Decimal(effective["insurance_ytd"]), Decimal(800))

    def test_only_manual_values_win_when_archive_is_incomplete(self):
        self.month(1, pay={})
        _, row = self.month(3, pay={})
        effective = self.store.calculation_inputs(row)
        self.assertTrue(all("02.2027" in effective["history_issues"][key] for key in
                            ("tax_ytd", "regional_ytd", "insurance_ytd", "ot_ytd_hours")))
        effective = self.store.calculation_inputs(row, self.pay | {"tax_ytd": "0", "ot_ytd_hours": "0:00"})
        self.assertEqual((effective["tax_ytd"], effective["ot_ytd_hours"]), ("0", "0:00"))
        self.assertNotIn("tax_ytd", effective["history_issues"])
        self.assertNotIn("ot_ytd_hours", effective["history_issues"])

    def test_explicit_archived_opening_balances_cover_earlier_absent_months(self):
        self.month(3, overtime=67, pay={"tax_ytd": "125000", "regional_ytd": "13000",
                                        "insurance_ytd": "150000", "ot_ytd_hours": "3:13", "regional_pct": "20"})
        _, row = self.month(4, pay={})
        effective = self.store.calculation_inputs(row)
        self.assertEqual(effective["tax_ytd"], "125967.50")
        self.assertEqual(effective["regional_ytd"], "13193.50")
        self.assertEqual(effective["insurance_ytd"], "151161.00")
        self.assertEqual(effective["ot_ytd_hours"], "4:20")
        self.assertIn("сохранённый остаток", effective["history_sources"]["tax_ytd"])

    def test_overtime_passes_yearly_threshold_in_following_calculation(self):
        self.month(1, overtime=480, pay={"ot_ytd_hours": "111"})
        sheet_id, row = self.month(2, overtime=120, pay={})
        sheet = self.store.get_sheet(sheet_id)
        effective = self.store.calculation_inputs(row)
        calculation = calculate_payroll(sheet, sheet["rows"][0], effective)
        self.assertEqual(effective["ot_ytd_hours"], "119")
        self.assertEqual([line["minutes"] for line in calculation["line_details"] if line["kind"] == "overtime"], [60, 60])

    def test_uses_frozen_version_once_and_keeps_authoritative_totals(self):
        old_sheet, old_row = self.month(1, pay={})
        group = self.store.save_group(old_sheet, "Производство")
        self.store.assign_group(old_sheet, [old_row], group)
        self.store.create_payroll_version(old_sheet, issued_on="2027-02-02")
        latest = self.store.create_payroll_version(old_sheet, scope="group", group_id=group, issued_on="2027-02-03")
        self.store.set_day(old_row, 12, {"regular": 600})
        self.store.save_payroll(old_row, self.pay | {"rate": "2"})
        _, row = self.month(2, pay={})
        effective = self.store.calculation_inputs(row)
        self.assertEqual(Decimal(effective["tax_ytd"]), Decimal(800))
        self.assertEqual(Decimal(effective["insurance_ytd"]), Decimal(800))
        self.assertIn(f"версия № {latest['id']}", effective["history_sources"]["tax_ytd"])
        self.store.remove_row(old_row)
        self.assertEqual(Decimal(self.store.calculation_inputs(row)["tax_ytd"]), Decimal(800))

    def test_released_version_uses_immutable_organization(self):
        old_sheet, _ = self.month(1, pay={})
        self.store.create_payroll_version(old_sheet, issued_on="2027-02-02")
        self.store.update_sheet(old_sheet, {"organization": "Организация другого работодателя"})
        _, current = self.month(2, pay={})
        effective = self.store.calculation_inputs(current)
        self.assertEqual(Decimal(effective["tax_ytd"]), Decimal(800))
        self.assertEqual(Decimal(effective["insurance_ytd"]), Decimal(800))

    def test_current_or_prior_multiple_employee_rows_require_review(self):
        self.month(1, pay={})
        self.month(1, department="Дублирующий отдел", pay={})
        _, current = self.month(2, pay={})
        self.assertIn("несколько", self.store.calculation_inputs(current)["history_issues"]["tax_ytd"])
        self.month(2, department="Дублирующий отдел")
        self.assertIn("02.2027", self.store.calculation_inputs(current)["history_issues"]["tax_ytd"])

    def test_copied_terms_and_pure_historical_hours_are_not_payment_confirmation(self):
        self.month(1, overtime=67, pay={}, generated=True)
        _, current = self.month(2, pay={})
        effective = self.store.calculation_inputs(current)
        self.assertEqual(effective["tax_ytd"], "")
        self.assertIn("Сохраните расчёт", effective["history_issues"]["tax_ytd"])
        self.assertEqual(effective["ot_ytd_hours"], "1:07")

    def test_automatically_planned_month_does_not_confirm_actual_overtime(self):
        sheet_id, previous = self.month(1, pay={}, generated=True)
        from schedules import load_schedules

        profile = next(template for template in load_schedules(self.store) if template["id"] == "weekly-5-2")
        self.store.apply_month_conditions(sheet_id, {previous: {"profile": profile}})
        _, current = self.month(2, pay={})
        effective = self.store.calculation_inputs(current)
        self.assertEqual(effective["ot_ytd_hours"], "")
        self.assertIn("01.2027", effective["history_issues"]["ot_ytd_hours"])

    def test_previous_december_payment_only_counts_in_correct_tax_year(self):
        _, december = self.month(12, year=2026, pay={"tax_payment_date": "2027-01-10"})
        _, early = self.month(1, pay={"tax_payment_date": "2027-01-15"})
        effective = self.store.calculation_inputs(early)
        self.assertEqual(Decimal(effective["tax_ytd"]), Decimal(800))
        self.assertEqual(effective["insurance_ytd"], "")
        self.assertEqual(effective["ot_ytd_hours"], "")
        self.store.save_payroll(december, self.pay | {"tax_payment_date": "2026-12-29"})
        effective = self.store.calculation_inputs(early)
        self.assertNotIn("tax_ytd", effective.get("history_issues", {}))
        self.assertEqual(effective["tax_ytd"], "")

    def test_same_date_or_unknown_december_blocks_january_zero(self):
        _, december = self.month(12, year=2026, pay={"tax_payment_date": "2027-01-15"})
        sheet_id, current = self.month(1, pay={"tax_payment_date": "2027-01-15"})
        sheet = self.store.get_sheet(sheet_id)
        effective = self.store.calculation_inputs(current)
        self.assertIn("одной датой", effective["history_issues"]["tax_ytd"])
        self.assertIsNone(calculate_payroll(sheet, sheet["rows"][0], effective)["tax"])
        self.store.save_payroll(december, self.pay)
        effective = self.store.calculation_inputs(current)
        self.assertIn("Укажите дату выплаты", effective["history_issues"]["tax_ytd"])
        self.assertIsNone(calculate_payroll(sheet, sheet["rows"][0], effective)["tax"])
        explicit = self.store.calculation_inputs(current, self.pay | {"tax_ytd": "0"})
        self.assertEqual(calculate_payroll(sheet, sheet["rows"][0], explicit)["tax"], Decimal(104))

    def test_known_future_payment_is_not_counted_and_does_not_block_tax(self):
        self.month(1, pay={"tax_payment_date": "2027-02-20"})
        sheet_id, row = self.month(2, pay={"tax_payment_date": "2027-02-15"})
        sheet = self.store.get_sheet(sheet_id)
        effective = self.store.calculation_inputs(row)
        self.assertFalse(effective["history_issues"])
        self.assertEqual(Decimal(effective["insurance_ytd"]), Decimal(800))
        self.assertEqual(calculate_payroll(sheet, sheet["rows"][0], effective)["tax"], Decimal(104))

    def test_prepayment_from_later_tab_does_not_make_january_base_zero(self):
        sheet_id, current = self.month(1, pay={"tax_payment_date": "2027-01-15"})
        self.month(2, pay={"tax_payment_date": "2027-01-14"})
        self.month(2, organization="Другой работодатель", pay={"tax_payment_date": "2027-01-13"})
        sheet = self.store.get_sheet(sheet_id)
        effective = self.store.calculation_inputs(current)
        self.assertIn("02.2027 есть ранняя выплата", effective["history_issues"]["tax_ytd"])
        self.assertNotIn("insurance_ytd", effective["history_issues"])
        self.assertIsNone(calculate_payroll(sheet, sheet["rows"][0], effective)["tax"])
        manual = self.store.calculation_inputs(current, self.pay | {"tax_ytd": "2399900", "tax_payment_date": "2027-01-15"})
        self.assertEqual(calculate_payroll(sheet, sheet["rows"][0], manual)["tax"], Decimal(118))

    def test_advance_before_known_future_payment_is_not_assumed_zero(self):
        self.month(1, pay={"tax_payment_date": "2027-02-20", "advance": "100"})
        sheet_id, current = self.month(2, pay={"tax_payment_date": "2027-02-15"})
        effective = self.store.calculation_inputs(current)
        sheet = self.store.get_sheet(sheet_id)
        self.assertIn("Дата аванса за 01.2027 неизвестна", effective["history_issues"]["tax_ytd"])
        self.assertIsNone(calculate_payroll(sheet, sheet["rows"][0], effective)["tax"])

    def test_delayed_payments_of_earlier_year_are_sequenced_by_actual_date(self):
        self.month(11, year=2026, pay={"tax_payment_date": "2027-01-04"})
        self.month(12, year=2026, pay={"tax_payment_date": "2026-12-30"})
        _, current = self.month(1, pay={"tax_payment_date": "2027-01-15"})
        self.assertEqual(Decimal(self.store.calculation_inputs(current)["tax_ytd"]), Decimal(800))

    def test_cannot_infer_tax_from_saved_fixed_withholding(self):
        self.month(1, pay={"tax_mode": "fixed", "tax_fixed": "100"})
        _, current = self.month(2, pay={})
        effective = self.store.calculation_inputs(current)
        self.assertEqual(effective["tax_ytd"], "")
        self.assertIn("01.2027", effective["history_issues"]["tax_ytd"])
        self.assertEqual(Decimal(effective["insurance_ytd"]), Decimal(800))

    def test_check_paid_absence_before_reusing_archived_calculation(self):
        _, past = self.month(1, overtime=15, pay={})
        self.store.set_day(past, 13, {"code": "ОТ"})
        _, current = self.month(2, pay={})
        effective = self.store.calculation_inputs(current)
        self.assertIn("отпускные", effective["history_issues"]["tax_ytd"])
        self.assertEqual(effective["ot_ytd_hours"], "0,25")
        self.store.save_payroll(past, self.pay | {"extras": [{"name": "Отпускные", "amount": "1000", "insurance": True}]})
        self.assertEqual(Decimal(self.store.calculation_inputs(current)["tax_ytd"]), Decimal("1837.50"))


if __name__ == "__main__":
    unittest.main()
