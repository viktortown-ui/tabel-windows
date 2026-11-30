from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from domain import month_days
from production_calendar import calendar_mark, production_calendar
from schedules import load_schedules, plan_schedule, schedule_minutes
from storage import Store


class ProductionCalendarTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(Path(folder.name) / "archive.sqlite3")
        self.addCleanup(self.store.close)
        self.office = load_schedules(self.store)[0]

    def test_published_five_day_totals(self):
        annual = {2024: 1979, 2025: 1972, 2026: 1972, 2027: 1972}
        for year, hours in annual.items():
            with self.subTest(year=year):
                monthly = (schedule_minutes(year, month, self.office, production_calendar(year, month))
                           for month in range(1, 13))
                self.assertEqual(sum(monthly), hours * 60)
        self.assertEqual(set(production_calendar(2028, 2)), {23})

    def test_working_weekend_uses_moved_weekday_and_shortens_only_once(self):
        hours = [360, 480, 420, 480, 300]
        profile = dict(self.office, steps=[{"regular": minutes} for minutes in hours] + [{"code": "В"}] * 2)
        for year, month, day, expected in ((2024, 4, 27, 360), (2024, 11, 2, 420), (2027, 2, 20, 300)):
            with self.subTest(year=year, month=month):
                sheet = {"year": year, "month": month, "rows": [{"id": 1, "name": "Тест", "days": {}}]}
                calendar = production_calendar(year, month)
                plan = plan_schedule(sheet, profile, [1], 1, month_days(year, month), holidays=calendar)
                self.assertEqual(plan["changes"][1][day]["regular"], expected)

    def test_calendar_override_changes_auto_norm_without_changing_actual_hours(self):
        sheet_id = self.store.create_sheet({"year": 2027, "month": 2})
        row_id = self.store.add_person(sheet_id, self.store.save_person({"name": "Сотрудник Тестовый"}))
        inputs = {"pay_mode": "salary", "rate": "80000", "norm_from_schedule": True}
        self.store.apply_month_conditions(sheet_id, {row_id: {"profile": self.office, "pay": inputs}})
        self.store.set_day(row_id, 20, {"regular": 480, "note": "Фактические часы"})
        saved_days = self.store.get_sheet(sheet_id)["rows"][0]["days"]
        self.assertEqual(self.store.load_payroll(row_id)["norm_hours"], "151")
        self.assertEqual(calendar_mark(self.store.get_sheet(sheet_id)["holidays"][20]), "−1")

        self.store.set_calendar_day(date(2027, 2, 20), "Выходной по приказу")
        self.assertEqual(self.store.load_payroll(row_id)["norm_hours"], "144")
        self.assertEqual(calendar_mark(self.store.get_sheet(sheet_id)["holidays"][20]), "П")

        self.store.set_calendar_day(date(2027, 2, 20), "Рабочая суббота", "working")
        self.assertEqual(self.store.load_payroll(row_id)["norm_hours"], "152")
        self.assertEqual(calendar_mark(self.store.get_sheet(sheet_id)["holidays"][20]), "Р")
        self.assertEqual(self.store.calendar_for(2027, 2)[20]["source_weekday"], 0)

        self.store.set_calendar_day(date(2027, 2, 20), "")
        self.assertEqual(self.store.load_payroll(row_id)["norm_hours"], "151")
        self.assertEqual(self.store.get_sheet(sheet_id)["rows"][0]["days"], saved_days)

    def test_cycles_and_absences_follow_their_own_rules(self):
        sheet_id = self.store.create_sheet({"year": 2027, "month": 2})
        row_id = self.store.add_person(sheet_id, self.store.save_person({"name": "Сотрудник Тестовый"}))
        sick_row = self.store.add_person(sheet_id, self.store.save_person({"name": "Второй Сотрудник"}))
        sheet = self.store.get_sheet(sheet_id)
        cycle = {"kind": "cycle", "name": "День через день", "anchor": "2027-02-20",
                 "steps": [{"regular": 720}, {"code": "В"}]}
        plan = plan_schedule(sheet, cycle, [row_id], 20, 23, holidays=sheet["holidays"])
        self.assertEqual(plan["changes"][row_id][20]["regular"], 720)
        self.assertEqual(plan["changes"][row_id][22]["regular"], 720)
        self.assertEqual(calendar_mark(sheet["holidays"][22]), "В")
        self.assertEqual(calendar_mark(sheet["holidays"][23]), "П")

        days = {"start_on": "2027-02-21", "end_on": "2027-02-23"}
        self.store.save_absence(sheet_id, row_id, dict(days, code="ОТ"))
        self.store.save_absence(sheet_id, sick_row, dict(days, code="Б"))
        rows = {row["id"]: row["days"] for row in self.store.get_sheet(sheet_id)["rows"]}
        self.assertEqual({day: mark["code"] for day, mark in rows[row_id].items()}, {21: "ОТ", 22: "ОТ"})
        self.assertEqual({day: mark["code"] for day, mark in rows[sick_row].items()}, {21: "Б", 22: "Б", 23: "Б"})
