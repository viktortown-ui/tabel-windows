"""Read the supplied types of Excel timesheets without Excel or add-ins."""

from calendar import monthrange
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from io import BytesIO
from pathlib import Path
import posixpath
import re
import xml.etree.ElementTree as ET
from zipfile import BadZipFile, ZipFile


MAIN_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
MONTHS = (
    "январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август",
    "сентябрь", "октябрь", "ноябрь", "декабрь",
)
DECIMAL_HOURS = re.compile(r"\+?\d+(?:[.,]\d+)?")
TIME_HOURS = re.compile(r"(\d{1,2}):([0-5]\d)")
ATTENDANCE_CODE = re.compile(r"(?:[А-ЯЁA-Z][А-ЯЁA-Z0-9./-]{0,11}|-)")
PRINTED_DATE = re.compile(r"(?<!\d)(\d{1,2})\.(\d{1,2})\.(\d{4})(?!\d)")
NAMED_PERIOD = re.compile(rf"^({'|'.join(MONTHS)})\s*(\d{{2}}|\d{{4}})?$")
NUMERIC_PERIOD = re.compile(r"^(0?[1-9]|1[0-2])\.(\d{2}|\d{4})(?:\s*\([^)]*\))?$")
INITIALS = re.compile(r"^(.+?\s+[А-ЯЁA-Z]\.\s*[А-ЯЁA-Z]\.)(?:\s+|(?=[А-ЯЁA-Z]))(.+)$")
CLASSIC_DATE_FORMATS = set(range(14, 18)) | {22} | set(range(27, 37)) | set(range(50, 59))
MARKS = {"я", "я/н"}
HOUR_FIELDS = {"я": "regular", "я/н": "regular", "н": "night", "пер-ка": "overtime", "рв": "holiday"}
HOUR_LABELS = {"regular": "Явка", "night": "Ночь", "overtime": "Переработка", "holiday": "РВ"}


@dataclass(frozen=True)
class Cell:
    value: object = None
    formula: str | None = None
    error: bool = False


EMPTY = Cell()


@dataclass
class Sheet:
    title: str
    rows: dict = field(default_factory=dict)

    def get(self, row, column):
        return self.rows.get(row, {}).get(column, EMPTY)

    def value(self, row, column):
        return self.get(row, column).value


def clean(value):
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    if isinstance(value, date):
        return value.isoformat()
    return " ".join(str(value).split())


def _tag(name):
    return MAIN_NS + name


def _rich_text(node):
    parts = []
    for child in node:
        if child.tag == _tag("t"):
            parts.append(child.text or "")
        if child.tag == _tag("r"):
            text = child.findtext(_tag("t"))
            parts.append(text or "")
    return "".join(parts)


def _column_number(address):
    number = 0
    for character in address:
        if "A" <= character <= "Z":
            number = number * 26 + ord(character) - 64
        else:
            break
    return number


def _address(row, column):
    letters = ""
    while column:
        column, digit = divmod(column - 1, 26)
        letters = chr(65 + digit) + letters
    return f"{letters}{row}"


def _excel_date(value, uses_1904):
    days = int(value)
    if uses_1904:
        return date(1904, 1, 1) + timedelta(days=days)
    base = date(1899, 12, 31) if days < 60 else date(1899, 12, 30)
    return base + timedelta(days=days)


def _date_styles(archive):
    if "xl/styles.xml" not in archive.namelist():
        return set()
    root = ET.fromstring(archive.read("xl/styles.xml"))
    date_ids = set(CLASSIC_DATE_FORMATS)
    for fmt in root.findall(f"{_tag('numFmts')}/{_tag('numFmt')}"):
        code = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', "", fmt.attrib["formatCode"].lower())
        if re.search(r"[dy]", code):
            date_ids.add(int(fmt.attrib["numFmtId"]))
    styles = root.findall(f"{_tag('cellXfs')}/{_tag('xf')}")
    return {i for i, style in enumerate(styles) if int(style.get("numFmtId", "0")) in date_ids}


