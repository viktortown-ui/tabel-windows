from decimal import Decimal
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from openpyxl import Workbook

from absence_pay import basis_months
from storage import Store


COLUMNS = {
    "name": "Трудящийся по ведомости",
    "number": "Код сотрудника в 1С",
    "period": "Месяц регистрации",
    "vacation_amount": "База отпускных по расчёту",
    "excluded_days": "Календарные потери",
    "sick_amount": "База по временной нетрудоспособности",
}


class BenefitHistoryBatchTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.store = Store(self.folder / "archive.sqlite3")
        self.addCleanup(self.store.close)
        self.sheet = self.store.create_sheet({"organization": "Учебная организация",
                                             "year": 2026, "month": 6})
        self.person = self.store.save_person({"name": "Волкова А. И.", "number": "0007"})
        self.row = self.store.add_person(self.sheet, self.person)
        self.vacation = self.store.save_absence(
            self.sheet, self.row, {"code": "ОТ", "start_on": "2026-06-01", "end_on": "2026-06-03"}
        )
        self.mapping = {"sheet": "Начисления", "header_row": 3, "columns": dict(COLUMNS)}
        self.profile = self.store.save_benefit_history_profile(self.sheet, "1С по месяцам", self.mapping)["id"]

    def workbook(self, filename, rows, *, columns=None, titles=None):
        columns = columns or tuple(COLUMNS)
        titles = titles or {}
        book = Workbook()
        tab = book.active
        tab.title = "Начисления"
        tab.append(["Сформировано из тестовой ведомости 1С"])
        tab.append(["Учебная организация"])
        tab.append([titles.get(key, COLUMNS[key]) for key in columns])
        for period, vacation, days, sick in rows:
            year, month = (2026, period) if isinstance(period, int) else period
            fields = {"name": "Волкова Анна Игоревна", "number": "0007", "period": f"{month:02d}.{year}",
                      "vacation_amount": vacation, "excluded_days": days, "sick_amount": sick}
            tab.append([fields[column] for column in columns])
        path = self.folder / filename
        book.save(path)
        book.close()
        return path

    def preview(self, paths, *, replace=False):
        return self.store.preview_benefit_history_batch(
            paths, sheet_id=self.sheet, profile_id=self.profile, replace=replace
        )

    def apply(self, paths, preview):
        return self.store.apply_benefit_history_batch(paths, preview)

    def history(self):
        return {
            row["month"]: (Decimal(row["amount"]), row["excluded_days"])
            for row in self.store.db.execute(
                "SELECT month,amount,excluded_days FROM benefit_history WHERE person_id=? AND year=2026",
                (self.person,),
            )
        }

    def sick_history(self):
        return {
            row["month"]: Decimal(row["amount"])
            for row in self.store.db.execute(
                "SELECT month,amount FROM benefit_sick_months WHERE person_id=? AND year=2026", (self.person,),
            )
        }

    def test_same_scheme_combines_reordered_files_and_skips_repeated_amounts(self):
        january = self.workbook("Январь.xlsx", [(1, 51200, 1, 51000), (1, 51200, 1, 51000)])
        february = self.workbook(
            "Февраль.xlsx", [(2, 63000, 0, 62000), (1, "51200,00", 1, "51000,00")],
            columns=tuple(reversed(COLUMNS)),
        )
        preview = self.preview([january, february, january])
        self.assertEqual(preview["file_count"], 2)
        self.assertEqual((preview["adds"], preview["conflicts"]), (4, 0))
        self.assertEqual(sum(row["status"] == "duplicate" for row in preview["rows"]), 4)
        self.assertEqual({row["file"] for row in preview["rows"]}, {january.name, february.name})
        self.assertEqual({row["file_path"] for row in preview["rows"]},
                         {str(january.resolve()), str(february.resolve())})
        self.assertEqual(preview["token"], self.preview([february, january])["token"])
        self.assertEqual(self.history(), {})
        self.assertEqual(self.sick_history(), {})
        self.apply([january, february], preview)
        self.assertEqual(self.history(), {1: (Decimal("51200"), 1), 2: (Decimal("63000"), 0)})
        self.assertEqual(self.sick_history(), {1: Decimal("51000"), 2: Decimal("62000")})

        replay = self.preview([february, january])
        self.assertEqual((replay["ready_count"], replay["unchanged"], replay["conflicts"]), (0, 4, 0))
        self.apply([february, january], replay)
        self.assertEqual(len(self.history()), 2)
        self.assertEqual(len(self.sick_history()), 2)

    def test_conflicting_files_protect_confirmed_history_even_when_replacing(self):
        self.store.save_benefit_basis(self.sheet, self.vacation, 2026, 1, "46000", 2)
        january = self.workbook("Январь.xlsx", [(1, 50000, 1, None), (3, 70000, 1, None)])
        second = self.workbook(
            "Другой январь.xlsx", [(1, 50001, 1, None), (2, 60000, 0, None), (3, 70000, 2, None)]
        )
        for paths in ([january, second], [second, january]):
            preview = self.preview(paths, replace=True)
            self.assertEqual((preview["adds"], preview["replacements"], preview["conflicts"]), (1, 0, 4))
            self.assertEqual(self.history(), {1: (Decimal("46000"), 2)})
        self.apply([second, january], preview)
        self.assertEqual(self.history(), {1: (Decimal("46000"), 2), 2: (Decimal("60000"), 0)})

    def test_normal_payroll_calculation_uses_twelve_unique_months_from_multiple_files(self):
        periods = basis_months("2026-06-01")
        previous = self.workbook("Прошлые начисления.xlsx", [(month, 58600, 0, None) for month in periods[:7]])
        recent = self.workbook("Новые начисления.xlsx", [(month, 58600, 0, None) for month in periods[6:]])
        selected = [recent, previous]
        preview = self.preview(selected)
        self.assertEqual((preview["adds"], preview["conflicts"]), (12, 0))
        self.apply(selected, preview)
        amount = self.store.preview_absence_pay(self.sheet, self.vacation)
        self.assertFalse(amount["issues"])
        self.assertEqual(amount["employer"], Decimal("6000"))

    def test_confirmed_basis_is_preserved_by_default(self):
        self.store.save_benefit_basis(self.sheet, self.vacation, 2026, 1, "46000", 2)
        january = self.workbook("Январь.xlsx", [(1, 45000, 1, None)])
        february = self.workbook("Февраль.xlsx", [(2, 61000, 0, None)])
        preview = self.preview([january, february])
        self.assertEqual((preview["adds"], preview["replacements"]), (1, 0))
        self.assertEqual(sum(row["status"] == "preserved" for row in preview["rows"]), 1)
        self.apply([january, february], preview)
        self.assertEqual(self.history(), {1: (Decimal("46000"), 2), 2: (Decimal("61000"), 0)})

    def test_changing_one_file_invalidates_the_entire_preview(self):
        january = self.workbook("Январь.xlsx", [(1, 50000, 1, None)])
        february = self.workbook("Февраль.xlsx", [(2, 60000, 0, None)])
        paths = [january, february]
        preview = self.preview(paths)
        self.workbook("Февраль.xlsx", [(2, 60001, 0, None)])
        with self.assertRaises(ValueError):
            self.apply(paths, preview)
        self.assertEqual(self.history(), {})
        self.apply(paths, self.preview(paths))
        self.assertEqual(self.history(), {1: (Decimal("50000"), 1), 2: (Decimal("60001"), 0)})

    def test_preview_reports_incompatible_and_broken_files_alongside_valid_data(self):
        january = self.workbook("Январь.xlsx", [(1, 50000, 1, None)])
        wrong_scheme = self.workbook("Другие заголовки.xlsx", [(2, 60000, 0, None)],
                                     titles={"vacation_amount": "Другая сумма"})
        broken = self.folder / "Повреждённый.xlsx"
        broken.write_bytes(b"not an XLSX workbook")
        paths = [january, wrong_scheme, broken]
        preview = self.preview(paths)
        self.assertEqual((preview["adds"], preview["conflicts"]), (1, 2))
        self.assertEqual(preview["failed_files"], 2)
        self.assertEqual({file["file"] for file in preview["files"] if file["status"] == "error"},
                         {wrong_scheme.name, broken.name})
        self.assertEqual({row["file"] for row in preview["rows"] if row["row"] == 0},
                         {wrong_scheme.name, broken.name})
        self.assertEqual(self.history(), {})
        self.apply(paths, preview)
        self.assertEqual(self.history(), {1: (Decimal("50000"), 1)})

    def test_changing_unreadable_file_also_invalidates_the_preview(self):
        january = self.workbook("Январь.xlsx", [(1, 50000, 1, None)])
        broken = self.folder / "Повреждённый.xlsx"
        broken.write_bytes(b"not an XLSX workbook")
        paths = [january, broken]
        preview = self.preview(paths)
        self.assertEqual((preview["adds"], preview["failed_files"]), (1, 1))
        broken.write_bytes(b"not a valid XLSX workbook either")
        with self.assertRaises(ValueError):
            self.apply(paths, preview)
        self.assertEqual(self.history(), {})

    def test_write_failure_rolls_back_already_inserted_rows_from_earlier_files(self):
        january = self.workbook("Январь.xlsx", [(1, 50000, 1, None)])
        february = self.workbook("Февраль.xlsx", [(2, 60000, 0, None)])
        paths = [january, february]
        preview = self.preview(paths)
        self.store.db.execute(
            """
            CREATE TRIGGER fail_second_history_row BEFORE INSERT ON benefit_history
            WHEN EXISTS(SELECT 1 FROM benefit_history)
            BEGIN
                SELECT RAISE(ABORT, 'second batch insert failed');
            END
            """
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.apply(paths, preview)
        self.assertEqual(self.history(), {})


if __name__ == "__main__":
    unittest.main()
