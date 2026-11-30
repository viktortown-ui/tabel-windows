"""Print-ready monthly timesheets with an embedded Cyrillic font."""

from copy import deepcopy
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
import os
import subprocess

from reportlab.lib.colors import HexColor, white
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.utils import simpleSplit
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from domain import ABSENCES, CODES, MONTHS, calendar_kind, daily_totals, month_days, summarize, total_minutes
from production_calendar import calendar_mark


PAGE_WIDTH, PAGE_HEIGHT = landscape(A4)
MARGIN = 19
WIDTH = PAGE_WIDTH - 2 * MARGIN
BODY_BOTTOM = PAGE_HEIGHT - 39
INK = HexColor("#142539")
MUTED = HexColor("#3B4A5A")
RULE = HexColor("#9EAAB4")
HEADER = HexColor("#DFE8EF")
WEEKEND = HexColor("#EBF1F7")
HOLIDAY = HexColor("#FFF0D6")
WORKING = HexColor("#EDF8F1")
CALENDAR_FILLS = {"weekend": (HexColor("#D3E0ED"), WEEKEND),
                  "holiday": (HexColor("#F4CE92"), HOLIDAY),
                  "working": (HexColor("#CFE7D8"), WORKING)}
STRIPE = HexColor("#F8FAFB")
NORMAL = "Tabel-Regular"
BOLD = "Tabel-Bold"
WEEKDAYS = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
TOTAL_KEYS = ("worked_days", "total", "regular", "night", "overtime", "holiday")
CATEGORIES = (("regular", "Дневные", None), ("night", "Ночные", None),
              ("overtime", "Сверхурочные", None), ("holiday", "Праздничные / отдельно", False),
              ("holiday", "Праздничные / учтены", True))
_preview_dir = None


