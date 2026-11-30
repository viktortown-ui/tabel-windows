from contextlib import closing
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from openpyxl import Workbook

from absence_pay import basis_months
from storage import Store


CAPTIONS = {
    "person": "Трудящийся по ведомости",
    "number": "Код позиции сотрудника",
    "period": "Месяц регистрации",
    "amount": "Начислено по колонке А",
    "other_amount": "Начислено по колонке Б",
    "excluded": "Календарные потери",
}


class BenefitMappingStoreTests(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.folder = Path(workspace.name)
        self.database = self.folder / "archive.sqlite3"
        self.store = Store(self.database)
        self.addCleanup(self.store.close)
        self.organization = "Учебный работодатель"
        self.sheet = self.store.create_sheet(
            {"organization": self.organization, "department": "Первая бригада", "year": 2026, "month": 6}
        )
        self.person = self.store.save_person({"name": "Волкова А. И.", "number": "0007"})
        self.row = self.store.add_person(self.sheet, self.person)
        self.vacation = self.store.save_absence(
            self.sheet, self.row, {"code": "ОТ", "start_on": "2026-06-01", "end_on": "2026-06-03"}
        )

    def workbook(self, filename, rows, *, order=None, titles=None):
        order = order or ("person", "number", "period", "amount", "excluded", "other_amount")
        titles = titles or {}
        workbook = Workbook()
        tab = workbook.active
        tab.title = "Начисления"
        tab.append(["Отчёт по расчётным данным 1С"])
        tab.append(["Данные сформированы пользователем"])
        tab.append([titles.get(key, CAPTIONS[key]) for key in order])
        for year, month, amount, excluded in rows:
            values = dict(person="Волкова Анна Игоревна", number="0007", period=f"{month:02d}.{year}",
                          amount=amount, excluded=excluded, other_amount=amount)
            tab.append([values[key] for key in order])
        path = self.folder / f"{filename}.xlsx"
        workbook.save(path)
        workbook.close()
        return path

    def mapping(self, *, amount="amount", excluded=True, full=False):
        columns = {key: CAPTIONS[value] for key, value in (("name", "person"), ("number", "number"),
                   ("period", "period"), ("vacation_amount", amount))}
        if excluded:
            columns["excluded_days"] = CAPTIONS["excluded"]
        return {"sheet": "Начисления", "header_row": 3, "columns": columns,
                "carry_period": False, "vacation_full_months": full}

    def profile(self, mapping=None, profile_id=None):
        return self.store.save_benefit_history_profile(
            self.sheet, "Зарплата из 1С", mapping or self.mapping(), profile_id=profile_id
        )

    def preview(self, path, *, profile_id=None, mapping=None, replace=False):
        return self.store.preview_benefit_history_import(
            path, sheet_id=self.sheet, profile_id=profile_id, mapping=mapping, replace=replace
        )

    def value(self, year, month):
        row = self.store.db.execute(
            "SELECT amount,excluded_days FROM benefit_history WHERE person_id=? AND year=? AND month=?",
            (self.person, year, month),
        ).fetchone()
        return (Decimal(row["amount"]), row["excluded_days"]) if row else None

    def test_remembered_profile_survives_restart_and_tracks_reordered_headers(self):
        periods = basis_months("2026-06-01")
        previous = self.workbook("first", [(*period, 58600, 0) for period in periods[:6]])
        next_file = self.workbook("following", [(*period, 58600, 0) for period in periods[6:]],
                                  order=("other_amount", "excluded", "number", "amount", "period", "person"))
        profile = self.profile()
        draft = self.preview(previous, profile_id=profile["id"])
        self.assertEqual((draft["adds"], draft["conflicts"]), (6, 0))
        self.assertIsNone(self.value(*periods[0]))
        self.store.apply_benefit_history_import(previous, draft)

        with closing(Store(self.database)) as reopened:
            saved, = reopened.list_benefit_history_profiles(self.sheet)
            self.assertEqual((saved["id"], saved["name"]), (profile["id"], "Зарплата из 1С"))
            draft = reopened.preview_benefit_history_import(next_file, sheet_id=self.sheet, profile_id=saved["id"])
            self.assertEqual((draft["adds"], draft["conflicts"]), (6, 0))
            reopened.apply_benefit_history_import(next_file, draft)
            result = reopened.preview_absence_pay(self.sheet, self.vacation)
            self.assertFalse(result["issues"])
            self.assertEqual(result["employer"], Decimal("6000"))
            self.assertEqual(reopened.db.execute("SELECT COUNT(*) FROM benefit_sick_months").fetchone()[0], 0)
        self.assertEqual(self.value(*periods[-1]), (Decimal("58600"), 0))

    def test_direct_mapping_can_confirm_full_months_without_an_excluded_days_column(self):
        source = self.workbook("without_days", [(2026, 5, 45000, None)],
                               order=("person", "number", "period", "amount", "other_amount"))
        with self.assertRaises(ValueError):
            self.preview(source, mapping=self.mapping(excluded=False))
        preview = self.preview(source, mapping=self.mapping(excluded=False, full=True))
        self.assertEqual(preview["adds"], 1)
        self.store.apply_benefit_history_import(source, preview)
        self.assertEqual(self.value(2026, 5), (Decimal("45000"), 0))
        self.assertEqual(self.store.list_benefit_history_profiles(self.sheet), [])

    def test_import_preserves_confirmed_basis_by_default_and_requires_explicit_replacement(self):
        source = self.workbook("revised", [(2026, 4, 55000, 2), (2026, 5, 63000, 3)])
        self.store.save_benefit_basis(self.sheet, self.vacation, 2026, 4, "46000", 1)
        profile = self.profile()
        draft = self.preview(source, profile_id=profile["id"])
        self.assertEqual((draft["adds"], draft["replacements"]), (1, 0))
        self.store.apply_benefit_history_import(source, draft)
        self.assertEqual(self.value(2026, 4), (Decimal("46000"), 1))
        self.assertEqual(self.value(2026, 5), (Decimal("63000"), 3))
        draft = self.preview(source, profile_id=profile["id"], replace=True)
        self.assertEqual((draft["adds"], draft["replacements"]), (0, 1))
        self.store.apply_benefit_history_import(source, draft)
        self.assertEqual(self.value(2026, 4), (Decimal("55000"), 2))

    def test_mapping_change_invalidates_preview_even_when_resulting_amounts_are_identical(self):
        source = self.workbook("same_values", [(2026, 5, 58600, 0)])
        profile = self.profile()
        stale = self.preview(source, profile_id=profile["id"])
        self.assertEqual(stale["adds"], 1)
        self.profile(self.mapping(amount="other_amount"), profile_id=profile["id"])
        current = self.preview(source, profile_id=profile["id"])
        self.assertEqual(current["rows"], stale["rows"])
        self.assertNotEqual(current["token"], stale["token"])
        with self.assertRaises(ValueError):
            self.store.apply_benefit_history_import(source, stale)
        self.assertIsNone(self.value(2026, 5))
        self.store.apply_benefit_history_import(source, current)
        self.assertEqual(self.value(2026, 5), (Decimal("58600"), 0))

    def test_file_change_invalidates_preview_with_an_unchanged_mapping(self):
        from benefit_history_import import inspect_benefit_history

        source = self.workbook("overwritten", [(2026, 5, 45000, 0)])
        profile = self.profile()
        opened = inspect_benefit_history(source).digest
        stale = self.preview(source, profile_id=profile["id"])
        self.workbook("overwritten", [(2026, 5, 47000, 0)])
        with self.assertRaisesRegex(ValueError, "Файл изменился после открытия"):
            self.store.preview_benefit_history_import(source, sheet_id=self.sheet, profile_id=profile["id"],
                                                       expected_digest=opened)
        with self.assertRaises(ValueError):
            self.store.apply_benefit_history_import(source, stale)
        self.assertIsNone(self.value(2026, 5))

    def test_deleting_profile_invalidates_its_preview_and_keeps_confirmed_history(self):
        source = self.workbook("retired_profile", [(2026, 4, 45000, 0), (2026, 5, 47000, 0)])
        self.store.save_benefit_basis(self.sheet, self.vacation, 2026, 4, "46000", 1)
        profile = self.profile()
        stale = self.preview(source, profile_id=profile["id"], replace=True)
        self.store.delete_benefit_history_profile(self.sheet, profile["id"])
        self.assertEqual(self.store.list_benefit_history_profiles(self.sheet), [])
        with self.assertRaises(ValueError):
            self.store.apply_benefit_history_import(source, stale)
        self.assertEqual(self.value(2026, 4), (Decimal("46000"), 1))
        self.assertIsNone(self.value(2026, 5))

    def test_saved_profiles_are_shared_only_within_the_same_employer(self):
        profile = self.profile()
        within = self.store.create_sheet({"organization": " УЧЕБНЫЙ  РАБОТОДАТЕЛЬ ",
                                          "department": "Вторая бригада", "year": 2026, "month": 7})
        outside = self.store.create_sheet({"organization": "Другая организация", "year": 2026, "month": 7})
        self.assertEqual([entry["id"] for entry in self.store.list_benefit_history_profiles(within)], [profile["id"]])
        self.assertEqual(self.store.list_benefit_history_profiles(outside), [])
        source = self.workbook("foreign", [(2026, 5, 45000, 0)])
        with self.assertRaises(ValueError):
            self.store.preview_benefit_history_import(source, sheet_id=outside, profile_id=profile["id"])
        self.assertIsNone(self.value(2026, 5))

    def test_missing_saved_header_refuses_to_take_a_differently_named_amount_column(self):
        profile = self.profile()
        source = self.workbook("renamed", [(2026, 5, 45000, 0)],
                               titles={"amount": "Платёж за текущий месяц"})
        try:
            draft = self.preview(source, profile_id=profile["id"])
        except ValueError:
            pass
        else:
            self.assertEqual(draft["ready_count"], 0)
            self.assertGreater(draft["conflicts"], 0)
        self.assertIsNone(self.value(2026, 5))


if __name__ == "__main__":
    unittest.main()
