"""Review the difference between payroll saved for two comparable months."""

from datetime import date
import tkinter as tk
from tkinter import messagebox, ttk

from domain import format_hours
from payroll import format_money
from payroll_compare import build_payroll_comparison, comparison_candidates, default_comparison
from ui import FONT, actions, add_button, dialog, identity_text, period_text


TITLE = "Почему изменилась выплата"
STATUS = {
    "changed": "Изменилось",
    "same": "Без изменений",
    "incomplete": "Нужен расчёт",
    "ambiguous": "Сверить состав",
    "current_only": "Только сейчас",
    "previous_only": "Только раньше",
}
STATUS_ORDER = tuple(STATUS)


def open_payroll_comparison(app):
    if app.sheet is None:
        messagebox.showinfo(TITLE, "Откройте табель с месяцем, который хотите сравнить.", parent=app.root)
        return None
    earlier = comparison_candidates(app.sheet, app.store.list_sheets())
    if not earlier:
        messagebox.showinfo(TITLE, "Добавьте более ранний табель этой же организации и подразделения.", parent=app.root)
        return None
    return ComparisonDialog(app, earlier)


def _caption(sheet):
    period = period_text(sheet)
    title = sheet.get("title") or ""
    prefix = f"{period} · {title}" if title and title.casefold() != period.casefold() else period
    return f"{prefix} · № {sheet['id']}"


def _signed(value, formatter=format_money):
    if value is None:
        return "—"
    return ("+" if value > 0 else "") + formatter(value)


def _hour(value):
    return "—" if value is None else format_hours(value)


