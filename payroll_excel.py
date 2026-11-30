"""Monthly payroll workbook generated from the application's payroll registry."""

from datetime import date
from decimal import Decimal
from textwrap import wrap

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.page import PageMargins

from domain import summarize
from exchange import _safe_write
from payroll_registry import EMPLOYER_FIELDS, REGISTRY_FIELDS


HEADER_ROW = 7
INK = "192D3D"
MUTED = "536B7E"
HEADER = "244557"
EDGE = "C9D7DF"
SUMMARY = "E6F1F4"
ALTERNATE = "F3F7F9"
ATTENTION = "FFF0CD"
ERROR = "FBE6E4"
MONEY_FORMAT = '#,##0.00;[Red](#,##0.00);0.00'
TIME_FORMAT = "[h]:mm"
MONTH_FORMAT = "[$-419]mmmm yyyy"

PEOPLE = (("index", "№", 4.7), ("name", "Сотрудник", 26), ("number", "Таб. №", 9), ("group_name", "Группа", 11))
STATUS = (("status", "Расчёт", 15),)
PAY = tuple((key, label, width) for (key, label), width in zip(REGISTRY_FIELDS, (8.7, 13, 11, 12, 12, 13, 12, 14), strict=True))
CONTRIBUTIONS = (("gross", "Начислено", 15), *(
    (key, label, width) for (key, label), width in zip(EMPLOYER_FIELDS, (14, 14, 17, 18), strict=True)
))
ISSUES = STATUS + (("issue", "Что проверить", 67),)
BENEFITS = (
    ("benefit_name", "Начисление за отсутствие", 42),
    ("employer_benefit", "Работодатель, ₽", 18),
    ("sfr_benefit", "СФР справочно, до НДФЛ, ₽", 22),
) + STATUS


def _line(target, row, first, last, value, **styling):
    if first < last:
        target.merge_cells(start_row=row, start_column=first, end_row=row, end_column=last)
    return _set(target, row, first, value, **styling)


def _set(target, row, column, value, *, color=INK, size=10, bold=False, wrap_text=False, align="left",
         fill=None, border=None):
    if isinstance(value, str):
        value = ILLEGAL_CHARACTERS_RE.sub("", value)
    cell = target.cell(row, column, value)
    if isinstance(value, str):
        cell.data_type = "s"
    cell.font = Font(name="Arial", size=size, color=color, bold=bold)
    cell.alignment = Alignment(horizontal=align, vertical="center", wrap_text=wrap_text)
    if fill:
        cell.fill = PatternFill("solid", fgColor=fill)
    if border:
        cell.border = Border(bottom=Side(style="thin", color=border))
    return cell


def _typed_money(value):
    if value is None:
        return None
    value = Decimal(str(value))
    if not value.is_finite() or Decimal(format(value, ".15g")) != value:
        raise ValueError("Сумма выходит за пределы точности чисел Excel. Выгрузите ведомость для меньшей группы.")
    return value


def _status(entry, employer=False):
    if entry["status"] == "error":
        return "Ошибка"
    if entry["status"] != "ready":
        return "Неполный" if entry.get("result") is not None else "Без расчёта"
    if employer and any(entry["result"].get(key) is None for key, _, _ in CONTRIBUTIONS):
        return "Неполные взносы"
    return "С замечаниями" if entry.get("issues") else "Готово"


