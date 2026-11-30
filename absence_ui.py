"""Vacation and sick leave periods with a preview of timesheet changes."""

from collections import Counter
from datetime import date, datetime
import tkinter as tk
from tkinter import messagebox, ttk


LABELS = {"ОТ": "Ежегодный отпуск (ОТ)", "Б": "Больничный (Б)"}


def _parse_date(value, label):
    text = value.strip()
    for parse in (date.fromisoformat, lambda raw: datetime.strptime(raw, "%d.%m.%Y").date()):
        try:
            return parse(text)
        except ValueError:
            continue
    raise ValueError(f"Укажите поле «{label}» в виде ДД.ММ.ГГГГ или ГГГГ-ММ-ДД.")


def _display_date(iso):
    return date.fromisoformat(iso).strftime("%d.%m.%Y")


def _table(parent, columns):
    table = ttk.Treeview(parent, columns=tuple(key for key, _, _, _ in columns), show="headings", height=5,
                         selectmode="browse")
    scroll = ttk.Scrollbar(parent, orient="vertical", command=table.yview)
    table.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    table.pack(side="left", expand=True, fill="both")
    for key, label, width, stretch in columns:
        table.heading(key, text=label)
        table.column(key, width=width, minwidth=min(width, 64), stretch=stretch,
                     anchor="e" if key in ("count", "replacements") else "w")
    return table


def open_absences(app):
    sheet = app.sheet
    if not sheet or not sheet["rows"]:
        messagebox.showinfo("Отпуск и больничный", "Откройте табель с сотрудниками.", parent=app.root)
        return
    AbsenceWindow(app, sheet)


