from calendar import monthrange
from contextlib import closing
from decimal import Decimal
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from absence_pay import basis_months
from payroll_registry import build_payroll_registry, require_pay_slip
from storage import SCHEMA_VERSION, Store


D = Decimal


class BenefitStoreTests(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.folder = Path(workspace.name)
        self.store = Store(self.folder / "live.sqlite3")
        self.addCleanup(self.store.close)
        self.scope = {"organization": "Учебное предприятие", "department": "Участок"}
        self.person = self.store.save_person({"name": "Тестовый сотрудник", "number": "001"})
        self.base_pay = {"rate": "100", "tax_mode": "flat", "tax_pct": "13",
                         "insurance_mode": "flat", "insurance_pct": "30", "injury_pct": "0.2"}

    def sheet(self, year, month, **metadata):
        sheet_id = self.store.create_sheet(self.scope | {"year": year, "month": month} | metadata)
        row_id = self.store.add_person(sheet_id, self.person)
        return sheet_id, row_id

    def register(self, sheet_id):
        return build_payroll_registry(self.store.get_sheet(sheet_id), self.store.calculation_inputs)

    def test_confirmed_archive_and_manual_vacation_basis_follow_person_across_months(self):
        keys = basis_months("2026-04-30")
        for year, month in keys[:-1]:
            _, row = self.sheet(year, month)
            self.store.set_days(row, {day: {"regular": 480} if day <= 10 else {"code": "В"}
                                      for day in range(1, monthrange(year, month)[1] + 1)})
            self.store.save_payroll(row, self.base_pay | {"rate": "732.5"})
        start, row = self.sheet(2026, 4)
        next_month, later_row = self.sheet(2026, 5)
        self.store.update_row(row, {"name": "Сотрудник после смены фамилии"})
        self.store.save_payroll(row, self.base_pay)
        self.store.save_payroll(later_row, self.base_pay)
        absence = self.store.save_absence(start, row, {"code": "ОТ", "start_on": "2026-04-30",
                                                        "end_on": "2026-05-03"})
        self.store.save_benefit_basis(start, absence, *keys[-1], "58600", 0)

        preview = self.store.preview_absence_pay(start, absence)
        self.assertEqual(len(preview["basis"]), 12)
        self.assertEqual([D(item["amount"]) for item in preview["basis"]], [D("58600")] * 12)
        self.assertEqual(sum(item["needs_confirmation"] for item in preview["basis"]), 11)
        self.assertTrue(preview["issues"])
        self.assertIsNone(self.register(start)["totals"]["due"])
        self.assertEqual(self.store.confirm_benefit_basis(start, absence), 11)
        self.assertEqual(self.store.confirm_benefit_basis(start, absence), 0)

        result = self.store.preview_absence_pay(start, absence)
        self.assertEqual((result["days"], result["employer"], result["sfr"], result["issues"]), (3, D("6000"), D("0"), []))
        april, may = self.register(start), self.register(next_month)
        self.assertEqual(april["totals"]["gross"], D("6000"))
        self.assertEqual(april["totals"]["due"], D("5220"))
        self.assertEqual(april["totals"]["insurance"], D("1800"))
        self.assertEqual(may["totals"]["gross"], D("0"))
        self.assertEqual(len(april["rows"][0]["result"]["benefit_employer"]), 1)
        self.assertIs(require_pay_slip(april["rows"][0]["result"]), april["rows"][0]["result"])
        self.assertEqual(self.store.load_payroll(row), self.base_pay)
        self.assertEqual(self.store.get_sheet(next_month)["rows"][0]["days"][2]["code"], "ОТ")

    def test_sickness_uses_confirmed_annual_base_and_posts_employer_only_once(self):
        december, row = self.sheet(2026, 12)
        january, next_row = self.sheet(2027, 1)
        self.store.save_payroll(row, self.base_pay)
        self.store.save_payroll(next_row, self.base_pay)
        absence = self.store.save_absence(december, row, {"code": "Б", "start_on": "2026-12-30",
                                                           "end_on": "2027-01-04"})
        settings = self.store.get_absence_pay_settings(december, absence) | {"ordinary_sick": True, "service_months": 96}
        self.assertTrue(self.store.save_absence_pay(december, absence, settings)["issues"])
        for year in (2024, 2025):
            self.store.save_benefit_basis(december, absence, year, 0, "730000")
        preview = self.store.preview_absence_pay(december, absence)
        self.assertEqual((preview["employer"], preview["sfr"], preview["days"]), (D("6000"), D("6000"), 6))
        dec_register = self.register(december)
        self.assertEqual(dec_register["totals"]["due"], D("5220"))
        self.assertEqual(dec_register["totals"]["insurance"], D("0"))
        self.assertEqual(dec_register["rows"][0]["result"]["benefit_sfr"][0][1], D("6000"))
        self.assertFalse(self.register(january)["rows"][0]["result"]["benefit_employer"])

        self.store.save_absence_pay(december, absence, settings | {"posting_sheet_id": january})
        self.assertEqual(self.register(december)["totals"]["gross"], D("0"))
        self.assertEqual(self.register(january)["totals"]["gross"], D("6000"))
        self.assertEqual(self.store.load_payroll(row), self.base_pay)
        self.assertEqual(self.store.load_payroll(next_row), self.base_pay)

    def test_vacation_uses_separate_northern_tax_base_by_payment_date(self):
        sheet, row = self.sheet(2025, 12)
        raw = self.base_pay | {"tax_mode": "resident", "tax_payment_date": "2026-01-14",
                               "regional_pct": "15", "tax_ytd": "2399000", "regional_ytd": "4999000"}
        self.store.save_payroll(row, raw)
        absence = self.store.save_absence(sheet, row, {"code": "ОТ", "start_on": "2025-12-28",
                                                       "end_on": "2025-12-30"})
        settings = self.store.get_absence_pay_settings(sheet, absence) | {
            "mode": "manual", "manual_employer": "100000", "regional_amount": "20000",
        }
        self.store.save_absence_pay(sheet, absence, settings)
        self.assertEqual(self.store.get_absence_pay_settings(sheet, absence)["regional_amount"], "20000")
        result = self.register(sheet)["rows"][0]["result"]
        self.assertTrue(result["tax_basis_resolved"])
        self.assertEqual((result["gross"], result["main_base"], result["regional_base"], result["tax"],
                          result["insurance_base"], result["injury_base"], result["due"]),
                         (D(100000), D(80000), D(20000), D(14960), D(100000), D(100000), D(85040)))
        self.assertEqual(sum(amount for _, amount in require_pay_slip(result)["benefit_employer"]), D(100000))
        self.assertTrue(result["benefit_employer"][-1][0].endswith("РК/СН"))

        self.store.save_payroll(row, raw | {"tax_payment_date": "2025-12-26"})
        result = self.register(sheet)["rows"][0]["result"]
        self.assertEqual((result["main_base"], result["regional_base"], result["tax"]),
                         (D(100000), D(0), D(14980)))
        self.assertEqual(len(result["benefit_employer"]), 1)
        with self.assertRaisesRegex(ValueError, "превышает"):
            self.store.save_absence_pay(sheet, absence, settings | {"regional_amount": "100001"})

    def test_missing_northern_component_blocks_only_automatic_tax_with_history_signal(self):
        _, prior_row = self.sheet(2025, 12)
        self.store.save_payroll(prior_row, self.base_pay | {"regional_pct": "15"})
        sheet, row = self.sheet(2026, 1)
        raw = self.base_pay | {"tax_mode": "resident", "tax_ytd": "0"}
        self.store.save_payroll(row, raw)
        absence = self.store.save_absence(sheet, row, {"code": "ОТ", "start_on": "2026-01-13",
                                                       "end_on": "2026-01-14"})
        settings = self.store.get_absence_pay_settings(sheet, absence) | {
            "mode": "manual", "manual_employer": "10000",
        }
        saved = self.store.save_absence_pay(sheet, absence, settings)
        self.assertEqual(saved["issues"], [])
        self.assertTrue(saved["tax_issues"])
        result = self.register(sheet)["rows"][0]["result"]
        self.assertFalse(result["tax_basis_resolved"])
        self.assertEqual((result["gross"], result["insurance"], result["tax"], result["due"]),
                         (D(10000), D(3000), None, None))
        self.assertIsNone(result["main_base"])
        self.assertTrue(result["benefit_tax_missing"])

        self.store.save_payroll(row, raw | {"tax_mode": "fixed", "tax_fixed": "1200"})
        fixed = self.register(sheet)["rows"][0]["result"]
        self.assertFalse(fixed["tax_basis_resolved"])
        self.assertEqual(require_pay_slip(fixed)["due"], D(8800))

        self.store.save_payroll(row, raw)
        self.store.save_absence_pay(sheet, absence, settings | {"regional_amount": "0"})
        confirmed = self.register(sheet)["rows"][0]["result"]
        self.assertTrue(confirmed["tax_basis_resolved"])
        self.assertEqual(require_pay_slip(confirmed)["due"], D(8700))

    def test_edited_earnings_require_reconfirmation_of_the_northern_component(self):
        sheet, row = self.sheet(2026, 1)
        self.store.save_payroll(row, self.base_pay | {"tax_mode": "resident", "regional_pct": "20"})
        absence = self.store.save_absence(sheet, row, {"code": "ОТ", "start_on": "2026-01-15",
                                                       "end_on": "2026-01-16"})
        for month in range(1, 13):
            self.store.save_benefit_basis(sheet, absence, 2025, month, "58600", 0)
        settings = self.store.get_absence_pay_settings(sheet, absence) | {"regional_amount": "800"}
        self.store.save_absence_pay(sheet, absence, settings)
        original = self.register(sheet)["rows"][0]["result"]
        self.assertEqual((original["gross"], original["regional_base"], original["tax"]),
                         (D(4000), D(800), D(520)))

        self.store.save_benefit_basis(sheet, absence, 2025, 12, "93760", 0)
        updated = self.store.preview_absence_pay(sheet, absence)
        self.assertEqual((updated["employer"], updated["regional_amount"]), (D(4200), None))
        self.assertTrue(any("изменилась" in notice for notice in updated["tax_issues"]))
        unconfirmed = self.register(sheet)["rows"][0]["result"]
        self.assertEqual((unconfirmed["gross"], unconfirmed["tax"]), (D(4200), None))

        self.store.save_absence_pay(sheet, absence, settings | {"regional_amount": "840"})
        resolved = require_pay_slip(self.register(sheet)["rows"][0]["result"])
        self.assertEqual((resolved["gross"], resolved["regional_base"], resolved["due"]),
                         (D(4200), D(840), D(3654)))

    def test_legacy_northern_vacation_is_kept_and_requires_explicit_tax_split(self):
        sheet, row = self.sheet(2026, 1)
        raw = self.base_pay | {"tax_mode": "resident", "regional_pct": "15", "tax_ytd": "2399000",
                               "regional_ytd": "4999000", "extras": [{"name": "Отпускные", "amount": "100000"}]}
        self.store.save_payroll(row, raw)
        self.store.save_absence(sheet, row, {"code": "ОТ", "start_on": "2026-01-20", "end_on": "2026-01-23"})
        pending = self.register(sheet)["rows"][0]["result"]
        self.assertEqual((pending["gross"], pending["tax"], pending["tax_basis_resolved"]), (D(100000), None, False))
        self.assertEqual(self.store.load_payroll(row), raw)

        self.store.save_payroll(row, raw | {"tax_mode": "fixed", "tax_fixed": "13000"})
        self.assertEqual(require_pay_slip(self.register(sheet)["rows"][0]["result"])["due"], D(87000))

        self.store.save_payroll(row, raw | {"extras": [
            {"name": "Отпускные", "amount": "80000", "tax": "main"},
            {"name": "Отпускные · РК/СН", "amount": "20000", "tax": "regional"},
        ]})
        resolved = require_pay_slip(self.register(sheet)["rows"][0]["result"])
        self.assertTrue(resolved["tax_basis_resolved"])
        self.assertEqual((resolved["gross"], resolved["tax"]), (D(100000), D(14960)))

    def test_2027_sick_minimum_is_saved_and_ledger_excludes_sfr_from_employer_amounts(self):
        sheet, row = self.sheet(2027, 1)
        self.store.save_payroll(row, self.base_pay)
        absence = self.store.save_absence(sheet, row, {"code": "Б", "start_on": "2027-01-03",
                                                       "end_on": "2027-01-09"})
        settings = self.store.get_absence_pay_settings(sheet, absence) | {
            "ordinary_sick": True, "service_months": "36",
        }
        for year in (2025, 2026):
            self.store.save_benefit_basis(sheet, absence, year, 0, "0")
        self.assertTrue(any("2027" in issue and "МРОТ" in issue
                            for issue in self.store.save_absence_pay(sheet, absence, settings)["issues"]))
        self.store.save_absence_pay(sheet, absence, settings | {"confirmed_minimum_2027": "30000"})
        result = self.register(sheet)["rows"][0]["result"]
        self.assertEqual((result["gross"], result["insurance_base"], result["benefit_sfr"][0][1]),
                         (D("2903.23"), D(0), D("3870.97")))
        self.assertEqual(require_pay_slip(result)["due"], D("2526.23"))

    def test_manual_value_is_invalidated_by_date_changes_and_deleted_with_absence(self):
        sheet, row = self.sheet(2026, 10)
        self.store.save_payroll(row, self.base_pay)
        period = {"code": "Б", "start_on": "2026-10-01", "end_on": "2026-10-04"}
        absence = self.store.save_absence(sheet, row, period)
        settings = self.store.get_absence_pay_settings(sheet, absence) | {
            "mode": "manual", "manual_employer": "1500,50", "manual_sfr": "700",
        }
        result = self.store.save_absence_pay(sheet, absence, settings)
        self.assertEqual((result["employer"], result["sfr"], result["issues"]), (D("1500.50"), D("700"), []))
        self.assertEqual(self.register(sheet)["totals"]["gross"], D("1500.50"))

        self.store.save_absence(sheet, row, period | {"end_on": "2026-10-06"}, absence)
        preview = self.store.preview_absence_pay(sheet, absence)
        self.assertTrue(any("изменились" in issue for issue in preview["issues"]))
        self.assertIsNone(self.register(sheet)["totals"]["gross"])
        self.store.save_absence_pay(sheet, absence, settings | {"manual_employer": "1800.50"})
        self.assertEqual(self.register(sheet)["totals"]["gross"], D("1800.50"))

        self.store.delete_absence(sheet, absence)
        self.assertEqual(self.register(sheet)["totals"]["gross"], D("0"))
        self.assertFalse(self.store.calculation_inputs(row).get("benefit_extras"))
        self.assertIsNone(self.store.db.execute("SELECT 1 FROM absence_payroll WHERE absence_id=?", (absence,)).fetchone())

    def test_existing_manual_extra_and_automatic_benefit_cannot_post_twice(self):
        sheet, row = self.sheet(2026, 10)
        raw = self.base_pay | {"extras": [{"name": "Больничные", "amount": "1200", "insurance": False, "injury": False}]}
        self.store.save_payroll(row, raw)
        absence = self.store.save_absence(sheet, row, {"code": "Б", "start_on": "2026-10-02", "end_on": "2026-10-03"})
        self.assertEqual(self.register(sheet)["totals"]["gross"], D("1200"))
        settings = self.store.get_absence_pay_settings(sheet, absence) | {"mode": "manual", "manual_employer": "1200"}
        self.store.save_absence_pay(sheet, absence, settings)
        marks = self.store.calculation_inputs(row)
        self.assertFalse(marks["benefit_extras"])
        self.assertTrue(any("дублирующую" in line for line in marks["benefit_missing"]))
        self.assertIsNone(self.register(sheet)["totals"]["gross"])
        self.assertEqual(self.store.load_payroll(row), raw)

    def test_v3_archive_opens_and_restores_reversibly_without_editing_original(self):
        sheet, row = self.sheet(2026, 10)
        self.store.set_day(row, 5, {"regular": 480, "note": "До обновления"})
        absence = self.store.save_absence(sheet, row, {"code": "Б", "start_on": "2026-10-06", "end_on": "2026-10-07"})
        self.store.save_payroll(row, self.base_pay)
        old = self.folder / "v3.sqlite3"
        self.store.backup(old)
        with closing(sqlite3.connect(old)) as db:
            db.executescript("DROP TABLE payroll_versions; DROP TABLE absence_payroll; DROP TABLE benefit_sick_months; "
                             "DROP TABLE benefit_history; PRAGMA user_version=3;")
        old_bytes = old.read_bytes()
        migrated = self.folder / "new.sqlite3"
        Store.copy_archive(old, migrated)
        with closing(Store(migrated)) as copy:
            self.assertEqual(copy.db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            self.assertEqual(copy.get_sheet(sheet)["rows"][0]["days"][5]["note"], "До обновления")
            self.assertEqual(copy.list_absences(sheet, row)[0]["id"], absence)
            self.assertEqual(copy.load_payroll(row), self.base_pay)
            self.assertTrue(copy.preview_absence_pay(sheet, absence)["issues"])

        settings = self.store.get_absence_pay_settings(sheet, absence) | {"mode": "manual", "manual_employer": "500"}
        self.store.save_absence_pay(sheet, absence, settings)
        self.store.restore(old)
        self.assertEqual(self.store.db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
        self.assertTrue(self.store.preview_absence_pay(sheet, absence)["issues"])
        self.store.restore(self.folder / "before-restore.sqlite3")
        self.assertEqual(self.store.preview_absence_pay(sheet, absence)["employer"], D("500"))
        self.assertEqual(old.read_bytes(), old_bytes)


if __name__ == "__main__":
    unittest.main()
