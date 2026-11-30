"""Exchange tables for Excel, Calc and CSV. Parsing and preview perform no writes."""

from collections import OrderedDict
import csv
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from hashlib import sha256
from io import StringIO
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from domain import BUCKETS, CODES, MONTHS, month_days, normalize_day, total_minutes
from importer import Cell, Sheet, _address, clean, read_legacy_tables, read_xlsx_tables


FILE_TYPES = (".xlsx", ".xlsm", ".csv", ".tsv")
FORMAT_SHEET = "Формат"
FORMAT_NAME = "Табель рабочего времени — обмен данными"
FORMAT_VERSION = 1
SHEET_FIELDS = {
    "key": "Ключ табеля", "year": "Год", "month": "Месяц", "title": "Название табеля",
    "organization": "Организация", "department": "Подразделение", "okpo": "ОКПО",
    "document_date": "Дата составления", "prepared_by": "Составил", "approved_by": "Утвердил", "notes": "Примечания к табелю",
}
STAFF_FIELDS = {"key": "Ключ строки", "sheet": "Ключ табеля", "name": "ФИО", "number": "Табельный номер",
                "position": "Должность", "group_name": "Группа", "group_color": "Цвет группы", "rate": "Оклад"}
DAY_FIELDS = {"key": "Ключ строки", "date": "Дата", "regular": "Явка, ч", "night": "Ночные, ч",
              "overtime": "Сверхурочные, ч", "holiday": "РВ, ч", "holiday_included": "РВ включены",
              "code": "Код отметки", "note": "Примечание"}
GROUP_FIELDS = {"sheet": "Ключ табеля", "name": "Группа", "color": "Цвет группы"}
CALENDAR_FIELDS = {"sheet": "Ключ табеля", "date": "Дата", "kind": "Признак дня", "name": "Название"}
FIELDS = {
    "name": "ФИО", "number": "Табельный номер", "position": "Должность", "group_name": "Группа",
    "organization": "Организация", "department": "Подразделение", "key": "Ключ табеля",
    "title": "Название табеля", **{key: value for key, value in DAY_FIELDS.items() if key != "key"},
}
ALIASES = {
    "name": ("сотрудник", "полное имя", "фамилия имя отчество", "фио сотрудника", "работник", "employee", "employee name", "full name", "name"),
    "number": ("таб номер", "табельный №", "т н", "таб номер сотрудника", "employee id", "personnel number", "employee number"),
    "position": ("профессия", "специальность", "position", "job", "role"),
    "group_name": ("бригада", "команда", "участок", "group", "team", "crew"),
    "organization": ("компания", "предприятие", "работодатель", "company", "organization"),
    "department": ("отдел", "цех", "структурное подразделение", "department", "unit"),
    "key": ("табель id", "timesheet id", "sheet id"),
    "title": ("табель", "название", "timesheet", "sheet title"),
    "date": ("рабочая дата", "день", "дата смены", "work date", "shift date", "date"),
    "regular": ("явка", "часы", "время", "дневные", "дневные часы", "отработано часов", "обычные часы", "regular", "hours", "day hours"),
    "night": ("ночные", "ночь", "ночные часы", "night", "night hours"),
    "overtime": ("сверхурочные", "переработка", "сверхурочные часы", "overtime"),
    "holiday": ("рв", "праздничные", "работа в выходной", "праздничные часы", "holiday", "holiday hours"),
    "holiday_included": ("рв входят", "рв уже учтены", "holiday included"),
    "code": ("код", "отметка", "тип", "статус", "absence code", "attendance code", "code"),
    "note": ("комментарий", "заметка", "примечания", "notes", "comment"),
}
COMMON_FIELDS = ("name", "number", "position", "group_name", "organization", "department", "key", "title")
ENTRY_FIELDS = ("date", "regular", "night", "overtime", "holiday", "holiday_included", "code", "note")
WIDE_VALUES = {"Я": "regular", "Н": "night", "С": "overtime", "РВ": "holiday"}
STATUS_WORDS = {label.casefold(): code for code, label in CODES.items()}
CODE_PATTERN = re.compile(r"(?:[A-ZА-ЯЁ][A-ZА-ЯЁ0-9./_-]{0,22}|-)")
DAY_NUMBER = re.compile(r"(\d{1,2})(?:\s+(?:пн|вт|ср|чт|пт|сб|вс|mon|tue|wed|thu|fri|sat|sun))?", re.I)
SHORT_DATE = re.compile(r"(\d{1,2})[./](\d{1,2})")
HOURS = re.compile(r"\+?\d+(?:[.,]\d+)?")
CLOCK = re.compile(r"(\d{1,2}):([0-5]\d)(?::00)?")