def _read_cell(node, strings, styles, uses_1904):
    kind = node.get("t", "n")
    value = node.findtext(_tag("v"))
    formula = node.find(_tag("f"))
    if kind == "inlineStr":
        inline = node.find(_tag("is"))
        value = _rich_text(inline) if inline is not None else ""
    elif value not in (None, ""):
        if kind == "s":
            value = strings[int(value)]
        elif kind == "d":
            value = date.fromisoformat(value[:10])
        elif kind == "b":
            value = value == "1"
        elif kind == "n":
            value = Decimal(value)
            if int(node.get("s", "0")) in styles:
                value = _excel_date(value, uses_1904)
    else:
        value = None
    formula_text = (formula.text or "") if formula is not None else None
    return Cell(value, formula_text, kind == "e")


def _load_xlsx(path):
    with ZipFile(BytesIO(path) if isinstance(path, bytes) else path) as archive:
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        relationships = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        targets = {item.attrib["Id"]: item.attrib["Target"] for item in relationships
                   if item.get("Type", "").endswith("/worksheet") and item.get("TargetMode") != "External"}
        prop = workbook.find(_tag("workbookPr"))
        uses_1904 = prop is not None and prop.get("date1904") in ("1", "true")
        strings = []
        if "xl/sharedStrings.xml" in archive.namelist():
            root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
            strings = [_rich_text(node) for node in root.findall(_tag("si"))]
        styles = _date_styles(archive)
        for descriptor in workbook.findall(f"{_tag('sheets')}/{_tag('sheet')}"):
            target = targets.get(descriptor.attrib[REL_NS + "id"])
            if target is None:
                continue
            member = target.lstrip("/") if target.startswith("/") else posixpath.normpath("xl/" + target)
            sheet = Sheet(descriptor.attrib["name"])
            with archive.open(member) as part:
                for _, node in ET.iterparse(part, events=("end",)):
                    if node.tag != _tag("row"):
                        continue
                    row = int(node.attrib["r"])
                    cells = {}
                    for element in node.findall(_tag("c")):
                        col = _column_number(element.attrib["r"])
                        cell = _read_cell(element, strings, styles, uses_1904)
                        if cell != EMPTY:
                            cells[col] = cell
                    if cells:
                        sheet.rows[row] = cells
                    node.clear()
            yield sheet


def _values(sheet, row):
    return {column: cell.value for column, cell in sheet.rows.get(row, {}).items()}


def _date_values(value):
    if isinstance(value, date):
        return [value]
    if isinstance(value, str):
        parsed = []
        for day, month, year in PRINTED_DATE.findall(value):
            try:
                parsed.append(date(int(year), int(month), int(day)))
            except ValueError:
                continue
        return parsed
    return []


def _reporting_period(sheet, date_row, first_day_column):
    title = clean(sheet.title).lower()
    match = NAMED_PERIOD.fullmatch(title)
    named_month = MONTHS.index(match[1]) + 1 if match else None
    named_year = int(match[2]) if match and match[2] else None
    if named_year is not None and named_year < 100:
        named_year += 2000
    values = [sheet.value(date_row, col) for col in range(first_day_column, first_day_column + 6)]
    dates = [parsed for value in values for parsed in _date_values(value)]
    if not dates:
        if named_month is None or named_year is None:
            return None, ["Не удалось определить месяц по датам и названию листа."]
        return (named_year, named_month), ["Месяц определён по названию листа. Даты в шапке не распознаны."]
    start = dates[0]
    end = dates[1] if len(dates) > 1 else None
    period = (start.year, start.month)
    notes = []
    numeric_title = NUMERIC_PERIOD.fullmatch(title)
    if numeric_title:
        title_month, title_year = map(int, numeric_title.groups())
        if title_year < 100:
            title_year += 2000
        if (title_year, title_month) != period:
            notes.append(f"Числовое название листа указывает на {title_month:02d}.{title_year}, "
                         f"а дата начала в шапке — на {start:%m.%Y}. Для календаря использована дата в шапке.")
    if named_month is not None and (named_year or start.year, named_month) != period:
        period = (named_year or start.year, named_month)
        notes.append(f"В шапке указан период {start:%m.%Y}, а в названии листа — {period[1]:02d}.{period[0]}. "
                     "Для календаря использовано название листа. Проверьте исходный период.")
    elif end is None:
        claimed_end = clean(values[4]) or "пусто"
        notes.append(f"Окончание периода в Excel не распознано ({claimed_end}). Месяц определён по начальной дате.")
    elif (end.year, end.month) != period or end < start:
        notes.append(f"Даты в шапке расходятся: {start:%d.%m.%Y} и {end:%d.%m.%Y}. "
                     "Месяц определён по начальной дате. Проверьте исходный период.")
    elif start.day != 1 or end.day != monthrange(*period)[1]:
        notes.append(f"В Excel указан неполный период {start:%d.%m.%Y}–{end:%d.%m.%Y}. "
                     "В приложении показан календарь целого месяца.")
    return period, notes


