from contextlib import closing
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from schedules import normalize_schedule
from storage import Store


class CurrentMonthConditionsTests(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.path = Path(workspace.name) / "archive.sqlite3"
        self.store = Store(self.path)
        self.addCleanup(self.store.close)
        self.scope = {"organization": "Учебная организация", "department": "Сменный участок"}
        self.march = self.store.create_sheet(dict(self.scope, year=2024, month=3))
        self.people = [self.store.save_person({"name": f"Сотрудник {number}", "position": "Техник", "rate": "0,5"})
                       for number in range(1, 4)]
        self.first, self.second, self.other = [self.store.add_person(self.march, person) for person in self.people]
        self.cycle = normalize_schedule({"id": "cycle", "name": "Два через два", "kind": "cycle",
                                         "anchor": "2024-02-29",
                                         "steps": [{"regular": 600, "night": 120}] * 2 + [{"code": "В"}] * 2})
        self.pay = {"pay_mode": "salary", "rate": "64000", "norm_from_schedule": True}

    def rows(self):
        return {row["id"]: row for row in self.store.get_sheet(self.march)["rows"]}

    def test_direct_group_assignment_preserves_facts_and_payroll(self):
        group = self.store.save_group(self.march, "Бригада")
        self.store.assign_group(self.march, [self.first], group)
        self.store.set_days(self.first, {
            1: {"note": "Ручная заметка"},
            2: {"code": "0"},
            3: {"regular": 415, "night": 65, "overtime": 90, "note": "Фактическая смена"},
        })
        self.store.save_absence(self.march, self.first, {
            "code": "Б", "start_on": "2024-03-05", "end_on": "2024-03-06", "note": "Больничный",
        })
        self.store.set_day(self.other, 1, {"regular": 320, "note": "Самостоятельный график"})
        self.store.save_payroll(self.other, {"pay_mode": "hourly", "rate": "510"})
        extra = {"pay_mode": "hourly", "rate": "400", "advance": "1100", "withholding": "50",
                 "extras": [{"name": "Мартовское начисление", "amount": "400,50", "tax": "none"}]}
        self.store.save_payroll(self.first, extra)
        before = deepcopy(self.rows())
        second_cycle = dict(self.cycle, anchor="2024-03-02")
        assignments = {
            self.first: {"profile": self.cycle, "position": "Сменный мастер", "pay": self.pay},
            self.second: {"profile": second_cycle, "position": "Сменный мастер", "pay": self.pay},
        }

        preview = self.store.preview_month_conditions(self.march, assignments)
        self.assertEqual((preview["employees"], preview["added"], preview["protected"], preview["absences"]),
                         (2, 57, 5, 0))
        self.assertEqual(self.rows(), before)
        self.assertEqual(self.store.load_payroll(self.first), extra)
        self.assertEqual(self.store.schedule_profiles(self.march), {})
        self.assertEqual(self.store.apply_month_conditions(self.march, assignments), preview)

        rows = self.rows()
        first, second = rows[self.first], rows[self.second]
        self.assertEqual({day: first["days"][day] for day in before[self.first]["days"]}, before[self.first]["days"])
        self.assertEqual((first["days"][4]["regular"], first["days"][7]["code"], first["days"][8]["night"]),
                         (600, "В", 120))
        self.assertEqual((second["days"][4]["code"], second["days"][6]["regular"]), ("В", 600))
        self.assertEqual((first["position"], first["rate"], first["group_id"]), ("Сменный мастер", "0,5", group))
        self.assertEqual(self.store.load_payroll(self.first), extra | self.pay | {"norm_hours": "180"})
        self.assertEqual(self.store.load_payroll(self.second), self.pay | {"norm_hours": "192"})
        self.assertEqual(self.store.schedule_profiles(self.march), {self.first: self.cycle, self.second: second_cycle})
        self.assertEqual(rows[self.other], before[self.other])
        self.assertEqual(self.store.load_payroll(self.other), {"pay_mode": "hourly", "rate": "510"})
        self.assertEqual({item["position"] for item in self.store.list_people()}, {"Техник"})
        self.assertIsNone(self.store.rollover_source(self.march))
        self.assertEqual(self.store.apply_month_conditions(self.march, assignments)["added"], 0)
        self.assertEqual(self.rows(), rows)

    def test_apply_rechecks_days_saved_after_preview(self):
        assignments = {self.first: {"profile": self.cycle}}
        self.assertEqual(self.store.preview_month_conditions(self.march, assignments)["added"], 31)
        with closing(Store(self.path)) as another:
            another.set_day(self.first, 4, {"regular": 333, "overtime": 37, "note": "После предпросмотра"})
        existing = self.rows()[self.first]["days"][4]
        result = self.store.apply_month_conditions(self.march, assignments)
        self.assertEqual((result["added"], result["protected"]), (30, 1))
        self.assertEqual(self.rows()[self.first]["days"][4], existing)

    def test_pay_only_can_use_saved_profile(self):
        self.store.set_many_days({}, profiles={self.first: self.cycle})
        self.store.set_day(self.first, 1, {"code": "0"})
        previous_days = self.rows()[self.first]["days"]
        result = self.store.apply_month_conditions(self.march, {self.first: {"pay": self.pay}})
        self.assertEqual((result["employees"], result["added"], result["protected"]), (1, 0, 1))
        self.assertEqual(self.store.load_payroll(self.first), self.pay | {"norm_hours": "180"})
        self.assertEqual(self.rows()[self.first]["days"], previous_days)

    def test_cleared_linked_absence_stays_empty_and_other_snapshot_survives(self):
        self.store.set_day(self.first, 5, {"regular": 365, "note": "Смена перед больничным"})
        original = self.rows()[self.first]["days"][5]
        absence = self.store.save_absence(self.march, self.first, {
            "code": "Б", "start_on": "2024-03-04", "end_on": "2024-03-05",
        }, overwrite=True)
        self.store.set_day(self.first, 4, {})
        assignments = {self.first: {"profile": self.cycle}}
        preview = self.store.preview_month_conditions(self.march, assignments)
        self.assertEqual((preview["added"], preview["protected"], preview["absences"]), (29, 2, 0))
        self.assertEqual(self.store.apply_month_conditions(self.march, assignments), preview)
        days = self.rows()[self.first]["days"]
        self.assertNotIn(4, days)
        self.assertEqual(days[5]["code"], "Б")
        self.store.delete_absence(self.march, absence)
        days = self.rows()[self.first]["days"]
        self.assertNotIn(4, days)
        self.assertEqual(days[5], original)

    def test_unapplied_registered_absence_overrides_new_schedule(self):
        absence = self.store.save_absence(self.march, self.first, {
            "code": "Б", "start_on": "2024-03-04", "end_on": "2024-03-05",
        })
        # Simulate a period already in the archive that has yet to be placed on this tab.
        with self.store.db:
            self.store.db.execute("DELETE FROM absence_marks WHERE absence_id=?", (absence,))
        self.store.set_days(self.first, {4: {}, 5: {}})
        self.store.set_day(self.first, 4, {"code": "0"})
        assignments = {self.first: {"profile": self.cycle}}
        preview = self.store.preview_month_conditions(self.march, assignments)
        self.assertEqual((preview["added"], preview["protected"], preview["absences"]), (30, 1, 1))
        self.assertEqual(self.store.apply_month_conditions(self.march, assignments), preview)
        self.assertEqual(self.rows()[self.first]["days"][4]["code"], "0")
        self.assertEqual(self.rows()[self.first]["days"][5]["code"], "Б")
        self.store.delete_absence(self.march, absence)
        self.assertEqual(self.rows()[self.first]["days"][5]["regular"], 600)

    def test_rejects_foreign_row_and_rolls_back_invalid_pay(self):
        april = self.store.create_sheet(dict(self.scope, year=2024, month=4))
        foreign = self.store.add_person(april, self.people[0])
        current = deepcopy(self.rows())
        self.store.save_payroll(self.first, {"pay_mode": "hourly", "rate": "410"})
        valid = {"profile": self.cycle, "position": "Мастер", "pay": self.pay}
        for second_id, second in ((foreign, valid), (self.second, {"pay": self.pay})):
            with self.subTest(second_id=second_id), self.assertRaises(ValueError):
                self.store.apply_month_conditions(self.march, {self.first: valid, second_id: second})
            self.assertEqual(self.rows(), current)
            self.assertEqual(self.store.load_payroll(self.first), {"pay_mode": "hourly", "rate": "410"})
            self.assertEqual(self.store.schedule_profiles(self.march), {})
        self.assertEqual(self.store.get_sheet(april)["rows"][0]["days"], {})


if __name__ == "__main__":
    unittest.main()
