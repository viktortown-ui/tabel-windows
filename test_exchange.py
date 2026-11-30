from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from openpyxl import Workbook, load_workbook

from exchange import (convert_table, detect_mapping, export_csv, export_template, export_xlsx, guess_header,
                      load_exchange, preview_totals)
from importer import read_workbook
from storage import Store


class ExchangeTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)

    def example(self):
        return {
            "year": 2024, "month": 2, "title": "Почасовой февраль", "organization": "Проверка обмена",
            "department": "Смена", "document_date": "2024-03-01", "okpo": "00000123", "prepared_by": "Мастер",
            "approved_by": "Начальник", "notes": "Строка 1\nСтрока 2",
            "groups": [{"name": "А", "color": "#185D70"}, {"name": "Б", "color": "#8D5B32"}],
            "holidays": {23: {"name": "Праздник", "kind": "holiday"}, 24: {"name": "Перенос", "kind": "working"}},
            "rows": [
                {"name": "=1+2", "position": "Мастер", "number": "0007", "rate": "900", "group_name": "А",
                 "group_color": "#185D70", "days": {23: {"regular": 481, "night": 120, "holiday": 120,
                                                         "holiday_included": True, "note": "@заметка\nПодробности"},
                                                      29: {"code": "Б/С"}}},
                {"name": "Второй сотрудник", "position": "", "number": "", "group_name": "", "days": {}},
            ],
        }

    def test_native_export_and_database_roundtrip(self):
        path = self.folder / "Обмен.xlsx"
        export_xlsx(path, [self.example()])
        workbook = load_workbook(path)
        self.addCleanup(workbook.close)
        self.assertEqual(workbook["Сотрудники"]["C2"].data_type, "s")
        self.assertEqual(workbook["Сотрудники"]["C2"].value, "=1+2")
        self.assertEqual(workbook["Сотрудники"]["D2"].value, "0007")
        self.assertNotIn("Оклад", [cell.value for cell in workbook["Сотрудники"][1]])
        parsed = read_workbook(path)
        self.assertEqual([(count, minutes) for _, count, minutes in preview_totals(parsed)], [(2, 601)])
        self.assertEqual(parsed["sheets"][0]["rows"][0]["days"][23]["note"], "@заметка\nПодробности")
        store = Store(self.folder / "store.sqlite3")
        self.addCleanup(store.close)
        source = load_exchange(path)
        result = store.import_parsed(path, source.automatic, expected_digest=source.digest)
        saved = store.get_sheet(result["added"][0])
        self.assertEqual(saved["document_date"], "2024-03-01")
        self.assertEqual(saved["rows"][0]["days"][23]["regular"], 481)
        self.assertEqual(saved["rows"][0]["group_name"], "А")
        self.assertEqual(len(saved["groups"]), 2)
        self.assertEqual(saved["holidays"][24]["kind"], "working")
        self.assertEqual(saved["holidays"][23]["name"], "Праздник")
        self.assertEqual(set(saved["calendar_overrides"]), {23, 24})
        store.set_calendar_day(date(2024, 2, 23), "")
        saved = store.get_sheet(result["added"][0])
        self.assertEqual(saved["holidays"][23]["kind"], "holiday")
        self.assertNotIn(23, saved["calendar_overrides"])
        reexport = self.folder / "Повторный обмен.xlsx"
        export_xlsx(reexport, [saved])
        self.assertEqual(set(read_workbook(reexport)["sheets"][0]["holidays"]), {24})
        self.assertEqual(saved["rows"][1]["days"], {})
        self.assertTrue(store.import_xlsx(path)["duplicate"])

    def test_source_change_between_preview_and_apply_blocks_commit(self):
        path = self.folder / "Обмен.xlsx"
        export_xlsx(path, [self.example()], include_rate=True)
        source = load_exchange(path)
        self.assertEqual(source.automatic["sheets"][0]["rows"][0]["rate"], "900")
        path.write_bytes(b"Another file")
        store = Store(self.folder / "store.sqlite3")
        self.addCleanup(store.close)
        with self.assertRaisesRegex(ValueError, "Файл изменился"):
            store.import_parsed(path, source.automatic, expected_digest=source.digest)
        self.assertEqual(store.list_sheets(), [])

    def test_native_exchange_rejects_fractional_month_and_repeated_empty_day(self):
        path = self.folder / "Обмен.xlsx"
        export_xlsx(path, [self.example()])
        workbook = load_workbook(path)
        self.addCleanup(workbook.close)
        sheet = workbook["Табели"]
        column = [cell.value for cell in sheet[1]].index("Месяц") + 1
        cell = sheet.cell(2, column)
        original = cell.value
        cell.value = 2.5
        workbook.save(path)
        with self.assertRaisesRegex(ValueError, "год и месяц"):
            read_workbook(path)
        cell.value = original
        marks = workbook["Отметки"]
        first = [cell.value for cell in marks[2]]
        for index in range(3, len(first) + 1):
            marks.cell(2, index).value = None
        marks.append(first)
        workbook.save(path)
        with self.assertRaisesRegex(ValueError, "повторная отметка"):
            read_workbook(path)

    def test_tall_cp1251_and_conflicting_marks(self):
        path = self.folder / "Табель.csv"
        path.write_bytes(("sep=;\r\nАкт рабочего времени\r\nФИО;Дата;Часы;Ночные;Отметка;№ сотрудника\r\n"
                          "Алексей;29.02.2024;8,25;2;Я;007\r\nАлексей;29.02.2024;8,25;2;Я;007\r\n"
                          "Алексей;01.03.2024;4;;Я;007\r\nАлексей;01.03.2024;6;;Я;007\r\n"
                          "Алексей;30.02.2024;8;;Я;007\r\n").encode("cp1251"))
        table = load_exchange(path).tables[0]
        row = guess_header(table)
        self.assertEqual(row, 3)
        mapping = dict(detect_mapping(table, row), number=6)
        parsed = convert_table(table, "daily", row, mapping)
        feb, mar = parsed["sheets"]
        self.assertEqual(feb["rows"][0]["number"], "007")
        self.assertEqual(feb["rows"][0]["days"][29]["regular"], 495)
        self.assertEqual(feb["rows"][0]["days"][29]["night"], 120)
        self.assertEqual(mar["rows"][0]["days"], {})
        self.assertEqual(len(parsed["supplemental"][0]["rows"]), 2)

    def test_calendar_dates_formulas_and_overflow(self):
        path = self.folder / "Календарь.xlsx"
        workbook = Workbook()
        tab = workbook.active
        tab.append(["ФИО", date(2024, 2, 27), "28 ср", 29, 30])
        tab.append(["Сотрудник", "РВ8", "8:15", "=7+1", 8])
        workbook.save(path)
        table = load_exchange(path).tables[0]
        parsed = convert_table(table, "calendar", 1, detect_mapping(table, 1), {"year": 2024, "month": 2})
        days = parsed["sheets"][0]["rows"][0]["days"]
        self.assertEqual(days, {27: {"holiday": 480}, 28: {"regular": 495}})
        self.assertEqual(len(parsed["supplemental"][0]["rows"]), 2)

    def test_csv_and_template_export(self):
        path = self.folder / "Данные.csv"
        export_csv(path, [self.example()])
        self.assertTrue(path.read_bytes().startswith(b"\xef\xbb\xbf"))
        self.assertIn("'=1+2", path.read_text(encoding="utf-8-sig"))
        self.assertIn("'@заметка", path.read_text(encoding="utf-8-sig"))
        table = load_exchange(path).tables[0]
        parsed = convert_table(table, "daily", 1, detect_mapping(table, 1))
        self.assertEqual(len(parsed["sheets"][0]["rows"]), 2)
        self.assertEqual(parsed["sheets"][0]["rows"][0]["days"][23]["regular"], 481)
        template = self.folder / "Шаблон.xlsx"
        export_template(template)
        source = load_exchange(template)
        self.assertIsNone(source.automatic)
        self.assertEqual([table.title for table in source.tables], ["По датам", "По дням месяца", "Как заполнить"])


if __name__ == "__main__":
    unittest.main()