def _header(sheet):
    for row, cells in sheet.rows.items():
        if row > 30:
            break
        for col, cell in cells.items():
            if clean(cell.value).lower() == "дни" and clean(sheet.value(row, col + 1)).lower() == "часы":
                return row, col
    return None


def _name_and_position(value, position):
    name = clean(value)
    raw = str(value or "")
    lines = [clean(line) for line in raw.splitlines() if clean(line)]
    if len(lines) > 1:
        return lines[0], clean(" ".join(lines[1:] + [position]))
    match = INITIALS.fullmatch(name)
    if match:
        return match[1], clean(" ".join([match[2], position]))
    return name, position


def _minutes(value):
    if isinstance(value, Decimal):
        minutes = value * 60
    elif isinstance(value, str):
        value = value.strip()
        match = TIME_HOURS.fullmatch(value)
        if match:
            minutes = Decimal(int(match[1]) * 60 + int(match[2]))
        elif DECIMAL_HOURS.fullmatch(value):
            minutes = Decimal(value.replace(",", ".")) * 60
        else:
            return None
    else:
        return None
    if not minutes.is_finite() or minutes < 0 or minutes > 24 * 60:
        return None
    return int(minutes.to_integral_value(rounding=ROUND_HALF_UP))


def _day(sheet, layers, column, split, findings):
    result = {}
    notes = []
    zero = False
    for row, key in layers:
        cell = sheet.get(row, column)
        value = clean(cell.value)
        if cell.error or (not value and cell.formula is not None and cell.value is None):
            location = _address(row, column)
            notes.append(f"Excel {location}: {value or 'отсутствует сохранённый результат формулы'}")
            findings["invalid_cells"] += 1
            continue
        if not value:
            continue
        minutes = _minutes(cell.value)
        if minutes is not None:
            if minutes:
                result[key] = minutes
            elif key == "regular":
                zero = True
            continue
        code = value.upper()
        if key in ("regular", "night") and ATTENDANCE_CODE.fullmatch(code):
            if "code" not in result:
                result["code"] = code
            elif result["code"] != code:
                notes.append(f"Дополнительная отметка Excel {_address(row, column)}: {value}")
                findings["other_marks"] += 1
        else:
            notes.append(f"Отметка Excel {_address(row, column)}: {value}")
            findings["other_marks"] += 1
    if result.get("holiday") and split:
        result["holiday_included"] = True
        if result["holiday"] > result.get("regular", 0) + result.get("night", 0):
            findings["rv_conflicts"] += 1
            notes.append("В Excel часов РВ больше, чем дневных и ночных часов за эту дату.")
    if zero and not any(result.get(key) for key in (*HOUR_FIELDS.values(), "code")):
        result["code"] = "0"
    if notes:
        result["note"] = "\n".join(notes)
    return result


def _extra(title, columns, rows):
    return {"title": title, "columns": columns, "rows": rows}