@dataclass
class ExchangeSource:
    path: Path
    digest: str
    tables: list
    automatic: dict | None


def _key(value):
    return " ".join(re.findall(r"[\w№]+", clean(value).casefold().replace("ё", "е")))


ALIASES = {field: {_key(FIELDS[field]), *map(_key, names)} for field, names in ALIASES.items()}


def _result():
    return {"sheets": [], "warnings": [], "supplemental": []}


def _literal(value):
    return value.strip() if isinstance(value, str) else clean(value)


def _raw(table, row, column):
    cell = table.get(row, column)
    if cell.error or (cell.formula is not None and cell.value is None):
        raise ValueError(f"ячейка {_address(row, column)} содержит ошибку или ещё не вычислена. Пересчитайте и сохраните книгу.")
    return cell.value


def _calendar_date(value):
    if isinstance(value, date):
        day = value.date() if isinstance(value, datetime) else value
    elif isinstance(value, str):
        value = value.strip()
        try:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[ T].*)?", value):
                day = datetime.fromisoformat(value).date()
            elif re.fullmatch(r"\d{1,2}\.\d{1,2}\.\d{4}", value):
                day = datetime.strptime(value, "%d.%m.%Y").date()
            else:
                raise ValueError
        except ValueError:
            raise ValueError("укажите дату в формате ДД.ММ.ГГГГ или ГГГГ-ММ-ДД.") from None
    else:
        raise ValueError("нужна календарная дата, например 15.02.2024.")
    if not 1900 <= day.year <= 2200:
        raise ValueError("год даты должен быть от 1900 до 2200.")
    return day


def _as_minutes(value, unit="hours"):
    if value is None or (isinstance(value, str) and not value.strip()):
        return 0
    if isinstance(value, Decimal):
        number = value
    else:
        text = _literal(value)
        clock = CLOCK.fullmatch(text)
        if clock:
            number = Decimal(int(clock[1]) * 60 + int(clock[2]))
            unit = "minutes"
        else:
            try:
                if not HOURS.fullmatch(text):
                    raise InvalidOperation
                number = Decimal(text.replace(",", "."))
            except InvalidOperation:
                raise ValueError(f"не распознаны часы «{text}». Используйте 8,25 или 8:15.") from None
    minutes = number * {"hours": 60, "excel-time": 1440, "minutes": 1}[unit]
    if not minutes.is_finite() or not 0 <= minutes <= 1440:
        raise ValueError("в одной категории должно быть от 0 до 24 часов.")
    return int(minutes.to_integral_value(rounding=ROUND_HALF_UP))


def _bool(value):
    word = _literal(value).casefold()
    if word in ("1", "да", "true", "yes", "y", "истина"):
        return True
    if word in ("", "0", "нет", "false", "no", "n", "ложь"):
        return False
    raise ValueError("для признака включённых часов РВ укажите «да» или «нет».")


def _day_from_fields(values, unit="hours", exact=False):
    values = dict(values)
    marked = any(_literal(values.get(k)) for k in BUCKETS)
    code = _literal(values.get("code"))
    if not exact:
        code = STATUS_WORDS.get(code.casefold(), code)
    day = {key: _as_minutes(values.get(key), unit) for key in BUCKETS}
    if marked and not any(day.values()) and not code:
        code = "0"
    day.update(holiday_included=_bool(values.get("holiday_included")), code=code, note=_literal(values.get("note")))
    return normalize_day(day)


