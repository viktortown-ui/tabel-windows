from contextlib import closing
from decimal import Decimal
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from openpyxl import Workbook

from absence_pay import basis_months
from payroll_registry import build_payroll_registry, require_pay_slip
from storage import SCHEMA_VERSION, Store


VACATION = ("ФИО", "Табельный номер", "Год", "Месяц", "Заработок для отпускных, ₽",
            "Исключённые календарные дни", "Организация")
SICK_YEAR = ("ФИО", "Табельный номер", "Год", "Заработок для больничных, ₽", "Организация")
SICK_MONTH = ("ФИО", "Табельный номер", "Год", "Месяц", "Заработок для больничных, ₽", "Организация")


class HistoryImportTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.store = Store(self.folder / "archive.sqlite3")
        self.addCleanup(self.store.close)
        self.org = "Учебный работодатель"
        self.sheet = self.store.create_sheet({"organization": self.org, "department": "Цех", "year": 2026, "month": 6})
        self.alice = self.person("Алёна Нестерова")
        self.bob = self.person("Борис Горин", number="0007")
        self.payroll = {"rate": "100", "tax_mode": "flat", "tax_pct": "13",
                        "insurance_mode": "flat", "insurance_pct": "30", "injury_pct": "0.2"}

    def person(self, name, number="", sheet=None):
        person = self.store.save_person({"name": name, "number": number})
        row = self.store.add_person(self.sheet if sheet is None else sheet, person)
        return person, row

    def workbook(self, name, *tables):
        wb = Workbook()
        for index, (title, headers, rows) in enumerate(tables):
            tab = wb.active if index == 0 else wb.create_sheet()
            tab.title = title
            tab.append(headers)
            for row in rows:
                tab.append(row)
        path = self.folder / f"{name}.xlsx"
        wb.save(path)
        wb.close()
        return path

    def preview(self, path, *, replace=False):
        return self.store.preview_benefit_history_import(path, sheet_id=self.sheet, replace=replace)

    def basis(self, person, year, month, org=None):
        found = self.store.db.execute(
            "SELECT amount,excluded_days FROM benefit_history WHERE person_id=? AND organization=? AND year=? AND month=?",
            (person, (org or self.org).casefold(), year, month)
        ).fetchone()
        return (Decimal(found["amount"]), found["excluded_days"]) if found else None

    def case(self, row, code, start, end):
        self.store.save_payroll(row, self.payroll)
        return self.store.save_absence(self.sheet, row, {"code": code, "start_on": start, "end_on": end})

    def registry(self):
        return build_payroll_registry(self.store.get_sheet(self.sheet), self.store.calculation_inputs)

    def test_import_activates_both_calculations_and_keeps_existing_by_default(self):
        first_id, first_row = self.alice
        second_id, second_row = self.bob
        vacation = self.case(first_row, "ОТ", "2026-06-01", "2026-06-03")
        illness = self.case(second_row, "Б", "2026-06-05", "2026-06-10")
        settings = self.store.get_absence_pay_settings(self.sheet, illness)
        self.store.save_absence_pay(self.sheet, illness, settings | {"ordinary_sick": True, "service_months": "96"})
        vacation_periods = basis_months("2026-06-01")
        self.store.save_benefit_basis(self.sheet, vacation, *vacation_periods[0], "29300")
        file = self.workbook(
            "history",
            ("Отпускные", VACATION,
             [("АЛЕНА   Нестерова", "0495", year, month, 58600, 0, self.org)
              for year, month in vacation_periods]),
            ("Больничные за год", SICK_YEAR, [("Борис Горин", 7, 2024, 730000, self.org)]),
            ("Больничные за месяц", SICK_MONTH,
             [("Борис Горин", 7, 2025, month, 70000 if month == 12 else 60000, self.org) for month in range(1, 13)]),
        )
        draft = self.preview(file)
        self.assertEqual(draft["input_rows"], 25)
        self.assertEqual(draft["replacements"], 0)
        self.assertEqual(self.basis(first_id, *vacation_periods[0]), (Decimal("29300"), 0))
        self.assertIsNone(self.basis(first_id, *vacation_periods[1]))
        self.assertTrue(self.store.preview_absence_pay(self.sheet, vacation)["issues"])
        self.assertTrue(self.store.preview_absence_pay(self.sheet, illness)["issues"])

        self.store.apply_benefit_history_import(file, draft)
        self.assertEqual(self.basis(first_id, *vacation_periods[0]), (Decimal("29300"), 0))
        self.assertEqual(self.basis(first_id, *vacation_periods[1]), (Decimal("58600"), 0))
        self.assertEqual(self.basis(second_id, 2024, 0), (Decimal("730000"), 0))
        vacation_result = self.store.preview_absence_pay(self.sheet, vacation)
        illness_result = self.store.preview_absence_pay(self.sheet, illness)
        self.assertFalse(vacation_result["issues"])
        self.assertFalse(illness_result["issues"])
        self.assertFalse(any(row["needs_confirmation"] for row in vacation_result["basis"]))
        self.assertEqual(vacation_result["employer"], Decimal("5750"))
        self.assertEqual((illness_result["employer"], illness_result["sfr"]), (Decimal("6000"), Decimal("6000")))
        registry = self.registry()
        self.assertEqual(registry["totals"]["gross"], Decimal("11750"))
        self.assertEqual(sum(require_pay_slip(row["result"])["gross"] for row in registry["rows"]), Decimal("11750"))
        self.assertEqual(self.store.load_payroll(first_row), self.payroll)
        self.assertEqual(self.store.load_payroll(second_row), self.payroll)
        self.assertFalse(any(row["number"] for row in self.store.list_people() if row["id"] == first_id))

        replacement = self.preview(file, replace=True)
        self.assertEqual(replacement["replacements"], 1)
        self.store.apply_benefit_history_import(file, replacement)
        self.assertEqual(self.store.preview_absence_pay(self.sheet, vacation)["employer"], Decimal("6000"))
        self.assertEqual(self.registry()["totals"]["gross"], Decimal("12000"))
        repeated = self.preview(file, replace=True)
        self.assertEqual((repeated["adds"], repeated["replacements"]), (0, 0))

    def test_monthly_sickness_keeps_unknown_month_distinct_from_confirmed_zero(self):
        _, row = self.bob
        illness = self.case(row, "Б", "2026-06-05", "2026-06-10")
        self.store.save_absence_pay(
            self.sheet, illness,
            self.store.get_absence_pay_settings(self.sheet, illness) | {"ordinary_sick": True, "service_months": "96"}
        )
        first = self.workbook(
            "partial",
            ("За год", SICK_YEAR, [("Борис Горин", "0007", 2024, 730000, "")]),
            ("За месяц", SICK_MONTH, [("Борис Горин", "0007", 2025, month, 60000, "") for month in range(1, 12)])
        )
        self.store.apply_benefit_history_import(first, self.preview(first))
        self.assertTrue(self.store.preview_absence_pay(self.sheet, illness)["issues"])
        last = self.workbook("zero", ("За месяц", SICK_MONTH, [("Борис Горин", "0007", 2025, 12, 0, "")]))
        self.store.apply_benefit_history_import(last, self.preview(last))
        calc = self.store.preview_absence_pay(self.sheet, illness)
        self.assertEqual([Decimal(value["amount"]) for value in calc["basis"]], [Decimal("730000"), Decimal("660000")])
        self.assertFalse(calc["issues"])

        explicit = self.workbook("annual", ("За год", SICK_YEAR, [("Борис Горин", "0007", 2025, "730 000,00", "")]))
        self.store.apply_benefit_history_import(explicit, self.preview(explicit))
        calc = self.store.preview_absence_pay(self.sheet, illness)
        self.assertEqual((calc["employer"], calc["sfr"]), (Decimal("6000"), Decimal("6000")))

    def test_id_and_name_conflicts_duplicate_records_and_foreign_org_are_not_saved(self):
        first, _ = self.alice
        second, _ = self.bob
        foreign_sheet = self.store.create_sheet({"organization": "Другой работодатель", "year": 2026, "month": 6})
        foreign, _ = self.person("Антон Жаров", "009", foreign_sheet)
        self.person("Сергей Однофамилец", "111")
        self.person("Сергей Однофамилец", "112")
        file = self.workbook("conflicts", ("Отпускные", VACATION, [
            ("Алёна Нестерова", "0007", 2026, 1, 10000, 0, ""),
            ("Борис Горин", "0007", 2026, 2, 20000, 0, ""),
            ("Борис Горин", "0007", 2026, 2, 30000, 0, ""),
            ("Антон Жаров", "009", 2026, 3, 40000, 0, "Другой работодатель"),
            ("Сергей Однофамилец", "", 2026, 4, 50000, 0, ""),
            ("Алёна Нестерова", "", 2026, 5, 60000, 0, ""),
        ]))
        draft = self.preview(file)
        self.assertEqual(draft["input_rows"], 6)
        self.assertEqual(draft["adds"], 1)
        self.store.apply_benefit_history_import(file, draft)
        self.assertIsNone(self.basis(first, 2026, 1))
        self.assertIsNone(self.basis(second, 2026, 2))
        self.assertIsNone(self.basis(foreign, 2026, 3, "Другой работодатель"))
        self.assertEqual(self.basis(first, 2026, 5), (Decimal("60000"), 0))

    def test_unique_full_name_matches_archived_initials_without_merging_distinct_people(self):
        unique, _ = self.person("Кузнецов И. А.")
        short, _ = self.person("Мельников И.А.")
        other, _ = self.person("Мельников Иван Андреевич")
        full, _ = self.person("Исаев Алексей Сергеевич")
        file = self.workbook("initials", ("Отпускные", VACATION, [
            ("Кузнецов Илья Аркадьевич", "", 2026, 1, 40000, 0, ""),
            ("Мельников Илья Аркадьевич", "", 2026, 2, 50000, 0, ""),
            ("Исаев Андрей Семёнович", "", 2026, 3, 60000, 0, ""),
        ]))
        draft = self.preview(file)
        self.assertEqual(draft["adds"], 1)
        self.assertTrue(any("инициалам" in row["message"] for row in draft["rows"]))
        self.store.apply_benefit_history_import(file, draft)
        self.assertEqual(self.basis(unique, 2026, 1), (Decimal("40000"), 0))
        self.assertIsNone(self.basis(short, 2026, 2))
        self.assertIsNone(self.basis(other, 2026, 2))
        self.assertIsNone(self.basis(full, 2026, 3))

    def test_schema_four_keeps_confirmed_basis_after_migration(self):
        _, row = self.alice
        vacation = self.case(row, "ОТ", "2026-06-01", "2026-06-03")
        for year, month in basis_months("2026-06-01"):
            self.store.save_benefit_basis(self.sheet, vacation, year, month, "58600")
        old = self.folder / "v4.sqlite3"
        self.store.backup(old)
        with closing(sqlite3.connect(old)) as db:
            db.executescript("DROP TABLE payroll_versions; DROP TABLE benefit_sick_months; "
                             "ALTER TABLE benefit_history DROP COLUMN origin; "
                             "PRAGMA user_version=4;")
        original = old.read_bytes()
        upgraded = self.folder / "upgraded.sqlite3"
        Store.copy_archive(old, upgraded)
        copy = Store(upgraded)
        try:
            self.assertEqual(copy.db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            self.assertEqual(copy.preview_absence_pay(self.sheet, vacation)["employer"], Decimal("6000"))
            self.assertEqual(copy.load_payroll(row), self.payroll)
        finally:
            copy.close()
        self.assertEqual(old.read_bytes(), original)

    def test_apply_rejects_changed_file_and_changed_target_value(self):
        first, row = self.alice
        vacation = self.case(row, "ОТ", "2026-06-01", "2026-06-03")
        self.store.save_benefit_basis(self.sheet, vacation, 2026, 5, "30000")
        original = [("Алёна Нестерова", "", 2026, month, 60000, 0, "") for month in (4, 5)]
        path = self.workbook("current", ("Отпускные", VACATION, original))
        stale_file = self.preview(path, replace=True)
        edited = original + [("Алёна Нестерова", "", 2026, 3, 60000, 0, "")]
        self.workbook("current", ("Отпускные", VACATION, edited))
        with self.assertRaises(ValueError):
            self.store.apply_benefit_history_import(path, stale_file)
        self.assertIsNone(self.basis(first, 2026, 4))
        self.assertEqual(self.basis(first, 2026, 5), (Decimal("30000"), 0))

        stale_database = self.preview(path, replace=True)
        self.store.save_benefit_basis(self.sheet, vacation, 2026, 5, "32000")
        with self.assertRaises(ValueError):
            self.store.apply_benefit_history_import(path, stale_database)
        self.assertIsNone(self.basis(first, 2026, 3))
        self.assertIsNone(self.basis(first, 2026, 4))
        self.assertEqual(self.basis(first, 2026, 5), (Decimal("32000"), 0))

    def test_database_write_failure_rolls_back_entire_import(self):
        first, _ = self.alice
        path = self.workbook("fail", ("Отпускные", VACATION, [
            ("Алёна Нестерова", "", 2026, 4, 60000, 0, ""),
            ("Алёна Нестерова", "", 2026, 5, 60000, 0, ""),
        ]))
        draft = self.preview(path)
        self.assertEqual(draft["adds"], 2)
        with self.store.db:
            self.store.db.execute(
                "CREATE TRIGGER fail_history_import BEFORE INSERT ON benefit_history WHEN new.month=5 "
                "BEGIN SELECT RAISE(ABORT, 'history blocked during test'); END"
            )
        with self.assertRaises((ValueError, sqlite3.IntegrityError)):
            self.store.apply_benefit_history_import(path, draft)
        self.assertIsNone(self.basis(first, 2026, 4))
        self.assertIsNone(self.basis(first, 2026, 5))


if __name__ == "__main__":
    unittest.main()