def _supplement_payments(sheet):
    if clean(sheet.title).lower() != "доплата":
        return None
    head = next((row for row, cells in sheet.rows.items() if any(
        "доплата" in clean(cell.value).lower() for cell in cells.values()
    )), None)
    if head is None:
        return None
    columns = max(sheet.rows[head])
    labels = ["№ в Excel", "Сотрудник", "Разряд"] + [
        clean(sheet.value(head, column)) or _address(head, column)
        for column in range(4, columns + 1)
    ]
    labels = ["Сумма" if label == "ОБЩАЯ" else label for label in labels]
    rows = []
    for row in sorted(sheet.rows):
        if row <= head:
            continue
        values = [clean(sheet.value(row, column)) for column in range(1, columns + 1)]
        if any(values):
            if not values[0] and not values[1]:
                values[1] = "Итого"
            rows.append(values)
    period = next((clean(cell.value) for row in sheet.rows if row < head
                   for cell in sheet.rows[row].values() if clean(cell.value)), "")
    return _extra(f"Доплата ({period})" if period else sheet.title, labels, rows)


def _declared_minutes(value):
    if isinstance(value, Decimal):
        return int((value * 60).to_integral_value(rounding=ROUND_HALF_UP))
    return None


def _compare_totals(sheet, row, total_column, layers, days):
    differences = []
    hours_column = total_column + 1
    for source_row, category in layers:
        declared = _declared_minutes(sheet.value(source_row, hours_column))
        actual = sum(day.get(category, 0) for day in days.values())
        if declared is not None and declared != actual:
            differences.append([_address(source_row, hours_column), HOUR_LABELS[category] + ", ч",
                                _format_minutes(declared), _format_minutes(actual)])
    declared_days = sheet.value(row, total_column)
    actual_days = sum(any(day.get(category, 0) > 0 for category in HOUR_FIELDS.values()) for day in days.values())
    if isinstance(declared_days, Decimal) and declared_days != actual_days:
        differences.append([_address(row, total_column), "Отработано дней", clean(declared_days), str(actual_days)])
    codes = Counter(day.get("code") for day in days.values())
    for col, code in enumerate(("ОТ", "Б", "ДО"), start=total_column + 2):
        declared = sheet.value(row, col)
        if isinstance(declared, Decimal) and declared != codes[code]:
            differences.append([_address(row, col), f"Дней с отметкой {code}", clean(declared), str(codes[code])])
    return differences


def _format_minutes(minutes):
    hours = (Decimal(minutes) / 60).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return clean(hours).replace(".", ",")


