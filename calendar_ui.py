"""Calendar overrides, monthly employee groups and highlighting controls."""

from calendar import monthrange
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re
import tkinter as tk
from tkinter import colorchooser, messagebox, ttk

from domain import daily_totals, format_hours, normalize_rule, rule_matches, summarize
from production_calendar import TRANSFERRED_DAYS_OFF, calendar_mark
from schedules import text_color


CALENDAR_LABELS = {"Праздник / выходной": "holiday", "Рабочий день": "working"}
SCOPES = {"Дневная ячейка": "cell", "Итог сотрудника": "employee", "Итог дня": "day"}
METRICS = {"Всего часов": "total", "Явка": "regular", "Ночные": "night", "Сверхурочные": "overtime",
           "Работа в выходной или праздник": "holiday", "Выходы": "worked_days", "Неявки": "absences"}
OPERATORS = {"Больше (>)": "gt", "Не меньше (≥)": "gte", "Меньше (<)": "lt", "Не больше (≤)": "lte", "Равно (=)": "eq"}
SYMBOLS = {"gt": ">", "gte": "≥", "lt": "<", "lte": "≤", "eq": "="}
COUNT_METRICS = {"worked_days", "absences"}
RED = "#DC2626"
PREVIEW_COLORS = (RED, "#FB923C", "#FACC15", "#8B5CF6", "#2563EB", "#16A34A")


def _reverse(mapping, key):
    return next(label for label, value in mapping.items() if key == value)


def _choose_color(window, var, title):
    _, chosen = colorchooser.askcolor(color=var.get(), parent=window, title=title)
    if chosen:
        var.set(chosen.upper())


def _swatch(frame, row, variable, window, title="Цвет", bright=False):
    from ui import FONT

    ttk.Label(frame, text=title).grid(row=row, column=0, sticky="w", pady=4)
    palette = ttk.Frame(frame)
    palette.grid(row=row, column=1, sticky="w", pady=4)
    sample = tk.Button(palette, relief="flat", font=(FONT, 9, "bold"), padx=9,
                       command=lambda: _choose_color(window, variable, title))
    sample.pack(side="left", padx=(0, 10))

    def update(*_):
        chosen = variable.get()
        ink = text_color(chosen)
        sample.configure(text=chosen + " · выбрать", background=chosen, foreground=ink,
                         activebackground=chosen, activeforeground=ink)

    if bright:
        for color in PREVIEW_COLORS:
            button = tk.Button(palette, text="  ", background=color, activebackground=color, relief="flat",
                               command=lambda value=color: variable.set(value), padx=2, takefocus=False)
            button.pack(side="left", padx=(0, 4))
    variable.trace_add("write", update)
    update()