def _context(target, title, sheet, registry, columns, *, details="", employer=False):
    last = len(columns)
    _line(target, 1, 1, last, title, bold=True, size=16)
    target.row_dimensions[1].height = 27
    period = date(sheet["year"], sheet["month"], 1)
    number = _line(target, 2, 1, 2, period, bold=True)
    number.number_format = MONTH_FORMAT
    organization = " / ".join(dict.fromkeys(text for text in (sheet.get("organization"), sheet.get("department")) if text))
    _line(target, 2, 3, last, organization, color=MUTED, wrap_text=True)
    target.row_dimensions[2].height = 25 if len(organization) > 90 else 17
    _line(target, 3, 1, last, registry["scope"], color=MUTED, wrap_text=True)
    target.row_dimensions[3].height = 16

    if details:
        _line(target, 4, 1, last, details, color=MUTED)
    else:
        _line(target, 4, 1, 2, "Сотрудников в выборке", bold=True, fill=SUMMARY)
        _set(target, 4, 3, registry["total_count"], bold=True, align="center", fill=SUMMARY)
        _line(target, 4, 4, 5, "Выплаты посчитаны" if employer else "Включено в итог", bold=True, fill=SUMMARY)
        _set(target, 4, 6, registry["ready_count"], bold=True, align="center", fill=SUMMARY)
        _line(target, 4, 7, last - 1, "Выплаты требуют проверки" if employer else "Требуют завершения или исправления", bold=True, fill=SUMMARY)
        _set(target, 4, last, registry["total_count"] - registry["ready_count"], bold=True, align="center", fill=SUMMARY)
    target.row_dimensions[4].height = 21

    if not details:
        if not registry["ready_count"]:
            note = "Завершённых расчётов нет. Денежные итоги появятся после сохранения условий и расчёта."
        elif employer:
            note = "Суммы в рублях. Если по включённой строке нет данных о взносе, общий итог этого взноса остаётся пустым."
        else:
            note = "Суммы в рублях. В итогах учтены часы и суммы завершённых расчётов."
            if registry["totals"].get("overpaid"):
                note += " Сумма к выдаче и переплата указаны под общим остатком."
        _line(target, 5, 1, last, note, wrap_text=True, color=MUTED)
        target.row_dimensions[5].height = 27 if len(note) > 120 else 17
    target.row_dimensions[6].height = 5


def _setup(target, columns):
    for column, (_, label, width) in enumerate(columns, start=1):
        target.column_dimensions[get_column_letter(column)].width = width
        _set(target, HEADER_ROW, column, label, align="center", wrap_text=True, bold=True, fill=HEADER, color="FFFFFF", border=EDGE)
    target.row_dimensions[HEADER_ROW].height = 32
    target.freeze_panes = f"C{HEADER_ROW + 1}"
    target.sheet_view.showGridLines = False
    target.sheet_view.zoomScale = 90
    target.sheet_properties.pageSetUpPr.fitToPage = True
    target.page_setup.orientation = target.ORIENTATION_LANDSCAPE
    target.page_setup.paperSize = target.PAPERSIZE_A4
    target.page_setup.fitToWidth = 1
    target.page_setup.fitToHeight = 0
    target.page_margins = PageMargins(left=0.24, right=0.24, top=0.32, bottom=0.35, header=0.12, footer=0.14)
    target.print_title_rows = f"1:{HEADER_ROW}"
    target.oddFooter.right.text = "&P / &N"
    target.oddFooter.right.size = 8
    target.oddFooter.right.font = "Arial"


def _person(entry, index, *, employer=False):
    employee, result = entry["employee"], entry.get("result")
    values = {key: employee.get(key) or "" for key, _, _ in PEOPLE if key != "index"}
    values["index"] = index
    values["status"] = _status(entry, employer)
    if not employer:
        values["worked_minutes"] = result["hours"]["total"] if result and "hours" in result else summarize(employee)["total"]
    if entry["status"] == "ready":
        values.update({key: result.get(key) for key, _, _ in (CONTRIBUTIONS if employer else PAY) if key != "worked_minutes"})
    return values


def _data_row(target, index, columns, values, *, total=False):
    fill = SUMMARY if total else ALTERNATE if index % 2 else None
    height = 17
    for column, (key, _, width) in enumerate(columns, start=1):
        value = values.get(key)
        money = key not in ("index", "name", "number", "group_name", "worked_minutes", "status", "issue", "benefit_name")
        duration = key == "worked_minutes"
        format_code = MONEY_FORMAT if money else TIME_FORMAT if duration else None
        if money:
            value = _typed_money(value)
        elif duration and value is not None:
            value = value / (24 * 60)
        if isinstance(value, str):
            usable = max(2, int(width - 1.4))
            lines = sum(max(1, len(wrap(line, width=usable))) for line in value.splitlines())
            height = max(height, 5 + 12 * lines)
        align = "right" if money or duration else "center" if key in ("index", "status") else "left"
        status_fill = (ERROR if value == "Ошибка" else ATTENTION) if key == "status" and value and value != "Готово" else fill
        cell = _set(target, index, column, value, bold=total or key == "due", fill=status_fill,
                    wrap_text=not (money or duration), align=align, border=EDGE if total else None)
        if format_code:
            cell.number_format = format_code
    target.row_dimensions[index].height = min(408, height)