def _daily_mark(value, unit):
    if not _literal(value):
        return {}
    text = _literal(value)
    code = STATUS_WORDS.get(text.casefold(), text.upper())
    pair = re.fullmatch(r"(РВ|Я|Н|С)\s*(\d.*)", code) or re.fullmatch(r"(\d.*?)\s*(РВ|Я|Н|С)", code)
    if pair:
        a, b = pair.groups()
        tag, hours = (a, b) if a in WIDE_VALUES else (b, a)
        minutes = _as_minutes(hours, unit)
        return {WIDE_VALUES[tag]: minutes} if minutes else {"code": "0"}
    if CODE_PATTERN.fullmatch(code):
        return {"code": code}
    minutes = _as_minutes(value, unit)
    return {"regular": minutes} if minutes else {"code": "0"}


def _read_csv(raw, name, default_delimiter=None):
    encodings = ("utf-16",) if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else ("utf-8-sig", "cp1251")
    for encoding in encodings:
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("Не удалось прочитать кодировку CSV. Сохраните файл в UTF-8.")
    if "\x00" in text:
        raise ValueError("В файле обнаружен двоичный текст. Сохраните его в формате CSV UTF-8.")
    first, _, tail = text.partition("\n")
    separator = re.fullmatch(r"sep=([;,\t])", first.rstrip("\r"), re.I)
    if separator:
        default_delimiter = separator[1]
        text = "\n" + tail
    try:
        if default_delimiter is None:
            default_delimiter = csv.Sniffer().sniff(text[:16384], delimiters=";,\t").delimiter
    except csv.Error:
        lines = text.splitlines()[:24]
        counts = {separator: sum(separator in line for line in lines) for separator in (";", "\t", ",")}
        default_delimiter = max(counts, key=counts.get)
    table = Sheet(name)
    try:
        reader = csv.reader(StringIO(text, newline=""), delimiter=default_delimiter, strict=True)
        for index, values in enumerate(reader, start=1):
            row = {col: Cell(value=value) for col, value in enumerate(values, start=1) if value.strip()}
            if row:
                table.rows[index] = row
    except csv.Error as error:
        raise ValueError(f"Не удалось разобрать CSV. Проверьте разделители и кавычки. {error}") from None
    return table


def load_exchange(path):
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in FILE_TYPES:
        raise ValueError("Откройте исходный файл в Excel или LibreOffice Calc, затем выберите «Сохранить как» и формат XLSX либо CSV UTF-8.")
    raw = path.read_bytes()
    native = False
    if suffix in (".csv", ".tsv"):
        tables = [_read_csv(raw, path.stem, "\t" if suffix == ".tsv" else None)]
        automatic = None
    else:
        tables = read_xlsx_tables(raw, path.name)
        automatic = read_native_tables(tables)
        native = automatic is not None
        if automatic is None:
            recognized = read_legacy_tables(tables)
            automatic = recognized if recognized["sheets"] or recognized["supplemental"] else None
    tables = [table for table in tables if table.rows and (not native or table.title != FORMAT_SHEET)]
    if not tables and not automatic:
        raise ValueError("Файл открыт, но таблиц с данными нет.")
    return ExchangeSource(path, sha256(raw).hexdigest(), tables, automatic)


def column_labels(table, header):
    candidates = {column for row, cells in table.rows.items() if header <= row <= header + 12 for column in cells}
    return {column: f"{_address(header, column)} · {clean(table.value(header, column)) or 'без заголовка'}" for column in sorted(candidates)}


def detect_mapping(table, header):
    raw = {column: _key(cell.value) for column, cell in table.rows.get(header, {}).items()}
    return {key: next((col for col, label in raw.items() if label in accepted), None) for key, accepted in ALIASES.items()}


def guess_header(table):
    rows = [row for row in table.rows if row <= 50]
    if not rows:
        return min(table.rows, default=1)

    def score(row):
        mapping = detect_mapping(table, row)
        days = sum(_possible_day(cell.value) is not None for cell in table.rows[row].values())
        return (4 if mapping["name"] else 0) + (3 if mapping["date"] else 0) + sum(bool(c) for c in mapping.values()) + min(5, days)

    return max(rows, key=score)


def _possible_day(value):
    if isinstance(value, date):
        return value
    text = clean(value)
    number = DAY_NUMBER.fullmatch(text)
    if number and 1 <= int(number[1]) <= 31:
        return int(number[1])
    short = SHORT_DATE.fullmatch(text)
    if short and 1 <= int(short[1]) <= 31 and 1 <= int(short[2]) <= 12:
        return int(short[1]), int(short[2])
    try:
        return _calendar_date(value)
    except ValueError:
        return None


