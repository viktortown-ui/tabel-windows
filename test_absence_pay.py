from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from fractions import Fraction
import unittest

from absence_pay import basis_months, basis_years, calculate_absence_pay


D = Decimal


def kopecks(value):
    return value.quantize(D(".01"), rounding=ROUND_HALF_UP)


class AbsencePayTests(unittest.TestCase):
    def setUp(self):
        self.leave = {"code": "ОТ", "start_on": "2024-03-07", "end_on": "2024-03-11"}
        self.months = {key: {"amount": "58 600,00", "excluded_days": 0} for key in basis_months(self.leave["start_on"])}
        self.sick = {"code": "Б", "start_on": "2026-12-30", "end_on": "2027-01-04"}

    def test_reference_periods_follow_start_of_absence(self):
        self.assertEqual(basis_months("2024-03-07"), tuple((2023, month) for month in range(3, 13)) +
                         ((2024, 1), (2024, 2)))
        self.assertEqual(basis_months(date(2026, 1, 2)), tuple((2025, month) for month in range(1, 13)))
        self.assertEqual(basis_years("2024-02-29"), (2022, 2023))
        self.assertEqual(basis_years("2026-12-30"), (2024, 2025))

    def test_annual_leave_excludes_holidays_and_counts_weekends(self):
        result = calculate_absence_pay(self.leave, vacation_months=self.months)
        self.assertEqual((result["average"], result["paid_days"], result["employer"], result["fund"]),
                         (D("2000.00"), 4, D("8000.00"), D("0.00")))
        changed = calculate_absence_pay(self.leave, vacation_months=self.months, holidays={date(2024, 3, 11)})
        self.assertEqual((changed["paid_days"], changed["total"]), (3, D("6000")))
        holiday_only = dict(self.leave, start_on="2024-03-08", end_on="2024-03-08")
        self.assertEqual(calculate_absence_pay(holiday_only)["paid_days"], 0)

    def test_vacation_prorates_leap_february_and_recognizes_fully_excluded_month(self):
        self.months[2024, 2] = {"amount": "23 100,75", "excluded_days": 15}
        self.months[2023, 5] = {"amount": "0", "excluded_days": 31}
        result = calculate_absence_pay(self.leave, vacation_months=self.months)
        expected = Fraction("609100.75") / (Fraction("29.3") * 10 + Fraction("29.3") * 14 / 29)
        numeric = D(expected.numerator) / expected.denominator
        self.assertEqual(result["employer"], kopecks(numeric * 4))
        self.assertEqual(result["average"], kopecks(numeric))

    def test_vacation_full_period_minimum_in_verified_year(self):
        record = dict(self.leave, start_on="2026-03-01", end_on="2026-03-03")
        months = {month: {"amount": "25 000", "excluded_days": 0} for month in basis_months(record["start_on"])}
        result = calculate_absence_pay(record, vacation_months=months)
        self.assertEqual(result["employer"], kopecks(D(27_093) / D("29.3") * 3))

    def test_sick_separates_the_two_payers_even_across_new_year(self):
        result = calculate_absence_pay(self.sick, sick_years={2024: "730000", 2025: "730000"}, service_months=96)
        december, january = result["by_month"][(2026, 12)], result["by_month"][(2027, 1)]
        self.assertEqual(december, {"employer": D("4000"), "fund": D("0"), "paid_days": 2})
        self.assertEqual(january, {"employer": D("2000"), "fund": D("6000"), "paid_days": 4})
        self.assertEqual((result["paid_days"], result["average"], result["total"]), (6, D("2000"), D("12000")))

    def test_sickness_yearly_caps_and_insurance_service_thresholds(self):
        record = dict(self.sick, start_on="2026-02-01", end_on="2026-02-06")
        amounts = {2024: "10 000 000", 2025: "1 000 000"}
        average = D(3_225_000) / 730
        for months, fraction in ((59, D(".6")), (60, D(".8")), (95, D(".8")), (96, D("1"))):
            with self.subTest(months=months):
                result = calculate_absence_pay(record, sick_years=amounts, service_months=months)
                self.assertEqual(result["average"], kopecks(average))
                self.assertEqual(result["employer"], kopecks(average * fraction * 3))
                self.assertEqual(result["fund"], result["employer"])

    def test_sick_min_monthly_floor_and_fraction_with_leap_year(self):
        record = {"code": "Б", "start_on": "2024-02-29", "end_on": "2024-03-04"}
        result = calculate_absence_pay(record, sick_years={2022: 0, 2023: 0}, service_months=36,
                                       part_time="0,5", regional_factor="1,15")
        minimum = D(19242) * D(".5") * D("1.15")
        self.assertEqual(result["employer"], kopecks(minimum / 29 + minimum / 31 * 2))
        self.assertEqual(result["fund"], kopecks(minimum / 31 * 2))
        self.assertEqual(result["total"], sum(month["employer"] + month["fund"] for month in result["by_month"].values()))

    def test_sick_short_service_caps_at_monthly_minimum(self):
        record = {"code": "Б", "start_on": "2024-02-28", "end_on": "2024-03-01"}
        result = calculate_absence_pay(record, sick_years={2022: 700_000, 2023: 900_000}, service_months=5)
        self.assertEqual(result["employer"], kopecks(D(19242) / 29 * 2 + D(19242) / 31))

    def test_2027_sick_uses_the_2025_and_2026_caps_and_confirmed_minimum(self):
        record = dict(self.sick, start_on="2027-02-26", end_on="2027-03-04")
        high = calculate_absence_pay(record, sick_years={2025: 9_000_000, 2026: 9_000_000},
                                     service_months=96, confirmed_minimum_2027="30000")
        average = D(2_759_000 + 2_979_000) / 730
        self.assertEqual(high["average"], D("7860.27"))
        self.assertEqual((high["employer"], high["fund"]), (kopecks(average * 3), kopecks(average * 4)))
        self.assertEqual(high["paid_days"], 7)

        low = calculate_absence_pay(record, sick_years={2025: 0, 2026: 0}, service_months=36,
                                    part_time="0,5", regional_factor="1,15", confirmed_minimum_2027="30 000")
        monthly = D(30_000) * D(".5") * D("1.15")
        self.assertEqual(low["employer"], kopecks(monthly / 28 * 3))
        self.assertEqual(low["fund"], kopecks(monthly / 31 * 4))
        with self.assertRaisesRegex(ValueError, "МРОТ"):
            calculate_absence_pay(record, sick_years={2025: 0, 2026: 0}, service_months=36,
                                  confirmed_minimum_2027="0")

    def test_sick_begun_in_2026_uses_2027_minimum_for_short_service_cap_in_january(self):
        amounts = {2024: 2_000_000, 2025: 2_000_000}
        result = calculate_absence_pay(self.sick, sick_years=amounts, service_months=5, confirmed_minimum_2027="30000")
        self.assertEqual(result["employer"], kopecks((D(27_093) * 2 + D(30_000)) / 31))
        self.assertEqual(result["fund"], kopecks(D(30_000) * 3 / 31))

    def test_missing_unverified_and_out_of_range_inputs_are_not_treated_as_zero(self):
        self.months.pop((2024, 2))
        with self.assertRaisesRegex(ValueError, r"02\.2024"):
            calculate_absence_pay(self.leave, vacation_months=self.months)
        with self.assertRaisesRegex(ValueError, "2025"):
            calculate_absence_pay(self.sick, sick_years={2024: 0}, service_months=96)
        with self.assertRaisesRegex(ValueError, "стаж"):
            calculate_absence_pay(self.sick, sick_years={2024: 0, 2025: 0})
        with self.assertRaisesRegex(ValueError, "2027.*МРОТ"):
            calculate_absence_pay(dict(self.sick, start_on="2027-01-01"),
                                  sick_years={2025: 900_000, 2026: 1000_000}, service_months=96)
        with self.assertRaisesRegex(ValueError, "Доля"):
            calculate_absence_pay(self.sick, sick_years={2024: 0, 2025: 0}, service_months=96, part_time="0")


if __name__ == "__main__":
    unittest.main()
