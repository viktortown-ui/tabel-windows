"""Read confirmed earnings columns from a workbook without changing the archive."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from pathlib import Path
import re

from domain import month_days
from exchange import _append, _format_table, _key, _raw, _read_csv, _safe_write
from importer import Sheet, clean, read_xlsx_tables


FILE_TYPES = (".xlsx", ".xlsm", ".csv", ".tsv")
HEADERS = {
    "name": "ФИО",
    "number": "Табельный номер",
    "year": "Год",
    "month": "Месяц",
    "period": "Период",
    "vacation_amount": "Заработок для отпускных, ₽",
    "excluded_days": "Исключённые календарные дни",
    "sick_amount": "Заработок для больничных, ₽",
    "organization": "Организация",
}
ALIASES = {
    "name": ("Ф. И. О.", "Ф.И.О. сотрудника", "ФИО сотрудника", "Сотрудник", "Работник", "Фамилия имя отчество"),
    "number": ("Таб. номер", "Таб. №", "Таб. N", "Табельный №", "Т/н", "ТН", "Табельный номер сотрудника"),
    "year": ("Календарный год", "Расчётный год", "Год начисления", "Год расчёта", "Отчётный год"),
    "month": ("Месяц начисления", "Расчётный месяц", "Отчётный месяц", "Месяц расчёта"),
    "period": ("Расчётный период", "Отчётный период", "Дата периода", "Дата начисления", "Месяц и год"),
    "vacation_amount": ("Заработок для отпускных", "Заработок для отпускных, руб.", "Заработок для отпуска",
                        "База отпускных", "База для отпускных", "База для отпуска", "Учитываемый заработок для отпускных",
                        "Учитываемые начисления для отпускных", "Заработок для расчёта отпускных"),
    "excluded_days": ("Исключено календарных дней", "Исключено дней", "Исключаемые дни", "Исключаемые календарные дни",
                      "Исключённые дни", "Число исключённых дней", "Искл. кал. дн."),
    "sick_amount": ("Заработок для больничных", "Заработок для больничных, руб.", "Заработок для больничного",
                    "Заработок для расчёта больничного", "База для больничных", "База больничного",
                    "База для больничного", "База больничных", "Облагаемый взносами заработок",
                    "Заработок, облагаемый страховыми взносами", "База ВНиМ", "Заработок для ВНиМ"),
    "organization": ("Работодатель", "Компания", "Предприятие"),
}
HEADER_KEYS = {_key(label): field for field, caption in HEADERS.items() for label in (caption, *ALIASES[field])}
MONTH_WORDS = (
    "январь января янв", "февраль февраля фев февр", "март марта мар", "апрель апреля апр", "май мая",
    "июнь июня июн", "июль июля июл", "август августа авг", "сентябрь сентября сен сент",
    "октябрь октября окт", "ноябрь ноября ноя нояб", "декабрь декабря дек",
)
MONTH_LABELS = {word: number for number, words in enumerate(MONTH_WORDS, start=1) for word in words.split()}
MONEY_TEXT = re.compile(r"(?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d+)(?:[.,]\d{1,2})?(?:\s*(?:₽|руб\.?))?", re.I)
TOTALS = re.compile(r"(?:всего|итог|итого|общий итог|подытог)(?:\b|:)", re.I)
PERIOD_FIELDS = ("year", "month", "period")
CENT = Decimal("0.01")


@dataclass(frozen=True)
class BenefitRow:
    sheet: str
    row: int
    name: str
    number: str
    year: int
    month: int
    vacation_amount: str | None
    excluded_days: int | None
    sick_amount: str | None
    organization: str = ""
    number_numeric: bool = False
    file_path: str = ""


@dataclass(frozen=True)
class BenefitIssue:
    sheet: str
    row: int
    message: str
    file_path: str = ""


@dataclass(frozen=True)
class BenefitWorkbook:
    path: Path
    digest: str
    records: tuple[BenefitRow, ...]
    issues: tuple[BenefitIssue, ...]


@dataclass(frozen=True)
class BenefitSource:
    path: Path
    digest: str
    tables: tuple[Sheet, ...]


def inspect_benefit_history(path, *, raw=None):
    """Load workbook cells for the mapping form and its read-only preview."""
    path = Path(path).resolve()
    suffix = path.suffix.lower()
    if suffix not in FILE_TYPES:
        raise ValueError("Сохраните книгу в формате XLSX, XLSM, CSV или TSV.")
    if raw is None:
        raw = path.read_bytes()
    tables = ([_read_csv(raw, path.stem, "\t" if suffix == ".tsv" else None)] if suffix in (".csv", ".tsv")
              else read_xlsx_tables(raw, path.name))
    return BenefitSource(path, sha256(raw).hexdigest(), tuple(tables))


def normalize_benefit_mapping(mapping, *, persistent=False):
    if not isinstance(mapping, dict):
        raise ValueError("Выберите лист и сопоставьте колонки.")
    sheet = mapping.get("sheet")
    header = mapping.get("header_row")
    columns = mapping.get("columns")
    if (not isinstance(sheet, str) or not sheet.strip() or type(header) is not int
            or not 1 <= header <= 1048576 or not isinstance(columns, dict)):
        raise ValueError("Укажите лист и номер строки заголовков.")
    if set(columns) - set(HEADERS):
        raise ValueError("Схема содержит неизвестное поле заработка.")
    if not set(columns) & {"name", "number"}:
        raise ValueError("Укажите колонку ФИО или табельного номера.")
    if not set(columns) & set(PERIOD_FIELDS):
        raise ValueError("Укажите колонку расчётного периода, года или месяца с годом.")
    if not set(columns) & {"vacation_amount", "sick_amount"}:
        raise ValueError("Укажите колонку заработка для отпускных или больничных.")
    carry = mapping.get("carry_period", False)
    full_months = mapping.get("vacation_full_months", False)
    if type(carry) is not bool or type(full_months) is not bool:
        raise ValueError("Проверьте настройки расчётного периода.")
    if "vacation_amount" in columns:
        if not set(columns) & {"month", "period"}:
            raise ValueError("Для отпускных выберите колонку месяца или периода с месяцем.")
        if "excluded_days" not in columns and not full_months:
            raise ValueError("Для отпускных выберите исключённые дни или подтвердите, что все месяцы отработаны полностью.")
    elif "excluded_days" in columns:
        raise ValueError("Исключённые дни используются вместе с заработком для отпускных.")
    clean_columns = {}
    for field, heading in columns.items():
        if isinstance(heading, str) and _key(heading):
            clean_columns[field] = clean(heading)
        elif not persistent and type(heading) is int and 1 <= heading <= 16384:
            clean_columns[field] = heading
        else:
            raise ValueError(f"Выберите заголовок для поля «{HEADERS[field]}».")
    if len({type(heading) for heading in clean_columns.values()}) != 1:
        raise ValueError("Сопоставьте все поля по заголовкам или по выбранным колонкам.")
    identities = [_key(value) if isinstance(value, str) else value for value in clean_columns.values()]
    if len(identities) != len(set(identities)):
        raise ValueError("Для каждого поля выберите свою колонку.")
    return {"sheet": sheet, "header_row": header, "columns": clean_columns,
            "carry_period": carry, "vacation_full_months": full_months}


def _named_columns(row, columns):
    matches = {key: [] for key in (_key(caption) for caption in columns.values())}
    for index, cell in row.items():
        if (key := _key(cell.value)) in matches:
            matches[key].append(index)
    if not all(matches.values()):
        return None
    if any(len(indices) > 1 for indices in matches.values()):
        raise ValueError("На листе повторяется сохранённый заголовок. Уточните колонку в предпросмотре.")
    return {field: matches[_key(caption)][0] for field, caption in columns.items()}


def stable_benefit_mapping(table, header_row, columns, carry_period=False, vacation_full_months=False):
    """Store captions so reordered columns retain their financial meanings."""
    candidate = normalize_benefit_mapping({"sheet": table.title, "header_row": header_row, "columns": columns,
                                           "carry_period": carry_period, "vacation_full_months": vacation_full_months})
    header = table.rows.get(header_row, {})
    if any(type(index) is not int or index not in header for index in candidate["columns"].values()):
        raise ValueError("Для сохранения схемы выберите колонки с заголовками.")
    captions = {field: clean(header[index].value) for field, index in candidate["columns"].items()}
    result = normalize_benefit_mapping(dict(candidate, columns=captions), persistent=True)
    _named_columns(header, captions)
    return result


def resolve_benefit_mapping(source, mapping):
    """Resolve a selected or saved mapping, allowing only unique structural relocation."""
    recipe = normalize_benefit_mapping(mapping)
    expected, header, columns = recipe["sheet"], recipe["header_row"], recipe["columns"]
    named = next((table for table in source.tables if table.title == expected), None)
    if all(type(value) is int for value in columns.values()):
        if named is None or not set(columns.values()) <= named.rows.get(header, {}).keys():
            raise ValueError("Лист или выбранные колонки изменились. Сопоставьте их заново.")
        return named, header, columns

    if named is not None and (found := _named_columns(named.rows.get(header, {}), columns)):
        return named, header, found
    candidates = (named,) if named is not None else source.tables
    matches = [(table, index, found) for table in candidates for index, cells in table.rows.items()
               if (found := _named_columns(cells, columns)) is not None]
    if len(matches) != 1:
        raise ValueError("Не удалось однозначно найти сохранённые заголовки. Проверьте лист и сопоставьте колонки заново.")
    return matches[0]


def _present(value):
    return value is not None and (not isinstance(value, str) or bool(value.strip()))


def _recognized_header(table):
    for row in sorted(table.rows)[:50]:
        fields, duplicate = {}, []
        for column, cell in sorted(table.rows[row].items()):
            field = HEADER_KEYS.get(_key(cell.value))
            if field in fields:
                duplicate.append(field)
            elif field:
                fields[field] = column
        if (fields.keys() & {"name", "number"} and fields.keys() & {"year", "period", "month"}
                and fields.keys() & {"vacation_amount", "sick_amount"}):
            return row, fields, duplicate
    return None


def _field(table, row, fields, key):
    column = fields.get(key)
    return _raw(table, row, column) if column is not None else None


def _year(value):
    text = re.sub(r"\s*(?:год|г\.?)$", "", clean(value).casefold())
    if not re.fullmatch(r"\d{4}", text) or not 1900 <= int(text) <= 2200:
        raise ValueError("Укажите год четырьмя цифрами, от 1900 до 2200.")
    return int(text)


def _month(value):
    text = clean(value).casefold().rstrip(".")
    if re.fullmatch(r"\d{1,2}", text) and 1 <= int(text) <= 12:
        return int(text)
    return MONTH_LABELS.get(text)


def _period_value(value):
    if isinstance(value, date):
        return _year(value.year), value.month
    text = re.sub(r"\s*(?:год|г\.?)$", "", clean(value).casefold())
    if re.fullmatch(r"\d{4}", text):
        return _year(text), 0
    if re.fullmatch(r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}", text):
        year, month, day = (int(item) for item in re.split(r"[-/.]", text))
        try:
            date(year, month, day)
        except ValueError:
            raise ValueError("В расчётном периоде указана неправильная календарная дата.") from None
        return _year(year), month
    if re.fullmatch(r"\d{1,2}[-/.]\d{1,2}[-/.]\d{4}", text):
        day, month, year = (int(item) for item in re.split(r"[-/.]", text))
        try:
            date(year, month, day)
        except ValueError:
            raise ValueError("В расчётном периоде указана неправильная календарная дата.") from None
        return _year(year), month
    match = re.fullmatch(r"(\d{4})[-/.\s]+([а-яё.]+|\d{1,2})", text)
    if match and (number := _month(match[2])):
        return _year(match[1]), number
    match = re.fullmatch(r"([а-яё.]+|\d{1,2})[-/.\s]+(\d{4})", text)
    if match and (number := _month(match[1])):
        return _year(match[2]), number
    if re.fullmatch(r"\d{6}", text) and (number := _month(text[4:])):
        return _year(text[:4]), number
    raise ValueError("Укажите период как месяц и год, например 03.2024, либо только год для годовой суммы.")


def _period(table, row, fields):
    year_value = _field(table, row, fields, "year")
    month_value = _field(table, row, fields, "month")
    period_value = _field(table, row, fields, "period")
    return _period_values(fields, year_value, month_value, period_value)


def _period_values(fields, year_value, month_value, period_value):
    if "month" in fields and not _present(month_value) and not _present(period_value):
        raise ValueError("Заполните месяц. Для годовой суммы используйте явный год в колонке «Период» или лист «По годам».")
    year = _year(year_value) if _present(year_value) else None
    month = _month(month_value) if _present(month_value) else None
    combined = []
    if _present(period_value):
        combined.append(_period_value(period_value))
    if _present(month_value) and month is None:
        found = _period_value(month_value)
        if not found[1]:
            raise ValueError("В колонке «Месяц» укажите номер, название или месяц с годом.")
        combined.append(found)
    years = {found_year for found_year, _ in combined}
    months = {found_month for _, found_month in combined if found_month}
    if year is not None:
        years.add(year)
    if month is not None:
        months.add(month)
    if len(years) > 1 or len(months) > 1:
        raise ValueError("Год и месяц расходятся между колонками. Оставьте один верный период.")
    if not years:
        raise ValueError("Укажите год расчётного периода.")
    return next(iter(years)), next(iter(months)) if months else 0


def _identifier(value, label):
    if not _present(value):
        return ""
    if isinstance(value, bool) or isinstance(value, date):
        raise ValueError(f"Проверьте поле «{label}».")
    return clean(value)


def _amount(value, label):
    if isinstance(value, Decimal):
        amount = value
    elif isinstance(value, str) and MONEY_TEXT.fullmatch(value.strip()):
        text = re.sub(r"\s*(?:₽|руб\.?)$", "", value.strip(), flags=re.I)
        amount = Decimal("".join(text.split()).replace(",", "."))
    else:
        raise ValueError(f"{label}. Укажите неотрицательную сумму в рублях и копейках.")
    try:
        if not amount.is_finite() or not 0 <= amount <= 1_000_000_000:
            raise ValueError
        rounded = amount.quantize(CENT)
        if abs(amount - rounded) > Decimal("0.0000001"):
            raise ValueError
    except (ValueError, InvalidOperation):
        raise ValueError(f"{label}. Укажите сумму от 0 до 1 000 000 000 ₽ с точностью до копеек.") from None
    return format(rounded.copy_abs(), "f")


def _vacation_fields(table, row, fields, year, month, full_months=False):
    value = _field(table, row, fields, "vacation_amount")
    days = _field(table, row, fields, "excluded_days")
    if not _present(value):
        if _present(days):
            raise ValueError("Для исключённых дней укажите заработок для отпускных. Подтверждённый ноль можно записать числом 0.")
        return None, None
    if not month:
        raise ValueError("Для базы отпускных укажите конкретный месяц.")
    amount = _amount(value, "Заработок для отпускных")
    if full_months and "excluded_days" not in fields:
        return amount, 0
    text = clean(days)
    limit = month_days(year, month)
    if not re.fullmatch(r"\d{1,2}", text) or not 0 <= int(text) <= limit:
        raise ValueError(f"Укажите исключённые календарные дни целым числом от 0 до {limit}. Для полного месяца введите 0.")
    if int(text) == limit and Decimal(amount):
        raise ValueError("Для полностью исключённого месяца заработок для отпускных должен быть равен 0.")
    return amount, int(text)


def _sick_field(table, row, fields):
    value = _field(table, row, fields, "sick_amount")
    return _amount(value, "Заработок для больничных") if _present(value) else None


def _record(table, row, fields, issues, *, period=None, full_months=False):
    fields_in_row = table.rows[row]
    if not (fields_in_row.keys() & set(fields.values())):
        return None
    try:
        name = _identifier(_field(table, row, fields, "name"), "ФИО")
        raw_number = _field(table, row, fields, "number")
        number = _identifier(raw_number, "Табельный номер")
        if not number and TOTALS.match(name):
            return None
        if not (name or number):
            raise ValueError("Укажите ФИО сотрудника или табельный номер.")
        organization = _identifier(_field(table, row, fields, "organization"), "Организация")
        year, month = _period(table, row, fields) if period is None else period
    except ValueError as error:
        issues.append(BenefitIssue(table.title, row, str(error)))
        return None

    vacation, excluded, sick = None, None, None
    errors = []
    try:
        vacation, excluded = _vacation_fields(table, row, fields, year, month, full_months)
    except ValueError as error:
        errors.append(str(error))
    try:
        sick = _sick_field(table, row, fields)
    except ValueError as error:
        errors.append(str(error))
    if vacation is None and sick is None and not errors:
        errors.append("Укажите хотя бы одну сумму, включая подтверждённый ноль, когда это применимо.")
    issues.extend(BenefitIssue(table.title, row, issue) for issue in errors)
    if vacation is None and sick is None:
        return None
    return BenefitRow(table.title, row, name, number, year, month, vacation, excluded, sick, organization,
                      number_numeric=isinstance(raw_number, Decimal))


def _mapped_rows(table, header, fields, options, issues):
    selected = set(fields.values())
    labels = {column: _key(table.value(header, column)) for column in selected}
    carried = None
    previous = header
    for index in sorted(row for row in table.rows if row > header):
        cells = table.rows[index]
        gap = index > previous + 1
        previous = index
        if gap:
            carried = None
        if not selected & cells.keys():
            carried = None
            continue
        if all(_key(table.value(index, column)) == caption for column, caption in labels.items()):
            carried = None
            continue
        period = None
        if options["carry_period"]:
            name = table.get(index, fields.get("name"))
            number = table.get(index, fields.get("number"))
            if TOTALS.match(clean(name.value)) and not (number.error or number.formula or _present(number.value)):
                carried = None
                continue
            try:
                values = tuple(_field(table, index, fields, key) for key in PERIOD_FIELDS)
                if any(map(_present, values)):
                    period = carried = _period_values(fields, *values)
                    if not (name.error or name.formula or _present(name.value)
                            or number.error or number.formula or _present(number.value)):
                        continue
                else:
                    period = carried
            except ValueError as error:
                carried = None
                issues.append(BenefitIssue(table.title, index, str(error)))
                continue
        record = _record(table, index, fields, issues, period=period, full_months=options["vacation_full_months"])
        if record:
            yield record


def parse_benefit_history(path, mapping=None, *, source=None):
    """Read earnings via automatically recognized or explicitly mapped columns."""
    if source is None:
        source = inspect_benefit_history(path)
    elif source.path != Path(path).resolve():
        raise ValueError("Выберите исходный файл ещё раз.")
    records, issues, recognized = [], [], False
    if mapping is not None:
        options = normalize_benefit_mapping(mapping)
        table, header, fields = resolve_benefit_mapping(source, options)
        records.extend(_mapped_rows(table, header, fields, options, issues))
        if not records and not issues:
            issues.append(BenefitIssue(table.title, header, "Под выбранными заголовками нет заполненных строк заработка."))
        return BenefitWorkbook(source.path, source.digest, tuple(records), tuple(issues))

    for table in source.tables:
        header = _recognized_header(table)
        if not header:
            continue
        recognized = True
        row_number, fields, duplicate = header
        if duplicate:
            labels = ", ".join(HEADERS[key] for key in dict.fromkeys(duplicate))
            issues.append(BenefitIssue(table.title, row_number, f"Повторяются колонки: {labels}. Оставьте по одной."))
            continue
        for row in sorted(number for number in table.rows if number > row_number):
            if record := _record(table, row, fields, issues):
                records.append(record)
    if not recognized:
        issues.append(BenefitIssue("", 0, "Нет таблицы с ФИО или табельным номером, периодом и колонкой заработка для отпускных или больничных. Сверьте книгу с шаблоном."))
    elif not records and not issues:
        issues.append(BenefitIssue("", 0, "В книге есть заголовки, но нет заполненных строк заработка."))
    return BenefitWorkbook(source.path, source.digest, tuple(records), tuple(issues))


def export_benefit_history_template(path):
    """Write a workbook that the application can reopen as benefit history."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment

    book = Workbook()
    monthly = book.active
    monthly.title = "По месяцам"
    yearly = book.create_sheet("По годам")
    common = ("name", "number", "year")
    for table, fields in (
        (monthly, common + ("month", "vacation_amount", "excluded_days", "sick_amount", "organization")),
        (yearly, common + ("sick_amount", "organization")),
    ):
        _append(table, [HEADERS[field] for field in fields])
        _format_table(table)
        table.column_dimensions["A"].width = 32
        table.column_dimensions["B"].number_format = "@"
    guide = book.create_sheet("Как заполнить")
    for row in (
        ("Поле", "Что указать"),
        ("Сотрудник", "Укажите ФИО и табельный номер из программы. Храните номер текстом, чтобы сохранились начальные нули."),
        ("По месяцам", "Одна строка на сотрудника за месяц. Укажите год и номер месяца от 1 до 12."),
        ("Отпускные", "Введите учитываемый заработок за месяц и число исключённых календарных дней. Для полного месяца введите 0 дней."),
        ("Больничные", "Введите заработок для больничных за год на листе «По годам» либо за каждый из 12 месяцев на листе «По месяцам»."),
        ("Нулевая сумма", "Если отсутствие заработка подтверждено, введите 0. Пустая ячейка означает, что сумма пока неизвестна."),
        ("Организация", "Оставьте пустой, чтобы использовать организацию открытого табеля, или укажите её название из архива."),
        ("Загрузка", "Сохраните книгу. В программе откройте историю заработка, выберите книгу и проверьте предпросмотр."),
    ):
        _append(guide, row)
    _format_table(guide)
    guide.column_dimensions["B"].width = 91
    for row in range(2, guide.max_row + 1):
        guide.cell(row, 2).alignment = Alignment(wrap_text=True, vertical="center")
        guide.row_dimensions[row].height = 32
    _safe_write(path, book.save)