def calendar_period_hint(table, header):
    dates = {_possible_day(cell.value) for cell in table.rows.get(header, {}).values()}
    periods = {(value.year, value.month) for value in dates if isinstance(value, date) and value.year >= 1901}
    return periods.pop() if len(periods) == 1 else None


def _wide_dates(table, header, mapping, year, month):
    limit = month_days(year, month)
    excluded = set(mapping.values())
    columns = {}
    for column, cell in table.rows.get(header, {}).items():
        if column in excluded:
            continue
        day = _possible_day(cell.value)
        if isinstance(day, date):
            if day.year > 1900 and (day.year, day.month) != (year, month):
                raise ValueError(f"Дата в {_address(header, column)} относится к другому месяцу. Для такого диапазона используйте таблицу по датам.")
            day = day.day
        if isinstance(day, tuple):
            if day[1] != month:
                raise ValueError(f"Дата в {_address(header, column)} относится к другому месяцу.")
            day = day[0]
        if day is not None:
            if day in columns.values():
                raise ValueError(f"Число {day} встречается дважды в строке заголовков.")
            columns[column] = day
    if not columns:
        raise ValueError("В выбранной строке не найдены заголовки дней. Используйте числа 1–31 или даты.")
    return columns, limit


def _period(y, m):
    try:
        y, m = int(_literal(y)), int(_literal(m))
        value = date(y, m, 1)
    except (ValueError, TypeError, OverflowError):
        raise ValueError("Укажите год и месяц табеля.") from None
    if not 1900 <= value.year <= 2200:
        raise ValueError("Год должен быть от 1900 до 2200.")
    return y, m


def convert_table(table, mode, header, mapping, defaults=None, unit="hours"):
    """Map one external sheet, recording questionable rows before confirmation."""
    if mode not in ("daily", "calendar") or unit not in ("hours", "excel-time", "minutes"):
        raise ValueError("Выберите формат строк и единицы часов.")
    defaults = defaults or {}
    mapping = {field: column for field, column in mapping.items() if column and field in FIELDS
               and (mode == "daily" or field in COMMON_FIELDS)}
    if not mapping.get("name") or (mode == "daily" and not mapping.get("date")):
        raise ValueError("Сопоставьте ФИО и дату для таблицы по датам. Для календаря достаточно ФИО и заголовков дней.")
    if len(set(mapping.values())) != len(mapping):
        raise ValueError("Один столбец сопоставлен нескольким полям.")
    wide_dates = {}
    result = _result()
    if mode == "calendar":
        year, month = _period(defaults.get("year"), defaults.get("month"))
        wide_dates, limit = _wide_dates(table, header, mapping, year, month)
        missing = limit - len({day for day in wide_dates.values() if day <= limit})
        if missing:
            result["warnings"].append(f"В заголовках отсутствуют даты за {missing} дней месяца. Эти дни останутся пустыми.")
    elif not any(field in mapping for field in ENTRY_FIELDS if field != "date"):
        raise ValueError("Сопоставьте хотя бы часы, код отметки или примечание.")

    sheets = OrderedDict()
    rejected = []
    ambiguous = set()
    exact_duplicates = 0
    used_columns = set(mapping.values()) | set(wide_dates)

    def reject(row, description, person=""):
        rejected.append([str(row), person, description])

    for index, source_row in table.rows.items():
        if index <= header or not any(c in used_columns for c in source_row):
            continue
        name = ""
        try:
            data = {field: _raw(table, index, column) for field, column in mapping.items()}
            name = clean(data.get("name"))
            if not name:
                raise ValueError("нет ФИО сотрудника.")
            if name.casefold() in ("итого", "общий итог", "всего", "total", "grand total"):
                continue
            if mode == "daily":
                when = _calendar_date(data.get("date"))
                year, month = when.year, when.month
                rows = {when.day: _day_from_fields(data, unit)}
            else:
                rows = {}
                for column, day in wide_dates.items():
                    try:
                        mark = _raw(table, index, column)
                        if _literal(mark) and day > limit:
                            raise ValueError(f"числа {day} нет в выбранном месяце. Значение «{_literal(mark)}» сохранено в исходнике.")
                        if _literal(mark):
                            rows[day] = _daily_mark(mark, unit)
                    except ValueError as error:
                        reject(index, f"{_address(index, column)} · {error}", name)
            organization = _literal(data.get("organization")) or _literal(defaults.get("organization"))
            department = _literal(data.get("department")) or _literal(defaults.get("department"))
            title = _literal(data.get("title")) or _literal(defaults.get("title")) or f"{MONTHS[month].capitalize()} {year}"
            doc = (year, month, organization, department, _literal(data.get("key")), title)
            if doc not in sheets:
                sheets[doc] = ({"year": year, "month": month, "title": title, "organization": organization,
                                "department": department, "source_sheet": table.title, "rows": []}, OrderedDict())
            sheet, people = sheets[doc]
            number = _literal(data.get("number"))
            identity = (_key(name), number)
            if identity not in people:
                person = {"name": name, "number": number, "position": _literal(data.get("position")),
                          "group_name": _literal(data.get("group_name")), "source_row": str(index), "days": {}}
                people[identity] = person
                sheet["rows"].append(person)
            person = people[identity]
            for day, entry in rows.items():
                if not any(entry.values()):
                    continue
                state = doc, identity, day
                previous = person["days"].get(day)
                if state in ambiguous or (previous is not None and normalize_day(previous) != normalize_day(entry)):
                    ambiguous.add(state)
                    person["days"].pop(day, None)
                    reject(index, f"отметки на {day:02d}.{month:02d}.{year} различаются. День оставлен пустым для проверки.", name)
                elif previous is not None:
                    exact_duplicates += 1
                else:
                    person["days"][day] = entry
        except ValueError as error:
            reject(index, str(error), name)

    result["sheets"] = [sheet for sheet, people in sheets.values()]
    if exact_duplicates:
        result["warnings"].append(f"Повторяющиеся одинаковые отметки объединены. Повторов — {exact_duplicates}.")
    if rejected:
        result["warnings"].append(f"Отметок или строк для проверки — {len(rejected)}. Они перечислены в замечаниях импорта.")
        result["supplemental"].append({"title": f"{table.title} · строки для проверки",
                                       "columns": ["Строка", "Сотрудник", "Причина"], "rows": rejected})
    if not result["sheets"]:
        detail = f" Пример: {rejected[0][2]}" if rejected else ""
        raise ValueError("После заголовка не осталось строк для импорта." + detail)
    return result


