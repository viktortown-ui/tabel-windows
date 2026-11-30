from copy import deepcopy
from datetime import date
import unittest

from rollover import build_rollover


class RolloverTests(unittest.TestCase):
    def source(self, *entries):
        return {"year": 2024, "month": 2, "rows": [dict(id=i, name=f"Сотрудник {i}", days=days)
                   for i, days in enumerate(entries, start=1)]}

    def test_weekdays_ignore_absences_and_honor_target_calendar(self):
        days = {d: {"regular": 480} for d in range(1, 30) if date(2024, 2, d).weekday() < 5}
        days[14] = {"code": "ОТ"}
        days[23] = {"code": "В"}
        days[10] = {"overtime": 60}
        days[27] = {"regular": 480, "overtime": 90, "holiday": 180, "holiday_included": True}
        source = self.source(days)
        source["holidays"] = {23: {"kind": "holiday"}}
        original = deepcopy(source)
        result = build_rollover(source, 2024, 3, calendar={8: "holiday", 9: {"kind": "working"}})
        normal = result["changes"][1]
        self.assertEqual(len(normal), 31)
        self.assertEqual(result["rows"][0]["label"], "5/2")
        self.assertEqual(normal[8]["code"], "В")
        self.assertEqual(normal[9]["regular"], 480)
        self.assertEqual(normal[11]["regular"], 480)
        self.assertTrue(all(not day["overtime"] and not day["holiday"] and day["code"] in ("", "В")
                            for day in normal.values()))
        self.assertEqual(source, original)

    def test_cyclic_shift_keeps_absolute_phase_across_leap_day(self):
        starts = date(2024, 1, 28)
        phases = ({"regular": 675}, {"regular": 225, "night": 450}, {}, {})
        days = {}
        for d in range(1, 30):
            shift = phases[(date(2024, 2, d) - starts).days % len(phases)]
            if shift:
                days[d] = dict(shift)
        days[5] = {"code": "Б"}
        result = build_rollover(self.source(days), 2024, 3, calendar={8: "holiday"})
        self.assertEqual(result["rows"][0]["label"], "2/2")
        for d, found in result["changes"][1].items():
            shift = phases[(date(2024, 3, d) - starts).days % len(phases)]
            self.assertEqual(found["regular"], shift.get("regular", 0))
            self.assertEqual(found["night"], shift.get("night", 0))
            self.assertEqual(found["code"], "" if shift else "В")

    def test_confirmed_pattern_can_plan_from_sparse_source(self):
        source = self.source({1: {"code": "Б"}}, {2: {"regular": 540}})
        known = {"id": "test", "name": "Подтверждённый цикл", "kind": "cycle", "anchor": "2024-02-28",
                 "steps": [{"regular": 720}, {"code": "В"}, {"code": "В"}]}
        result = build_rollover(source, 2024, 3, row_ids={2}, known={2: known})
        self.assertEqual([row["row_id"] for row in result["rows"]], [2])
        self.assertEqual(result["changes"][2][1]["code"], "В")
        self.assertEqual(result["changes"][2][2]["regular"], 720)
        self.assertEqual(result["profiles"][2]["anchor"], "2024-02-28")

    def test_missing_tail_and_sparse_data_are_left_unresolved(self):
        partial = {d: {"regular": 480} for d in range(1, 22) if date(2024, 2, d).weekday() < 5}
        result = build_rollover(self.source(partial, {2: {"regular": 675}}), 2024, 3)
        self.assertEqual([entry["status"] for entry in result["rows"]], ["unresolved", "unresolved"])
        self.assertEqual(result["changes"], {})
        self.assertEqual(result["suggested_changes"], {})

    def test_a_reviewable_rotation_is_not_available_for_default_apply(self):
        symbols = {"a": (675, 0), "b": (90, 120), "c": (150, 315), "d": (240, 435)}
        marks = "bc...aabdc...aabdc..aabdc...."
        days = {d: {"regular": symbols[mark][0], "night": symbols[mark][1]}
                for d, mark in enumerate(marks, 1) if mark in symbols}
        result = build_rollover(self.source(days), 2024, 3)
        self.assertEqual(result["rows"][0]["status"], "review")
        self.assertEqual(result["changes"], {})
        self.assertEqual(result["profiles"], {})
        self.assertEqual(len(result["suggested_changes"][1]), 31)
        self.assertEqual(len(result["suggested_profiles"][1]["steps"]), 8)

    def test_same_or_earlier_period_has_no_next_month_rollover(self):
        with self.assertRaisesRegex(ValueError, "после исходного табеля"):
            build_rollover(self.source({}), 2024, 2)


if __name__ == "__main__":
    unittest.main()