def open_calendar(app, initial_day=None):
    from ui import (FONT, HOLIDAY_HEADER, INK, PAPER, SUNDAY_HEADER, WEEKDAYS, WEEKEND_HEADER,
                    WORKING_HEADER, actions, add_button, dialog, form_field, period_text)

    sheet = app.sheet
    year, month = sheet["year"], sheet["month"]
    first, count = monthrange(year, month)
    window, body, reveal = dialog(app.root, "Календарь · " + period_text(sheet), width=540)
    current = tk.IntVar(window, initial_day or (app.grid.selection[1] + 1 if app.grid.selected_cells() else 1))
    name = tk.StringVar(window)
    kind = tk.StringVar(window)
    status = tk.StringVar(window)
    panel = ttk.Frame(body)
    panel.pack(fill="x")
    for col, caption in enumerate(WEEKDAYS):
        panel.columnconfigure(col, weight=1, uniform="week")
        ttk.Label(panel, text=caption.upper(), anchor="center", style="Muted.TLabel").grid(row=0, column=col, sticky="ew", pady=(0, 5))
    day_buttons = {}
    for number in range(1, count + 1):
        week, weekday = divmod(first + number - 1, 7)
        button = tk.Button(panel, text=str(number), font=(FONT, 10, "bold"), relief="flat", pady=7,
                           command=lambda day=number: pick(day))
        button.grid(row=week + 1, column=weekday, sticky="ew", padx=2, pady=2)
        day_buttons[number] = button
    ttk.Separator(body).pack(fill="x", pady=12)
    ttk.Label(body, textvariable=status, font=(FONT, 12, "bold")).pack(anchor="w", pady=(0, 5))
    form = ttk.Frame(body)
    form.pack(fill="x")
    ttk.Label(form, text="Тип отметки").grid(row=0, column=0, sticky="w", padx=(0, 14), pady=4)
    ttk.Combobox(form, textvariable=kind, values=tuple(CALENDAR_LABELS), state="readonly").grid(row=0, column=1, sticky="ew", pady=4)
    name_box = form_field(form, 1, "Название", name)
    hint = ("Для графика 5/2 переносы и сокращения уже учтены. П — праздник, В — перенос выходного, "
            "Р — рабочий день, −1 — на час короче." if year in TRANSFERRED_DAYS_OFF
            else "Для этого года доступны федеральные праздники и ручные отметки.")
    ttk.Label(body, text=hint, style="Muted.TLabel", wraplength=485).pack(anchor="w", pady=(8, 0))
    ttk.Label(body, text="Ручная отметка действует во всех табелях на эту дату.",
              style="Muted.TLabel").pack(anchor="w", pady=(5, 0))

    def pick(day):
        current.set(day)
        records = app.sheet.get("holidays", {})
        selected = records.get(day)
        dt = date(year, month, day)
        specials = {"holiday": HOLIDAY_HEADER, "working": WORKING_HEADER}
        for number, button in day_buttons.items():
            weekday = (first + number - 1) % 7
            base = SUNDAY_HEADER if weekday == 6 else WEEKEND_HEADER if weekday == 5 else PAPER
            record = records.get(number)
            color = specials[record["kind"]] if record else base
            mark = calendar_mark(record)
            button.configure(text=f"{number} {mark}".strip(), background=color, activebackground=color, foreground=INK,
                             highlightthickness=2, highlightbackground="#09685F" if day == number else color,
                             relief="solid" if day == number else "flat", borderwidth=1)
        name.set(selected["name"] if selected else "")
        kind.set(_reverse(CALENDAR_LABELS, selected["kind"]) if selected else next(iter(CALENDAR_LABELS)))
        has_override = day in app.sheet.get("calendar_overrides", records)
        source = " · ручная отметка" if has_override else " · календарь РФ" if selected else ""
        status.set(f"{dt:%d.%m.%Y} · {WEEKDAYS[dt.weekday()].capitalize()}{source}")
        remove_button.state(["!disabled"] if has_override else ["disabled"])

    def save(remove=False):
        chosen = CALENDAR_LABELS[kind.get()]
        caption = "" if remove else name.get().strip() or ("Праздничный день" if chosen == "holiday" else "Рабочий день")
        try:
            app.store.set_calendar_day(date(year, month, current.get()), caption, chosen)
            app.reload("Календарная отметка снята" if remove else "Календарь обновлён")
            pick(current.get())
        except Exception as error:
            app.error(error, window, "Календарь")

    footer = actions(body)
    remove_button = add_button(footer, "Снять отметку", lambda: save(remove=True))
    add_button(footer, "Сохранить дату", save, side="right", primary=True)
    add_button(footer, "Закрыть", window.destroy, side="right")
    window.bind("<Return>", lambda _event: save())
    pick(current.get())
    reveal(name_box)


