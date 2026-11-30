from contextlib import closing
from datetime import date
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest

from domain import calendar_kind, daily_totals, format_hours, parse_hours, rule_matches, summarize, totals_for_rows
from payroll import calculate_payroll
from payroll_registry import build_payroll_registry, require_pay_slip
from schedules import PALETTE, load_actions, load_palette, load_schedules, plan_action, plan_schedule, save_settings, schedule_minutes
from storage import APP_ID, SCHEMA, SCHEMA_VERSION, Store


class HoursTests(unittest.TestCase):
    def test_hours_and_minutes_are_equivalent(self):
        self.assertEqual(parse_hours("8,25"), 495)
        self.assertEqual(parse_hours("8:15"), 495)
        self.assertEqual(parse_hours(format_hours(497)), 497)
        with self.assertRaises(ValueError):
            parse_hours("24:01")

    def test_holiday_included_in_ordinary_hours(self):
        days = {1: {"regular": 480, "holiday": 480, "holiday_included": True},
                2: {"holiday": 240}, 3: {"code": "ОТ"}}
        summary = summarize({"days": days})
        self.assertEqual(summary["total"], 720)
        self.assertEqual(summary["holiday"], 720)
        self.assertEqual(summary["worked_days"], 2)
        self.assertEqual(summary["absences"], {"ОТ": 1})

    def test_daily_and_person_totals_reconcile(self):
        rows = [
            {"days": {1: {"regular": 480, "holiday": 120, "holiday_included": True}, 2: {"code": "Б"}}},
            {"days": {1: {"night": 390, "overtime": 90}, 2: {"holiday": 300}, 3: {"code": "В"}}},
        ]
        by_day = daily_totals(rows)
        month = totals_for_rows(rows)
        for key in ("regular", "night", "overtime", "holiday", "total", "worked_days"):
            self.assertEqual(sum(day[key] for day in by_day.values()), month[key])
        self.assertEqual((by_day[1]["total"], by_day[1]["holiday"], month["total"]), (960, 120, 1260))
        self.assertEqual(by_day[2]["absences"], {"Б": 1})


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.store = Store(self.root / "archive.sqlite3")
        self.addCleanup(self.store.close)
        self.sheet_id = self.store.create_sheet({"year": 2024, "month": 2})
        self.person_id = self.store.save_person({"name": "Сотрудник Тестовый", "position": "Оператор", "number": "007"})
        self.row_id = self.store.add_person(self.sheet_id, self.person_id)

    def test_invalid_calendar_day_rolls_back_range(self):
        self.store.set_day(self.row_id, 29, {"regular": 480})
        with self.assertRaises(ValueError):
            self.store.set_days(self.row_id, {1: {"regular": 480}, 30: {"regular": 480}})
        with self.assertRaises(ValueError):
            self.store.update_sheet(self.sheet_id, {"year": 2025})
        self.assertEqual(list(self.store.get_sheet(self.sheet_id)["rows"][0]["days"]), [29])

    def test_copy_roster_and_keep_historical_snapshot(self):
        self.store.set_day(self.row_id, 5, {"regular": 480})
        self.store.save_person({"name": "Сотрудник Тестовый", "position": "Мастер", "number": "007"}, self.person_id)
        copied = self.store.create_sheet({"year": 2024, "month": 3}, copy_people_from=self.sheet_id)
        old_row = self.store.get_sheet(self.sheet_id)["rows"][0]
        new_row = self.store.get_sheet(copied)["rows"][0]
        self.assertEqual(old_row["position"], "Оператор")
        self.assertEqual(new_row["person_id"], old_row["person_id"])
        self.assertEqual(new_row["number"], "007")
        self.assertEqual(new_row["days"], {})

    def test_restore_is_reversible(self):
        saved = self.root / "saved.sqlite3"
        self.store.backup(saved)
        self.store.set_day(self.row_id, 1, {"code": "0"})
        self.store.restore(saved)
        self.assertEqual(self.store.get_sheet(self.sheet_id)["rows"][0]["days"], {})
        self.store.restore(self.root / "before-restore.sqlite3")
        self.assertEqual(self.store.get_sheet(self.sheet_id)["rows"][0]["days"][1]["code"], "0")

    def test_incomplete_archive_leaves_live_data_and_recovery_copy_intact(self):
        invalid = self.root / "incomplete.sqlite3"
        self.store.backup(invalid)
        with closing(sqlite3.connect(invalid)) as db, db:
            db.execute("DROP TABLE preferences")
        self.store.set_day(self.row_id, 1, {"regular": 463})
        before = self.root / "before-restore.sqlite3"
        self.store.backup(before)
        recovery = before.read_bytes()
        with self.assertRaisesRegex(ValueError, "копия неполная"):
            self.store.restore(invalid)
        with self.assertRaisesRegex(ValueError, "копия неполная"):
            Store.copy_archive(invalid, self.root / "seed.sqlite3")
        self.assertEqual(before.read_bytes(), recovery)
        self.assertEqual(self.store.get_sheet(self.sheet_id)["rows"][0]["days"][1]["regular"], 463)

    def test_rotation_across_leap_day_keeps_existing_absence(self):
        self.store.set_day(self.row_id, 29, {"code": "Б"})
        cycle = next(template for template in load_schedules(self.store) if template["id"] == "cycle-2-2")
        cycle["anchor"] = "2024-02-27"
        february = plan_schedule(self.store.get_sheet(self.sheet_id), cycle, [self.row_id], 27, 29)
        self.assertEqual(february["total"], 1440)
        self.assertEqual(february["skipped"], 1)
        self.assertNotIn(29, february["changes"][self.row_id])
        self.store.set_many_days(february["changes"])
        self.assertEqual(self.store.get_sheet(self.sheet_id)["rows"][0]["days"][29]["code"], "Б")
        march = self.store.create_sheet({"year": 2024, "month": 3}, copy_people_from=self.sheet_id)
        next_month = self.store.get_sheet(march)
        row_id = next_month["rows"][0]["id"]
        forecast = plan_schedule(next_month, cycle, [row_id], 1, 2)
        self.assertEqual(forecast["changes"][row_id][1]["code"], "В")
        self.assertEqual(forecast["changes"][row_id][2]["regular"], 720)

    def test_apply_supplemental_hours_preserves_base_time_and_settings(self):
        self.store.set_day(self.row_id, 1, {"regular": 480, "note": "Начало в 08:00"})
        holiday = {"name": "РВ внутри явки", "color": "#123456", "entry": {"holiday": 120, "holiday_included": True}}
        save_settings(self.store, [holiday], PALETTE | {"work": "#ABCDEF"})
        self.assertEqual(load_palette(self.store)["work"], "#ABCDEF")
        action = load_actions(self.store)[0]
        sheet = self.store.get_sheet(self.sheet_id)
        preview = plan_action(sheet, {self.row_id: [1]}, action, "add")
        self.assertEqual(preview["delta"], 0)
        self.assertEqual(preview["changes"][self.row_id][1]["note"], "Начало в 08:00")
        self.store.set_many_days(preview["changes"])
        row = self.store.get_sheet(self.sheet_id)["rows"][0]
        self.assertEqual((summarize(row)["total"], summarize(row)["holiday"]), (480, 120))
        with self.assertRaisesRegex(ValueError, "включённые часы РВ|Включённые часы РВ"):
            plan_action(sheet, {self.row_id: [2]}, action)

    def test_copy_roster_groups_and_rules_with_recurring_rate_only(self):
        group = self.store.save_group(self.sheet_id, "Бригада А", "#BFE1FF")
        self.store.assign_group(self.sheet_id, [self.row_id], group)
        self.store.set_day(self.row_id, 1, {"regular": 480})
        self.store.save_payroll(self.row_id, {"rate": "500", "advance": "5000", "tax_ytd": "80000", "extras": [{"name": "Разовая премия"}]})
        rule = {"name": "Более 7 часов", "metric": "total", "scope": "cell", "operator": "gt",
                "threshold": 420, "color": "#FF0000", "enabled": True}
        self.store.save_rules(self.sheet_id, [rule])
        copy = self.store.create_sheet({"year": 2024, "month": 3}, copy_people_from=self.sheet_id, copy_row_ids=[self.row_id])
        sheet = self.store.get_sheet(copy)
        copied_row = sheet["rows"][0]
        self.assertEqual(rule_matches(sheet["rules"], "cell", {"total": 480}), rule)
        self.assertIsNone(rule_matches(sheet["rules"], "cell", {"total": 420}))
        self.assertEqual(copied_row["group_name"], "Бригада А")
        self.assertNotEqual(copied_row["group_id"], group)
        self.assertEqual(copied_row["days"], {})
        self.assertEqual(self.store.load_payroll(copied_row["id"]), {"rate": "500"})
        with self.assertRaises(ValueError):
            self.store.assign_group(self.sheet_id, [self.row_id, copied_row["id"]], None)
        self.assertEqual(self.store.get_sheet(self.sheet_id)["rows"][0]["group_id"], group)
        self.store.delete_group(self.sheet_id, group)
        self.assertIsNone(self.store.get_sheet(self.sheet_id)["rows"][0]["group_id"])
        self.assertEqual(self.store.get_sheet(copy)["rows"][0]["group_name"], "Бригада А")

    def test_calendar_overrides_are_by_date_and_shared_between_departments(self):
        second = self.store.create_sheet({"year": 2024, "month": 2, "department": "Отдел Б"})
        holiday = date(2024, 2, 29)
        saturday = date(2024, 2, 24)
        self.store.set_calendar_day(holiday, "Праздник")
        self.store.set_calendar_day(saturday, "Перенос", "working")
        self.assertEqual(calendar_kind(holiday, self.store.get_sheet(second)["holidays"]), "holiday")
        self.assertEqual(calendar_kind(saturday, self.store.get_sheet(self.sheet_id)["holidays"]), "working")
        self.store.set_calendar_day(saturday, "")
        self.assertEqual(calendar_kind(saturday, self.store.get_sheet(second)["holidays"]), "weekend")

    def test_calendar_changes_refresh_automatic_salary_norms_only_in_affected_month(self):
        profile = next(template for template in load_schedules(self.store) if template["id"] == "weekly-5-2")
        second = self.store.create_sheet({"year": 2024, "month": 2, "department": "Отдел Б"})
        next_month = self.store.create_sheet({"year": 2024, "month": 3})
        second_row = self.store.add_person(second, self.person_id)
        next_row = self.store.add_person(next_month, self.person_id)
        manual_row = self.store.add_person(second, self.store.save_person({"name": "Ручная норма"}))
        automatic = {"pay_mode": "salary", "rate": "160000", "norm_from_schedule": True}
        for sheet_id, row_id in ((self.sheet_id, self.row_id), (second, second_row), (next_month, next_row)):
            self.store.apply_month_conditions(sheet_id, {row_id: {"profile": profile, "pay": automatic}})
        manual = {"pay_mode": "salary", "rate": "160000", "norm_hours": "150"}
        self.store.set_many_days({}, profiles={manual_row: profile})
        self.store.save_payroll(manual_row, manual)
        self.store.set_day(self.row_id, 29, {"regular": 480, "note": "Отработано фактически"})
        before = self.store.get_sheet(self.sheet_id)["rows"][0]["days"]
        pay = self.store.load_payroll(self.row_id) | {"advance": "2000", "extras": [{"name": "Доплата", "amount": "50"}]}
        self.assertEqual(pay["norm_hours"], "159")
        self.store.save_payroll(self.row_id, pay | {"norm_hours": "168"})
        self.assertEqual(self.store.load_payroll(self.row_id), pay)
        raw = self.store.db.execute("SELECT payload FROM payroll_inputs WHERE row_id=?", (self.row_id,)).fetchone()[0]
        self.assertEqual(json.loads(raw)["norm_hours"], "168")
        next_pay = self.store.load_payroll(next_row)

        self.store.set_calendar_day("2024-02-29", "Праздник")
        self.assertEqual(self.store.load_payroll(self.row_id), pay | {"norm_hours": "151"})
        self.assertEqual(self.store.load_payroll(second_row)["norm_hours"], "151")
        self.assertEqual(self.store.load_payroll(manual_row), manual)
        self.assertEqual(self.store.load_payroll(next_row), next_pay)
        self.assertEqual(self.store.get_sheet(self.sheet_id)["rows"][0]["days"], before)

        self.store.set_calendar_day("2024-02-24", "Рабочая суббота", "working")
        self.assertEqual(self.store.load_payroll(self.row_id)["norm_hours"], "159")
        self.store.set_calendar_day("2024-02-24", "")
        self.assertEqual(self.store.load_payroll(self.row_id)["norm_hours"], "151")
        self.store.set_calendar_day("2024-02-29", "")
        self.assertEqual(self.store.load_payroll(self.row_id), pay)
        self.assertEqual(self.store.get_sheet(self.sheet_id)["rows"][0]["days"], before)

    def test_imported_calendar_dates_refresh_existing_salary_norms(self):
        profile = next(template for template in load_schedules(self.store) if template["id"] == "weekly-5-2")
        self.store.apply_month_conditions(self.sheet_id, {self.row_id: {
            "profile": profile, "pay": {"pay_mode": "salary", "rate": "160000", "norm_from_schedule": True},
        }})
        source = self.root / "Календарь"
        source.write_bytes(b"import fixture with a unique digest")
        imported = {"year": 2024, "month": 2, "title": "Импортированный табель", "rows": [],
                    "holidays": {29: {"name": "Праздник", "kind": "holiday"}}}
        self.store.import_parsed(source, {"sheets": [imported]})
        self.assertEqual(self.store.load_payroll(self.row_id)["norm_hours"], "151")

    def test_old_backup_is_upgraded_before_restore_and_reversible(self):
        old = self.root / "old.sqlite3"
        with closing(sqlite3.connect(old)) as db:
            db.executescript(f"{SCHEMA}\nPRAGMA application_id={APP_ID}; PRAGMA user_version=1;")
            with db:
                db.execute("INSERT INTO preferences(key,value) VALUES('legacy','yes')")
        self.store.save_group(self.sheet_id, "Временная", "#DCEBFF")
        self.store.restore(old)
        self.assertEqual(self.store.get_preference("legacy"), "yes")
        self.assertEqual(self.store.db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
        self.store.restore(self.root / "before-restore.sqlite3")
        self.assertEqual(self.store.get_sheet(self.sheet_id)["groups"][0]["name"], "Временная")
        with closing(sqlite3.connect(old)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)

    def test_deleted_employee_row_can_be_recovered_with_its_data(self):
        group = self.store.save_group(self.sheet_id, "Смена 1", "#BFE1FF")
        self.store.update_row(self.row_id, {"name": "Исправленная фамилия", "group_id": group})
        self.store.set_day(self.row_id, 29, {"regular": 495})
        self.store.save_payroll(self.row_id, {"rate": "320,50"})
        self.store.remove_row(self.row_id)
        self.assertEqual(self.store.get_sheet(self.sheet_id)["rows"], [])
        self.assertEqual(self.store.load_payroll(self.row_id), {})
        self.assertEqual(len(self.store.list_people()), 1)
        self.store.restore(self.root / "before-delete.sqlite3")
        row = self.store.get_sheet(self.sheet_id)["rows"][0]
        self.assertEqual((row["name"], row["group_id"], row["days"][29]["regular"]), ("Исправленная фамилия", group, 495))
        self.assertEqual(self.store.load_payroll(row["id"]), {"rate": "320,50"})

    def test_rollover_fills_existing_only_when_empty_and_links_exact_source(self):
        month = self.store.create_sheet({"year": 2024, "month": 3}, copy_people_from=self.sheet_id)
        target_row = self.store.get_sheet(month)["rows"][0]["id"]
        self.store.set_day(target_row, 1, {"regular": 450, "note": "Фактические часы"})
        profile = load_schedules(self.store)[0]
        result = self.store.rollover_sheet({"year": 2024, "month": 3}, self.sheet_id,
                                           {self.row_id: {1: {"regular": 480}, 2: {"code": "В"}}},
                                           existing_id=month, profiles={self.row_id: profile})
        self.assertEqual(result, month)
        self.assertEqual(self.store.rollover_source(month), self.sheet_id)
        row = self.store.get_sheet(month)["rows"][0]
        self.assertEqual((row["days"][1]["regular"], row["days"][1]["note"], row["days"][2]["code"]),
                         (450, "Фактические часы", "В"))
        self.assertEqual(self.store.schedule_profiles(month)[target_row], profile)

    def test_registered_leave_applies_to_future_tab_and_restores_underlying_shift(self):
        leave = {"code": "ОТ", "start_on": "2024-02-28", "end_on": "2024-03-10"}
        self.store.set_day(self.row_id, 29, {"regular": 480, "note": "Исходная смена"})
        report = self.store.preview_absence(self.sheet_id, self.row_id, leave)
        self.assertEqual((report["days"], report["excluded"], report["pending_days"], report["replacements"]), (11, 1, 9, 1))
        with self.assertRaises(ValueError):
            self.store.save_absence(self.sheet_id, self.row_id, leave)
        absence_id = self.store.save_absence(self.sheet_id, self.row_id, leave, overwrite=True)
        march = self.store.rollover_sheet({"year": 2024, "month": 3}, self.sheet_id,
                                           {self.row_id: {1: {"regular": 480}, 8: {"code": "В"}}})
        row = self.store.get_sheet(march)["rows"][0]
        self.assertEqual((row["days"][1]["code"], row["days"][8]["code"], row["days"][10]["code"]), ("ОТ", "В", "ОТ"))
        self.assertEqual(summarize(row)["absences"], {"ОТ": 9})
        self.store.set_day(row["id"], 2, {"code": "ОТ", "note": "Ручное исправление"})
        self.store.delete_absence(march, absence_id)
        row = self.store.get_sheet(march)["rows"][0]
        self.assertEqual((row["days"][1]["regular"], row["days"][2]["note"]), (480, "Ручное исправление"))
        self.assertEqual(self.store.get_sheet(self.sheet_id)["rows"][0]["days"][29]["note"], "Исходная смена")

    def test_sick_leave_protects_holidays_from_schedule_overwrite(self):
        data = {"code": "Б", "start_on": "2024-03-08", "end_on": "2024-03-10"}
        self.store.save_absence(self.sheet_id, self.row_id, data)
        march = self.store.create_sheet({"year": 2024, "month": 3}, copy_people_from=self.sheet_id)
        sheet = self.store.get_sheet(march)
        row = sheet["rows"][0]
        protected = self.store.scheduled_absences(march, 2024, 3)[row["person_id"]]
        self.assertEqual(set(protected), {8, 9, 10})
        profile = load_schedules(self.store)[0]
        plan = plan_schedule(sheet, profile, [row["id"]], 7, 11, overwrite=True,
                             protected={row["id"]: protected}, holidays=self.store.calendar_for(2024, 3))
        self.assertEqual(set(plan["changes"][row["id"]]), {7, 11})
        self.assertEqual(summarize(row)["absences"], {"Б": 3})

    def test_onboarding_is_atomic_and_norm_recalculates_next_month(self):
        profile = load_schedules(self.store)[0]
        pay = {"pay_mode": "salary", "rate": "72000", "norm_from_schedule": True}
        added = self.store.onboard_employee(self.sheet_id, {"name": "Новый оператор", "position": "Оператор"},
                                            profile=profile, start_day=15, pay_inputs=pay)
        source = self.store.get_sheet(self.sheet_id)
        row = next(row for row in source["rows"] if row["id"] == added)
        self.assertEqual(min(row["days"]), 15)
        self.assertEqual(self.store.schedule_profiles(source["id"])[added], profile)
        feb = self.store.load_payroll(added)["norm_hours"]
        self.assertEqual(feb, format_hours(schedule_minutes(2024, 2, profile, self.store.calendar_for(2024, 2))))
        month = self.store.rollover_sheet({"year": 2024, "month": 3}, source["id"], {}, copy_row_ids=[added])
        copied = self.store.get_sheet(month)["rows"][0]
        march = self.store.load_payroll(copied["id"])["norm_hours"]
        self.assertEqual(march, format_hours(schedule_minutes(2024, 3, profile, self.store.calendar_for(2024, 3))))
        self.assertTrue(self.store.load_payroll(copied["id"])["norm_from_schedule"])
        limit = len(self.store.list_people())
        with self.assertRaises(ValueError):
            self.store.onboard_employee(self.sheet_id, {"name": "Невалидный сотрудник"}, profile=profile, start_day=30)
        self.assertEqual(len(self.store.list_people()), limit)


class PayrollTests(unittest.TestCase):
    @staticmethod
    def calculate(days, inputs, month=1, year=2026):
        return calculate_payroll({"year": year, "month": month}, {"days": days},
                                 {"rate": "100", "injury_pct": "0.2"} | inputs)

    def test_hourly_work_and_included_rv_reconcile(self):
        result = self.calculate({1: {"regular": 360, "night": 120, "holiday": 120, "holiday_included": True}}, {})
        self.assertEqual(result["gross"], Decimal("1040"))
        self.assertEqual(result["tax"], Decimal("135"))
        self.assertEqual(result["insurance"], Decimal("312"))
        self.assertEqual(result["injury"], Decimal("2.08"))
        self.assertEqual(result["due"], Decimal("905"))
        self.assertEqual(result["employer_cost"], Decimal("1354.08"))
        self.assertEqual(result["hours"]["total"], 480)

    def test_ytd_brackets_are_incremental_and_region_is_separate(self):
        result = self.calculate({}, {"tax_ytd": "2350000", "regional_ytd": "4970000", "insurance_ytd": "2960000",
                                      "extras": [{"name": "Премия", "amount": "100000", "tax": "main"},
                                                 {"name": "РК", "amount": "40000", "tax": "regional", "insurance": False, "injury": False}]}, month=11)
        self.assertEqual(result["tax"], Decimal("19400"))
        self.assertEqual(result["insurance"], Decimal("17931"))
        self.assertEqual(result["main_base"], Decimal("100000"))
        self.assertEqual(result["regional_base"], Decimal("40000"))
        self.assertEqual(result["injury"], Decimal("200"))

    def test_official_2026_general_cap_example(self):
        result = self.calculate({}, {"extras": [{"name": "Начислено", "amount": "3500000"}]})
        self.assertEqual(result["insurance"], Decimal("972371"))
        self.assertEqual(result["tax"], Decimal("477000"))

    def test_sme_part_splits_at_both_thresholds(self):
        result = self.calculate({}, {"insurance_mode": "sme", "insurance_ytd": "2960000", "tax_ytd": "0",
                                      "extras": [{"name": "Начислено", "amount": "100000"}]}, month=11)
        self.assertEqual(result["insurance"], Decimal("17871.64"))

    def test_it_2027_at_and_across_annual_cap(self):
        days = {1: {"regular": 480}}
        inputs = {"insurance_mode": "it", "tax_ytd": "0"}
        for prior, expected in (("3310200", "120.00"), ("3310600", "90.40"), ("3311000", "60.80")):
            with self.subTest(prior=prior):
                result = self.calculate(days, inputs | {"insurance_ytd": prior}, month=12, year=2027)
                self.assertEqual(result["insurance"], Decimal(expected))

    def test_september_overtime_boundary_and_missing_totals(self):
        days = {1: {"overtime": 60}, 2: {"overtime": 120}}
        inputs = {"ot_ytd_hours": "119:30", "tax_ytd": "0", "insurance_ytd": "0"}
        self.assertEqual(self.calculate(days, inputs, month=9)["gross"], Decimal("575"))
        self.assertEqual(self.calculate(days, inputs, month=8)["gross"], Decimal("450"))
        self.assertIsNone(self.calculate(days, {}, month=9)["gross"])
        draft = self.calculate({1: {"regular": 480}}, {}, month=9)
        self.assertEqual(draft["gross"], Decimal("800"))
        self.assertIsNone(draft["due"])

    def test_tax_uses_payment_year_and_insurance_uses_accrual_year(self):
        result = self.calculate({1: {"regular": 480}}, {"tax_payment_date": "2027-01-10", "insurance_ytd": "2979000"}, month=12)
        self.assertEqual(result["insurance"], Decimal("120.80"))
        self.assertEqual(result["tax"], Decimal("104"))
        self.assertEqual(result["payment_date"], "2027-01-10")

    def test_cross_year_advance_requires_exact_tax_but_keeps_accrual_working(self):
        days = {1: {"regular": 480}}
        settings = {"tax_payment_date": "2027-01-10", "insurance_ytd": "2979000", "advance": "300"}
        automatic = self.calculate(days, settings, month=12)
        self.assertIsNone(automatic["tax"])
        self.assertEqual(automatic["insurance"], Decimal("120.80"))
        self.assertIn("Есть аванс", automatic["missing"][0])
        exact = self.calculate(days, settings | {"tax_mode": "fixed", "tax_fixed": "104"}, month=12)
        self.assertEqual(exact["due"], Decimal("396"))


class PayrollRegistryTests(unittest.TestCase):
    def setUp(self):
        self.sheet = {
            "year": 2026, "month": 1, "groups": [{"id": 11, "name": "Бригада А"}, {"id": 12, "name": "Бригада Б"}],
            "rows": [{"id": row, "name": f"Тестовый {row}", "group_id": group, "days": {3: {"regular": minutes}}}
                     for row, group, minutes in ((1, 11, 480), (2, 12, 451), (3, None, 420), (4, None, 350))],
        }
        self.inputs = {1: {"rate": "125.05", "withholding": "50,25", "withholding_basis": "Исполнительный документ",
                           "advance": "300", "injury_pct": "0,2"},
                       2: {"rate": "100", "advance": "50"}, 3: {}, 4: {"rate": "Ошибка"}}

    def test_every_amount_reconciles_with_payslips_and_group_totals(self):
        register = build_payroll_registry(self.sheet, self.inputs.get)
        self.assertEqual((register["total_count"], register["ready_count"], register["missing_count"]), (4, 2, 2))
        self.assertEqual([row["status"] for row in register["rows"]], ["ready", "ready", "missing", "error"])
        expected = {"gross": "1752.07", "tax": "228", "withholding": "50.25", "deductions": "278.25",
                    "take_home": "1473.82", "advance": "350", "due": "1123.82"}
        group_totals = [build_payroll_registry(self.sheet, self.inputs.get, "group", group)["totals"] for group in (11, 12)]
        slips = [require_pay_slip(row["result"]) for row in register["rows"] if row["status"] == "ready"]
        for key, amount in expected.items():
            self.assertEqual(register["totals"][key], Decimal(amount))
            self.assertEqual(sum(total[key] for total in group_totals), Decimal(amount))
            self.assertEqual(sum(slip[key] for slip in slips), Decimal(amount))
        self.assertEqual(register["totals"]["worked_minutes"], 931)
        self.assertEqual(register["totals"]["insurance"], Decimal("525.62"))
        self.assertIsNone(register["totals"]["injury"])
        self.assertIsNone(register["totals"]["employer_cost"])
        self.assertIsNone(build_payroll_registry(self.sheet, self.inputs.get, "ungrouped")["totals"]["gross"])

    def test_slip_requires_basis_and_rejects_mismatched_result(self):
        self.inputs[1].pop("withholding_basis")
        result = build_payroll_registry(self.sheet, self.inputs.get)["rows"][0]["result"]
        with self.assertRaisesRegex(ValueError, "основание"):
            require_pay_slip(result)
        with self.assertRaisesRegex(ValueError, "не сходятся"):
            require_pay_slip(result | {"withholding_basis": "Заявление", "due": Decimal("0")})

    def test_completed_zero_salary_is_distinct_from_unknown(self):
        self.inputs[3] = {"rate": "0"}
        register = build_payroll_registry(self.sheet, self.inputs.get, "ungrouped")
        self.assertEqual(register["ready_count"], 1)
        self.assertEqual(register["totals"]["due"], Decimal("0"))

    def test_overpayment_does_not_reduce_other_workers_payment(self):
        self.inputs[1]["advance"] = "900"
        totals = build_payroll_registry(self.sheet, self.inputs.get)["totals"]
        self.assertEqual(totals["payable"], Decimal("603.67"))
        self.assertEqual(totals["overpaid"], Decimal("79.85"))
        self.assertEqual(totals["due"], totals["payable"] - totals["overpaid"])


if __name__ == "__main__":
    unittest.main()