class ComparisonDialog:
    def __init__(self, app, earlier):
        self.app, self.current_id, self.earlier = app, app.sheet["id"], earlier
        self.sheet = app.sheet
        self.previous = None
        self.report = None
        self.rows = {}
        self.scopes = [("Весь табель", "all", None)]
        self.scopes.extend((f"{group['name']} · группа", "group", group["id"]) for group in self.sheet["groups"])
        if any(row.get("group_id") is None for row in self.sheet["rows"]):
            self.scopes.append(("Без группы", "ungrouped", None))

        width = min(914, max(760, app.root.winfo_screenwidth() - 36))
        height = min(528, max(436, app.root.winfo_screenheight() - 58))
        self.window, body, reveal = dialog(app.root, TITLE, width=width, height=height)
        ttk.Label(body, text=f"{TITLE} · {period_text(self.sheet)}",
                  font=(FONT, 16, "bold")).pack(anchor="w")
        if caption := identity_text(self.sheet):
            ttk.Label(body, text=caption, wraplength=width - 44, style="Muted.TLabel").pack(anchor="w")

        controls = ttk.Frame(body)
        controls.pack(fill="x", pady=(10, 5))
        ttk.Label(controls, text="Сравнить с").pack(side="left", padx=(0, 7))
        self.period = ttk.Combobox(controls, values=[_caption(sheet) for sheet in earlier], state="readonly", width=34)
        self.period.pack(side="left")
        linked = app.store.rollover_source(self.current_id)
        target = default_comparison(earlier, linked)
        if target is not None:
            self.period.current(next(i for i, sheet in enumerate(earlier) if sheet["id"] == target))
        self.period.bind("<<ComboboxSelected>>", self.refresh)
        ttk.Label(controls, text="Состав").pack(side="left", padx=(12, 7))
        self.scope = ttk.Combobox(controls, values=[entry[0] for entry in self.scopes], state="readonly", width=19)
        self.scope.pack(side="left")
        target_scope = ("ungrouped", None) if app.group_filter == 0 else ("group", app.group_filter)
        self.scope.current(next((i for i, option in enumerate(self.scopes) if option[1:] == target_scope), 0))
        self.scope.bind("<<ComboboxSelected>>", self.refresh)

        self.summary = tk.StringVar(self.window)
        self.payable = tk.StringVar(self.window)
        ttk.Label(body, textvariable=self.summary, wraplength=width - 45,
                  font=(FONT, 10, "bold")).pack(anchor="w")
        ttk.Label(body, textvariable=self.payable, wraplength=width - 45,
                  style="Muted.TLabel").pack(anchor="w", pady=(2, 6))

        footer = actions(body)
        self.days_button = add_button(footer, "Дни табеля…", self.open_days, compact=True)
        self.pay_button = add_button(footer, "Текущий расчёт…", self.open_payroll, compact=True)
        add_button(footer, "Закрыть", self.window.destroy, side="right", primary=True)

        content = ttk.Frame(body)
        content.pack(fill="both", expand=True)
        content.columnconfigure(0, weight=2)
        content.columnconfigure(1, weight=3)
        content.rowconfigure(0, weight=1)
        roster = ttk.Frame(content)
        roster.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        pane = ttk.Frame(content)
        pane.grid(row=0, column=1, sticky="nsew")
        self.people = app.table(roster, (("name", "Сотрудник", 149, True), ("delta", "Разница, ₽", 92, False),
                                         ("status", "Статус", 105, False)))
        self.people.column("delta", anchor="e")
        self.people.tag_configure("changed", background="#EAF3FF")
        self.people.tag_configure("incomplete", background="#FFF2DC")
        self.people.bind("<<TreeviewSelect>>", self.select_employee)

        note_width = max(320, (width - 56) * 3 // 5 - 18)
        self.note = tk.StringVar(self.window)
        self.summary_employee = tk.StringVar(self.window)
        ttk.Label(pane, textvariable=self.summary_employee, wraplength=note_width,
                  font=(FONT, 10, "bold")).pack(anchor="w", pady=(0, 4))
        ttk.Label(pane, textvariable=self.note, wraplength=note_width,
                  style="Muted.TLabel").pack(side="bottom", fill="x", pady=(5, 0))
        tabs = ttk.Notebook(pane)
        tabs.pack(fill="both", expand=True)
        self.tables = {}
        for key, caption, difference in (
            ("bridge", "Разница", "Влияние, ₽"), ("accruals", "Начисления", "Разница, ₽"),
            ("facts", "Часы и ставка", "Разница"),
        ):
            frame = ttk.Frame(tabs, padding=4)
            tabs.add(frame, text=caption)
            table = app.table(frame, (("title", "Что изменилось", 157, True), ("old", "Было", 74, False),
                                      ("new", "Стало", 74, False), ("delta", difference, 85, False)))
            for column in ("old", "new", "delta"):
                table.column(column, anchor="e")
            self.tables[key] = table
        self.refresh()
        reveal(self.period)

    def refresh(self, _event=None):
        last = self.selected()
        prior_key = last["employee"]["person_id"] if last and "person_id" in last["employee"] else None
        self.people.delete(*self.people.get_children())
        self.rows.clear()
        self.report = None
        self.previous = None
        index = self.period.current()
        if index < 0:
            self.summary.set("Выберите прошлый табель для сравнения.")
            self.payable.set("")
            self.select_employee()
            return
        current = self.app.store.get_sheet(self.current_id)
        previous = self.app.store.get_sheet(self.earlier[index]["id"])
        if current is None or previous is None:
            self.summary.set("Откройте окно сравнения заново, чтобы выбрать доступные табели.")
            self.payable.set("")
            self.select_employee()
            return
        self.sheet, self.previous = current, previous
        _, scope, group_id = self.scopes[self.scope.current()]
        try:
            report = build_payroll_comparison(current, previous, self.app.store.calculation_inputs,
                                              scope=scope, group_id=group_id)
        except ValueError as error:
            self.summary.set(str(error))
            self.payable.set("")
            self.select_employee()
            return
        self.report = report
        self.summary.set(f"Сопоставлено {report['compared']} из {report['count']} · изменилось {report['changed']}")
        if report["compared"]:
            self.payable.set(f"К выплате по сопоставленным · {format_money(report['payable_before'])} ₽"
                             f" → {format_money(report['payable_after'])} ₽")
        else:
            self.payable.set("Для разницы нужна рассчитанная сумма по одному сотруднику в обоих месяцах.")

        ordered = sorted(report["rows"], key=lambda row: (STATUS_ORDER.index(row["status"]),
                                                           row["employee"]["name"].casefold()))
        selected = None
        for i, row in enumerate(ordered):
            key = str(i)
            employee = row["employee"]
            self.rows[key] = row
            self.people.insert("", "end", iid=key, tags=(row["status"],),
                               values=(employee["name"], _signed(row["delta"]), STATUS[row["status"]]))
            if prior_key is not None and employee.get("person_id") == prior_key:
                selected = key
        if self.rows:
            selected = selected if selected is not None else "0"
            self.people.selection_set(selected)
            self.people.focus(selected)
            self.people.see(selected)
        self.select_employee()

    def selected(self):
        key = self.people.selection()
        return self.rows.get(key[0]) if key else None

    def select_employee(self, _event=None):
        row = self.selected()
        self.days_button.state(["!disabled"] if row and (row["previous"] or row["current"]) else ["disabled"])
        self.pay_button.state(["!disabled"] if row and row["current"] else ["disabled"])
        for table in self.tables.values():
            table.delete(*table.get_children())
        if row is None:
            self.summary_employee.set("")
            self.note.set("")
            return
        self.note.set((row["note"] or "Разница рассчитана по сохранённым данным двух табелей.")[:340])
        self.summary_employee.set("Остаток к выплате · "
                                  f"{_money_or_dash(row['before'])} → {_money_or_dash(row['after'])}")
        bridge = self.tables["bridge"]
        for item in row["bridge"]:
            bridge.insert("", "end", values=(item["title"], format_money(item["old"]), format_money(item["new"]),
                                              _signed(item["effect"])))
        if row["bridge"]:
            old, new = row["previous_take_home"], row["current_take_home"]
            bridge.insert("", "end", values=("На руки за месяц", format_money(old), format_money(new), ""))
            bridge.insert("", "end", values=("Остаток к выплате", format_money(row["before"]),
                                              format_money(row["after"]), _signed(row["delta"])))
        for item in row["accruals"]:
            self.tables["accruals"].insert("", "end", values=(item["title"], format_money(item["old"]),
                                                            format_money(item["new"]), _signed(item["delta"])))
        if row["bridge"] and not row["accruals"]:
            self.tables["accruals"].insert("", "end", values=("Без изменений", "", "", ""))
        for item in row["facts"]:
            formatter = _hour if item["unit"] == "hours" else format_money
            self.tables["facts"].insert("", "end", values=(item["title"], formatter(item["old"]),
                                                         formatter(item["new"]), _signed(item["delta"], formatter)))

    def open_payroll(self):
        row = self.selected()
        if row and row["current"]:
            from payroll_ui import open_payroll

            editor = open_payroll(self.app, row["current"]["employee"]["id"], parent=self.window, from_registry=True)
            if editor:
                self.window.wait_window(editor.window)
                self.refresh()

    def open_days(self):
        row = self.selected()
        if row and (row["current"] or row["previous"]):
            _show_days(self.app, self.window, row, self.sheet, self.previous)


def _money_or_dash(value):
    return "—" if value is None else f"{format_money(value)} ₽"


def _show_days(app, parent, row, current, previous):
    window, body, reveal = dialog(parent, "Отметки двух месяцев", width=720, height=410)
    ttk.Label(body, text=row["employee"]["name"], font=(FONT, 13, "bold")).pack(anchor="w", pady=(0, 6))
    chooser = ttk.Combobox(body, state="readonly", width=30)
    chooser.pack(anchor="w", pady=(0, 8))
    options = [(sheet, entry["employee"]) for sheet, entry in ((current, row["current"]), (previous, row["previous"]))
               if entry is not None]
    chooser.configure(values=[period_text(sheet) for sheet, _ in options])
    chooser.current(0)
    add_button(actions(body), "Закрыть", window.destroy, side="right", primary=True)
    note = tk.StringVar(window)
    ttk.Label(body, textvariable=note, wraplength=670, style="Muted.TLabel").pack(side="bottom", fill="x", pady=(5, 0))
    table = app.table(body, (("day", "Дата", 95, True), ("code", "Код", 75, False), ("daytime", "Явка", 81, False),
                             ("night", "Ночные", 81, False), ("extra", "Сверхурочные", 105, False),
                             ("holiday", "РВ", 68, False)))

    def selected(_event=None):
        _, employee = options[chooser.current()]
        selection = table.selection()
        entry = employee["days"].get(int(selection[0]), {}) if selection else {}
        notes = [entry.get("note", "")]
        if entry.get("holiday_included"):
            notes.append("Часы РВ входят в смену.")
        note.set(" · ".join(text for text in notes if text)[:300])

    def update(_event=None):
        sheet, employee = options[chooser.current()]
        table.delete(*table.get_children())
        for day, entry in sorted(employee["days"].items()):
            when = date(sheet["year"], sheet["month"], day)
            hours = [format_hours(entry.get(key, 0)) if entry.get(key) else "—"
                     for key in ("regular", "night", "overtime", "holiday")]
            table.insert("", "end", iid=str(day), values=(f"{when:%d.%m.%Y}", entry.get("code") or "—", *hours))
        if children := table.get_children():
            table.selection_set(children[0])
            table.focus(children[0])
        selected()

    table.bind("<<TreeviewSelect>>", selected)
    chooser.bind("<<ComboboxSelected>>", update)
    update()
    reveal(chooser)
    return window