def open_groups(app):
    from ui import FONT, actions, add_button, dialog, form_field, period_text

    sheet_id = app.sheet["id"]
    window, body, reveal = dialog(app.root, "Группы сотрудников · " + period_text(app.sheet), width=870, height=520)
    ttk.Label(body, text="Выберите группу слева и сотрудников справа. Shift и Ctrl помогают выбрать несколько строк.",
              wraplength=800).pack(anchor="w", pady=(0, 9))
    footer = actions(body)
    area = ttk.Frame(body)
    area.pack(fill="both", expand=True)
    left = ttk.Frame(area)
    right = ttk.Frame(area)
    left.pack(side="left", fill="both", padx=(0, 12))
    right.pack(side="left", fill="both", expand=True)
    ttk.Label(left, text="Группы этого месяца", font=(FONT, 10, "bold")).pack(anchor="w", pady=(2, 6))
    group_table = app.table(left, (("name", "Группа", 190, True), ("count", "Людей", 56, False)))
    search = tk.StringVar(window)
    entry = ttk.Entry(right, textvariable=search)
    bar = ttk.Frame(right)
    bar.pack(fill="x", pady=(0, 6))
    ttk.Label(bar, text="Поиск сотрудников").pack(side="left", padx=(0, 7))
    entry.pack(in_=bar, side="left", fill="x", expand=True)
    add_button(bar, "Выбрать все", lambda: people.selection_set(*people.get_children()), side="right", compact=True)
    people = app.table(right, (("name", "Сотрудник", 290, True), ("group", "Группа", 125, True)))
    people.configure(selectmode="extended")

    def refresh(group_id=None, selected=()):
        groups = app.sheet["groups"]
        counts = Counter(row.get("group_id") for row in app.sheet["rows"])
        group_table.delete(*group_table.get_children())
        group_table.insert("", "end", iid="0", values=("Без группы", counts[None]))
        for item in groups:
            tag = "g" + str(item["id"])
            group_table.tag_configure(tag, background=item["color"], foreground=text_color(item["color"]))
            group_table.insert("", "end", iid=str(item["id"]), values=(item["name"], counts[item["id"]]), tags=(tag,))
        group_table.selection_set(str(group_id or 0) if group_table.exists(str(group_id or 0)) else "0")
        update_people(selected)

    def update_people(selected=()):
        tokens = search.get().casefold().split()
        people.delete(*people.get_children())
        for row in app.sheet["rows"]:
            hay = " ".join(row[key] for key in ("name", "position", "number")).casefold()
            if all(token in hay for token in tokens):
                people.insert("", "end", iid=str(row["id"]), values=(row["name"], row.get("group_name") or "Без группы"))
        ids = [str(i) for i in selected if people.exists(str(i))]
        if ids:
            people.selection_set(*ids)
            people.see(ids[0])

    def current_group():
        return int(group_table.selection()[0]) if group_table.selection() else 0

    def edit_group(new=False):
        group_id = None if new else current_group()
        group = next((item for item in app.sheet["groups"] if item["id"] == group_id), None)
        if not new and not group:
            return
        popup, form, show = dialog(window, "Новая группа" if new else "Изменить группу", width=445)
        fields = ttk.Frame(form)
        fields.pack(fill="x")
        name = tk.StringVar(popup, group["name"] if group else "")
        field = form_field(fields, 0, "Название", name)
        color = tk.StringVar(popup, group["color"] if group else "#DCEBFF")
        _swatch(fields, 1, color, popup)

        def save():
            try:
                saved = app.store.save_group(sheet_id, name.get(), color.get(), group_id)
                app.reload("Группа сохранена")
                refresh(saved, people.selection())
                popup.destroy()
            except Exception as error:
                app.error(error, popup, "Группа сотрудников")

        buttons = actions(form)
        add_button(buttons, "Сохранить", save, side="right", primary=True)
        add_button(buttons, "Отмена", popup.destroy, side="right")
        popup.bind("<Return>", lambda _event: save())
        show(field)

    def remove_group():
        selected = current_group()
        if not selected:
            return
        group = next(item for item in app.sheet["groups"] if item["id"] == selected)
        if not messagebox.askyesno("Удалить группу", f"Удалить «{group['name']}»? Сотрудники перейдут в «Без группы».",
                                   parent=window, default="no"):
            return
        try:
            app.store.delete_group(sheet_id, selected)
            app.reload("Группа удалена")
            refresh(0, people.selection())
        except Exception as error:
            app.error(error, window, "Удалить группу")

    def assign():
        selected = people.selection()
        if not selected:
            messagebox.showinfo("Группа сотрудников", "Выберите одну или несколько строк справа.", parent=window)
            return
        group_id = current_group()
        try:
            app.store.assign_group(sheet_id, map(int, selected), group_id or None)
            app.reload(f"Группа обновлена · строк {len(selected)}")
            refresh(group_id, selected)
        except Exception as error:
            app.error(error, window, "Назначить группу")

    add_button(footer, "Новая группа", lambda: edit_group(new=True))
    add_button(footer, "Изменить", edit_group)
    add_button(footer, "Удалить", remove_group)
    add_button(footer, "Назначить выбранным", assign, side="right", primary=True)
    add_button(footer, "Закрыть", window.destroy, side="right")
    group_table.bind("<Double-Button-1>", lambda event: edit_group() if group_table.identify_row(event.y) else None)
    search.trace_add("write", lambda *_: update_people())
    selected_rows = {app.grid.rows[row]["id"] for row, _ in app.grid.selected_cells()}
    selected = app.grid.staff_selected()
    if selected:
        selected_rows.add(selected["id"])
    refresh(selected["record"].get("group_id") if selected else None, selected_rows)
    reveal(entry)