def _native_rows(table, fields, optional=()):
    columns = {clean(cell.value): column for column, cell in table.rows.get(1, {}).items()}
    missing = [label for key, label in fields.items() if key not in optional and label not in columns]
    if missing:
        raise ValueError(f"На листе «{table.title}» отсутствуют столбцы: {', '.join(missing)}.")
    for row in table.rows:
        if row > 1:
            values = {key: _raw(table, row, columns[label]) for key, label in fields.items() if label in columns}
            if any(_literal(value) for value in values.values()):
                yield row, values


def read_native_tables(tables):
    by_name = {table.title: table for table in tables}
    marker = by_name.get(FORMAT_SHEET)
    if marker is None or marker.value(1, 1) != FORMAT_NAME:
        return None
    if marker.value(1, 2) != FORMAT_VERSION:
        raise ValueError("Для этой книги обмена нужна другая версия приложения «Табель».")
    for name in ("Табели", "Сотрудники", "Отметки", "Группы", "Календарь"):
        if name not in by_name:
            raise ValueError(f"В книге обмена отсутствует лист «{name}».")
    sheets, staff = {}, {}
    for row, fields in _native_rows(by_name["Табели"], SHEET_FIELDS):
        year, month = _period(fields["year"], fields["month"])
        key = _literal(fields["key"])
        if not key or key in sheets:
            raise ValueError(f"Повторный или пустой ключ табеля в строке {row} листа «Табели».")
        sheet = {field: _literal(value) for field, value in fields.items() if field not in ("key", "year", "month")}
        sheet.update(year=year, month=month, rows=[], groups=[], holidays={}, source_sheet="Табели")
        if fields["document_date"]:
            sheet["document_date"] = _calendar_date(fields["document_date"]).isoformat()
        sheets[key] = sheet

    for row, fields in _native_rows(by_name["Группы"], GROUP_FIELDS):
        sheet = sheets.get(_literal(fields["sheet"]))
        name = _literal(fields["name"])
        if sheet is None or not name:
            raise ValueError(f"Нет табеля или названия группы в строке {row} листа «Группы».")
        sheet["groups"].append({"name": name, "color": _literal(fields["color"])})
    for row, fields in _native_rows(by_name["Сотрудники"], STAFF_FIELDS, optional=("rate",)):
        key = _literal(fields["key"])
        sheet = sheets.get(_literal(fields["sheet"]))
        if sheet is None or key in staff or not key or not clean(fields["name"]):
            raise ValueError(f"Неверная привязка или ФИО сотрудника в строке {row} листа «Сотрудники».")
        employee = {field: _literal(value) for field, value in fields.items() if field not in ("key", "sheet")}
        employee.update(days={}, source_row=str(row))
        sheet["rows"].append(employee)
        staff[key] = sheet, employee
    occupied = set()
    for row, fields in _native_rows(by_name["Отметки"], DAY_FIELDS):
        key = _literal(fields["key"])
        if key not in staff:
            raise ValueError(f"Не найден сотрудник для строки {row} листа «Отметки».")
        sheet, employee = staff[key]
        when = _calendar_date(fields["date"])
        if (when.year, when.month) != (sheet["year"], sheet["month"]) or (key, when.day) in occupied:
            raise ValueError(f"Дата за пределами табеля или повторная отметка в строке {row} листа «Отметки».")
        occupied.add((key, when.day))
        entry = _day_from_fields(fields, exact=True)
        if any(entry.values()):
            employee["days"][when.day] = entry
    for row, fields in _native_rows(by_name["Календарь"], CALENDAR_FIELDS):
        sheet = sheets.get(_literal(fields["sheet"]))
        when = _calendar_date(fields["date"])
        kind = _literal(fields["kind"])
        if sheet is None or kind not in ("holiday", "working") or (when.year, when.month) != (sheet["year"], sheet["month"]) or when.day in sheet["holidays"]:
            raise ValueError(f"Неверный день календаря в строке {row} листа «Календарь».")
        sheet["holidays"][when.day] = {"name": _literal(fields["name"]), "kind": kind}
    return {**_result(), "sheets": list(sheets.values())}


