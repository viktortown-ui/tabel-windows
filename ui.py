from __future__ import annotations

import calendar
import csv
import ctypes
import io
import json
import os
import tkinter as tk
from collections import Counter
from ctypes import wintypes
from datetime import date
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter.font import Font

from domain import (CODES, calendar_kind, check_sheet, daily_totals, day_label, format_hours, normalize_day,
                    parse_hours, rule_matches, summarize, total_minutes, totals_for_rows)
from production_calendar import calendar_mark
from schedules import PALETTE, day_kind, load_actions, load_palette, plan_action, text_color


MONTHS = (
    "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь", "Июль",
    "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь",
)
WEEKDAYS = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
NAVY = "#142840"
INK = "#182C42"
MUTED = "#536980"
ACCENT = "#09685F"
ACCENT_DARK = "#07554D"
BG = "#EDF3F8"
PAPER = "#FFFFFF"
LINE = "#DFE8F0"
WEEKEND = "#EFF2F8"
WEEKEND_HEADER = "#CAD4F5"
SUNDAY_HEADER = "#D9CFF7"
HOLIDAY = "#FFEEE0"
HOLIDAY_HEADER = "#FFD0A8"
WORKING_HEADER = "#BEE9D4"
SELECT = "#A7DFD4"
FONT = "Segoe UI"
HOUR_FIELDS = (("regular", "Явка"), ("night", "Ночные"), ("overtime", "Сверхурочные"), ("holiday", "РВ"))
ACTION_MODES = {"Только пустые": "blank", "Заменить": "replace", "Добавить": "add"}


def period_text(sheet):
    return f"{MONTHS[sheet['month'] - 1]} {sheet['year']}"


def identity_text(sheet):
    return " · ".join(dict.fromkeys(value for value in (sheet.get("department"), sheet.get("organization")) if value))


def fit_text(text, font, width):
    if font.measure(text) <= width:
        return text
    while text and font.measure(text + "…") > width:
        text = text[:-1]
    return text.rstrip() + "…"


def setup_styles(root):
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", font=(FONT, 10), foreground=INK, background=BG)
    style.configure("TFrame", background=BG)
    style.configure("Paper.TFrame", background=PAPER)
    style.configure("TLabel", background=BG, foreground=INK)
    style.configure("Muted.TLabel", background=BG, foreground=MUTED)
    style.configure("Title.TLabel", background=BG, foreground=INK, font=(FONT, 22, "bold"))
    style.configure("TButton", background=PAPER, bordercolor="#CBD8E4", padding=(10, 7))
    style.configure("Compact.TButton", padding=(7, 6))
    style.configure("TMenubutton", background=PAPER, bordercolor="#CBD8E4", padding=(8, 6))
    style.map("TMenubutton", background=[("active", "#E2EDF6")])
    style.map("TButton", background=[("disabled", "#E7EDF2"), ("active", "#E2EDF6")],
              foreground=[("disabled", "#7F8D9C")])
    style.configure("Accent.TButton", background=ACCENT, foreground=PAPER, bordercolor=ACCENT)
    style.map("Accent.TButton", background=[("disabled", "#E7EDF2"), ("active", ACCENT_DARK)],
              foreground=[("disabled", "#7F8D9C"), ("active", PAPER)])
    style.configure("TEntry", fieldbackground=PAPER, bordercolor="#CBD8E4", padding=5)
    style.configure("TCombobox", fieldbackground=PAPER, bordercolor="#CBD8E4", padding=5)
    style.map("TCombobox", fieldbackground=[("readonly", PAPER)], selectbackground=[("readonly", PAPER)],
              selectforeground=[("readonly", INK)])
    style.configure("TSpinbox", fieldbackground=PAPER, bordercolor="#CBD8E4", padding=5)
    style.configure("Treeview", background=PAPER, fieldbackground=PAPER, bordercolor=LINE,
                    rowheight=30, font=(FONT, 10))
    style.configure("Treeview.Heading", background="#E3EDF5", foreground=INK, font=(FONT, 10, "bold"))
    style.map("Treeview", background=[("selected", SELECT)], foreground=[("selected", INK)])
    style.configure("TScrollbar", background="#BCD0E0", troughcolor=BG, bordercolor=LINE,
                    arrowcolor=INK)