def _threshold(text, metric):
    value = text.strip().replace(",", ".")
    if metric in COUNT_METRICS:
        if not value.isascii() or not value.isdecimal():
            raise ValueError("Укажите целое число выходов или неявок.")
        return int(value)
    match = re.fullmatch(r"(\d{1,8}):(\d{2})", value)
    if match and int(match[2]) < 60:
        return int(match[1]) * 60 + int(match[2])
    if not re.fullmatch(r"\d{1,8}(?:\.\d{1,2})?", value):
        raise ValueError("Укажите порог в часах. Примеры 12, 12,5 или 12:30.")
    try:
        return int((Decimal(value) * 60).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    except InvalidOperation:
        raise ValueError("Укажите порог в часах.") from None


def _format_threshold(rule, unit=False):
    if rule["metric"] in COUNT_METRICS:
        return str(rule["threshold"])
    return format_hours(rule["threshold"]) + (" ч" if unit else "")


def open_rules(app):
    from ui import FONT, actions, add_button, dialog, form_field, period_text

    sheet = app.sheet
    rules = [dict(rule) for rule in sheet["rules"]]
    samples = {"employee": [summarize(row) for row in sheet["rows"]],
               "day": [total for total in daily_totals(sheet["rows"]).values() if total["marked_days"]],
               "cell": [summarize({"days": {1: mark}}) for row in sheet["rows"] for mark in row["days"].values()]}
    window, body, reveal = dialog(app.root, "Правила подсветки · " + period_text(sheet), width=880, height=520)
    ttk.Label(body, text="Первое подходящее правило подсвечивает отметку или итог. Срабатывания показаны по всему табелю.",
              wraplength=820).pack(anchor="w", pady=(0, 10))
    footer = actions(body)
    edit_bar = ttk.Frame(body)
    edit_bar.pack(fill="x", pady=(0, 8))
    table = app.table(body, (("name", "Правило", 200, True), ("scope", "Область", 145, False),
                             ("metric", "Показатель", 150, True), ("threshold", "Условие", 90, False),
                             ("matches", "Срабатываний", 109, False), ("status", "Статус", 70, False)))

    def selected():
        return int(table.selection()[0]) if table.selection() else None

    def refresh(index=None):
        table.delete(*table.get_children())
        counts = Counter(id(match) for scope, values in samples.items() for value in values
                         if (match := rule_matches(rules, scope, value)))
        for i, rule in enumerate(rules):
            scope = rule["scope"]
            tag = f"rule{i}"
            table.tag_configure(tag, background=rule["color"] if rule["enabled"] else "#EDF3F8",
                                foreground=text_color(rule["color"]) if rule["enabled"] else "#536980")
            condition = f"{SYMBOLS[rule['operator']]} {_format_threshold(rule, unit=True)}"
            values = (rule["name"], _reverse(SCOPES, scope), _reverse(METRICS, rule["metric"]), condition,
                      counts[id(rule)], "Вкл." if rule["enabled"] else "Выкл.")
            table.insert("", "end", iid=str(i), values=values, tags=(tag,))
        if index is not None and 0 <= index < len(rules):
            table.selection_set(str(index))
            table.see(str(index))

    def edit(index=None, default=None):
        existing = rules[index] if index is not None else (default or {})
        popup, fields, show = dialog(window, "Новое правило" if index is None else "Изменить правило", width=565)
        form = ttk.Frame(fields)
        form.pack(fill="x")
        name = tk.StringVar(popup, existing.get("name", ""))
        name_entry = form_field(form, 0, "Название", name)
        scope = tk.StringVar(popup, _reverse(SCOPES, existing.get("scope", "cell")))
        metric = tk.StringVar(popup, _reverse(METRICS, existing.get("metric", "total")))
        operator = tk.StringVar(popup, _reverse(OPERATORS, existing.get("operator", "gt")))
        for row, label, variable, choices in ((1, "Область", scope, SCOPES), (2, "Показатель", metric, METRICS),
                                                (3, "Условие", operator, OPERATORS)):
            ttk.Label(form, text=label).grid(row=row, column=0, sticky="w", padx=(0, 14), pady=4)
            ttk.Combobox(form, textvariable=variable, values=tuple(choices), state="readonly").grid(row=row, column=1, sticky="ew", pady=4)
        threshold = tk.StringVar(popup, _format_threshold(existing) if existing.get("metric") else "12")
        form_field(form, 4, "Порог", threshold)
        ttk.Label(form, text="Для часов можно ввести 12,5 или 12:30.", style="Muted.TLabel").grid(row=5, column=1, sticky="w")
        color = tk.StringVar(popup, existing.get("color", RED))
        _swatch(form, 6, color, popup, title="Подсветка", bright=True)
        enabled = tk.BooleanVar(popup, existing.get("enabled", True))
        ttk.Checkbutton(form, text="Использовать правило", variable=enabled).grid(row=7, column=1, sticky="w", pady=(6, 0))

        def commit():
            try:
                code = METRICS[metric.get()]
                rule = normalize_rule(dict(name=name.get(), scope=SCOPES[scope.get()], metric=code,
                                           operator=OPERATORS[operator.get()], threshold=_threshold(threshold.get(), code),
                                           color=color.get(), enabled=enabled.get()))
                if index is None:
                    rules.append(rule)
                else:
                    rules[index] = rule
                refresh(len(rules) - 1 if index is None else index)
                popup.destroy()
            except Exception as error:
                app.error(error, popup, "Правило подсветки")

        buttons = actions(fields)
        add_button(buttons, "Готово", commit, side="right", primary=True)
        add_button(buttons, "Отмена", popup.destroy, side="right")
        popup.bind("<Return>", lambda _event: commit())
        show(name_entry)

    def example():
        edit(default={"name": "Смена больше 12 часов", "scope": "cell", "metric": "total", "operator": "gt",
                      "threshold": 720, "color": RED, "enabled": True})

    def remove():
        index = selected()
        if index is not None:
            rules.pop(index)
            refresh(min(index, len(rules) - 1))

    def move(direction):
        index = selected()
        if index is not None and 0 <= index + direction < len(rules):
            swap = index + direction
            rules[index], rules[swap] = rules[swap], rules[index]
            refresh(swap)

    def save():
        try:
            app.store.save_rules(sheet["id"], rules)
            app.reload("Правила подсветки сохранены")
            window.destroy()
        except Exception as error:
            app.error(error, window, "Правила подсветки")

    add_button(edit_bar, "Добавить", edit)
    add_button(edit_bar, "Изменить", lambda: edit(selected()) if selected() is not None else None)
    add_button(edit_bar, "Удалить", remove)
    add_button(edit_bar, "Поднять", lambda: move(-1))
    add_button(edit_bar, "Опустить", lambda: move(1))
    add_button(edit_bar, "Пример > 12 ч", example, side="right")
    add_button(footer, "Сохранить правила", save, side="right", primary=True)
    add_button(footer, "Отмена", window.destroy, side="right")
    table.bind("<Double-Button-1>", lambda event: edit(selected()) if table.identify_row(event.y) else None)
    refresh(0)
    reveal(table)