@lru_cache(maxsize=1)
def _register_fonts():
    windows = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    options = (
        (windows / "arial.ttf", windows / "arialbd.ttf"),
        (windows / "segoeui.ttf", windows / "segoeuib.ttf"),
        (Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
         Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")),
    )
    for regular, bold in options:
        if regular.is_file() and bold.is_file():
            pdfmetrics.registerFont(TTFont(NORMAL, str(regular)))
            pdfmetrics.registerFont(TTFont(BOLD, str(bold)))
            return
    raise OSError("Для создания PDF нужен системный шрифт Arial или Segoe UI.")


def _value(value):
    return " ".join(str(value or "").split())


def _wrap(value, width, size=8, font=NORMAL):
    lines = []
    for line in simpleSplit(_value(value), font, size, width):
        while pdfmetrics.stringWidth(line, font, size) > width:
            cut = 1
            while pdfmetrics.stringWidth(line[:cut + 1], font, size) <= width:
                cut += 1
            lines.append(line[:cut])
            line = line[cut:]
        lines.append(line)
    return tuple(lines)


def _hours(minutes):
    hours, rest = divmod(minutes or 0, 60)
    return f"{hours}:{rest:02}" if rest else str(hours)


def _day_time(minutes):
    return _hours(minutes) if minutes else ""


def _display_date(value):
    if not value:
        return ""
    try:
        return date.fromisoformat(value).strftime("%d.%m.%Y")
    except ValueError:
        return value


def _paint(canvas, text, x, top, *, size=8, font=NORMAL, color=INK,
           align="left", width=None, narrow=False):
    if not text:
        return
    scale = 1
    if width:
        actual = pdfmetrics.stringWidth(text, font, size)
        if actual > width:
            scale = max(0.7, width / actual) if narrow else 1
            size *= width / (actual * scale)
    if scale != 1:
        canvas.saveState()
        canvas.scale(scale, 1)
        x /= scale
    canvas.setFont(font, size)
    canvas.setFillColor(color)
    baseline = PAGE_HEIGHT - top - size
    if align == "center":
        canvas.drawCentredString(x, baseline, text)
    elif align == "right":
        canvas.drawRightString(x, baseline, text)
    else:
        canvas.drawString(x, baseline, text)
    if scale != 1:
        canvas.restoreState()


def _rectangle(canvas, x, top, width, height, fill):
    canvas.setFillColor(fill)
    canvas.rect(x, PAGE_HEIGHT - top - height, width, height, fill=1, stroke=0)


def _line(canvas, x1, y1, x2, y2, width=0.36):
    canvas.setStrokeColor(RULE)
    canvas.setLineWidth(width)
    canvas.line(x1, PAGE_HEIGHT - y1, x2, PAGE_HEIGHT - y2)


@dataclass
class _Row:
    cells: list
    strong: bool = False
    name_lines: int = 0

    @property
    def height(self):
        return max(17, 4 + max(map(len, self.cells), default=0) * 9)


@dataclass
class _Grid:
    widths: list
    headings: list
    left: tuple
    calendar_columns: tuple = ()
    bands: tuple = ()
    day_columns: tuple = ()

    @property
    def header_height(self):
        return 24 + (15 if self.bands else 0)

    def render(self, canvas, top, rows):
        edges = [MARGIN]
        for width in self.widths:
            edges.append(edges[-1] + width)
        grid_width = edges[-1] - MARGIN
        start = top
        _rectangle(canvas, MARGIN, start, grid_width, self.header_height, HEADER)
        if self.bands:
            for first, last, title in self.bands:
                _paint(canvas, title, (edges[first] + edges[last]) / 2, top + 3,
                       size=7, font=BOLD, align="center")
            top += 15
            _line(canvas, MARGIN, top, edges[-1], top)
        for col, kind in self.calendar_columns:
            _rectangle(canvas, edges[col], top, self.widths[col], 24, CALENDAR_FILLS[kind][0])
        for col, labels in enumerate(self.headings):
            if isinstance(labels, str):
                labels = (labels,)
            offset = 12 - len(labels) * 4
            for n, label in enumerate(labels):
                _paint(canvas, label, (edges[col] + edges[col + 1]) / 2,
                       top + offset + n * 8, size=7.1 if n == 0 else 6.1,
                       font=BOLD if n == 0 else NORMAL, align="center", width=self.widths[col] - 2)
        headings_bottom = top + 24
        top = headings_bottom
        for row_number, row in enumerate(rows):
            _rectangle(canvas, MARGIN, top, grid_width, row.height,
                       HEADER if row.strong else (STRIPE if row_number % 2 else white))
            if not row.strong:
                for col, kind in self.calendar_columns:
                    _rectangle(canvas, edges[col], top, self.widths[col], row.height, CALENDAR_FILLS[kind][1])
            for col, lines in enumerate(row.cells):
                left = col in self.left
                center = (edges[col] + edges[col + 1]) / 2
                offset = (row.height - len(lines) * 9) / 2
                for n, value in enumerate(lines):
                    is_name = col == 1 and row.name_lines > n
                    is_position = col == 1 and 0 < row.name_lines <= n
                    _paint(canvas, value, edges[col] + 4 if left else center,
                           top + offset + n * 9, size=7.2 if col in self.day_columns or is_position else 8,
                           font=BOLD if row.strong or is_name else NORMAL,
                           color=MUTED if is_position else INK,
                           align="left" if left else "center", width=self.widths[col] - (8 if left else 2),
                           narrow=col in self.day_columns)
            _line(canvas, MARGIN, top, edges[-1], top, 0.6 if row.strong else 0.36)
            top += row.height
        for i, edge in enumerate(edges):
            band_edge = i in (0, len(self.widths)) or any(i in band[:2] for band in self.bands)
            _line(canvas, edge, start if band_edge else headings_bottom - 24, edge, top,
                  0.65 if band_edge else 0.32)
        _line(canvas, MARGIN, start, edges[-1], start, 0.65)
        _line(canvas, MARGIN, top, edges[-1], top, 0.65)
        return top


def _calendar(sheet, day_count, first):
    holidays = sheet.get("holidays", {})
    labels, marked_columns = [], []
    for day in range(1, day_count + 1):
        when = date(sheet["year"], sheet["month"], day)
        kind = calendar_kind(when, holidays)
        label = (str(day), WEEKDAYS[when.weekday()])
        if holidays:
            label += (calendar_mark(holidays.get(day)),)
        labels.append(label)
        if kind in CALENDAR_FILLS:
            marked_columns.append((first + day - 1, kind))
    return labels, tuple(marked_columns)


def _header_labels(sheet):
    org = _value(sheet.get("organization"))
    department = _value(sheet.get("department"))
    title = _value(sheet.get("title"))
    labels = [org, department]
    month = MONTHS[sheet["month"]]
    period_titles = {month, f"{month}{sheet['year']}", f"{month}{sheet['year'] % 100:02}"}
    if title and title.casefold() not in {label.casefold() for label in labels}:
        compact_title = title.casefold().replace(" ", "")
        if compact_title not in period_titles and not title.casefold().replace("ё", "е").startswith("табель учета рабочего времени"):
            labels.append(title)
    labels.append(sheet.get("print_scope", ""))
    return [line for label in labels for line in _wrap(label, WIDTH - 184, 9)]


def _draw_header(canvas, sheet, title, labels):
    _paint(canvas, title, MARGIN, 20, size=20, font=BOLD)
    period = f"{MONTHS[sheet['month']].capitalize()} {sheet['year']}"
    right = PAGE_WIDTH - MARGIN
    _paint(canvas, period, right, 20, size=14, font=BOLD, align="right")
    document_date = _display_date(sheet.get("document_date"))
    if document_date:
        _paint(canvas, f"Дата составления {document_date}", right, 40, size=8, align="right", color=MUTED)
    if sheet.get("okpo"):
        _paint(canvas, f"ОКПО {sheet['okpo']}", right, 53, size=8, align="right", color=MUTED)
    for i, label in enumerate(labels):
        _paint(canvas, label, MARGIN, 48 + i * 12, size=9, color=MUTED)


def _pages(groups, capacity):
    pages = [[]]
    used = 0
    for group in groups:
        height = sum(row.height for row in group)
        if pages[-1] and used + height > capacity:
            pages.append([])
            used = 0
        pages[-1].extend(group)
        used += height
    return pages


def _category_amounts(records, key, included):
    return [record.get(key, 0) if included is None or bool(record.get("holiday_included")) == included
            else 0 for record in records]


def _individual_breakdown(employee, day_count, width):
    records = [employee.get("days", {}).get(day, {}) for day in range(1, day_count + 1)]
    if not any(record.get("night") or record.get("overtime") or record.get("holiday") for record in records):
        return []
    rows = []
    for key, label, included in CATEGORIES:
        amounts = _category_amounts(records, key, included)
        if any(amounts):
            cells = [(), _wrap(label, width), ()] + [(_day_time(minutes),) for minutes in amounts]
            cells += [(), (_hours(sum(amounts)),), (), (), (), ()]
            rows.append(_Row(cells))
    return rows


def _section_main(sheet, day_count, daily):
    fixed_left = [20, 154, 43]
    fixed_right = [29, 34, 30, 30, 32, 31]
    day_width = (WIDTH - sum(fixed_left) - sum(fixed_right)) / day_count
    days, weekend = _calendar(sheet, day_count, len(fixed_left))
    first_total = len(fixed_left) + day_count
    grid = _Grid(fixed_left + [day_width] * day_count + fixed_right,
                 ["№", ("Сотрудник", "Должность"), ("Табельный", "номер")] + days
                 + ["Дни", "Всего", "Дневн.", "Ночн.", "Сверх.", "Празд."],
                 (1,), weekend, ((0, 3, "Сотрудники"), (3, first_total, "Дни месяца и отметки"),
                                 (first_total, first_total + 6, "Итоги за месяц")),
                 tuple(range(3, first_total)))
    groups, notes, used_codes = [], [], set()
    included = False
    for index, employee in enumerate(sheet["rows"], 1):
        name = _wrap(employee["name"], fixed_left[1] - 8, font=BOLD)
        cells = [(str(index),), name + _wrap(employee.get("position"), fixed_left[1] - 8, size=7.2),
                 _wrap(employee.get("number"), fixed_left[2] - 2)]
        for day in range(1, day_count + 1):
            record = employee.get("days", {}).get(day, {})
            time = _day_time(total_minutes(record))
            code = _value(record.get("code"))
            if not time and not code and record.get("holiday"):
                code = "РВ"
            if code:
                used_codes.add(code)
            full_code = pdfmetrics.stringWidth(code, NORMAL, 6) > day_width - 2
            note = str(record.get("note") or "").strip()
            if note or full_code:
                notes.append((f"{day:02}.{sheet['month']:02}", str(index), employee["name"], code, note))
            code = "*" if full_code else (f"{code}*" if note else code)
            if pdfmetrics.stringWidth(code, NORMAL, 6) > day_width - 2:
                code = "*"
            cells.append(tuple(part for part in (time, code) if part))
            included |= bool(record.get("holiday_included") and record.get("holiday"))
        summary = summarize(employee)
        for key in TOTAL_KEYS:
            cells.append((str(summary[key]) if key == "worked_days" else _hours(summary[key]),))
        group = [_Row(cells, name_lines=len(name))]
        if len(sheet["rows"]) == 1:
            group.extend(_individual_breakdown(employee, day_count, fixed_left[1] - 8))
        groups.append(group)
    count = len(groups)
    totals = {key: sum(day.get(key, 0) for day in daily) for key in TOTAL_KEYS}
    total_cells = [(), (f"Итого по табелю · {count} чел.",), ()]
    total_cells.extend((_hours(day.get("total", 0)),) for day in daily)
    total_cells.extend((str(totals[key]) if key == "worked_days" else _hours(totals[key]),)
                       for key in TOTAL_KEYS)
    final_rows = []
    daily_absences = [sum(day.get("absences", {}).values()) for day in daily]
    absence_count = sum(daily_absences)
    if absence_count:
        cells = [(), ("Неявки по дням",), ()] + [(str(count),) for count in daily_absences]
        cells.extend([(str(absence_count),)] + [()] * (len(TOTAL_KEYS) - 1))
        final_rows.append(_Row(cells, strong=True))
    final_rows.append(_Row(total_cells, strong=True))
    return grid, groups, final_rows, notes, used_codes, included


def _section_categories(sheet, day_count, daily):
    left = [20, 146, 106]
    end = 47
    day_width = (WIDTH - sum(left) - end) / day_count
    days, weekend = _calendar(sheet, day_count, len(left))
    start_total = 3 + day_count
    grid = _Grid(left + [day_width] * day_count + [end],
                 ["№", "Сотрудник", "Вид времени"] + days + ["Итого"], (1, 2), weekend,
                 ((0, 3, "Сотрудники"), (3, start_total, "Часы по дням месяца"),
                  (start_total, start_total + 1, "Часы")), tuple(range(3, start_total)))
    special_hours = any(day.get("night") or day.get("overtime") or day.get("holiday") for day in daily)
    if not special_hours or len(sheet["rows"]) == 1:
        return grid, []
    groups = []
    bucket_totals = [[0] * day_count for _ in CATEGORIES]
    for index, employee in enumerate(sheet["rows"], 1):
        records = [employee.get("days", {}).get(day, {}) for day in range(1, day_count + 1)]
        group = []
        for (key, label, included), totals in zip(CATEGORIES, bucket_totals):
            amounts = _category_amounts(records, key, included)
            if not any(amounts):
                continue
            for day, minutes in enumerate(amounts):
                totals[day] += minutes
            identity = [(str(index),), _wrap(employee["name"], left[1] - 8)] if not group else [(), ()]
            cells = identity + [_wrap(label, left[2] - 8)]
            cells.extend((_day_time(value),) for value in amounts)
            cells.append((_hours(sum(amounts)),))
            group.append(_Row(cells))
        if group:
            groups.append(group)
    rollup = [(label, totals) for (_, label, _), totals in zip(CATEGORIES, bucket_totals)]
    rollup.append(("Всего отработано", [day.get("total", 0) for day in daily]))
    final_rows = []
    for label, totals in rollup:
        title = ("Итого по табелю",) if not final_rows else ()
        cells = [(), title, _wrap(label, left[2] - 8, font=BOLD)]
        cells.extend((_hours(minutes),) for minutes in totals)
        cells.append((_hours(sum(totals)),))
        final_rows.append(_Row(cells, strong=True))
    if groups:
        groups[-1].extend(final_rows)
    return grid, groups


def _section_notes(sheet, notes):
    widths = [46, 24, 151, 105, WIDTH - 326]
    grid = _Grid(widths, ["Дата", "№", "Сотрудник", "Код", "Примечание"], (2, 3, 4))
    if _value(sheet.get("notes")):
        notes = [("", "", "К табелю в целом", "", sheet["notes"]), *notes]
    groups = []
    for when, number, person, code, note in notes:
        content = tuple(line for paragraph in str(note).splitlines()
                        for line in _wrap(paragraph, widths[4] - 8))
        chunks = [content[i:i + 18] for i in range(0, len(content), 18)] or [()]
        for chunk in chunks:
            groups.append([_Row([(when,), (number,), _wrap(person, widths[2] - 8),
                                 _wrap(code, widths[3] - 8), chunk])])
    return grid, groups


def _section_absences(sheet):
    if len(sheet["rows"]) == 1:
        return None, []
    counts = [(index, employee, summarize(employee)["absences"])
              for index, employee in enumerate(sheet["rows"], 1)]
    codes = sorted({code for _, _, tally in counts for code in tally})
    if not codes:
        return None, []
    first = [20, 200, 56]
    code_width = min(108, (WIDTH - sum(first) - 42) / len(codes))
    headings = []
    for code in codes:
        labels = _wrap(CODES.get(code, code), code_width - 2, size=6.1)
        headings.append((code, " ".join(labels)) if len(labels) == 1 else (code,))
    grid = _Grid(first + [code_width] * len(codes) + [42],
                 ["№", "Сотрудник", ("Табельный", "номер"), *headings, "Всего"], (1,),
                 bands=((0, 3, "Сотрудники"), (3, 4 + len(codes), "Дни неявок")))
    totals = {code: 0 for code in codes}
    groups = []
    for index, employee, tally in counts:
        if not tally:
            continue
        cells = [(str(index),), _wrap(employee["name"], first[1] - 8),
                 _wrap(employee.get("number"), first[2] - 2)]
        for code in codes:
            count = tally[code]
            totals[code] += count
            cells.append((str(count),) if count else ())
        cells.append((str(sum(tally.values())),))
        groups.append([_Row(cells)])
    groups[-1].append(_Row([(), ("Итого",), ()] + [(str(totals[code]),) for code in codes]
                           + [(str(sum(totals.values())),)], strong=True))
    return grid, groups


def _summary_lines(codes, included, has_notes):
    time_note = "Время в часах и минутах. Итоги показаны по датам и за месяц."
    if codes.intersection(ABSENCES):
        time_note += " «Неявки по дням» считает сотрудников с отметкой о неявке на каждую дату."
    labels = [time_note]
    if included:
        labels.append("Праздничные часы, уже учтённые в дневных или ночных, повторно в графу «Всего» не входят.")
    if has_notes:
        labels.append("Ячейка со звёздочкой (*) раскрыта на листе примечаний.")
    known_codes = sorted(codes.intersection(CODES))
    if known_codes:
        code_list = "  ·  ".join(f"{code} - {CODES[code]}" for code in known_codes)
        labels.extend(_wrap(code_list, WIDTH, 7.5))
    if codes.difference(CODES):
        labels.append("Остальные обозначения сохранены из табеля.")
    return labels


def _calendar_summary(sheet):
    entries = sheet.get("holidays", {})
    if not entries:
        return [], []
    labels = ["Календарь. П — праздник, В — перенос выходного, Р — рабочий день, −1 — на час короче."]
    names = [(day, info) for day, info in sorted(entries.items()) if _value(info.get("name"))]
    inline = "  ·  ".join(f"{day:02}.{sheet['month']:02} {_value(info['name'])}" for day, info in names)
    if len(inline) <= 160:
        labels.extend(_wrap(inline, WIDTH, 7.5))
        return labels, []
    labels.append("Названия отмеченных дат приведены в примечаниях.")
    return labels, [(f"{day:02}.{sheet['month']:02}", "", "Календарь", calendar_mark(info),
                     info["name"]) for day, info in names]


def _signature(canvas, top, x, title, name):
    _paint(canvas, title, x, top, size=8, font=BOLD)
    _paint(canvas, _value(name), x, top + 15, size=8, width=190)
    _line(canvas, x, top + 27, x + 190, top + 27)
    _line(canvas, x + 205, top + 27, x + 307, top + 27)
    _paint(canvas, "Фамилия, инициалы", x, top + 29, size=6.8, color=MUTED)
    _paint(canvas, "Подпись", x + 205, top + 29, size=6.8, color=MUTED)


def _write_pdf(sheet, output):
    _register_fonts()
    day_count = month_days(sheet["year"], sheet["month"])
    by_date = daily_totals(sheet["rows"])
    daily = [by_date.get(day, {}) for day in range(1, day_count + 1)]
    labels = _header_labels(sheet)
    top = max(70, 51 + len(labels) * 12)
    main_grid, groups, final_rows, notes, codes, included = _section_main(sheet, day_count, daily)
    summary = _summary_lines(codes, included, bool(notes))
    calendar_lines, calendar_notes = _calendar_summary(sheet)
    summary.extend(calendar_lines)
    if len(sheet["rows"]) == 1:
        absences = summarize(sheet["rows"][0])["absences"]
        if absences:
            counts = "  ·  ".join(f"{code} {count} дн." for code, count in sorted(absences.items()))
            summary.extend(_wrap(f"Неявки за месяц • {counts}", WIDTH, 7.5))
    capacity = BODY_BOTTOM - top - main_grid.header_height
    pack = _pages(groups, capacity)
    tail_space = sum(row.height for row in final_rows) + len(summary) * 11 + 53
    last_space = capacity - tail_space
    last_height = sum(row.height for row in pack[-1])
    if last_height > last_space:
        keep = []
        remaining = min(last_height / 2, last_space)
        if pack[-1]:
            remaining = min(last_space, max(remaining, pack[-1][-1].height))
        while pack[-1] and pack[-1][-1].height <= remaining:
            row = pack[-1].pop()
            keep.insert(0, row)
            remaining -= row.height
        pack.append(keep)
    sections = [("Табель учёта рабочего времени", main_grid, rows, i == len(pack) - 1)
                for i, rows in enumerate(pack)]
    for title, (grid, groups) in (
        ("Детализация рабочего времени", _section_categories(sheet, day_count, daily)),
        ("Сводка неявок", _section_absences(sheet)),
        ("Примечания к табелю", _section_notes(sheet, [*calendar_notes, *notes])),
    ):
        if groups:
            sections.extend((title, grid, rows, False)
                            for rows in _pages(groups, BODY_BOTTOM - top - grid.header_height))

    canvas = Canvas(str(output), pagesize=(PAGE_WIDTH, PAGE_HEIGHT), pageCompression=1)
    canvas.setTitle(f"Табель учёта рабочего времени · {MONTHS[sheet['month']]} {sheet['year']}")
    previous_title = None
    for page_no, (title, grid, rows, final_main) in enumerate(sections, 1):
        if title != previous_title:
            page_key = f"section-{page_no}"
            canvas.bookmarkPage(page_key)
            canvas.addOutlineEntry(title, page_key)
            previous_title = title
        _draw_header(canvas, sheet, title, labels)
        bottom = grid.render(canvas, top, rows + final_rows if final_main else rows)
        if final_main:
            for i, label in enumerate(summary):
                _paint(canvas, label, MARGIN, bottom + 8 + i * 11, size=7.5, color=MUTED)
            sign_y = bottom + 15 + len(summary) * 11
            _signature(canvas, sign_y, MARGIN, "Табель составил(а)", sheet.get("prepared_by"))
            _signature(canvas, sign_y, MARGIN + WIDTH / 2, "Табель утвердил(а)", sheet.get("approved_by"))
        _line(canvas, MARGIN, PAGE_HEIGHT - 30, PAGE_WIDTH - MARGIN, PAGE_HEIGHT - 30)
        if len(sections) > len(pack):
            main_range = f"страницы 1-{len(pack)}" if len(pack) > 1 else "страница 1"
            _paint(canvas, f"Основная форма · {main_range}", MARGIN,
                   PAGE_HEIGHT - 24, size=8, color=MUTED)
        _paint(canvas, f"Страница {page_no} из {len(sections)}", PAGE_WIDTH - MARGIN,
               PAGE_HEIGHT - 24, size=8, align="right", color=MUTED)
        canvas.showPage()
    canvas.save()


def select_print_sheet(sheet, row_ids=None, scope=""):
    """Assemble a report snapshot in roster order, with notes from its own scope."""
    rows = sheet["rows"]
    if row_ids is not None:
        identifiers = set(row_ids)
        rows = [row for row in rows if row["id"] in identifiers]
        if not rows or {row["id"] for row in rows} != identifiers:
            raise ValueError("Выберите сотрудников из открытого табеля.")
    result = {**sheet, "rows": rows, "print_scope": scope}
    if len(rows) != len(sheet["rows"]):
        result["notes"] = ""
    return deepcopy(result)


def export_pdf(sheet, destination):
    """Save the full timesheet and any associated details to a PDF file."""
    target = Path(destination)
    with NamedTemporaryFile(dir=target.parent, prefix=".tabel-", suffix=".pdf", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        _write_pdf(sheet, temporary)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def open_pdf(path):
    """Open the PDF viewer where the user can select printer and settings."""
    path = Path(path).resolve()
    try:
        os.startfile(path)
        return
    except OSError as error:
        root = Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)"))
        edge = root / "Microsoft" / "Edge" / "Application" / "msedge.exe"
        if edge.is_file():
            subprocess.Popen([str(edge), path.as_uri()], creationflags=subprocess.CREATE_NO_WINDOW)
            return
        raise OSError("Не удалось открыть PDF. Выберите программу просмотра PDF в параметрах Windows.") from error


def preview_pdf(sheet):
    """Generate a temporary PDF and open it for preview and printing."""
    global _preview_dir
    if _preview_dir is None:
        _preview_dir = TemporaryDirectory(prefix="Tabel-preview-", ignore_cleanup_errors=True)
    with NamedTemporaryFile(dir=_preview_dir.name, prefix="Табель-", suffix=".pdf", delete=False) as handle:
        path = Path(handle.name)
    try:
        export_pdf(sheet, path)
        open_pdf(path)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return path
