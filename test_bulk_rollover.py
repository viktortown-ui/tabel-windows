from copy import deepcopy
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from rollover import build_rollover
from schedules import normalize_schedule
from storage import Store


class BulkRolloverTests(unittest.TestCase):
    def setUp(self):
        self.workspace = TemporaryDirectory()
        self.addCleanup(self.workspace.cleanup)
        self.store = Store(Path(self.workspace.name) / "archive.sqlite3")
        self.addCleanup(self.store.close)
        self.scope = {"organization": "Тестовая организация", "department": "Учебная смена"}
        self.february = self.store.create_sheet({**self.scope, "year": 2024, "month": 2})
        self.march_data = {**self.scope, "year": 2024, "month": 3}
        self.march = self.store.create_sheet(self.march_data)
        self.person_id = self.store.save_person({"name": "Учебный сотрудник", "position": "Инженер", "rate": "1"})
        self.source_row = self.store.add_person(self.february, self.person_id)
        self.target_row = self.store.add_person(self.march, self.person_id)
        self.store.update_row(self.target_row, {"position": "Техник", "rate": "0,5"})
        self.weekly = normalize_schedule({"id": "original-weekly", "name": "Тест 5/2", "kind": "weekly",
                                          "steps": [{"regular": 480}] * 5 + [{"code": "В"}] * 2})
        self.cycle = normalize_schedule({"id": "test-cycle", "name": "Тест 2/2", "kind": "cycle",
                                         "anchor": "2024-02-28",
                                         "steps": [{"regular": 720}] * 2 + [{"code": "В"}] * 2})

    def test_bulk_preserves_fact_cells_specific_pay_data_and_employment_fraction(self):
        self.store.set_days(self.target_row, {1: {"note": "Ручное примечание"}, 2: {"code": "0"},
                                              3: {"regular": 405, "night": 75, "note": "Фактические часы"},
                                              4: {"code": "Б"}})
        old_cells = deepcopy(self.store.get_sheet(self.march)["rows"][0]["days"])
        february_pay = {"pay_mode": "hourly", "rate": "350,50", "tax_ytd": "11100",
                        "extras": [{"name": "Февральское начисление", "amount": "8000"}], "advance": "500"}
        self.store.save_payroll(self.source_row, february_pay)
        march_pay = {"pay_mode": "hourly", "rate": "400", "tax_ytd": "21000", "regional_ytd": "2000",
                     "insurance_ytd": "33000", "ot_ytd_hours": "12:30", "tax_payment_date": "2024-04-05",
                     "tax_fixed": "500", "insurance_fixed": "1800", "advance": "1100,10", "withholding": "50",
                     "withholding_basis": "Учебное основание",
                     "extras": [{"name": "Мартовское начисление", "amount": "400,50", "tax": "none"}]}
        self.store.save_payroll(self.target_row, march_pay)
        self.store.set_many_days({}, profiles={self.target_row: self.weekly})
        pay_patch = {"pay_mode": "salary", "rate": "64000", "norm_from_schedule": True}
        conditions = {self.source_row: {"position": "Сменный инженер", "profile": self.cycle, "pay": pay_patch}}
        changes = {self.source_row: {day: {"regular": 720} for day in range(1, 6)}}
        found = self.store.rollover_sheet(self.march_data, self.february, changes, existing_id=self.march,
                                          copy_row_ids=[self.source_row], conditions=conditions)
        self.assertEqual(found, self.march)
        employee = self.store.get_sheet(self.march)["rows"][0]
        self.assertEqual((employee["id"], employee["position"], employee["rate"]),
                         (self.target_row, "Сменный инженер", "0,5"))
        self.assertEqual({day: employee["days"][day] for day in old_cells}, old_cells)
        self.assertEqual(employee["days"][5]["regular"], 720)
        self.assertEqual(self.store.load_payroll(self.target_row), march_pay | pay_patch | {"norm_hours": "180"})
        self.assertEqual(self.store.schedule_profiles(self.march)[self.target_row], self.cycle)
        self.assertEqual(self.store.load_payroll(self.source_row), february_pay)
        self.assertEqual(self.store.get_sheet(self.february)["rows"][0]["position"], "Инженер")
        self.assertEqual(self.store.list_people()[0]["position"], "Инженер")

    def test_salary_only_uses_retained_target_schedule_and_calendar(self):
        self.store.set_many_days({}, profiles={self.source_row: self.cycle, self.target_row: self.weekly})
        self.store.set_calendar_day(date(2024, 3, 9), "Ручной рабочий день", "working")
        dates = {1: {"note": "Проверить"}, 8: {"code": "0"}}
        self.store.set_days(self.target_row, dates)
        saved = deepcopy(self.store.get_sheet(self.march)["rows"][0]["days"])
        pay = {"pay_mode": "salary", "rate": "42000", "norm_from_schedule": True}
        self.store.rollover_sheet(self.march_data, self.february, {}, existing_id=self.march,
                                  conditions={self.source_row: {"pay": pay}})
        self.assertEqual(self.store.schedule_profiles(self.march)[self.target_row], self.weekly)
        self.assertEqual(self.store.load_payroll(self.target_row), pay | {"norm_hours": "167"})
        self.assertEqual(self.store.get_sheet(self.march)["rows"][0]["days"], saved)

    def test_known_weekly_plan_agrees_with_norm_on_holiday_and_working_override(self):
        self.store.set_calendar_day(date(2024, 3, 9), "Ручной рабочий день", "working")
        calendar = self.store.calendar_for(2024, 3)
        source = self.store.get_sheet(self.february)
        plan = build_rollover(source, 2024, 3, known={self.source_row: self.weekly}, calendar=calendar)
        planned = plan["changes"][self.source_row]
        self.assertEqual(planned[8]["code"], "В")
        self.assertEqual(planned[9]["regular"], 480)
        self.assertEqual(planned[7]["regular"], 420)
        self.assertEqual(sum(item["regular"] + item["night"] for item in planned.values()), 167 * 60)

    def test_explicit_profile_applies_even_when_no_new_days_are_written(self):
        self.store.set_many_days({}, profiles={self.target_row: self.weekly})
        self.store.set_day(self.target_row, 1, {"code": "0"})
        saved = deepcopy(self.store.get_sheet(self.march)["rows"][0]["days"])
        pay = {"pay_mode": "salary", "rate": "42000", "norm_from_schedule": True, "norm_hours": "160"}
        self.store.save_payroll(self.target_row, pay)
        self.store.rollover_sheet(self.march_data, self.february, {}, existing_id=self.march,
                                  conditions={self.source_row: {"profile": self.cycle}})
        self.assertEqual(self.store.schedule_profiles(self.march)[self.target_row], self.cycle)
        self.assertEqual(self.store.load_payroll(self.target_row), pay | {"norm_hours": "180"})
        self.assertEqual(self.store.get_sheet(self.march)["rows"][0]["days"], saved)

    def test_invalid_pay_norm_rolls_back_cells_and_conditions(self):
        before = deepcopy(self.store.get_sheet(self.march))
        with self.assertRaises(ValueError):
            self.store.rollover_sheet(self.march_data, self.february, {self.source_row: {2: {"regular": 480}}},
                                      existing_id=self.march, conditions={self.source_row: {
                                          "position": "Новая должность",
                                          "pay": {"pay_mode": "salary", "rate": "42000", "norm_from_schedule": True},
                                      }})
        self.assertEqual(self.store.get_sheet(self.march), before)
        self.assertEqual(self.store.load_payroll(self.target_row), {})
        self.assertEqual(self.store.schedule_profiles(self.march), {})
        self.assertIsNone(self.store.rollover_source(self.march))

    def test_rejects_period_specific_salary_inputs_and_other_unit(self):
        other = self.store.create_sheet({**self.march_data, "department": "Другой участок"})
        with self.assertRaisesRegex(ValueError, "организации и подразделения"):
            self.store.rollover_sheet(self.march_data, self.february, {}, existing_id=other)
        with self.assertRaisesRegex(ValueError, "постоянные параметры"):
            self.store.rollover_sheet(self.march_data, self.february, {}, existing_id=self.march,
                                      conditions={self.source_row: {"pay": {"advance": "1100"}}})
        self.assertFalse(self.store.get_sheet(other)["rows"])
        self.assertEqual(self.store.load_payroll(self.target_row), {})

    def test_link_stays_with_the_original_sheet_until_its_period_changes(self):
        self.store.rollover_sheet(self.march_data, self.february, {}, existing_id=self.march)
        another_source = self.store.create_sheet({**self.scope, "year": 2024, "month": 2})
        with self.assertRaisesRegex(ValueError, "другим исходным табелем"):
            self.store.rollover_sheet(self.march_data, another_source, {}, existing_id=self.march)
        self.store.update_sheet(self.february, {"title": "Исправленное название февральского табеля"})
        self.assertEqual(self.store.rollover_source(self.march), self.february)
        self.store.update_sheet(self.february, {"month": 1})
        self.assertIsNone(self.store.rollover_source(self.march))
        self.store.update_sheet(self.february, {"month": 2})
        self.assertIsNone(self.store.rollover_source(self.march))
        self.store.rollover_sheet(self.march_data, another_source, {}, existing_id=self.march)
        self.assertEqual(self.store.rollover_source(self.march), another_source)

    def test_employer_codes_guard_existing_and_new_rollover(self):
        self.store.update_sheet(self.february, {"okpo": "12345678"})
        data = self.march_data | {"okpo": "00001234"}
        other = self.store.create_sheet(data)
        for target in (None, other):
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, "той же организации"):
                self.store.rollover_sheet(data, self.february, {}, existing_id=target)
        self.assertIsNone(self.store.rollover_source(other))


if __name__ == "__main__":
    unittest.main()