def _monthly(sheet, header_row, total_column):
    detail = [(row, column, clean(cell.value).lower()) for row, cells in sheet.rows.items()
              if row > header_row for column, cell in cells.items()
              if column < 8 and clean(cell.value).lower() in MARKS]
    if not detail:
        return None, ["Распознана форма табеля, но строки сотрудников отсутствуют."], []
    label_col = Counter(column for _, column, _ in detail).most_common(1)[0][0]
    detail = [(row, mark) for row, column, mark in detail if column == label_col]
    day_col = label_col + 1
    date_row = header_row - 3
    period, notes = _reporting_period(sheet, date_row, day_col)
    warnings = list(notes)
    if period is None:
        return None, warnings, []
    year, month = period
    length = monthrange(year, month)[1]
    header = _values(sheet, header_row - 1)
    first = next((column for column, value in header.items() if "фамилия" in clean(value).lower()
                  or "фио" in clean(value).lower()), 2 if label_col == 3 else 1)
    number_col = next((column for column, value in header.items()
                       if clean(value).lower().strip(":") == "табельный номер"), None)
    rate_col = next((column for column, cell in sheet.rows.get(header_row, {}).items()
                     if clean(cell.value).lower() in ("оклад", "ставка")), None)
    doc_date = _date_values(sheet.value(date_row + 1, day_col))
    okpo_col = next((column + 1 for column, cell in sheet.rows.get(date_row, {}).items()
                     if "окпо" in clean(cell.value).lower()), None)
    if okpo_col is None:
        okpo_col = next((column for column, cell in sheet.rows.get(date_row, {}).items()
                         if column >= total_column and re.fullmatch(r"\d{8}(?:\d{2})?", clean(cell.value))), None)

    rows = []
    extras = []
    stray = []
    overflow_count = 0
    overflow_total = 0
    differences = []
    findings = Counter()
    heading = _values(sheet, header_row)
    for col in range(day_col, min(day_col + length, total_column)):
        label = heading.get(col)
        expected = col - day_col + 1
        if not (label == expected or isinstance(label, date) and label.day == expected or clean(label) == str(expected)):
            findings["day_headers"] += 1
    if total_column - day_col < length:
        findings["short_calendar"] = length - (total_column - day_col)

    for row, mark in detail:
        layers = [(row, "regular")]
        for following in range(row + 1, row + 4):
            tag = clean(sheet.value(following, label_col)).lower()
            if tag not in HOUR_FIELDS or tag in MARKS:
                break
            layers.append((following, HOUR_FIELDS[tag]))
        position = clean(" ".join(clean(sheet.value(layer, first)) for layer, _ in layers[1:]))
        name, position = _name_and_position(sheet.value(row, first), position)
        days = {}
        for col in range(day_col, total_column):
            day = _day(sheet, layers, col, mark == "я", findings)
            if not day:
                continue
            index = col - day_col + 1
            if index <= length:
                days[index] = day
            elif day != {"code": "0"}:
                values = [(layer, HOUR_LABELS[field], clean(sheet.value(layer, col))) for layer, field in layers]
                nonzero = [(layer, label, value) for layer, label, value in values if value and value != "0"]
                cells = ", ".join(_address(layer, col) for layer, _, _ in nonzero)
                marks = " / ".join(f"{label} {value}" for _, label, value in nonzero)
                stray.append([name or f"Строка {row} без ФИО", str(index), cells, marks])
                overflow_count += 1
                overflow_total += day.get("regular", 0) + day.get("night", 0)
        if not name:
            occupied = [i for i, day in days.items() if day != {"code": "0"}]
            if occupied:
                findings["unnamed"] += 1
                for i in occupied:
                    col = day_col + i - 1
                    values = [f"{_address(layer, col)}: {clean(sheet.value(layer, col))}"
                              for layer, _ in layers if clean(sheet.value(layer, col))]
                    stray.append([f"Строка {row} без ФИО", str(i), "", "; ".join(values)])
            continue
        mismatch = _compare_totals(sheet, row, total_column, layers, days)
        if mismatch:
            findings["totals"] += 1
            differences.extend([name, *problem] for problem in mismatch)
        if mark == "я/н":
            for extra_row in range(row, row + 4):
                for column, cell in sheet.rows.get(extra_row, {}).items():
                    if column > total_column + 4 and clean(cell.value):
                        extras.append([name, _address(extra_row, column), clean(cell.value)])
        rows.append({
            "name": name, "position": position,
            "number": clean(sheet.value(row, number_col)), "rate": clean(sheet.value(row, rate_col)),
            "source_row": str(row), "days": days,
        })

    supplemental = []
    if stray:
        supplemental.append(_extra(f"{sheet.title.strip()} · отметки для проверки",
                                   ["Сотрудник", "Число в Excel", "Ячейки", "Исходные значения"], stray))
    if extras:
        supplemental.append(_extra(f"{sheet.title.strip()} · доплаты и примечания",
                                   ["Сотрудник", "Ячейка", "Запись Excel"], extras))
    if differences:
        supplemental.append(_extra(f"{sheet.title.strip()} · расхождения итогов Excel",
                                   ["Сотрудник", "Ячейка Excel", "Показатель", "Итог Excel", "По календарю"], differences))

    if overflow_count:
        warning = f"За пределами календаря {overflow_count} заполненных дней по сотрудникам ({_format_minutes(overflow_total)} ч явок)."
        warnings.append(warning + " Значения сохранены в разделе «Отметки для проверки».")
    if findings["rv_conflicts"]:
        warnings.append(f"В {findings['rv_conflicts']} отметках часов РВ больше, чем дневных и ночных. Проверьте эти дни.")
    if findings["unnamed"]:
        warnings.append(f"В {findings['unnamed']} строках часы указаны без ФИО. Значения сохранены в разделе «Отметки для проверки».")
    if findings["invalid_cells"]:
        warnings.append(f"Ошибки или несохранённые результаты Excel в {findings['invalid_cells']} ячейках с отметками. "
                        "Адреса ячеек указаны в примечаниях к дням.")
    derived_errors = sum(cell.error for cells in sheet.rows.values() for cell in cells.values()) - findings["invalid_cells"]
    if derived_errors > 0:
        warnings.append(f"Во вспомогательных ячейках Excel обнаружено ошибок: {derived_errors}.")
    if findings["day_headers"]:
        warnings.append(f"Проверьте заголовки дней Excel: {findings['day_headers']} несовпадений внутри календаря. "
                        "Отметки прочитаны по порядку столбцов.")
    if findings["short_calendar"]:
        warnings.append(f"В Excel отсутствуют столбцы для последних {findings['short_calendar']} дней месяца.")
    if findings["other_marks"]:
        warnings.append(f"Дополнительные отметки Excel сохранены в примечаниях к дням ({findings['other_marks']}).")
    if differences:
        warnings.append(f"Строк с расхождениями итогов Excel и расчёта по календарю — {findings['totals']}. "
                        "Сравнение доступно в приложении к импорту.")
    if not rows:
        return None, warnings + ["Ни одной строки с ФИО сотрудника."], supplemental

    report = {
        "year": year, "month": month, "organization": clean(sheet.value(date_row - 2, day_col)),
        "department": clean(sheet.value(date_row - 1, day_col)), "title": sheet.title.strip(),
        "okpo": clean(sheet.value(date_row, okpo_col)), "document_date": doc_date[0].isoformat() if doc_date else "",
        "notes": "\n".join(warnings), "rows": rows,
    }
    return report, warnings, supplemental