def _append(table, values):
    table.append(values)
    for cell in table[table.max_row]:
        if isinstance(cell.value, str):
            cell.data_type = "s"
        elif isinstance(cell.value, date):
            cell.number_format = "dd.mm.yyyy"
        elif isinstance(cell.value, float):
            cell.number_format = "0.00"


def _format_table(table):
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    table.freeze_panes = "A2"
    table.auto_filter.ref = table.dimensions
    table.row_dimensions[1].height = 30
    for cell in table[1]:
        cell.fill = PatternFill("solid", fgColor="20495C")
        cell.font = Font(color="FFFFFF", bold=True)
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    for number, cells in enumerate(table.iter_cols(), start=1):
        values = [len(str(cell.value).split("\n")[0]) for cell in cells[:200] if cell.value is not None]
        table.column_dimensions[get_column_letter(number)].width = min(40, max(11, max(values, default=9) + 3))


def _safe_write(path, writer):
    path = Path(path)
    with NamedTemporaryFile(prefix="tabel-", suffix=path.suffix, dir=path.parent, delete=False) as file:
        temp = Path(file.name)
    try:
        writer(temp)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _hour_output(minutes):
    return minutes / 60 if minutes else None


def export_xlsx(path, sheets, include_rate=False):
    """Write workbook exchange records with typed dates, numbers and literal text."""
    from openpyxl import Workbook

    workbook = Workbook()
    workbook.remove(workbook.active)
    staff_fields = {key: label for key, label in STAFF_FIELDS.items() if include_rate or key != "rate"}
    definitions = (("Табели", SHEET_FIELDS), ("Сотрудники", staff_fields), ("Отметки", DAY_FIELDS),
                   ("Группы", GROUP_FIELDS), ("Календарь", CALENDAR_FIELDS))
    for name, labels in definitions:
        _append(workbook.create_sheet(name), list(labels.values()))
    for index, sheet in enumerate(sheets, start=1):
        sid = f"Т{index}"
        values = {**sheet, "key": sid}
        if sheet.get("document_date"):
            values["document_date"] = _calendar_date(sheet["document_date"])
        _append(workbook["Табели"], [values.get(key) for key in SHEET_FIELDS])
        for group in sheet.get("groups", []):
            _append(workbook["Группы"], [sid, group["name"], group.get("color", "")])
        overrides = sheet.get("calendar_overrides", sheet.get("holidays", {}))
        for day, info in sorted(overrides.items()):
            when = date(sheet["year"], sheet["month"], int(day))
            _append(workbook["Календарь"], [sid, when, info["kind"], info.get("name", "")])
        for row_index, employee in enumerate(sheet["rows"], start=1):
            key = f"{sid}-{row_index}"
            values = {**employee, "key": key, "sheet": sid}
            _append(workbook["Сотрудники"], [values.get(field) for field in staff_fields])
            for day, entry in sorted(employee["days"].items()):
                when = date(sheet["year"], sheet["month"], int(day))
                data = {**entry, "key": key, "date": when}
                data.update({bucket: _hour_output(entry.get(bucket, 0)) for bucket in BUCKETS})
                data["holiday_included"] = "да" if entry.get("holiday_included") else ""
                _append(workbook["Отметки"], [data.get(field) for field in DAY_FIELDS])
    for name, _ in definitions:
        _format_table(workbook[name])
    marker = workbook.create_sheet(FORMAT_SHEET)
    _append(marker, [FORMAT_NAME, FORMAT_VERSION])
    marker.sheet_state = "hidden"
    _safe_write(path, workbook.save)