def _finish(target, columns, count, *, total_rows=0):
    letter = get_column_letter(len(columns))
    last_data = HEADER_ROW + count
    if count:
        target.auto_filter.ref = f"A{HEADER_ROW}:{letter}{last_data}"
    target.print_area = f"A1:{letter}{last_data + total_rows}"


def _report(target, title, sheet, registry, *, employer=False):
    columns = PEOPLE + (CONTRIBUTIONS if employer else PAY) + STATUS
    _context(target, title, sheet, registry, columns, employer=employer)
    _setup(target, columns)
    rows = registry["rows"]
    for index, entry in enumerate(rows, start=1):
        _data_row(target, HEADER_ROW + index, columns, _person(entry, index, employer=employer))
    last = HEADER_ROW + len(rows) + 1
    totals = registry["totals"]
    _data_row(target, last, columns, totals, total=True)
    _line(target, last, 1, 4, "Итого по включённым строкам", bold=True, fill=SUMMARY, border=EDGE)
    footer = 1
    if not employer and totals.get("overpaid"):
        due_column = next(index for index, (key, _, _) in enumerate(columns, start=1) if key == "due")
        for offset, (key, label) in enumerate((("payable", "К выдаче (положительные остатки)"),
                                               ("overpaid", "Переплата (отрицательные остатки)")), start=1):
            _line(target, last + offset, 1, due_column - 1, label, bold=True)
            cell = _set(target, last + offset, due_column, _typed_money(totals[key]), bold=True, align="right")
            cell.number_format = MONEY_FORMAT
            target.row_dimensions[last + offset].height = 17
        footer += 2
    _finish(target, columns, len(rows), total_rows=footer)


def _issue_report(target, sheet, registry):
    entries = []
    for index, entry in enumerate(registry["rows"], start=1):
        issues = entry.get("issues", [])
        if not issues and entry["status"] != "ready":
            issues = ("Расчёт требует заполнения или проверки.",)
        if issues:
            person = _person(entry, index)
            entries.extend({**person, "issue": issue} for issue in issues)
    if not entries:
        return
    tab = target.create_sheet("Замечания")
    columns = PEOPLE + ISSUES
    _context(tab, "Замечания к ведомости", sheet, registry, columns,
             details="Замечания по расчётам в выбранном табеле")
    _setup(tab, columns)
    for index, entry in enumerate(entries, start=HEADER_ROW + 1):
        _data_row(tab, index, columns, entry)
    _finish(tab, columns, len(entries))


def _benefits_report(target, sheet, registry):
    entries = []
    for index, entry in enumerate(registry["rows"], start=1):
        result = entry.get("result") or {}
        person = _person(entry, index)
        for source, field in (("benefit_employer", "employer_benefit"), ("benefit_sfr", "sfr_benefit")):
            entries.extend({**person, "benefit_name": name, field: amount} for name, amount in result.get(source, ()))
    if not entries:
        return
    tab = target.create_sheet("Отпуска и больничные")
    columns = PEOPLE + BENEFITS
    _context(tab, "Отпускные и больничные", sheet, registry, columns,
             details="Суммы работодателя входят в готовые расчёты. Выплаты СФР показаны справочно до НДФЛ.")
    _setup(tab, columns)
    for index, entry in enumerate(entries, start=HEADER_ROW + 1):
        _data_row(tab, index, columns, entry)
    _finish(tab, columns, len(entries))


def export_payroll_xlsx(sheet, registry, destination):
    """Export the selected roster's saved payroll and review details as typed Excel cells."""
    workbook = Workbook()
    payroll = workbook.active
    payroll.title = "Ведомость"
    payroll.sheet_properties.tabColor = HEADER
    _report(payroll, "Расчётная ведомость", sheet, registry)
    contributions = workbook.create_sheet("Взносы")
    _report(contributions, "Взносы и расходы работодателя", sheet, registry, employer=True)
    _benefits_report(workbook, sheet, registry)
    _issue_report(workbook, sheet, registry)
    _safe_write(destination, workbook.save)
