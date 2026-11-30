from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from openpyxl import load_workbook

from payroll import calculate_payroll
from payroll_excel import export_payroll_xlsx
from payroll_registry import build_payroll_registry, payroll_status, require_pay_slip


class PayrollBenefitIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.person = {"id": 1, "name": "Учебный сотрудник", "days": {2: {"regular": 480}, 3: {"code": "Б"}}}
        self.sheet = {"year": 2026, "month": 1, "rows": [self.person]}
        self.inputs = {
            "rate": "100", "tax_mode": "flat", "tax_pct": "13",
            "insurance_mode": "flat", "insurance_pct": "30", "injury_pct": "0,2",
            "benefit_extras": [
                {"name": "Отпускные", "amount": "1000"},
                {"name": "Больничный за счёт работодателя", "amount": "300", "insurance": False, "injury": False},
            ],
            "benefit_sfr": [{"name": "Пособие по больничному", "amount": "900"}],
        }

    def test_employer_benefits_enter_payroll_and_sfr_stays_informational(self):
        result = calculate_payroll(self.sheet, self.person, self.inputs)
        expected = {"gross": "2100", "tax": "273", "insurance_base": "1800", "injury_base": "1800",
                    "insurance": "540", "injury": "3.60", "due": "1827", "employer_cost": "2643.60"}
        self.assertEqual({key: result[key] for key in expected}, {key: Decimal(value) for key, value in expected.items()})
        self.assertEqual(result["benefit_employer"], [("Отпускные", Decimal("1000")),
                                                      ("Больничный за счёт работодателя", Decimal("300"))])
        self.assertEqual(result["benefit_sfr"], [("Пособие по больничному", Decimal("900"))])
        self.assertIs(require_pay_slip(result), result)

    def test_missing_benefit_prevents_complete_payment_and_registry_totals(self):
        message = "Укажите подтверждённый заработок за 2024 год."
        edit = self.inputs | {"benefit_missing": [message]}
        register = build_payroll_registry(self.sheet, lambda _identifier: edit)
        self.assertEqual(register["ready_count"], 0)
        self.assertIsNone(register["totals"]["due"])
        entry = register["rows"][0]
        self.assertEqual(entry["issues"], [message])
        self.assertIn(("Отпускные", Decimal("1000")), entry["result"]["lines"])
        with self.assertRaisesRegex(ValueError, message):
            require_pay_slip(entry["result"])

    def test_only_known_benefits_can_be_paid_without_wage_rate(self):
        person = self.person | {"days": {3: {"code": "Б"}}}
        result = calculate_payroll(self.sheet, person, self.inputs | {"rate": ""})
        self.assertIsNone(result["hourly_rate"])
        self.assertEqual(payroll_status(result), "ready")
        self.assertEqual(result["due"], Decimal("1131.00"))

    def test_xlsx_reports_employer_and_sfr_separately(self):
        register = build_payroll_registry(self.sheet, lambda _identifier: self.inputs)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "Контроль.xlsx"
            export_payroll_xlsx(self.sheet, register, path)
            workbook = load_workbook(path, data_only=True)
            try:
                tab = workbook["Отпуска и больничные"]
                self.assertEqual([(tab.cell(row, 6).value, tab.cell(row, 7).value) for row in range(8, 11)],
                                 [(1000, None), (300, None), (None, 900)])
                self.assertEqual(workbook["Ведомость"]["L9"].value, 1827)
            finally:
                workbook.close()


if __name__ == "__main__":
    unittest.main()