def export_template(path):
    from openpyxl import Workbook

    workbook = Workbook()
    tall = workbook.active
    tall.title = "По датам"
    _append(tall, [FIELDS[key] for key in ("name", "date", "regular", "night", "overtime", "holiday",
                                          "holiday_included", "code", "note", "number", "position", "group_name")])
    wide = workbook.create_sheet("По дням месяца")
    _append(wide, [FIELDS[key] for key in ("name", "number", "position", "group_name")] + list(range(1, 32)))
    for table in (tall, wide):
        _format_table(table)
        table.column_dimensions["A"].width = 29
    guide = workbook.create_sheet("Как заполнить")
    for row in (["Форма", "Как заполнить"],
                ["По датам", "Одна строка на сотрудника за каждую календарную дату. Часы — 8,25 или 8:15."],
                ["По дням месяца", "Одна строка на сотрудника. В дне укажите 8,25, Н 8, РВ 8 или код ОТ, Б, В."],
                ["Импорт", "В приложении откройте обмен файлами, выберите файл и лист, затем проверьте столбцы и итог."]):
        _append(guide, row)
    _format_table(guide)
    guide.column_dimensions["B"].width = 98
    _safe_write(path, workbook.save)


def _csv_text(value):
    value = str(value or "")
    strip = value.lstrip()
    if strip and strip != "-" and strip[0] in "=+-@":
        return "'" + value
    return value


def export_csv(path, sheets):
    order = ("key", "title", "organization", "department", "name", "number", "position", "group_name", *ENTRY_FIELDS)

    def write(temp):
        with temp.open("w", encoding="utf-8-sig", newline="") as target:
            writer = csv.writer(target, delimiter=";")
            writer.writerow([FIELDS[key] for key in order])
            for index, sheet in enumerate(sheets, start=1):
                for employee in sheet["rows"]:
                    for day, entry in sorted(employee["days"].items() or [(1, {})]):
                        when = date(sheet["year"], sheet["month"], day).isoformat()
                        values = {**sheet, **employee, **entry, "key": f"Т{index}", "date": when}
                        values["holiday_included"] = "да" if entry.get("holiday_included") else ""
                        values.update({key: str(round(entry.get(key, 0) / 60, 8)).replace(".", ",") if entry.get(key) else "" for key in BUCKETS})
                        writer.writerow([_csv_text(values.get(key)) for key in order])

    _safe_write(path, write)


def preview_totals(parsed):
    for sheet in parsed["sheets"]:
        day_entries = [entry for row in sheet["rows"] for entry in row["days"].values()]
        yield sheet, len(day_entries), sum(map(total_minutes, day_entries))
