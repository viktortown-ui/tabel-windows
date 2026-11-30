from datetime import date
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from openpyxl import Workbook, load_workbook

from benefit_history_import import (export_benefit_history_template, inspect_benefit_history,
                                    normalize_benefit_mapping, parse_benefit_history,
                                    resolve_benefit_mapping, stable_benefit_mapping)


class BenefitHistoryExcelTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.folder = Path(work.name)

    def _xlsx(self, *rows):
        path = self.folder / "История.xlsx"
        workbook = Workbook()
        workbook.active.title = "Начисления"
        for row in rows:
            workbook.active.append(row)
        workbook.save(path)
        return path

    def test_generated_template_reads_both_layouts_and_preserves_identifier_types(self):
        path = self.folder / "Шаблон.xlsx"
        export_benefit_history_template(path)
        with open(path, "rb") as source:
            workbook = load_workbook(source)
            self.assertEqual(workbook.sheetnames, ["По месяцам", "По годам", "Как заполнить"])
            self.assertEqual(workbook["По месяцам"].column_dimensions["B"].number_format, "@")
            workbook["По месяцам"].append(["Работник Первый", "00017", 2024, 2, 45000.25, 0, 46500, "Организация А"])
            workbook["По годам"].append([None, 17, 2025, 600000, None])
            workbook.save(path)
            workbook.close()
        parsed = parse_benefit_history(path)
        self.assertEqual(parsed.issues, ())
        self.assertEqual(parsed.digest, sha256(path.read_bytes()).hexdigest())
        first, second = parsed.records
        self.assertEqual((first.sheet, first.row, first.name, first.number, first.number_numeric),
                         ("По месяцам", 2, "Работник Первый", "00017", False))
        self.assertEqual((first.year, first.month, first.vacation_amount, first.excluded_days, first.sick_amount, first.organization),
                         (2024, 2, "45000.25", 0, "46500.00", "Организация А"))
        self.assertEqual((second.name, second.number, second.number_numeric, second.year, second.month, second.sick_amount),
                         ("", "17", True, 2025, 0, "600000.00"))

    def test_common_aliases_and_explicit_period_values(self):
        parsed = parse_benefit_history(self._xlsx(
            ["Справка о заработке"],
            ["Ф.И.О. сотрудника", "Таб. №", "Расчётный период", "База отпускных", "Исключено дней", "База ВНиМ"],
            ["Первый Работник", "001", date(2024, 2, 29), "52\u202f300,50 руб.", 0, None],
            ["Первый Работник", "001", "марта 2024", 4000, 13, "7 000"],
            ["Первый Работник", "001", "2024/04", 0, 30, None],
            ["Первый Работник", "001", "15.05.2024", None, None, 1500],
            ["Первый Работник", "001", "2025 г.", None, None, 0],
            ["Итого по сотрудникам", None, None, 56300.5, None, 8500],
        ))
        self.assertEqual(parsed.issues, ())
        self.assertEqual([(row.year, row.month) for row in parsed.records],
                         [(2024, 2), (2024, 3), (2024, 4), (2024, 5), (2025, 0)])
        self.assertEqual(parsed.records[0].vacation_amount, "52300.50")
        self.assertEqual(parsed.records[1].sick_amount, "7000.00")
        self.assertIsNone(parsed.records[2].sick_amount)
        self.assertEqual(parsed.records[-1].sick_amount, "0.00")

    def test_missing_month_on_monthly_sheet_is_not_annual_sick_income(self):
        parsed = parse_benefit_history(self._xlsx(
            ["ФИО", "Год", "Месяц", "Заработок для больничных"],
            ["Первый Работник", 2024, None, 10000],
        ))
        self.assertEqual(parsed.records, ())
        self.assertEqual((parsed.issues[0].sheet, parsed.issues[0].row), ("Начисления", 2))
        self.assertIn("Заполните месяц", parsed.issues[0].message)

    def test_valid_sick_amount_survives_missing_or_wrong_vacation_days(self):
        parsed = parse_benefit_history(self._xlsx(
            ["ФИО", "Период", "База отпускных", "Исключено дней", "Заработок для больничных"],
            ["Первый Работник", "2024-02", 18000, None, 20000],
            ["Первый Работник", "2024-03", 100, 31, 120],
            ["Первый Работник", "2024-04", None, 5, 200],
            ["Первый Работник", "2024-05", None, None, None],
        ))
        self.assertEqual([row.sick_amount for row in parsed.records], ["20000.00", "120.00", "200.00"])
        self.assertTrue(all(row.vacation_amount is None and row.excluded_days is None for row in parsed.records))
        self.assertEqual([issue.row for issue in parsed.issues], [2, 3, 4, 5])

    def test_gross_columns_and_duplicate_amount_headings_are_never_guessed(self):
        parsed = parse_benefit_history(self._xlsx(
            ["ФИО", "Год", "Начислено", "Больничные", "Отпускные", "НДФЛ", "К выплате"],
            ["Первый Работник", 2024, 50000, 1020, 2020, 1000, 49000],
        ))
        self.assertEqual(parsed.records, ())
        self.assertIn("колонкой заработка", parsed.issues[0].message)
        parsed = parse_benefit_history(self._xlsx(
            ["ФИО", "Год", "Заработок для больничных", "База больничного"],
            ["Первый Работник", 2024, 103000, 104000],
        ))
        self.assertEqual(parsed.records, ())
        self.assertEqual(parsed.issues[0].row, 1)
        self.assertIn("Повторяются колонки", parsed.issues[0].message)

    def test_formula_requires_cached_value_and_cache_is_read_without_execution(self):
        path = self._xlsx(
            ["ФИО", "Год", "Заработок для больничных"],
            ["Первый Работник", 2024, "=1000+250"],
        )
        parsed = parse_benefit_history(path)
        self.assertEqual(parsed.records, ())
        self.assertIn("ячейка C2", parsed.issues[0].message)
        cached = self.folder / "после пересчёта.xlsx"
        with ZipFile(path) as original, ZipFile(cached, "w") as output:
            for member in original.namelist():
                part = original.read(member)
                if member == "xl/worksheets/sheet1.xml":
                    part = part.replace(b"<f>1000+250</f><v></v>", b"<f>1000+250</f><v>1250</v>")
                output.writestr(member, part)
        self.assertEqual(parse_benefit_history(cached).records[0].sick_amount, "1250.00")

    def test_csv_uses_text_identifier_and_rejects_conflicting_period(self):
        path = self.folder / "Начисления.csv"
        path.write_text("Работник;Таб. №;Год;Месяц;Период;Заработок для больничных\n"
                        "Первый Работник;002;2024;3;04.2024;1000\n"
                        "Второй Работник;0003;2024;6;06.2024;1 250,10\n", encoding="utf-8-sig")
        parsed = parse_benefit_history(path)
        self.assertEqual(len(parsed.records), 1)
        self.assertEqual((parsed.records[0].number, parsed.records[0].number_numeric, parsed.records[0].sick_amount),
                         ("0003", False, "1250.10"))
        self.assertIn("расходятся", parsed.issues[0].message)

    def test_custom_mapping_remembers_header_names_and_safely_relocates(self):
        original = self._xlsx(
            ["Свод по начислениям из 1С"],
            [None],
            ["Работник в штате", "Расчёт", "Учитываемая сумма"],
            ["Первый Работник", "февраль 2024", 12500],
        )
        source = inspect_benefit_history(original)
        indexed = {"sheet": "Начисления", "header_row": 3,
                   "columns": {"name": 1, "period": 2, "sick_amount": 3}}
        mapping = stable_benefit_mapping(source.tables[0], 3, indexed["columns"])
        self.assertEqual(normalize_benefit_mapping(mapping, persistent=True)["columns"],
                         {"name": "Работник в штате", "period": "Расчёт", "sick_amount": "Учитываемая сумма"})
        self.assertEqual(parse_benefit_history(original, indexed, source=source).records[0].sick_amount, "12500.00")

        moved = self.folder / "Новый экспорт 1С.xlsx"
        wb = Workbook()
        wb.active.title = "Январь  2025"
        wb.active.append(["Название отчёта"])
        wb.active.append(["Учитываемая сумма", "Работник в штате", "Расчёт"])
        wb.active.append([15000, "Первый Работник", date(2025, 1, 31)])
        wb.save(moved)
        table, header, columns = resolve_benefit_mapping(inspect_benefit_history(moved), mapping)
        self.assertEqual((table.title, header, columns),
                         ("Январь  2025", 2, {"name": 2, "period": 3, "sick_amount": 1}))
        parsed = parse_benefit_history(moved, mapping)
        self.assertFalse(parsed.issues)
        self.assertEqual((parsed.records[0].year, parsed.records[0].month, parsed.records[0].sick_amount), (2025, 1, "15000.00"))
        table_from_ui = stable_benefit_mapping(table, header, columns)
        self.assertEqual(table_from_ui["sheet"], "Январь  2025")
        self.assertEqual(parse_benefit_history(moved, table_from_ui).records[0], parsed.records[0])

    def test_ambiguous_headers_stop_profile_before_later_pagination_header(self):
        path = self._xlsx(
            ["Сотрудник", "Период", "Начислено", "Начислено"],
            ["Первый Работник", "03.2024", 200, 500],
            ["Сотрудник", "Период", "Начислено"],
            ["Второй Работник", "03.2024", 80],
        )
        stable = {"sheet": "Начисления", "header_row": 1,
                  "columns": {"name": "Сотрудник", "period": "Период", "sick_amount": "Начислено"}}
        with self.assertRaisesRegex(ValueError, "повторяется"):
            parse_benefit_history(path, stable)
        with self.assertRaisesRegex(ValueError, "повторяется"):
            stable_benefit_mapping(inspect_benefit_history(path).tables[0], 1,
                                   {"name": 1, "period": 2, "sick_amount": 4})
        transient = {"sheet": "Начисления", "header_row": 1,
                     "columns": {"name": 1, "period": 2, "sick_amount": 4}}
        self.assertEqual(parse_benefit_history(path, transient).records[0].sick_amount, "500.00")
        renamed = dict(stable, columns={**stable["columns"], "sick_amount": "Новый заголовок"})
        with self.assertRaisesRegex(ValueError, "однозначно"):
            parse_benefit_history(path, renamed)

    def test_custom_full_months_are_opt_in_and_never_replace_explicit_days_column(self):
        path = self._xlsx(
            ["Работник", "Месяц и год", "Учтённый доход", "Дни исключения"],
            ["Первый Работник", "Январь 2025", 25000, None],
        )
        mapped = {"sheet": "Начисления", "header_row": 1,
                  "columns": {"name": 1, "period": 2, "vacation_amount": 3}}
        with self.assertRaisesRegex(ValueError, "отработаны полностью"):
            parse_benefit_history(path, mapped)
        checked = dict(mapped, vacation_full_months=True)
        one = parse_benefit_history(path, checked)
        self.assertFalse(one.issues)
        self.assertEqual((one.records[0].vacation_amount, one.records[0].excluded_days), ("25000.00", 0))
        formula = dict(checked, columns={**mapped["columns"], "excluded_days": 4})
        self.assertFalse(parse_benefit_history(path, formula).records)
        self.assertIn("исключённые", parse_benefit_history(path, formula).issues[0].message)

    def test_contiguous_group_period_opt_in_skips_totals_and_does_not_cross_bad_dates(self):
        path = self._xlsx(
            ["Работник", "Месяц", "Сумма"],
            [None, "03.2024", 300],
            ["Первый Работник", None, 100],
            ["Второй Работник", None, 200],
            ["Итого по месяцу", None, 300],
            ["Строка без даты", None, 400],
            [None, "04.2024", None],
            ["Третий Работник", None, 500],
            ["Ошибка в дате", "0404.2025", 600],
            ["Строка после ошибочной даты", None, 700],
            [None, "Май 2024", None],
            ["Работник", "Месяц", "Сумма"],
            ["Строка после повторного заголовка", None, 800],
        )
        mapped = {"sheet": "Начисления", "header_row": 1,
                  "columns": {"name": 1, "period": 2, "sick_amount": 3}}
        self.assertFalse(parse_benefit_history(path, mapped).records)
        checked = parse_benefit_history(path, dict(mapped, carry_period=True))
        self.assertEqual([(row.row, row.month, row.sick_amount) for row in checked.records],
                         [(3, 3, "100.00"), (4, 3, "200.00"), (8, 4, "500.00")])
        self.assertEqual([issue.row for issue in checked.issues], [6, 9, 10, 13])


if __name__ == "__main__":
    unittest.main()