class TimesheetGrid(ttk.Frame):
    header_height = 48
    row_height = 34
    footer_height = 42
    left_width = 244
    right_width = 78

    def __init__(self, parent, on_selection, on_edit, on_staff, on_input, on_fill, on_undo, on_totals, on_calendar, on_payroll):
        super().__init__(parent, style="Paper.TFrame")
        self.on_selection = on_selection
        self.on_edit = on_edit
        self.on_staff = on_staff
        self.on_input = on_input
        self.on_fill = on_fill
        self.on_undo = on_undo
        self.on_totals = on_totals
        self.on_calendar = on_calendar
        self.on_payroll = on_payroll
        self.local_clipboard = None
        self.rows = []
        self.dates = []
        self.daily = []
        self.scope = ""
        self.total = 0
        self.palette = {}
        self.holidays = {}
        self.selection = None
        self.anchor = None
        self.dragging = False
        self.x_offset = self.y_offset = 0
        self.day_width = 33
        self.canvas = tk.Canvas(self, background=PAPER, highlightthickness=2,
                                highlightcolor=ACCENT, highlightbackground=LINE, takefocus=1)
        self.yscroll = ttk.Scrollbar(self, orient="vertical", command=self.scroll_y)
        self.xscroll = ttk.Scrollbar(self, orient="horizontal", command=self.scroll_x)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.yscroll.grid(row=0, column=1, sticky="ns")
        self.xscroll.grid(row=1, column=0, sticky="ew")
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self.canvas.bind("<Configure>", lambda _event: self.paint())
        self.canvas.bind("<Button-1>", self.click)
        self.canvas.bind("<Shift-Button-1>", lambda event: self.click(event, extend=True))
        self.canvas.bind("<B1-Motion>", self.drag)
        self.canvas.bind("<ButtonRelease-1>", lambda _event: setattr(self, "dragging", False))
        self.canvas.bind("<Double-Button-1>", self.activate)
        self.canvas.bind("<Button-3>", self.context_menu)
        self.canvas.bind("<Motion>", self.update_cursor)
        self.canvas.bind("<MouseWheel>", self.wheel)
        self.canvas.bind("<Shift-MouseWheel>", lambda event: self.wheel(event, horizontal=True))
        self.canvas.bind("<KeyPress>", self.keypress)

    def set_data(self, rows, dates, daily=None, scope="", keep_selection=True):
        previous = None
        previous_anchor = None
        previous_range = []
        if keep_selection and self.selection:
            row, day = self.selection
            if row < len(self.rows):
                previous = (self.rows[row]["id"], day)
            if self.anchor and self.anchor[0] < len(self.rows):
                anchor_row, anchor_day = self.anchor
                previous_anchor = self.rows[anchor_row]["id"], anchor_day
                lo, hi = sorted((row, anchor_row))
                previous_range = [item["id"] for item in self.rows[lo:hi + 1]]
        self.rows = rows
        self.dates = dates
        self.daily = daily if daily is not None else []
        self.scope = scope
        self.total = sum(item["total"] for item in self.daily)
        self.selection = self.anchor = None
        if previous is None:
            self.x_offset = self.y_offset = 0
        else:
            indexes = {record["id"]: index for index, record in enumerate(self.rows)}
            if previous[0] in indexes:
                self.selection = (indexes[previous[0]], min(previous[1], len(dates) - 1))
                self.anchor = self.selection
                if previous_anchor and previous_anchor[0] in indexes:
                    anchor_row = indexes[previous_anchor[0]]
                    lo, hi = sorted((self.selection[0], anchor_row))
                    if previous_range == [item["id"] for item in self.rows[lo:hi + 1]]:
                        self.anchor = (anchor_row, min(previous_anchor[1], len(dates) - 1))
        self.paint()
        self.on_selection()

    def visible_sizes(self):
        return (max(1, self.canvas.winfo_width() - self.left_width - self.right_width),
                max(1, self.footer_top() - self.header_height))

    def footer_top(self):
        return self.canvas.winfo_height() - (self.footer_height if self.dates else 0)

    def day_at(self, x):
        if self.left_width <= x < self.canvas.winfo_width() - self.right_width:
            day = (x - self.left_width + self.x_offset) // self.day_width
            if 0 <= day < len(self.dates):
                return day
        return -1

    def _scroll(self, axis, *args):
        horizontal = axis == "x"
        offset_attr = f"{axis}_offset"
        offset = getattr(self, offset_attr)
        total = len(self.dates) * self.day_width if horizontal else len(self.rows) * self.row_height
        visible = self.visible_sizes()[0 if horizontal else 1]
        unit = self.day_width if horizontal else self.row_height
        if args[0] == "moveto":
            offset = round(float(args[1]) * total)
        elif args[1] == "pages":
            offset += int(args[0]) * max(unit, visible - unit)
        else:
            offset += int(args[0]) * unit
        setattr(self, offset_attr, min(max(0, offset), max(0, total - visible)))
        self.paint()

    def scroll_x(self, action, *args):
        self._scroll("x", action, *args) if action == "moveto" else self._scroll("x", *args)

    def scroll_y(self, action, *args):
        self._scroll("y", action, *args) if action == "moveto" else self._scroll("y", *args)

    def wheel(self, event, horizontal=False):
        self._scroll("x" if horizontal else "y", -int(event.delta / 120) * 3, "units")
        return "break"

    def pick(self, x, y):
        row = (y - self.header_height + self.y_offset) // self.row_height
        if not self.header_height <= y < self.footer_top() or not 0 <= row < len(self.rows):
            return None
        return row, self.day_at(x)

    def update_cursor(self, event):
        on_day_total = self.dates and event.y >= self.footer_top()
        on_person_total = event.x >= self.canvas.winfo_width() - self.right_width and self.pick(event.x, event.y)
        on_calendar = event.y < self.header_height and self.day_at(event.x) >= 0
        cursor = "hand2" if on_day_total or on_person_total or on_calendar else ""
        if self.canvas.cget("cursor") != cursor:
            self.canvas.configure(cursor=cursor)

    def click(self, event, extend=False):
        self.canvas.focus_set()
        self.dragging = False
        if event.y < self.header_height:
            day = self.day_at(event.x)
            if day >= 0:
                self.on_calendar(day + 1)
            return "break"
        if self.dates and event.y >= self.footer_top():
            day = self.day_at(event.x)
            self.on_totals(day=day + 1 if day >= 0 else None, visible=True)
            return "break"
        cell = self.pick(event.x, event.y)
        if cell is not None:
            self.select(*cell, extend=extend)
            self.dragging = cell[1] >= 0
            if event.x >= self.canvas.winfo_width() - self.right_width:
                self.on_totals(row=self.rows[cell[0]])
        return "break"

    def drag(self, event):
        if self.dragging:
            cell = self.pick(event.x, event.y)
            if cell and cell[1] >= 0 and cell != self.selection:
                self.select(*cell, extend=True)
        return "break"

    def activate(self, event=None, *, cell=None):
        if cell is None:
            cell = self.pick(event.x, event.y) if event else self.selection
        if cell:
            self.select(*cell)
            row, day = cell
            if day < 0:
                self.on_staff(self.rows[row])
            else:
                self.on_edit(self.rows[row], day + 1)
        return "break"

    def context_menu(self, event):
        cell = self.pick(event.x, event.y)
        if cell is None:
            return
        if cell not in self.selected_cells():
            self.select(*cell)
        row, day = cell
        menu = tk.Menu(self, tearoff=False)
        if day < 0:
            menu.add_command(label="Карточка сотрудника", command=lambda: self.on_staff(self.rows[row]))
            menu.add_command(label="Итоги сотрудника", command=lambda: self.on_totals(row=self.rows[row]))
            menu.add_command(label="Расчёт зарплаты…", command=lambda: self.on_payroll(self.rows[row]["id"]))
        else:
            menu.add_command(label="Изменить отметку", command=lambda: self.activate(cell=cell))
            menu.add_command(label="Заполнить выделение", command=self.on_fill)
            menu.add_command(label="Итоги дня", command=lambda: self.on_totals(day=day + 1, visible=True))
            menu.add_separator()
            menu.add_command(label="Копировать", command=self.copy)
            menu.add_command(label="Вставить", command=self.paste)
            menu.add_command(label="Очистить", command=lambda: self.on_input(self.selected_cells(), ""))
        self.canvas.focus_set()
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def select(self, row, day, *, extend=False):
        if not extend or self.anchor is None or min(self.anchor[1], day) < 0:
            self.anchor = (row, day)
        self.selection = (row, day)
        visible_x, visible_y = self.visible_sizes()
        self.y_offset = min(max(self.y_offset, (row + 1) * self.row_height - visible_y), row * self.row_height)
        if day >= 0:
            self.x_offset = min(max(self.x_offset, (day + 1) * self.day_width - visible_x), day * self.day_width)
        self.paint()
        self.on_selection()

    def selected_cells(self):
        if self.selection is None or self.selection[1] < 0:
            return []
        row, day = self.selection
        row1, day1 = self.anchor
        return [(r, d) for r in range(min(row, row1), max(row, row1) + 1)
                for d in range(min(day, day1), max(day, day1) + 1)]

    def copy(self):
        cells = self.selected_cells()
        if not cells:
            return "break"
        lines = {}
        details = {}
        for row, day in cells:
            lines.setdefault(row, []).append(self.rows[row]["days"].get(day + 1, {}).get("copy", ""))
            details.setdefault(row, []).append(self.rows[row]["days"].get(day + 1, {}).get("raw", {}))
        output = io.StringIO(newline="")
        csv.writer(output, delimiter="\t", lineterminator="\n").writerows(lines.values())
        raw = output.getvalue()
        self.clipboard_clear()
        self.clipboard_append(raw)
        self.local_clipboard = (raw.replace("\r\n", "\n"), list(details.values()))
        return "break"

    def paste(self):
        cells = self.selected_cells()
        if not cells:
            return "break"
        try:
            raw = self.clipboard_get()
        except tk.TclError:
            return "break"
        raw = raw.replace("\r\n", "\n")
        if self.local_clipboard and self.local_clipboard[0] == raw:
            values = self.local_clipboard[1]
        else:
            values = list(csv.reader(io.StringIO(raw), delimiter="\t"))
        if len(values) == 1 and len(values[0]) == 1:
            self.on_input(cells, values[0][0])
        elif values:
            row, day = cells[0]
            if row + len(values) > len(self.rows) or day + max(map(len, values)) > len(self.dates):
                messagebox.showwarning("Вставить отметки", "Выделенная область выходит за пределы табеля.", parent=self)
                return "break"
            self.on_input([(row + i, day + j, value) for i, line in enumerate(values)
                           for j, value in enumerate(line)], None)
        return "break"

    def keypress(self, event):
        if not self.rows:
            return
        key = event.keysym
        ctrl = bool(event.state & 0x4)
        shift = bool(event.state & 0x1)
        if ctrl and (key.lower() == "c" or event.keycode == 67):
            return self.copy()
        if ctrl and (key.lower() == "v" or event.keycode == 86):
            return self.paste()
        if ctrl and (key.lower() == "z" or event.keycode == 90):
            self.on_undo()
            return "break"
        row, day = self.selection or (0, 0)
        moves = {"Left": (0, -1), "Right": (0, 1), "Up": (-1, 0), "Down": (1, 0),
                 "Prior": (-max(1, self.visible_sizes()[1] // self.row_height), 0),
                 "Next": (max(1, self.visible_sizes()[1] // self.row_height), 0)}
        if key == "F3" and self.selection:
            self.on_totals(row=self.rows[row])
        elif key in moves:
            dr, dd = moves[key] if self.selection else (0, 0)
            self.select(min(max(row + dr, 0), len(self.rows) - 1),
                        min(max(day + dd, -1), len(self.dates) - 1), extend=shift)
        elif key in ("Home", "End"):
            self.select(row, 0 if key == "Home" else len(self.dates) - 1, extend=shift)
        elif key in ("Return", "KP_Enter", "F2"):
            if self.selection is None:
                self.select(0, 0 if self.dates else -1)
            return self.activate()
        elif key in ("Delete", "BackSpace") and self.selection and day >= 0:
            self.on_input(self.selected_cells(), "")
        elif not ctrl and event.char and event.char.isprintable() and self.selection and day >= 0:
            self.on_edit(self.rows[row], day + 1, event.char)
        else:
            return
        return "break"

    def staff_selected(self):
        return self.rows[self.selection[0]] if self.selection else None

    def paint(self):
        canvas = self.canvas
        canvas.delete("all")
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if width <= 1 or height <= 1:
            return
        visible_x, visible_y = self.visible_sizes()
        self.day_width = max(30, visible_x // max(len(self.dates), 1))
        days_width = len(self.dates) * self.day_width
        rows_height = len(self.rows) * self.row_height
        self.x_offset = min(self.x_offset, max(0, days_width - visible_x))
        self.y_offset = min(self.y_offset, max(0, rows_height - visible_y))
        self.xscroll.set(self.x_offset / max(1, days_width), min(1, (self.x_offset + visible_x) / max(1, days_width)))
        self.yscroll.set(self.y_offset / max(1, rows_height), min(1, (self.y_offset + visible_y) / max(1, rows_height)))

        def box(x1, y1, x2, y2, fill):
            canvas.create_rectangle(x1, y1, x2, y2, outline=LINE, fill=fill)

        def label(x, y, text, *, anchor="center", color=INK, size=9, bold=False):
            canvas.create_text(x, y, text=text, anchor=anchor, fill=color,
                               font=(FONT, size, "bold" if bold else "normal"))

        first_row = self.y_offset // self.row_height
        last_row = min(len(self.rows), first_row + visible_y // self.row_height + 2)
        first_day = self.x_offset // self.day_width
        last_day = min(len(self.dates), first_day + visible_x // self.day_width + 2)
        chosen = set(self.selected_cells())
        right = width - self.right_width
        shade = "#F7FAFD"
        day_kinds = [calendar_kind(dt, self.holidays) for dt in self.dates]
        weekend_color = self.palette.get("weekend", WEEKEND)
        for row in range(first_row, last_row):
            record = self.rows[row]
            y = self.header_height + row * self.row_height - self.y_offset
            bottom = y + self.row_height
            normal = PAPER if row % 2 == 0 else shade
            for day in range(first_day, last_day):
                x = self.left_width + day * self.day_width - self.x_offset
                cell = record["days"].get(day + 1, {})
                text = cell.get("text", "")
                extra = cell.get("extra", "")
                base = {"weekend": weekend_color, "holiday": HOLIDAY}.get(day_kinds[day], normal)
                fill = cell.get("fill") or base
                ink = cell.get("ink", INK)
                if (row, day) in chosen:
                    fill = SELECT
                    ink = INK
                box(x, y, x + self.day_width, bottom, fill)
                label(x + self.day_width / 2, y + (12 if extra else 16), text, bold=bool(text), color=ink,
                      size=8 if self.day_width < 36 and len(text) > 4 else 9)
                if extra:
                    label(x + self.day_width / 2, y + 25, extra, color=ink, size=7)
                if self.selection == (row, day):
                    canvas.create_rectangle(x + 1, y + 1, x + self.day_width - 1, bottom - 1,
                                            width=2, outline=ACCENT)
                if cell.get("note"):
                    canvas.create_polygon(x + self.day_width - 6, y + 1, x + self.day_width - 1, y + 1,
                                          x + self.day_width - 1, y + 6, fill=ink)
                if cell.get("rule") and (row, day) in chosen:
                    canvas.create_rectangle(x + 3, y + 3, x + 7, y + 7, fill=cell["rule"]["color"], outline="")
            selected_row = self.selection is not None and self.selection[0] == row
            box(0, y, self.left_width, bottom, SELECT if selected_row else normal)
            row_rule = record.get("rule")
            total_fill = row_rule["color"] if row_rule else SELECT if selected_row else normal
            total_ink = text_color(total_fill) if row_rule else INK
            box(right, y, width, bottom, total_fill)
            if record.get("group_color"):
                canvas.create_rectangle(2, y + 2, 6, bottom - 2, fill=record["group_color"], outline="")
            label(17, y + 16, str(record["index"]), color=MUTED, size=8)
            label(32, y + 10, record["name"], anchor="w", bold=True)
            label(32, y + 24, record.get("subtitle", ""), anchor="w", color=MUTED, size=8)
            label(right + self.right_width / 2, y + 11, record["total"], color=total_ink, bold=True)
            label(right + self.right_width / 2, y + 25, record.get("total_detail", ""),
                  color=total_ink if row_rule else MUTED, size=8)

        box(0, 0, width, self.header_height, "#E3EDF5")
        for day in range(first_day, last_day):
            x = self.left_width + day * self.day_width - self.x_offset
            dt = self.dates[day]
            kind = day_kinds[day]
            fill = {"holiday": HOLIDAY_HEADER, "working": WORKING_HEADER}.get(kind, "#E3EDF5")
            if kind == "weekend":
                fill = weekend_color if weekend_color != PALETTE["weekend"] else SUNDAY_HEADER if dt.weekday() == 6 else WEEKEND_HEADER
            color = text_color(fill)
            box(x, 0, x + self.day_width, self.header_height, fill)
            label(x + self.day_width / 2, 16, str(dt.day), color=color, bold=True)
            mark = calendar_mark(self.holidays.get(dt.day))
            caption = f"{WEEKDAYS[dt.weekday()]} {mark}".strip()
            label(x + self.day_width / 2, 34, caption, color=color, size=8)
            if self.selection and self.selection[1] == day:
                canvas.create_line(x + 3, self.header_height - 3, x + self.day_width - 3, self.header_height - 3,
                                   fill=color, width=3)
        box(0, 0, self.left_width, self.header_height, "#E3EDF5")
        box(right, 0, width, self.header_height, "#E3EDF5")
        label(17, 24, "№", color=MUTED, size=8)
        label(32, 24, "Сотрудник", bold=True, anchor="w")
        label(right + self.right_width / 2, 24, "Итого, ч", bold=True)
        if self.dates:
            top = self.footer_top()
            box(0, top, width, height, "#D8EBEC")
            for day in range(first_day, last_day):
                x = self.left_width + day * self.day_width - self.x_offset
                if day >= len(self.daily):
                    break
                value = self.daily[day]
                hours = format_hours(value["total"]) if value.get("marked_days") else "—"
                day_rule = value.get("rule")
                fill = day_rule["color"] if day_rule else "#DDEFF0"
                ink = text_color(fill) if day_rule else INK
                box(x, top, x + self.day_width, height, fill)
                label(x + self.day_width / 2, top + 13, hours, color=ink, bold=True,
                      size=7 if self.day_width < 37 and len(hours) > 4 else 9)
                label(x + self.day_width / 2, top + 30, str(value["worked_days"]) if value["worked_days"] else "—",
                      color=ink if day_rule else MUTED, size=8)
            box(0, top, self.left_width, height, "#D8EBEC")
            box(right, top, width, height, "#D8EBEC")
            label(32, top + 13, "Итоги дней · часы / выходы", anchor="w", bold=True)
            label(32, top + 30, self.scope, anchor="w", color=MUTED, size=8)
            label(right + self.right_width / 2, top + 13, format_hours(self.total), bold=True)
            label(right + self.right_width / 2, top + 30, "За месяц", color=MUTED, size=8)
        if not self.rows:
            message = "По выбранному фильтру нет сотрудников" if self.scope.startswith("Найдено") else "В этом табеле пока нет сотрудников"
            label(width / 2, self.header_height + 54, message, color=MUTED, size=12)


def form_field(frame, row, label, variable, **options):
    ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", padx=(0, 14), pady=4)
    entry = ttk.Entry(frame, textvariable=variable, **options)
    entry.grid(row=row, column=1, sticky="ew", pady=4)
    frame.grid_columnconfigure(1, weight=1)
    return entry


def _dialog_work_area(parent, window):
    if parent._windowingsystem == "win32":
        class MonitorInfo(ctypes.Structure):
            _fields_ = (("size", wintypes.DWORD), ("monitor", wintypes.RECT),
                        ("work", wintypes.RECT), ("flags", wintypes.DWORD))

        user = ctypes.windll.user32
        monitor_from_window = user.MonitorFromWindow
        monitor_from_window.restype = wintypes.HMONITOR
        monitor = monitor_from_window(wintypes.HWND(int(parent.frame(), 0)), 2)
        info = MonitorInfo(ctypes.sizeof(MonitorInfo))
        if monitor and user.GetMonitorInfoW(wintypes.HMONITOR(monitor), ctypes.byref(info)):
            hwnd = wintypes.HWND(int(window.frame(), 0))
            frame = wintypes.RECT()
            style = user.GetWindowLongW(hwnd, -16)
            extended_style = user.GetWindowLongW(hwnd, -20)
            user.AdjustWindowRectEx(ctypes.byref(frame), style, False, extended_style)
            return (info.work.left, info.work.top, info.work.right, info.work.bottom,
                    frame.right - frame.left, frame.bottom - frame.top)
    return 0, 0, parent.winfo_screenwidth(), parent.winfo_screenheight(), 0, 0


def dialog(parent, title, width=560, height=None):
    window = tk.Toplevel(parent)
    window.withdraw()
    window.title(title)
    window.configure(background=BG)
    window.transient(parent)
    window.minsize(width, 180)
    body = ttk.Frame(window, padding=20)
    body.pack(fill="both", expand=True)
    previous_grab = parent.grab_current()

    def release(event):
        if event.widget is window and previous_grab and previous_grab.winfo_exists():
            previous_grab.grab_set()

    def reveal(focus=None):
        window.update_idletasks()
        left, top, right, bottom, border_w, border_h = _dialog_work_area(parent, window)
        w = min(max(window.winfo_reqwidth(), width), max(1, right - left - border_w))
        h = min(height or window.winfo_reqheight(), max(1, bottom - top - border_h))
        min_w, min_h = window.minsize()
        if w < min_w or h < min_h:
            window.minsize(min(min_w, w), min(min_h, h))
        outer_w, outer_h = w + border_w, h + border_h
        x = min(max(left, parent.winfo_rootx() + (parent.winfo_width() - outer_w) // 2), right - outer_w)
        y = min(max(top, parent.winfo_rooty() + (parent.winfo_height() - outer_h) // 2), bottom - outer_h)
        window.geometry(f"{w}x{h}+{x}+{y}")
        window.deiconify()
        window.wait_visibility()
        window.grab_set()
        if focus is not None:
            focus.focus_set()

    window.bind("<Escape>", lambda _event: window.destroy())
    window.bind("<Destroy>", release)
    return window, body, reveal


def actions(body):
    footer = ttk.Frame(body)
    footer.pack(fill="x", side="bottom", pady=(14, 0))
    return footer


def add_button(parent, title, command, *, side="left", primary=False, compact=False):
    style = "Accent.TButton" if primary else "Compact.TButton" if compact else "TButton"
    button = ttk.Button(parent, text=title, command=command, style=style)
    button.pack(side=side, padx=(0, 7) if side == "left" else (7, 0))
    return button


def add_menu(parent, title, entries, *, side="left", width=None):
    button = ttk.Menubutton(parent, text=title, width=width)
    menu = tk.Menu(button, tearoff=False)
    for label, command in entries:
        menu.add_command(label=label, command=command)
    button.configure(menu=menu)
    button.pack(side=side, padx=(0, 7) if side == "left" else (7, 0))
    return button


class TimesheetApp:
    def __init__(self, root, store):
        self.root = root
        self.store = store
        self.sheet = None
        self.undo_data = None
        self.undo_profiles = None
        self.palette = {}
        self.quick_actions = []
        self.quick_buttons = []
        self.quick_menu_button = None
        self.group_filter = None
        self.group_options = []
        self.cell_rules = []
        self.root.title("Табель рабочего времени")
        self.root.configure(background=BG)
        self.root.minsize(960, 600)
        self.root.geometry("1320x760")
        try:
            self.root.state("zoomed")
        except tk.TclError:
            pass
        setup_styles(root)
        self.staff_name_font = Font(root, family=FONT, size=9, weight="bold")
        self.staff_subtitle_font = Font(root, family=FONT, size=8)
        self.search = tk.StringVar(root)
        self.period = tk.StringVar(root, "Табель рабочего времени")
        self.subtitle = tk.StringVar(root, "Создайте табель или загрузите данные из Excel.")
        self.status = tk.StringVar(root, "Локальная база")
        self.selection_text = tk.StringVar(root, "")
        self.action_mode = tk.StringVar(root, next(iter(ACTION_MODES)))
        self.build()
        self.refresh_settings()
        self.search.trace_add("write", lambda *_: self.refresh_grid(keep_selection=False))
        self.root.bind("<Control-KeyPress>", self.shortcut)
        self.root.bind("<Alt-KeyPress>", self.quick_shortcut)
        self.root.bind("<F1>", lambda _event: self.help())
        sheets = self.store.list_sheets()
        if sheets:
            remembered = self.store.last_sheet_id()
            sheet_ids = {entry["id"] for entry in sheets}
            latest = max(sheets, key=lambda entry: (entry["year"], entry["month"], entry["id"]))
            self.load(remembered if remembered in sheet_ids else latest["id"])
        else:
            self.refresh_grid()
        self.root.after_idle(self.grid.canvas.focus_set)

    def shortcut(self, event):
        key = {77: "m", 78: "n", 79: "o", 80: "p"}.get(event.keycode, event.keysym.lower())
        if key == "n":
            self.edit_sheet(new=True)
        elif key == "o":
            self.archive()
        elif key == "p" and self.sheet:
            self.print_dialog()
        elif key == "m" and self.sheet:
            self.open_next_month()
        else:
            return None
        return "break"

    def quick_shortcut(self, event):
        if event.keysym in tuple("12345") and self.grid.selected_cells():
            index = int(event.keysym) - 1
            if index < len(self.quick_actions):
                self.use_quick_action(self.quick_actions[index])
                return "break"
        return None

    def build(self):
        masthead = tk.Frame(self.root, background=NAVY, padx=19, pady=12)
        masthead.pack(fill="x")
        mark = tk.Label(masthead, text="Т", padx=9, pady=1, font=(FONT, 17, "bold"),
                        background="#B4E5D9", foreground=NAVY)
        mark.pack(side="left", padx=(0, 11))
        tk.Label(masthead, text="Табель рабочего времени", font=(FONT, 16, "bold"),
                 background=NAVY, foreground=PAPER).pack(side="left")
        tk.Button(masthead, text="Справка  F1", command=self.help, relief="flat", background="#28425F",
                  foreground=PAPER, activebackground="#3A5571", activeforeground=PAPER,
                  font=(FONT, 9, "bold"), padx=10, pady=5).pack(side="right")
        tk.Button(masthead, text="Настройки", command=self.open_settings, relief="flat", background="#28425F",
                  foreground=PAPER, activebackground="#3A5571", activeforeground=PAPER,
                  font=(FONT, 9, "bold"), padx=10, pady=5).pack(side="right", padx=(0, 7))
        self.rule_button = tk.Button(masthead, text="Подсветка", command=self.open_rules, relief="flat", background="#28425F",
                                     foreground=PAPER, activebackground="#3A5571", activeforeground=PAPER,
                                     disabledforeground="#B6C5D4", font=(FONT, 9, "bold"), padx=10, pady=5)
        self.rule_button.pack(side="right", padx=(0, 7))

        main = ttk.Frame(self.root, padding=(18, 13, 18, 10))
        main.pack(expand=True, fill="both")
        toolbar = ttk.Frame(main)
        toolbar.pack(fill="x")
        add_button(toolbar, "Новый табель", lambda: self.edit_sheet(new=True), primary=True)
        self.next_button = add_button(toolbar, "Следующий месяц", self.open_next_month, compact=True)
        add_button(toolbar, "Архив", self.archive, compact=True)
        add_menu(toolbar, "Данные", (("Импорт исходного Excel…", self.import_excel),
                    ("Импорт и экспорт таблиц…", self.open_exchange),
                    ("История начислений из Excel…", self.open_benefit_history_import),
                    ("Резервные копии…", self.backup_dialog)), width=8)
        add_button(toolbar, "Сотрудники", self.people, compact=True)
        self.plan_button = add_button(toolbar, "Графики", self.open_planner, compact=True)
        self.print_button = add_button(toolbar, "Печать / PDF", self.print_dialog, side="right", primary=True)
        add_menu(toolbar, "Зарплата", (("Проверка перед выплатой…", self.open_payroll_review),
                    ("Расчёт по сотруднику…", self.open_payroll),
                    ("Почему изменилась выплата…", self.open_payroll_comparison),
                    ("Сводная ведомость…", self.open_payroll_registry),
                    ("Версии и выдача…", self.open_payroll_versions),
                    ("Должности и условия…", self.open_positions)), side="right", width=12)

        intro = ttk.Frame(main)
        intro.pack(fill="x", pady=(10, 9))
        period = ttk.Frame(intro)
        period.pack(side="left", fill="x", expand=True)
        titlebar = ttk.Frame(period)
        titlebar.pack(fill="x")
        self.previous_period = ttk.Button(titlebar, text="← Предыдущий", style="Compact.TButton",
                                          command=lambda: self.open_adjacent_month(-1))
        self.previous_period.pack(side="left", padx=(0, 8))
        ttk.Label(titlebar, textvariable=self.period, style="Title.TLabel").pack(side="left")
        self.next_period = ttk.Button(titlebar, text="→", width=3, style="Compact.TButton",
                                      command=lambda: self.open_adjacent_month(1))
        self.next_period.pack(side="left", padx=(8, 0))
        self.conditions_button = add_button(titlebar, "Назначить группе…", self.open_current_conditions, compact=True)
        self.conditions_button.pack_configure(padx=(9, 0))
        ttk.Label(period, textvariable=self.subtitle, style="Muted.TLabel", wraplength=500).pack(anchor="w")
        metrics = ttk.Frame(intro)
        metrics.pack(side="right", anchor="center")
        self.metrics = {}
        for attr, label in (("people", "Сотрудники"), ("total", "Часы за месяц"),
                            ("night", "Ночные"), ("holiday", "Часы РВ"), ("overtime", "Сверхурочные")):
            metric = tk.Frame(metrics, background=PAPER, padx=10, pady=5, highlightbackground=LINE, highlightthickness=1)
            metric.pack(side="left", padx=(6, 0))
            value = tk.StringVar(self.root, "—")
            tk.Label(metric, textvariable=value, font=(FONT, 14, "bold"),
                     background=PAPER, foreground=INK).pack(anchor="w")
            tk.Label(metric, text=label, font=(FONT, 8),
                     background=PAPER, foreground=MUTED).pack(anchor="w")
            self.metrics[attr] = value

        grid_actions = ttk.Frame(main)
        grid_actions.pack(fill="x", pady=(0, 6))
        self.add_staff_button = add_button(grid_actions, "+ Сотрудник", self.add_staff, compact=True)
        self.staff_button = add_button(grid_actions, "Карточка", lambda: self.staff_details(self.grid.staff_selected()), compact=True)
        self.fill_button = add_button(grid_actions, "Заполнить", self.fill, compact=True)
        self.undo_button = add_button(grid_actions, "Отменить", self.undo, compact=True)
        self.calendar_button = add_button(grid_actions, "Календарь", self.open_calendar, compact=True)
        self.sheet_menu = add_menu(grid_actions, "Табель", (("Группы сотрудников…", self.open_groups),
                    ("Отпуск и больничный…", self.open_absences),
                    ("Проверить табель…", self.check), ("Реквизиты…", self.edit_sheet)), width=8)
        search = ttk.Entry(grid_actions, textvariable=self.search, width=14)
        search.pack(side="right")
        ttk.Label(grid_actions, text="Поиск", style="Muted.TLabel").pack(side="right", padx=(9, 6))
        self.group_combo = ttk.Combobox(grid_actions, state="readonly", width=11)
        self.group_combo.pack(side="right", padx=(4, 0))
        self.group_combo.bind("<<ComboboxSelected>>", self.change_group_filter)
        grid_actions.bind("<Configure>", lambda event: self.group_combo.configure(width=11 if event.width < 980 else 19))

        quick = ttk.Frame(main)
        quick.pack(fill="x", pady=(0, 7))
        ttk.Label(quick, text="Быстрый ввод", style="Muted.TLabel").pack(side="left", padx=(0, 9))
        self.action_mode_box = ttk.Combobox(quick, textvariable=self.action_mode, values=tuple(ACTION_MODES),
                                            state="readonly", width=13)
        self.action_mode_box.pack(side="left", padx=(0, 8))
        self.month_totals_button = add_button(quick, "Итоги месяца", self.show_totals, side="right")
        self.quick_choices = ttk.Frame(quick)
        self.quick_choices.pack(side="left", fill="x", expand=True)

        self.grid = TimesheetGrid(main, self.update_selection, self.edit_day, self.staff_details,
                                  self.grid_input, self.fill, self.undo, self.show_totals, self.open_calendar,
                                  self.open_payroll)
        self.grid.pack(fill="both", expand=True)
        self.grid.canvas.bind("<Alt-KeyPress>", self.quick_shortcut)
        self.selection_label = ttk.Label(main, textvariable=self.selection_text, style="Muted.TLabel",
                                         wraplength=1100)
        self.selection_label.pack(fill="x", pady=(6, 0), anchor="w")
        main.bind("<Configure>", lambda event: self.selection_label.configure(wraplength=max(300, event.width - 38)))
        statusbar = ttk.Frame(main)
        statusbar.pack(fill="x", pady=(4, 0))
        ttk.Label(statusbar, textvariable=self.status, style="Muted.TLabel").pack(side="left")
        ttk.Label(statusbar, text="Enter — отметка   ·   Shift — диапазон   ·   F3 — итоги   ·   Ctrl+Z — отмена",
                  style="Muted.TLabel").pack(side="right")

    def refresh_settings(self):
        self.palette = load_palette(self.store)
        self.quick_actions = load_actions(self.store)
        for widget in self.quick_choices.winfo_children():
            widget.destroy()
        self.quick_buttons = []
        self.quick_menu_button = None
        for index, action in enumerate(self.quick_actions[:5], 1):
            color = action["color"]
            ink = text_color(color)
            name = self.truncate(action["name"], 12)
            button = tk.Button(self.quick_choices, text=f"{index}  {name}", padx=8, pady=4, relief="flat",
                               background=color, foreground=ink, activebackground=color,
                               activeforeground=ink, disabledforeground=MUTED, font=(FONT, 9, "bold"),
                               command=lambda selected=action: self.use_quick_action(selected))
            button.pack(side="left", padx=(0, 5))
            self.quick_buttons.append((button, color))
        if len(self.quick_actions) > 5:
            menu_button = ttk.Menubutton(self.quick_choices, text="Все")
            menu = tk.Menu(menu_button, tearoff=False)
            for action in self.quick_actions:
                menu.add_command(label=action["name"], command=lambda selected=action: self.use_quick_action(selected))
            menu_button.configure(menu=menu)
            menu_button.pack(side="left")
            self.quick_menu_button = menu_button
        self.grid.palette = self.palette
        self.refresh_grid()

    def use_quick_action(self, action):
        targets = {}
        for row, day in self.grid.selected_cells():
            targets.setdefault(self.grid.rows[row]["id"], set()).add(day + 1)
        if not targets or not self.sheet:
            return
        try:
            mode = ACTION_MODES[self.action_mode.get()]
            plan = plan_action(self.sheet, targets, action, mode)
            changes_count = sum(map(len, plan["changes"].values()))
            if mode == "replace" and plan["replaced"] > 1 and not messagebox.askyesno(
                "Заменить отметки",
                f"Отметка «{action['name']}» заменит {plan['replaced']} заполненных ячеек. "
                f"Итог по изменяемым ячейкам {format_hours(plan['previous_total'])} → {format_hours(plan['total'])} ч.",
                parent=self.root, default="no",
            ):
                return
            if changes_count:
                self.apply_changes(plan["changes"])
            self.status.set(f"{action['name']} · записано {changes_count} · пропущено {plan['skipped']}")
        except Exception as error:
            self.error(error, title="Быстрый ввод")
        self.grid.canvas.focus_set()

    def open_settings(self):
        from settings_ui import open_settings

        open_settings(self)

    def open_planner(self):
        from planner_ui import open_planner

        open_planner(self)

    def open_current_conditions(self):
        if self.sheet and self.grid.rows:
            from current_conditions_ui import open_current_conditions

            return open_current_conditions(self)

    def open_next_month(self):
        if self.sheet:
            from rollover_ui import open_next_month

            open_next_month(self)

    def open_adjacent_month(self, direction):
        if self.sheet:
            from rollover_ui import open_adjacent_month

            open_adjacent_month(self, direction)

    def open_exchange(self):
        from exchange_ui import open_exchange

        open_exchange(self)

    def open_benefit_history_import(self):
        from benefit_history_import_ui import open_benefit_history_import

        open_benefit_history_import(self)

    def open_payroll(self, row_id=None):
        from payroll_ui import open_payroll

        open_payroll(self, row_id=row_id)

    def open_payroll_registry(self):
        from payroll_registry_ui import open_payroll_registry

        open_payroll_registry(self)

    def open_payroll_review(self):
        from payroll_review_ui import open_payroll_review

        return open_payroll_review(self)

    def open_payroll_comparison(self):
        from payroll_compare_ui import open_payroll_comparison

        return open_payroll_comparison(self)

    def open_payroll_versions(self):
        from payroll_versions_ui import open_payroll_versions

        return open_payroll_versions(self)

    def open_positions(self):
        from position_ui import open_positions

        open_positions(self)

    def open_calendar(self, day=None):
        if self.sheet:
            from calendar_ui import open_calendar

            open_calendar(self, day)

    def open_groups(self):
        if self.sheet:
            from calendar_ui import open_groups

            open_groups(self)

    def open_absences(self):
        if self.sheet:
            from absence_ui import open_absences

            open_absences(self)

    def open_rules(self):
        if self.sheet:
            from calendar_ui import open_rules

            open_rules(self)

    def error(self, error, parent=None, title="Табель рабочего времени"):
        messagebox.showerror(title, str(error), parent=parent or self.root)

    def load(self, sheet_id):
        self.sheet = self.store.get_sheet(sheet_id)
        self.undo_data = None
        self.undo_profiles = None
        self.group_filter = None
        self.action_mode.set(next(iter(ACTION_MODES)))
        self.search.set("")
        self.grid.set_data([], [], keep_selection=False)
        self.refresh_grid()
        if self.sheet:
            self.store.remember_sheet(sheet_id)
            self.status.set("Табель открыт из локальной базы")
        else:
            self.status.set("Локальная база")

    def reload(self, message="Изменения сохранены"):
        if self.sheet:
            self.sheet = self.store.get_sheet(self.sheet["id"])
        self.refresh_grid()
        self.status.set(message)

    def cell_view(self, data):
        code = data.get("code", "")
        night = data.get("night", 0)
        overtime = data.get("overtime", 0)
        holiday = data.get("holiday", 0)
        total = total_minutes(data)
        primary = format_hours(total) if total else code
        extra = " ".join(value for value, count in (("Н", night), ("С", overtime), ("РВ", holiday)) if count)
        if code and total:
            extra = " ".join(dict.fromkeys((code, *extra.split())))
        applied = rule_matches(self.cell_rules, "cell", summarize({"days": {1: data}})) if self.cell_rules else None
        fill = applied["color"] if applied else self.palette.get(day_kind(data))
        return {"fill": fill, "ink": text_color(fill) if fill else INK,
                "text": primary, "extra": extra, "note": data.get("note", ""),
                "copy": day_label(data), "raw": data, "rule": applied}

    def change_group_filter(self, _event=None):
        index = self.group_combo.current()
        self.group_filter = self.group_options[index][1] if index >= 0 else None
        self.refresh_grid(keep_selection=False)

    def update_groups(self):
        self.group_options = [("Все группы", None), ("Без группы", 0)]
        if self.sheet:
            self.group_options.extend((f"{group['name']} · группа" if group["name"] in ("Все группы", "Без группы")
                                       else group["name"], group["id"]) for group in self.sheet.get("groups", ()))
        self.group_combo.configure(values=[label for label, _ in self.group_options], state="readonly" if self.sheet else "disabled")
        index = next((i for i, (_, group_id) in enumerate(self.group_options) if group_id == self.group_filter), 0)
        self.group_filter = self.group_options[index][1]
        self.group_combo.current(index)

    def refresh_grid(self, keep_selection=True):
        sheet = self.sheet
        self.period.set(period_text(sheet) if sheet else "Начните с нового табеля")
        if sheet:
            caption = " · ".join(value for value in (identity_text(sheet), sheet.get("title"))
                                 if value and value.casefold() != period_text(sheet).casefold())
            self.subtitle.set(caption or "Табель рабочего времени")
        else:
            self.subtitle.set("Нажмите «Новый табель» или загрузите Excel через меню «Данные».")
        for button in (self.print_button, self.add_staff_button, self.sheet_menu, self.calendar_button,
                       self.plan_button, self.month_totals_button, self.next_button, self.previous_period, self.next_period):
            button.state(["!disabled"] if sheet else ["disabled"])
        self.rule_button.configure(state="normal" if sheet else "disabled")
        self.update_groups()
        rules = sheet.get("rules", []) if sheet else []
        self.cell_rules = [rule for rule in rules if rule["enabled"] and rule["scope"] == "cell"]
        self.grid.holidays = sheet.get("holidays", {}) if sheet else {}
        query = self.search.get().strip().casefold()
        days = [date(sheet["year"], sheet["month"], day) for day in
                range(1, calendar.monthrange(sheet["year"], sheet["month"])[1] + 1)] if sheet else []
        rows = []
        metrics = {"people": 0, "total": 0, "night": 0, "holiday": 0, "overtime": 0}
        for index, row in enumerate(sheet["rows"] if sheet else [], 1):
            calculated = summarize(row)
            metrics["people"] += 1
            for key in ("total", "night", "holiday", "overtime"):
                metrics[key] += calculated[key]
            if query and not all(part in " ".join((row["name"], row["position"], row["number"])).casefold()
                                 for part in query.split()):
                continue
            if self.group_filter is not None and (row.get("group_id") or 0) != self.group_filter:
                continue
            summary = [row.get("group_name", ""), f"{row['position']}" if row["position"] else "",
                       f"№ {row['number']}" if row["number"] else "",
                       f"{row['rate']} ст." if row["rate"] else ""]
            display_cells = {day: self.cell_view(data) for day, data in row["days"].items()}
            column_width = self.grid.left_width - 42
            rows.append({"id": row["id"], "index": index, "name": fit_text(row["name"], self.staff_name_font, column_width),
                         "subtitle": fit_text(" · ".join(filter(None, summary)), self.staff_subtitle_font, column_width),
                         "total": format_hours(calculated["total"]), "total_detail": f"дней: {calculated['worked_days']}",
                         "days": display_cells, "record": row, "group_color": row.get("group_color"),
                         "rule": rule_matches(rules, "employee", calculated)})
        for key, var in self.metrics.items():
            var.set((str(metrics[key]) if key == "people" else format_hours(metrics[key])) if sheet else "—")
        daily = daily_totals(row["record"] for row in rows)
        daily_values = []
        for day in days:
            value = daily.get(day.day, {"total": 0, "worked_days": 0})
            value["rule"] = rule_matches(rules, "day", value) if value.get("marked_days") else None
            daily_values.append(value)
        filtered = query or self.group_filter is not None
        scope = f"Найдено {len(rows)} из {metrics['people']} сотрудников" if filtered else "Весь табель · нажмите для разбивки"
        self.grid.set_data(rows, days, daily_values, scope, keep_selection=keep_selection)
        self.conditions_button.state(["!disabled"] if rows else ["disabled"])

    @staticmethod
    def truncate(text, length):
        return text if len(text) <= length else text[:length - 1].rstrip() + "…"

    def update_selection(self):
        row = self.grid.staff_selected()
        self.staff_button.state(["!disabled"] if row else ["disabled"])
        self.fill_button.state(["!disabled"] if row else ["disabled"])
        self.undo_button.state(["!disabled"] if self.undo_data else ["disabled"])
        cells = self.grid.selected_cells()
        has_cells = bool(cells)
        for button, color in self.quick_buttons:
            button.configure(state="normal" if has_cells else "disabled", background=color if has_cells else "#E2EAF1")
        if self.quick_menu_button:
            self.quick_menu_button.state(["!disabled"] if has_cells else ["disabled"])
        selection = self.grid.selection
        if not selection:
            self.selection_text.set("Дважды по дню — открыть отметку. Щелчок по итогу — увидеть разбивку." if self.sheet else "")
            return
        _, day = selection
        record = row["record"]
        selected_count = len(cells)
        if day < 0:
            totals = summarize(record)
            parts = [record["name"], f"{format_hours(totals['total'])} ч", f"рабочих дней {totals['worked_days']}"]
            if row.get("rule"):
                parts.append(f"Подсветка: {row['rule']['name']}")
            self.selection_text.set("  ·  ".join(parts))
        elif selected_count > 1:
            first_row, first_day = cells[0]
            last_row, last_day = cells[-1]
            first, last = self.grid.dates[first_day], self.grid.dates[last_day]
            period = f"{first:%d.%m}" if first == last else f"{first:%d.%m}–{last:%d.%m}"
            people = record["name"] if first_row == last_row else f"{last_row - first_row + 1} чел."
            selected_total = sum(total_minutes(self.grid.rows[r]["record"]["days"].get(d + 1, {}))
                                 for r, d in cells)
            self.selection_text.set(f"{period}  ·  {people}  ·  Ячеек {selected_count}  ·  {format_hours(selected_total)} ч")
        else:
            current = self.grid.dates[day]
            data = record["days"].get(day + 1, {})
            parts = [f"{current:%d.%m.%Y}, {WEEKDAYS[current.weekday()]}", record["name"], self.describe_day(data)]
            annotation = self.sheet.get("holidays", {}).get(day + 1)
            if annotation:
                parts.append(annotation["name"])
            elif calendar_kind(current, self.grid.holidays) == "weekend":
                parts.append("Выходной по календарю")
            applied = row["days"].get(day + 1, {}).get("rule")
            if applied:
                parts.append(f"Подсветка: {applied['name']}")
            self.selection_text.set("  ·  ".join(parts))

    def show_totals(self, row=None, day=None, visible=False):
        if not self.sheet:
            return
        if row:
            title = "Итоги сотрудника"
            subtitle = f"{row['record']['name']} · {period_text(self.sheet)}"
            rows = [row["record"]]
        else:
            title = "Итоги дня" if day else "Итоги месяца"
            filtered = self.search.get().strip() or self.group_filter is not None
            scope = "По выбранному фильтру" if visible and filtered else "Весь табель"
            period = self.grid.dates[day - 1].strftime("%d.%m.%Y") if day else period_text(self.sheet)
            subtitle = f"{period} · {scope}"
            if day and day in self.sheet.get("holidays", {}):
                subtitle += f" · {self.sheet['holidays'][day]['name']}"
            rows = [item["record"] for item in self.grid.rows] if visible else self.sheet["rows"]
        day_count = 1 if day else len(self.grid.dates)
        if day:
            rows = [{"days": {day: data}} if (data := item["days"].get(day)) else {"days": {}} for item in rows]
        results = totals_for_rows(rows)
        entries = [entry for item in rows for entry in item["days"].values()]
        code_counts = Counter(entry["code"] for entry in entries if entry.get("code"))
        included = sum(entry.get("holiday", 0) for entry in entries if entry.get("holiday_included"))
        window, body, reveal = dialog(self.root, title, width=615, height=530)
        ttk.Label(body, text=subtitle, font=(FONT, 12, "bold"), wraplength=560).pack(anchor="w", pady=(0, 10))
        footer = actions(body)
        add_button(footer, "Закрыть", window.destroy, side="right", primary=True)
        tree = self.table(body, (("metric", "Показатель", 400, True), ("value", "Значение", 130, False)))
        items = [("Всего часов", f"{format_hours(results['total'])} ч")]
        items.extend((label, f"{format_hours(results[key])} ч") for key, label in HOUR_FIELDS)
        if included:
            items.append(("Из РВ входит в явку и ночные", f"{format_hours(included)} ч"))
        rule = row.get("rule") if row else self.grid.daily[day - 1].get("rule") if day else None
        if rule:
            items.append(("Правило подсветки", rule["name"]))
        if not row:
            items.append(("Строк сотрудников", len(rows)))
        items.extend((("Выходы" if not row else "Рабочие дни", results["worked_days"]),
                      ("Отмечено дней", results["marked_days"]),
                      ("Дней без отметки", len(rows) * day_count - results["marked_days"])))
        for code, count in sorted(code_counts.items()):
            items.append((f"{code} · {CODES.get(code, 'Дополнительный код')}", count))
        tree.tag_configure("total", background="#D8EBEC", font=(FONT, 10, "bold"))
        for i, values in enumerate(items):
            tree.insert("", "end", values=values, tags=("total",) if i == 0 else ())
        reveal(tree)

    @staticmethod
    def describe_day(data):
        values = [f"{label} {format_hours(data[key])} ч" for key, label in HOUR_FIELDS if data.get(key)]
        if data.get("holiday_included") and data.get("holiday"):
            values.append("РВ входят в явку / ночные")
        code = data.get("code", "")
        if code:
            values.append(f"{code} — {CODES.get(code, 'отметка')}")
        if data.get("note"):
            values.append(data["note"].replace("\n", " "))
        return "  ·  ".join(values) or "Нет отметки"

    def day_fields(self, frame, initial=None, typed="", *, partial=False):
        initial = initial or {}
        hour_fields = (("regular", "Явка, ч"), ("night", "Ночные, ч"), ("overtime", "Сверхурочные, ч"),
                       ("holiday", "Выходной / праздник, ч"))
        numbers = {}
        hour_widgets = {}
        for row, (key, label) in enumerate(hour_fields):
            number = tk.StringVar(frame, format_hours(initial[key]) if initial.get(key) else "")
            numbers[key] = number
            hour_widgets[key] = form_field(frame, row, label, number)
        included = tk.BooleanVar(frame, bool(initial.get("holiday_included")))
        ttk.Checkbutton(frame, text="Часы РВ уже входят в явку / ночные",
                        variable=included).grid(row=4, column=1, sticky="w", pady=(3, 10))
        codes = {f"{key} — {label}": key for key, label in CODES.items()}
        labels = {value: key for key, value in codes.items()}
        initial_code = initial.get("code", "")
        code = tk.StringVar(frame, labels.get(initial_code, initial_code))
        ttk.Label(frame, text="Код отметки").grid(row=5, column=0, sticky="w", padx=(0, 14), pady=4)
        code_box = ttk.Combobox(frame, textvariable=code, values=("", *codes))
        code_box.grid(row=5, column=1, sticky="ew", pady=4)
        note = tk.StringVar(frame, initial.get("note", ""))
        form_field(frame, 6, "Примечание", note)
        ttk.Label(frame, text="Ввод часов, например 8,25 или 8:15.", style="Muted.TLabel").grid(
            row=7, column=1, sticky="w", pady=(2, 0))
        focus = hour_widgets["regular"]
        if typed and (typed.isdigit() or typed in ".,:"):
            numbers["regular"].set(typed)
            focus.icursor("end")
        elif typed:
            code.set(typed.upper())
            code_box.icursor("end")
            focus = code_box
        else:
            focus.selection_range(0, "end")

        def read():
            values = {key: parse_hours(value.get()) for key, value in numbers.items()}
            text = code.get().strip()
            selected_code = codes.get(text, text)
            if not selected_code and any(var.get().strip() for var in numbers.values()) and not any(values.values()):
                selected_code = "0"
            values.update(code=selected_code, note=note.get(), holiday_included=included.get())
            values = normalize_day(values)
            hours_changed = any(values[key] != initial.get(key, 0) for key in (*numbers, "holiday_included"))
            if hours_changed and total_minutes(values) > 1440:
                raise ValueError("В один день можно внести до 24 часов суммарно.")
            if (hours_changed and not partial and values["holiday_included"]
                    and values["holiday"] > values["regular"] + values["night"]):
                raise ValueError("Включённые часы РВ должны помещаться в сумму явки и ночных часов.")
            return values

        return read, focus

    def edit_day(self, row, day, typed="", *, parent=None):
        record = row["record"]
        when = self.grid.dates[day - 1]
        window, body, reveal = dialog(parent or self.root, f"Отметка за {when:%d.%m.%Y}")
        ttk.Label(body, text=record["name"], font=(FONT, 13, "bold"), wraplength=520).pack(anchor="w", pady=(0, 9))
        if marked := self.sheet.get("holidays", {}).get(day):
            ttk.Label(body, text=marked["name"], style="Muted.TLabel", wraplength=520).pack(anchor="w", pady=(0, 6))
        fields = ttk.Frame(body)
        fields.pack(fill="x")
        read, focus = self.day_fields(fields, record["days"].get(day), typed)

        def close():
            window.destroy()
            if parent is None:
                self.grid.canvas.focus_set()

        def save(data=None):
            try:
                self.apply_changes({record["id"]: {day: read() if data is None else data}})
            except Exception as error:
                self.error(error, window, "Отметка за день")
                return
            close()

        footer = actions(body)
        add_button(footer, "Очистить", lambda: save({}))
        add_button(footer, "Сохранить", save, side="right", primary=True)
        add_button(footer, "Отмена", close, side="right")
        window.bind("<Return>", lambda _event: save())
        window.bind("<Escape>", lambda _event: close())
        window.protocol("WM_DELETE_WINDOW", close)
        reveal(focus)
        return window

    @staticmethod
    def parse_clipboard(value):
        if isinstance(value, dict):
            return normalize_day(value)
        text = value.strip()
        if not text:
            return {}
        parts = text.split(maxsplit=1)
        if parts[0][:1].isdigit():
            minutes = parse_hours(parts[0])
            return normalize_day({"regular": minutes, "code": parts[1] if len(parts) > 1 else ("0" if not minutes else "")})
        return normalize_day({"code": text})

    def grid_input(self, cells, shared_value):
        changes = {}
        try:
            for cell in cells:
                row, day = cell[:2]
                value = self.parse_clipboard(cell[2] if len(cell) == 3 else shared_value)
                changes.setdefault(self.grid.rows[row]["id"], {})[day + 1] = value
            self.apply_changes(changes)
        except Exception as error:
            self.error(error, title="Изменение отметок")

    def apply_changes(self, changes, *, profiles=None):
        if not changes and not profiles:
            return
        affected = {row["id"]: row["days"] for row in self.sheet["rows"] if row["id"] in changes}
        previous = {row_id: {day: affected[row_id].get(day, {}) for day in days}
                    for row_id, days in changes.items()}
        saved_profiles = self.store.schedule_profiles(self.sheet["id"]) if profiles else {}
        self.store.set_many_days(changes, profiles=profiles)
        for row_id in profiles or {}:
            previous.setdefault(row_id, {})
        self.undo_data = previous
        self.undo_profiles = {row_id: saved_profiles.get(row_id) for row_id in profiles} if profiles else None
        message = f"Сохранено отметок: {sum(map(len, changes.values()))}" if changes else "График сохранён для следующих месяцев"
        self.reload(message)

    def undo(self):
        if not self.undo_data or not self.sheet:
            return
        try:
            self.store.set_many_days(self.undo_data, profiles=self.undo_profiles)
        except Exception as error:
            self.error(error)
            return
        self.undo_data = None
        self.undo_profiles = None
        self.reload("Последнее изменение отметок отменено")

    def fill(self):
        row = self.grid.staff_selected()
        if not row:
            return
        selected = self.grid.selected_cells()
        record = row["record"]
        window, body, reveal = dialog(self.root, "Заполнить отметки", width=580)
        scope = tk.StringVar(window, "selection" if len(selected) > 1 else "range")
        ttk.Radiobutton(body, text=f"Выделенные ячейки ({len(selected)})", variable=scope,
                        value="selection", state="normal" if selected else "disabled").pack(anchor="w")
        ttk.Radiobutton(body, text=f"Диапазон сотрудника · {record['name']}", variable=scope,
                        value="range").pack(anchor="w")
        period = ttk.Frame(body)
        period.pack(fill="x", pady=(4, 6))
        limit = len(self.grid.dates)
        start = tk.IntVar(window, 1)
        end = tk.IntVar(window, limit)
        for label, variable in (("С числа", start), ("По число", end)):
            ttk.Label(period, text=label).pack(side="left", padx=(0, 8))
            ttk.Spinbox(period, from_=1, to=limit, textvariable=variable, width=5).pack(side="left", padx=(0, 14))
        workdays = tk.BooleanVar(window, True)
        blanks = tk.BooleanVar(window, True)
        ttk.Checkbutton(body, text="Только рабочие даты календаря", variable=workdays).pack(anchor="w")
        ttk.Checkbutton(body, text="Только пустые ячейки", variable=blanks).pack(anchor="w")
        ttk.Separator(body).pack(fill="x", pady=10)
        fields = ttk.Frame(body)
        fields.pack(fill="x")
        read, focus = self.day_fields(fields)

        def save():
            try:
                value = read()
                if not any(value.values()):
                    raise ValueError("Укажите часы, код или примечание для заполнения.")
                if scope.get() == "selection":
                    targets = [(self.grid.rows[r]["record"], d + 1) for r, d in selected]
                else:
                    first, last = start.get(), end.get()
                    if not 1 <= first <= last <= limit:
                        raise ValueError(f"Укажите диапазон от 1 до {limit} числа.")
                    targets = [(record, day) for day in range(first, last + 1)]
                changes = {}
                for target, day in targets:
                    kind = calendar_kind(self.grid.dates[day - 1], self.sheet.get("holidays", {}))
                    if (workdays.get() and kind not in ("workday", "working")) or (blanks.get() and day in target["days"]):
                        continue
                    changes.setdefault(target["id"], {})[day] = value
                if not changes:
                    raise ValueError("В выбранном диапазоне нет ячеек, подходящих под условия.")
                self.apply_changes(changes)
            except Exception as error:
                self.error(error, window, "Заполнение табеля")
                return
            window.destroy()
            self.grid.canvas.focus_set()

        footer = actions(body)
        add_button(footer, "Заполнить", save, side="right", primary=True)
        add_button(footer, "Отмена", window.destroy, side="right")
        reveal(focus)

    def edit_sheet(self, new=False):
        if not new and not self.sheet:
            return
        title = "Новый табель" if new else "Реквизиты табеля"
        window, body, reveal = dialog(self.root, title, width=640)
        now = date.today()
        record = self.sheet or {}
        default_year = now.year if new else record["year"]
        default_month = now.month if new else record["month"]
        year = tk.StringVar(window, str(default_year))
        month = tk.StringVar(window, MONTHS[default_month - 1])
        period = ttk.Frame(body)
        period.pack(fill="x", pady=(0, 8))
        ttk.Label(period, text="Месяц").pack(side="left", padx=(0, 8))
        month_box = ttk.Combobox(period, textvariable=month, values=MONTHS, state="readonly", width=14)
        month_box.pack(side="left", padx=(0, 12))
        ttk.Label(period, text="Год").pack(side="left", padx=(0, 8))
        ttk.Spinbox(period, textvariable=year, from_=1900, to=2200, width=6).pack(side="left")

        form = ttk.Frame(body)
        form.pack(fill="x")
        specs = (("organization", "Организация"), ("department", "Подразделение"), ("title", "Название"),
                 ("okpo", "Код ОКПО"), ("document_date", "Дата документа"), ("prepared_by", "Составил(а)"),
                 ("approved_by", "Утвердил(а)"))
        vars_by_key = {}
        for index, (key, label) in enumerate(specs):
            value = record.get(key, "") if not new or key in ("organization", "department", "okpo") else ""
            if key == "document_date" and value:
                value = date.fromisoformat(value).strftime("%d.%m.%Y")
            var = tk.StringVar(window, value)
            vars_by_key[key] = var
            form_field(form, index, label, var)
        ttk.Label(form, text="Дата в формате ДД.ММ.ГГГГ", style="Muted.TLabel").grid(row=7, column=1, sticky="w")
        ttk.Label(form, text="Примечания").grid(row=8, column=0, sticky="nw", pady=6)
        notes = tk.Text(form, width=1, height=3, background=PAPER, foreground=INK, relief="flat",
                        highlightthickness=1, highlightbackground=LINE, wrap="word", font=(FONT, 10), padx=6, pady=3)
        notes.grid(row=8, column=1, sticky="ew", pady=(6, 4))
        if not new:
            notes.insert("1.0", record.get("notes", ""))

        sources = {}
        copied = tk.StringVar(window, "Пустой список")
        if new:
            options = self.store.list_sheets()
            for sheet in options:
                caption = " · ".join(part for part in (period_text(sheet), identity_text(sheet), sheet.get("title", "")) if part)
                if caption in sources:
                    caption += f" (№ {sheet['id']})"
                sources[caption] = (sheet["id"], None)
            source = next((caption for caption, (id_, _) in sources.items() if id_ == record.get("id")), None)
            if source:
                copied.set(source)
                visible = [row["id"] for row in self.grid.rows]
                if 0 < len(visible) < len(record["rows"]):
                    subset = f"Сотрудники по текущему фильтру ({len(visible)})"
                    sources = {subset: (record["id"], visible), **sources}
            ttk.Label(form, text="Перенести сотрудников").grid(row=9, column=0, sticky="w", pady=(12, 0))
            ttk.Combobox(form, textvariable=copied, state="readonly", values=("Пустой список", *sources)).grid(
                row=9, column=1, sticky="ew", pady=(12, 0))
            ttk.Label(form, text="В новый табель переносится состав, группы и правила подсветки.",
                      style="Muted.TLabel", wraplength=490).grid(row=10, column=1, sticky="w", pady=(4, 0))
        elif record.get("source_sheet"):
            ttk.Label(form, text=f"Исходный лист Excel · {record['source_sheet']}", style="Muted.TLabel",
                      wraplength=580).grid(row=9, column=0, columnspan=2, sticky="w", pady=(10, 0))

        def save():
            try:
                data = {key: var.get().strip() for key, var in vars_by_key.items()}
                data.update(year=int(year.get()), month=MONTHS.index(month.get()) + 1)
                data["notes"] = notes.get("1.0", "end-1c").strip()
                if data["document_date"]:
                    raw = data["document_date"]
                    if "." in raw:
                        day, m, y = map(int, raw.split("."))
                        data["document_date"] = date(y, m, day).isoformat()
                    else:
                        data["document_date"] = date.fromisoformat(raw).isoformat()
                if new:
                    source_id, row_ids = sources.get(copied.get(), (None, None))
                    sheet_id = self.store.create_sheet(data, source_id, copy_row_ids=row_ids)
                else:
                    sheet_id = record["id"]
                    self.store.update_sheet(sheet_id, data)
            except Exception as error:
                self.error(error, window, title)
                return
            window.destroy()
            self.load(sheet_id)
            self.status.set("Табель создан" if new else "Реквизиты сохранены")

        footer = actions(body)
        add_button(footer, "Создать" if new else "Сохранить", save, side="right", primary=True)
        add_button(footer, "Отмена", window.destroy, side="right")
        reveal(month_box)

    def table(self, body, columns):
        area = ttk.Frame(body)
        area.pack(fill="both", expand=True)
        tree = ttk.Treeview(area, columns=[key for key, _, _, _ in columns], show="headings", selectmode="browse")
        for key, label, width, stretch in columns:
            tree.heading(key, text=label)
            tree.column(key, width=width, minwidth=48, stretch=stretch, anchor="w")
        scrollbar = ttk.Scrollbar(area, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        tree.pack(side="left", expand=True, fill="both")
        return tree

    @staticmethod
    def selected_id(tree):
        return int(tree.selection()[0]) if tree.selection() else None

    def archive(self):
        window, body, reveal = dialog(self.root, "Архив табелей", width=790, height=505)
        bar = ttk.Frame(body)
        bar.pack(fill="x", pady=(0, 12))
        ttk.Label(bar, text="Поиск по месяцу, году, организации или названию").pack(side="left", padx=(0, 12))
        search = tk.StringVar(window)
        entry = ttk.Entry(bar, textvariable=search)
        entry.pack(side="left", fill="x", expand=True)
        footer = actions(body)
        tree = self.table(body, (("period", "Период", 145, False), ("org", "Подразделение / организация", 250, True),
                                 ("title", "Название", 220, True), ("rows", "Строк", 65, False)))

        def update(target=None):
            tree.delete(*tree.get_children())
            query = search.get().strip().casefold().split()
            for record in self.store.list_sheets():
                identity = identity_text(record)
                values = (period_text(record), identity, record["title"] or record["source_sheet"], record["row_count"])
                hay = " ".join(map(str, (*values, f"{record['month']:02}.{record['year']}"))).casefold()
                if all(token in hay for token in query):
                    tree.insert("", "end", iid=record["id"], values=values)
            candidates = tree.get_children()
            if candidates:
                choice = str(target) if str(target) in candidates else candidates[0]
                tree.selection_set(choice)
                tree.see(choice)

        def open_sheet():
            selected = self.selected_id(tree)
            if selected is not None:
                try:
                    self.load(selected)
                except Exception as error:
                    self.error(error, window)
                    return
                window.destroy()

        def delete_sheet():
            selected = self.selected_id(tree)
            if not selected:
                return
            record = self.store.get_sheet(selected)
            if not messagebox.askyesno("Удалить табель", f"Удалить табель «{period_text(record)}» и все его отметки?",
                                       parent=window, default="no"):
                return
            try:
                self.store.delete_sheet(selected)
                if self.sheet and self.sheet["id"] == selected:
                    left = self.store.list_sheets()
                    self.load(left[0]["id"] if left else None)
                update()
                self.status.set("Табель удалён. Копия базы сохранена перед удалением.")
            except Exception as error:
                self.error(error, window)

        add_button(footer, "Исходные Excel", lambda: self.sources(window))
        add_button(footer, "Удалить табель", delete_sheet)
        add_button(footer, "Открыть", open_sheet, side="right", primary=True)
        add_button(footer, "Закрыть", window.destroy, side="right")
        tree.bind("<Double-Button-1>", lambda event: open_sheet() if tree.identify_row(event.y) else None)
        window.bind("<Return>", lambda _event: open_sheet())
        search.trace_add("write", lambda *_: update())
        update(self.sheet["id"] if self.sheet else None)
        reveal(entry)

    def staff_form(self, parent, title, commit, record=None, global_card=False, remove=None, groups=None):
        record = record or {}
        window, body, reveal = dialog(parent, title, width=570)
        form = ttk.Frame(body)
        form.pack(fill="x")
        values = {}
        widgets = {}
        for index, (key, label) in enumerate((("name", "ФИО"), ("position", "Должность"),
                                              ("number", "Табельный номер"), ("rate", "Ставка"))):
            value = tk.StringVar(window, record.get(key, ""))
            values[key] = value
            widgets[key] = form_field(form, index, label, value)
        active = tk.BooleanVar(window, bool(record.get("active", True)))
        if global_card:
            ttk.Checkbutton(form, text="Активен в справочнике", variable=active).grid(row=4, column=1, sticky="w", pady=8)
        elif record.get("source_row"):
            ttk.Label(form, text=f"Строка исходного Excel · {record['source_row']}", style="Muted.TLabel").grid(
                row=4, column=1, sticky="w", pady=8)
        group_box = None
        if groups is not None:
            options = [("Без группы", None), *[(item["name"], item["id"]) for item in groups]]
            ttk.Label(form, text="Группа в табеле").grid(row=5, column=0, sticky="w", pady=4)
            group_box = ttk.Combobox(form, values=[name for name, _ in options], state="readonly")
            group_box.grid(row=5, column=1, sticky="ew", pady=4)
            selected = next((i for i, (_, group_id) in enumerate(options) if group_id == record.get("group_id")), 0)
            group_box.current(selected)

        def save():
            try:
                data = {key: var.get().strip() for key, var in values.items()}
                data["active"] = active.get()
                if group_box is not None:
                    data["group_id"] = options[group_box.current()][1]
                commit(data)
            except Exception as error:
                self.error(error, window, title)
                return
            window.destroy()

        def remove_row():
            if not messagebox.askyesno("Убрать из табеля", "Удалить строку сотрудника со всеми отметками за этот месяц?",
                                       parent=window, default="no"):
                return
            try:
                remove()
            except Exception as error:
                self.error(error, window, title)
                return
            window.destroy()

        footer = actions(body)
        if remove:
            add_button(footer, "Убрать из табеля", remove_row)
        add_button(footer, "Сохранить", save, side="right", primary=True)
        add_button(footer, "Отмена", window.destroy, side="right")
        window.bind("<Return>", lambda _event: save())
        widgets["name"].selection_range(0, "end")
        reveal(widgets["name"])
        return window

    def staff_details(self, row, *, parent=None):
        if not row:
            return
        record = row["record"]

        def save(data):
            self.store.update_row(record["id"], data)
            self.reload("Данные сотрудника в табеле сохранены")

        def remove():
            self.store.remove_row(record["id"])
            self.undo_data = None
            self.reload("Строка сотрудника удалена")

        return self.staff_form(parent or self.root, f"Сотрудник в табеле · {period_text(self.sheet)}", save,
                               record, remove=remove, groups=self.sheet.get("groups", []))

    def add_staff(self):
        if self.sheet:
            self.people(adding=True)

    def people(self, adding=False):
        title = "Добавить сотрудника в табель" if adding else "Справочник сотрудников"
        window, body, reveal = dialog(self.root, title, width=780, height=500)
        bar = ttk.Frame(body)
        bar.pack(fill="x", pady=(0, 12))
        ttk.Label(bar, text="Поиск по ФИО, должности или номеру").pack(side="left", padx=(0, 12))
        query = tk.StringVar(window)
        search = ttk.Entry(bar, textvariable=query)
        search.pack(side="left", fill="x", expand=True)
        archived = tk.BooleanVar(window, False)
        ttk.Checkbutton(bar, text="Показать неактивных", variable=archived,
                        command=lambda: update()).pack(side="right", padx=(10, 0))
        footer = actions(body)
        tree = self.table(body, (("name", "ФИО", 245, True), ("position", "Должность", 210, True),
                                 ("number", "Номер", 83, False), ("rate", "Ставка", 70, False),
                                 ("status", "Статус", 105, False)))
        people = {}

        def update(target=None):
            tree.delete(*tree.get_children())
            tokens = query.get().casefold().strip().split()
            in_sheet = {row["person_id"] for row in self.sheet["rows"]} if self.sheet else set()
            people.clear()
            for record in self.store.list_people():
                if (not archived.get() and not record["active"]) or (adding and record["id"] in in_sheet):
                    continue
                hay = " ".join(record[key] for key in ("name", "position", "number")).casefold()
                if all(value in hay for value in tokens):
                    people[record["id"]] = record
                    values = (record["name"], record["position"], record["number"], record["rate"],
                              "В табеле" if record["id"] in in_sheet else "Активен" if record["active"] else "Неактивен")
                    tree.insert("", "end", iid=record["id"], values=values)
            candidates = tree.get_children()
            if candidates:
                choice = str(target) if str(target) in candidates else candidates[0]
                tree.selection_set(choice)
                tree.see(choice)

        def edit_person(new=False):
            if new and adding:
                from onboarding_ui import open_onboarding

                open_onboarding(self, parent=window, on_saved=window.destroy)
                return
            current = self.selected_id(tree) if not new else None
            if current is None and not new:
                return

            def save(data):
                person = self.store.save_person(data, current)
                query.set("")
                update(person)
                self.status.set("Справочник сотрудников сохранён")

            self.staff_form(window, "Новый сотрудник" if new else "Карточка в справочнике", save,
                            people.get(current), global_card=True)

        def add():
            person = self.selected_id(tree)
            if person is None or not self.sheet:
                return
            try:
                row_id = self.store.add_person(self.sheet["id"], person)
                self.group_filter = None
                self.search.set("")
                self.reload("Сотрудник добавлен в табель")
                window.destroy()
                row = next(i for i, item in enumerate(self.grid.rows) if item["id"] == row_id)
                self.grid.select(row, -1)
                self.grid.canvas.focus_set()
            except Exception as error:
                self.error(error, window, title)

        add_button(footer, "Новый сотрудник", lambda: edit_person(new=True))
        add_button(footer, "Изменить", edit_person)
        if self.sheet:
            add_button(footer, "В текущий табель", add, side="right", primary=True)
        add_button(footer, "Закрыть", window.destroy, side="right")
        tree.bind("<Double-Button-1>", lambda event: (add() if adding else edit_person()) if tree.identify_row(event.y) else None)
        query.trace_add("write", lambda *_: update())
        update()
        reveal(search)

    def import_excel(self):
        path = filedialog.askopenfilename(parent=self.root, title="Выберите книгу Excel",
                                          filetypes=(("Книга Excel", "*.xlsx"), ("Все файлы", "*.*")))
        if not path:
            return
        self.status.set("Читаем книгу Excel…")
        self.root.configure(cursor="watch")
        self.root.update_idletasks()
        try:
            result = self.store.import_xlsx(path)
            if result["duplicate"]:
                self.status.set("Эта книга уже сохранена в локальной базе")
                messagebox.showinfo("Импорт Excel", "Эта версия книги уже есть в архиве.", parent=self.root)
                return
            imported = set(result["added"])
            records = [record for record in self.store.list_sheets() if record["id"] in imported]
            if records:
                latest = max(records, key=lambda record: (record["year"], record["month"], record["id"]))
                self.load(latest["id"])
            self.status.set(f"Импорт завершён · табелей {len(imported)}")
            summary = (f"Добавлено табелей: {len(imported)}.\nИсходная книга сохранена в архиве." if imported
                       else "Дополнительные таблицы и исходная книга сохранены в архиве.")
            if result["warnings"]:
                message = f"{summary}\n\nЗамечаний при чтении: {len(result['warnings'])}."
                self.text_window("Книга добавлена", message, "\n".join(result["warnings"]))
            else:
                messagebox.showinfo("Импорт Excel", summary, parent=self.root)
        except Exception as error:
            self.status.set("Книга не добавлена")
            self.error(error, title="Импорт Excel")
        finally:
            self.root.configure(cursor="")

    def sources(self, parent):
        window, body, reveal = dialog(parent, "Исходные книги Excel", width=860, height=500)
        ttk.Label(body, text="Оригиналы книг, замечания импорта и дополнительные таблицы.", style="Muted.TLabel").pack(
            anchor="w", pady=(0, 10))
        footer = actions(body)
        tree = self.table(body, (("file", "Имя файла", 430, True), ("date", "Импортировано", 165, False),
                                 ("warnings", "Замечаний", 95, False), ("extras", "Приложений", 100, False)))
        sources = {item["id"]: item for item in self.store.list_sources()}
        for item in sources.values():
            imported = str(item["imported_at"]).replace("T", " ")[:16]
            tree.insert("", "end", iid=item["id"], values=(item["filename"], imported,
                        len(item["warnings"]), len(item["supplemental"])))
        if sources:
            source_id = self.sheet.get("source_id") if self.sheet else None
            choice = source_id if source_id in sources else next(iter(sources))
            tree.selection_set(choice)
            tree.see(choice)

        def show_warnings():
            item = sources.get(self.selected_id(tree))
            if item:
                self.text_window("Замечания импорта", item["filename"],
                                 "\n".join(item["warnings"]) or "При чтении книги замечаний нет.", parent=window)

        def show_extras():
            item = sources.get(self.selected_id(tree))
            if item:
                self.source_details(window, item)

        def save_copy():
            item = sources.get(self.selected_id(tree))
            if item is None:
                return
            path = filedialog.asksaveasfilename(parent=window, title="Сохранить исходный Excel",
                                               defaultextension=".xlsx", initialfile=item["filename"],
                                               filetypes=(("Книга Excel", "*.xlsx"),))
            if path:
                try:
                    self.store.save_source(item["id"], path)
                    self.status.set(f"Оригинал Excel сохранён · {Path(path).name}")
                except Exception as error:
                    self.error(error, window)

        add_button(footer, "Замечания", show_warnings)
        add_button(footer, "Дополнительные таблицы", show_extras)
        add_button(footer, "Сохранить Excel", save_copy, side="right", primary=True)
        add_button(footer, "Закрыть", window.destroy, side="right")
        tree.bind("<Double-Button-1>", lambda event: show_warnings() if tree.identify_row(event.y) else None)
        reveal(tree)

    def source_details(self, parent, source):
        extras = source["supplemental"]
        if not extras:
            messagebox.showinfo("Дополнительные таблицы", "В этой книге нет дополнительных таблиц.", parent=parent)
            return
        window, body, reveal = dialog(parent, "Дополнительные таблицы Excel", width=910, height=530)
        titles = [item.get("title", "Приложение") for item in extras]
        combo = ttk.Combobox(body, values=titles, state="readonly")
        combo.current(0)
        combo.pack(fill="x", pady=(0, 9))
        footer = actions(body)
        area = ttk.Frame(body)
        area.pack(expand=True, fill="both")
        tree = ttk.Treeview(area, show="headings")
        vertical = ttk.Scrollbar(area, orient="vertical", command=tree.yview)
        horizontal = ttk.Scrollbar(area, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        tree.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        area.grid_columnconfigure(0, weight=1)
        area.grid_rowconfigure(0, weight=1)

        def show():
            selected = extras[combo.current()]
            headings = selected.get("columns") or ["Данные"]
            rows = selected.get("rows") or []
            tree.delete(*tree.get_children())
            keys = tuple(f"data{index}" for index in range(len(headings)))
            tree.configure(columns=keys)
            for key, title in zip(keys, headings):
                tree.heading(key, text=title)
                tree.column(key, width=max(120, min(300, len(str(title)) * 8)), stretch=True)
            for row in rows:
                if isinstance(row, dict):
                    row = [row.get(title, "") for title in headings]
                display = [value if isinstance(value, (str, int, float)) else json.dumps(value, ensure_ascii=False)
                           for value in row]
                tree.insert("", "end", values=display)

        add_button(footer, "Закрыть", window.destroy, side="right")
        combo.bind("<<ComboboxSelected>>", lambda _event: show())
        show()
        reveal(combo)

    def text_window(self, title, subtitle, content, parent=None):
        parent = parent or self.root
        window, body, reveal = dialog(parent, title, width=750, height=520)
        ttk.Label(body, text=subtitle, wraplength=680, font=(FONT, 11, "bold")).pack(anchor="w", pady=(0, 12))
        footer = actions(body)
        add_button(footer, "Закрыть", window.destroy, side="right", primary=True)
        frame = ttk.Frame(body)
        frame.pack(expand=True, fill="both")
        text = tk.Text(frame, background=PAPER, foreground=INK, relief="flat", wrap="word",
                       font=(FONT, 10), padx=12, pady=9, spacing3=5,
                       selectbackground=SELECT, selectforeground=INK)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        text.pack(side="left", expand=True, fill="both")
        text.insert("1.0", content)
        text.configure(state="disabled")
        reveal(text)

    def check(self):
        if not self.sheet:
            return
        issues = check_sheet(self.sheet)
        notes = self.sheet.get("notes", "").strip()
        if not issues and not notes:
            messagebox.showinfo("Проверка табеля", "Замечаний нет. Табель можно распечатать.", parent=self.root)
            return
        paragraphs = []
        if notes:
            paragraphs.append(f"Примечания к табелю\n{notes}")
        if issues:
            paragraphs.append("Проверка текущих отметок\n" + "\n".join(f"• {issue}" for issue in issues))
        self.text_window("Проверка табеля", f"{period_text(self.sheet)} · замечаний {len(issues)}",
                         "\n\n".join(paragraphs))

    def print_dialog(self):
        if self.sheet:
            from print_ui import open_print

            open_print(self)

    def backup_dialog(self):
        window, body, reveal = dialog(self.root, "Резервные копии", width=565)
        ttk.Label(body, text="Копия включает табели, сотрудников и оригиналы Excel.", wraplength=510).pack(anchor="w")
        ttk.Label(body, text="Папка базы", font=(FONT, 9, "bold")).pack(anchor="w", pady=(12, 2))
        location = ttk.Entry(body)
        location.insert(0, str(self.store.path.parent))
        location.configure(state="readonly")
        location.pack(fill="x")

        def save():
            path = filedialog.asksaveasfilename(parent=window, title="Создать резервную копию",
                                               initialfile=f"Табель — копия {date.today():%Y-%m-%d}.sqlite3",
                                               defaultextension=".sqlite3", filetypes=(("База Табеля", "*.sqlite3"),))
            if path:
                try:
                    self.store.backup(path)
                    self.status.set(f"Резервная копия сохранена · {Path(path).name}")
                    messagebox.showinfo("Резервная копия", f"Копия сохранена.\n{path}", parent=window)
                except Exception as error:
                    self.error(error, window, "Резервная копия")

        def restore():
            path = filedialog.askopenfilename(parent=window, title="Выберите резервную копию",
                                              filetypes=(("База Табеля", "*.sqlite3 *.db"), ("Все файлы", "*.*")))
            if not path or not messagebox.askyesno("Восстановление базы",
                    "Заменить текущую базу выбранной копией? Перед заменой приложение сохранит текущие данные.",
                    parent=window, default="no"):
                return
            try:
                self.store.restore(path)
                entries = self.store.list_sheets()
                saved = self.store.last_sheet_id()
                selected = saved if any(record["id"] == saved for record in entries) else entries[0]["id"] if entries else None
                self.load(selected)
                self.refresh_settings()
                self.status.set("База восстановлена из резервной копии")
                window.destroy()
            except Exception as error:
                self.error(error, window, "Восстановление базы")

        def open_folder():
            try:
                os.startfile(self.store.path.parent)
            except OSError as error:
                self.error(error, window)

        footer = actions(body)
        add_button(footer, "Папка базы", open_folder)
        add_button(footer, "Восстановить", restore)
        button = add_button(footer, "Создать копию", save, side="right", primary=True)
        reveal(button)

    def help(self):
        from help_ui import open_help

        open_help(self)


def run(store):
    root = tk.Tk()
    icon = Path(__file__).with_name("icon.ico")
    if icon.is_file():
        try:
            root.iconbitmap(default=str(icon))
        except (OSError, tk.TclError):
            pass
    app = TimesheetApp(root, store)
    root.report_callback_exception = lambda _kind, error, _trace: app.error(error)
    root.mainloop()