def read_xlsx_tables(source, filename=None):
    """Read worksheet values and formula-cache state without executing formulas."""
    try:
        return list(_load_xlsx(source))
    except (BadZipFile, ET.ParseError, InvalidOperation, IndexError, KeyError, OverflowError, ValueError) as exc:
        name = filename or ("Excel" if isinstance(source, bytes) else Path(source).name)
        raise ValueError(f"Не удалось прочитать книгу «{name}». Проверьте, что это исправный файл Excel.") from exc


def read_legacy_tables(tables):
    """Recognize and normalize the original monthly workbook layouts."""
    result = {"sheets": [], "warnings": [], "supplemental": []}
    for sheet in tables:
        if not sheet.rows:
            continue
        payments = _supplement_payments(sheet)
        if payments is not None:
            result["supplemental"].append(payments)
            continue
        header = _header(sheet)
        if header is None:
            result["warnings"].append(f"{sheet.title}: структура табеля не распознана. Лист доступен в исходном Excel.")
            continue
        report, warnings, supplemental = _monthly(sheet, *header)
        if report is not None:
            result["sheets"].append(report)
        result["warnings"].extend(f"{sheet.title.strip()}: {warning}" for warning in warnings)
        result["supplemental"].extend(supplemental)
    return result


def read_workbook(source, filename=None):
    """Return normalized legacy or exchange records without modifying the source."""
    from exchange import read_native_tables

    tables = read_xlsx_tables(source, filename)
    result = read_native_tables(tables) or read_legacy_tables(tables)
    if not result["sheets"] and not result["supplemental"]:
        raise ValueError("Формат листов не распознан автоматически. Откройте «Обмен файлами» и сопоставьте столбцы вручную.")
    return result