class AbsenceWindow:
    def __init__(self, app, sheet):
        from ui import FONT, actions, add_button, dialog, period_text

        self.app = app
        self.sheet = sheet
        self.store = app.store
        self.roster = sheet["rows"]
        self.edit_id = None
        self.preview = None
        self.history = {}
        self.loading = False
        self.default_date = date(sheet["year"], sheet["month"], 1).strftime("%d.%m.%Y")
        current_employee = app.grid.staff_selected()
        initial = next((i for i, row in enumerate(self.roster)
                        if current_employee and row["id"] == current_employee["id"]), 0)
        width = min(855, max(680, app.root.winfo_screenwidth() - 36))
        height = min(615, max(435, app.root.winfo_screenheight() - 78))
        self.window, body, reveal = dialog(app.root, "Отпуск и больничный", width=width, height=height)
        self.window.minsize(min(width, 710), min(height, 435))
        body.configure(width=width, height=height)
        body.pack_propagate(False)

        heading = ttk.Frame(body)
        heading.pack(fill="x", pady=(0, 9))
        ttk.Label(heading, text="Отпуск и больничный", font=(FONT, 17, "bold")).pack(side="left")
        ttk.Label(heading, text=period_text(sheet), style="Muted.TLabel").pack(side="right")

        footer = actions(body)
        add_button(footer, "Закрыть", self.window.destroy, compact=True)
        add_button(footer, "Новый период", self.new_period, compact=True)
        self.save_button = add_button(footer, "Сохранить период", self.save, side="right", primary=True)
        add_button(footer, "Предпросмотр", self.make_preview, side="right", compact=True)

        form = ttk.Frame(body)
        form.pack(fill="x")
        self.form_title = tk.StringVar(self.window, "Новый период")
        ttk.Label(form, textvariable=self.form_title, style="Muted.TLabel").grid(
            row=0, column=0, columnspan=6, sticky="w", pady=(0, 3))
        ttk.Label(form, text="Сотрудник").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=3)
        employee_labels = [self._employee_label(row) for row in self.roster]
        repeated = Counter(employee_labels)
        choices = [f"{label} · строка {i}" if repeated[label] > 1 else label
                   for i, label in enumerate(employee_labels, 1)]
        self.employee = ttk.Combobox(form, values=choices, state="readonly", width=32)
        self.employee.current(initial)
        self.employee.grid(row=1, column=1, columnspan=5, sticky="ew", pady=3)
        self.employee.bind("<<ComboboxSelected>>", self._employee_changed)

        self.code = tk.StringVar(self.window, LABELS["ОТ"])
        self.start = tk.StringVar(self.window, self.default_date)
        self.end = tk.StringVar(self.window, self.default_date)
        self.note = tk.StringVar(self.window)
        ttk.Label(form, text="Вид").grid(row=2, column=0, sticky="w", padx=(0, 8), pady=3)
        ttk.Combobox(form, textvariable=self.code, values=tuple(LABELS.values()), width=21,
                     state="readonly").grid(row=2, column=1, sticky="ew", pady=3)
        ttk.Label(form, text="Начало").grid(row=2, column=2, sticky="w", padx=(10, 6), pady=3)
        start_entry = ttk.Entry(form, textvariable=self.start, width=12)
        start_entry.grid(row=2, column=3, sticky="ew", pady=3)
        ttk.Label(form, text="Окончание").grid(row=2, column=4, sticky="w", padx=(10, 6), pady=3)
        ttk.Entry(form, textvariable=self.end, width=12).grid(row=2, column=5, sticky="ew", pady=3)
        ttk.Label(form, text="Примечание").grid(row=3, column=0, sticky="w", padx=(0, 8), pady=3)
        ttk.Entry(form, textvariable=self.note).grid(row=3, column=1, columnspan=5, sticky="ew", pady=3)
        form.grid_columnconfigure(1, weight=2)
        form.grid_columnconfigure(3, weight=1)
        form.grid_columnconfigure(5, weight=1)

        explanation = ("Обе даты включены. Отпуск включает обычные выходные и пропускает нерабочие праздники. "
                       "Больничный учитывает все календарные даты. Для сохранённого периода доступна кнопка «Оплата периода…».")
        ttk.Label(body, text=explanation, style="Muted.TLabel", wraplength=width - 56).pack(
            fill="x", pady=(4, 8), anchor="w")
        self.tabs = ttk.Notebook(body)
        self.tabs.pack(fill="both", expand=True)
        self.preview_tab = ttk.Frame(self.tabs, padding=10)
        self.history_tab = ttk.Frame(self.tabs, padding=10)
        self.tabs.add(self.preview_tab, text="Предпросмотр")
        self.tabs.add(self.history_tab, text="Сохранённые периоды")

        self.preview_message = tk.StringVar(self.window)
        ttk.Label(self.preview_tab, textvariable=self.preview_message, wraplength=width - 68).pack(
            fill="x", anchor="w", pady=(0, 6))
        preview_frame = ttk.Frame(self.preview_tab)
        preview_frame.pack(fill="both", expand=True)
        self.preview_table = _table(preview_frame, (("period", "Месяц", 120, False), ("name", "Табель", 300, True),
                                                   ("count", "Дат для отметки", 118, False),
                                                   ("replacements", "Замен", 80, False)))

        buttons = ttk.Frame(self.history_tab)
        buttons.pack(fill="x", pady=(0, 6))
        self.edit_button = add_button(buttons, "Изменить", self.edit_period, compact=True)
        self.pay_button = add_button(buttons, "Оплата периода…", self.open_pay, compact=True)
        self.delete_button = add_button(buttons, "Удалить период", self.delete_period, compact=True)
        history_frame = ttk.Frame(self.history_tab)
        history_frame.pack(fill="both", expand=True)
        self.history_table = _table(history_frame, (("name", "Вид", 185, False), ("start", "Начало", 105, False),
                                                   ("end", "Окончание", 105, False), ("note", "Примечание", 210, True)))
        self.history_table.bind("<<TreeviewSelect>>", self._history_buttons)
        self.history_table.bind("<Double-Button-1>", lambda event: self.edit_period()
                                if self.history_table.identify_row(event.y) else None)

        for variable in (self.code, self.start, self.end, self.note):
            variable.trace_add("write", self._changed)
        self._changed()
        self.load_history()
        reveal(start_entry)

    @staticmethod
    def _employee_label(employee):
        number = f"№ {employee['number']}" if employee.get("number") else ""
        details = (employee["name"], number, employee.get("group_name") or employee.get("position"))
        return " · ".join(filter(None, details))

    def _row_id(self):
        return self.roster[self.employee.current()]["id"]

    def _changed(self, *_args):
        if self.loading:
            return
        self.preview = None
        self.preview_message.set("Укажите даты и нажмите «Предпросмотр», чтобы увидеть отметки и возможные замены.")
        self.preview_table.delete(*self.preview_table.get_children())
        self.save_button.state(["disabled"])

    def _employee_changed(self, _event):
        self.edit_id = None
        self.form_title.set("Новый период")
        self._changed()
        self.load_history()

    def _input(self):
        first = _parse_date(self.start.get(), "Начало")
        last = _parse_date(self.end.get(), "Окончание")
        if last < first:
            raise ValueError("Окончание периода должно быть в день начала или позже.")
        code = next(key for key, label in LABELS.items() if label == self.code.get())
        return dict(code=code, start_on=first.isoformat(), end_on=last.isoformat(), note=self.note.get().strip())

    def load_history(self, select_id=None):
        try:
            periods = self.store.list_absences(self.sheet["id"], self._row_id())
        except Exception as error:
            self.app.error(error, self.window, "Сохранённые периоды")
            return
        self.history = {item["id"]: item for item in periods}
        self.history_table.delete(*self.history_table.get_children())
        for item in periods:
            self.history_table.insert("", "end", iid=str(item["id"]), values=(
                LABELS[item["code"]], _display_date(item["start_on"]), _display_date(item["end_on"]), item.get("note", "")))
        if select_id in self.history:
            self.history_table.selection_set(str(select_id))
            self.history_table.focus(str(select_id))
            self.history_table.see(str(select_id))
        self._history_buttons()

    def _history_buttons(self, _event=None):
        state = ["!disabled"] if self.history_table.selection() else ["disabled"]
        self.edit_button.state(state)
        self.pay_button.state(state)
        self.delete_button.state(state)

    def _history_item(self):
        chosen = self.history_table.selection()
        return self.history.get(int(chosen[0])) if chosen else None

    def open_pay(self):
        from absence_pay_ui import open_absence_pay

        item = self._history_item()
        if item:
            open_absence_pay(self.app, self.sheet, self._row_id(), parent=self.window, absence_id=item["id"],
                             on_change=lambda: self._reload("Данные для оплаты периода обновлены"))

    def new_period(self):
        self.edit_id = None
        self.form_title.set("Новый период")
        self.loading = True
        self.code.set(LABELS["ОТ"])
        self.start.set(self.default_date)
        self.end.set(self.default_date)
        self.note.set("")
        self.loading = False
        self._changed()
        self.tabs.select(self.preview_tab)

    def edit_period(self):
        item = self._history_item()
        if item is None:
            return
        self.edit_id = item["id"]
        self.form_title.set("Изменение сохранённого периода")
        self.loading = True
        self.code.set(LABELS[item["code"]])
        self.start.set(_display_date(item["start_on"]))
        self.end.set(_display_date(item["end_on"]))
        self.note.set(item.get("note", ""))
        self.loading = False
        self._changed()
        self.tabs.select(self.preview_tab)

    def _render_preview(self, result):
        from ui import period_text

        self.preview = result
        lines = [f"Дат для отметки {result['days']} · в табелях {result['existing_days']}"]
        if result["excluded"]:
            lines.append(f"пропущено праздников {result['excluded']}")
        if result["pending_days"]:
            lines.append(f"ожидают табелей {result['pending_days']}")
        if result["replacements"]:
            lines.append(f"замен существующих отметок {result['replacements']}")
        self.preview_message.set(" · ".join(lines))
        self.preview_table.delete(*self.preview_table.get_children())
        for item in result["sheets"]:
            self.preview_table.insert("", "end", values=(period_text(item), item["title"],
                                      item["count"], item["replacements"]))
        self.save_button.state(["!disabled"] if result["days"] or self.edit_id is not None else ["disabled"])
        self.tabs.select(self.preview_tab)

    def make_preview(self):
        try:
            preview = self.store.preview_absence(self.sheet["id"], self._row_id(), self._input(), self.edit_id)
        except Exception as error:
            self.app.error(error, self.window, "Предпросмотр периода")
            return
        self._render_preview(preview)

    def save(self):
        if self.preview is None:
            return
        try:
            data = self._input()
            preview = self.store.preview_absence(self.sheet["id"], self._row_id(), data, self.edit_id)
            if preview != self.preview:
                self._render_preview(preview)
                return
            replacements = preview["replacements"]
            if replacements and not messagebox.askyesno("Заменить отметки",
                    f"Период заменит уже внесённые отметки в {replacements} ячейках. Сохранить с заменой?",
                    parent=self.window, default="no"):
                return
            identifier = self.store.save_absence(self.sheet["id"], self._row_id(), data, self.edit_id,
                                                 overwrite=bool(replacements))
        except Exception as error:
            self.app.error(error, self.window, "Сохранить период")
            return
        self._reload("Период отсутствия сохранён")
        self.new_period()
        self.load_history(select_id=identifier)
        self.tabs.select(self.history_tab)

    def delete_period(self):
        item = self._history_item()
        if item is None:
            return
        if not messagebox.askyesno("Удалить период",
                f"Удалить период {_display_date(item['start_on'])} – {_display_date(item['end_on'])}? "
                "Программа восстановит прежние значения в ячейках, где сохранилась отметка этого периода.",
                parent=self.window, default="no"):
            return
        try:
            self.store.delete_absence(self.sheet["id"], item["id"])
        except Exception as error:
            self.app.error(error, self.window, "Удалить период")
            return
        self._reload("Период отсутствия удалён")
        self.new_period()
        self.load_history()
        self.tabs.select(self.history_tab)

    def _reload(self, message):
        self.app.undo_data = None
        self.app.reload(message)
