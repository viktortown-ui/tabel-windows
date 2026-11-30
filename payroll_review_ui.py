"""Review timesheet and payroll issues from one window."""

from datetime import date
import tkinter as tk
from tkinter import messagebox, ttk

from payroll import format_money
from payroll_review import build_payroll_review
from ui import FONT, actions, add_button, dialog, identity_text, period_text


TITLE = "Проверка перед выплатой"
STATUS = {
    "blocked": "Исправить",
    "review": "Сверить",
    "ready": "Без замечаний",
}
ACTION = {
    "day": "Открыть отметку…",
    "payroll": "Открыть расчёт…",
    "benefits": "Открыть начисления…",
    "staff": "Открыть карточку…",
}
FILTERS = ("Требуют внимания", "Только исправления", "Только сверка", "Все сотрудники")
AMOUNTS = (("gross", "Начислено"), ("deductions", "удержано"), ("advance", "выплачено"), ("due", "остаток"))


def open_payroll_review(app):
    if app.sheet is None:
        messagebox.showinfo(TITLE, "Сначала откройте табель за нужный месяц.", parent=app.root)
        return None
    return PayrollReviewDialog(app)


def _table(parent, columns, select):
    panel = ttk.Frame(parent)
    panel.pack(fill="both", expand=True)
    tree = ttk.Treeview(panel, columns=[key for key, _, _ in columns], show="headings",
                        height=6, selectmode="browse")
    for index, (key, label, width) in enumerate(columns):
        tree.heading(key, text=label)
        tree.column(key, width=width, minwidth=min(width, 48), stretch=index == 0,
                    anchor="e" if key == "amount" else "w")
    scroll = ttk.Scrollbar(panel, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    tree.pack(side="left", fill="both", expand=True)
    tree.bind("<<TreeviewSelect>>", select)
    tree.tag_configure("blocked", background="#FBE7E4")
    tree.tag_configure("review", background="#FFF2DC")
    return tree


class PayrollReviewDialog:
    def __init__(self, app):
        self.app, self.sheet_id = app, app.sheet["id"]
        self.sheet = app.sheet
        self.rows = {}
        self.report = None
        self.scopes = []
        self.active_row = None
        width = min(910, max(760, app.root.winfo_screenwidth() - 36))
        height = min(515, max(435, app.root.winfo_screenheight() - 60))
        self.window, body, reveal = dialog(app.root, TITLE, width=width, height=height)
        ttk.Label(body, text=f"{TITLE} · {period_text(self.sheet)}",
                  font=(FONT, 16, "bold")).pack(anchor="w")
        if caption := identity_text(self.sheet):
            ttk.Label(body, text=caption, wraplength=width - 45,
                      style="Muted.TLabel").pack(anchor="w", pady=(2, 0))

        options = ttk.Frame(body)
        options.pack(fill="x", pady=(8, 6))
        ttk.Label(options, text="Область").pack(side="left", padx=(0, 6))
        self.scope = ttk.Combobox(options, state="readonly", width=20)
        self.scope.pack(side="left")
        self.scope.bind("<<ComboboxSelected>>", lambda _event: self.refresh())
        ttk.Label(options, text="Показать").pack(side="left", padx=(14, 6))
        self.filter = ttk.Combobox(options, values=FILTERS, state="readonly", width=21)
        self.filter.current(0)
        self.filter.pack(side="left")
        self.filter.bind("<<ComboboxSelected>>", lambda _event: self.populate())

        self.summary = tk.StringVar(self.window)
        self.totals = tk.StringVar(self.window)
        ttk.Label(body, textvariable=self.summary, wraplength=width - 45,
                  font=(FONT, 10, "bold")).pack(anchor="w", pady=(0, 2))
        ttk.Label(body, textvariable=self.totals, wraplength=width - 45,
                  style="Muted.TLabel").pack(anchor="w", pady=(0, 8))

        footer = actions(body)
        add_button(footer, "Обновить проверку", self.refresh, compact=True)
        self.registry_button = add_button(footer, "К ведомости…", self.open_registry, compact=True)
        add_button(footer, "Закрыть", self.window.destroy, side="right", compact=True)
        self.fix_button = add_button(footer, "Открыть", self.open_issue, side="right", primary=True)

        lists = ttk.Frame(body)
        lists.pack(fill="both", expand=True)
        lists.grid_columnconfigure(0, weight=5)
        lists.grid_columnconfigure(1, weight=6)
        lists.grid_rowconfigure(0, weight=1)
        employees = ttk.Frame(lists)
        employees.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        detail = ttk.Frame(lists)
        detail.grid(row=0, column=1, sticky="nsew")
        ttk.Label(employees, text="Сотрудники", font=(FONT, 10, "bold")).pack(anchor="w", pady=(0, 5))
        ttk.Label(detail, text="Что проверить", font=(FONT, 10, "bold")).pack(anchor="w", pady=(0, 5))
        wrap = max(330, (width - 52) * 6 // 11 - 15)
        self.amount_text = tk.StringVar(self.window)
        ttk.Label(detail, textvariable=self.amount_text, wraplength=wrap,
                  style="Muted.TLabel").pack(fill="x", pady=(0, 5))
        self.issue_text = tk.StringVar(self.window)
        ttk.Label(detail, textvariable=self.issue_text, style="Muted.TLabel",
                  wraplength=wrap).pack(side="bottom", fill="x", pady=(6, 0))
        self.employees = _table(employees, (("name", "Сотрудник", 178), ("amount", "Остаток, ₽", 98),
                                            ("status", "Проверка", 121)), self.employee_selected)
        self.issues = _table(detail, (("text", "Замечание", 316), ("severity", "Действие", 94)), self.issue_selected)
        self.issues.bind("<Double-Button-1>", lambda event: self.open_issue() if self.issues.identify_row(event.y) else None)
        self.issues.bind("<Return>", lambda _event: self.open_issue())
        self.refresh(group_hint=app.group_filter)
        reveal(self.employees)

    def _populate_scopes(self, previous, group_hint):
        self.scopes = [("Весь табель", "all", None)]
        self.scopes.extend((group["name"] + " · группа" if group["name"] in ("Весь табель", "Без группы")
                            else group["name"], "group", group["id"]) for group in self.sheet.get("groups", ()))
        if any(row.get("group_id") is None for row in self.sheet["rows"]):
            self.scopes.append(("Без группы", "ungrouped", None))
        self.scope.configure(values=[item[0] for item in self.scopes])
        if previous is None:
            previous = ("ungrouped", None) if group_hint == 0 else ("group", group_hint) if group_hint else ("all", None)
        self.scope.current(next((i for i, option in enumerate(self.scopes) if option[1:] == previous), 0))

    def refresh(self, employee_id=None, group_hint=None):
        previous = self.scopes[self.scope.current()][1:] if self.scopes else None
        employee_id = employee_id if employee_id is not None else self.selected_employee_id()
        self.sheet = self.app.store.get_sheet(self.sheet_id)
        if self.sheet is None:
            self.window.destroy()
            return
        self._populate_scopes(previous, group_hint)
        _, kind, group_id = self.scopes[self.scope.current()]
        try:
            self.report = build_payroll_review(self.sheet, self.app.store.calculation_inputs, scope=kind, group_id=group_id)
        except Exception as error:
            self.report = None
            self.app.error(error, self.window, TITLE)
        self.populate(employee_id)

    def selected_employee_id(self):
        selected = self.employees.selection()
        return int(selected[0]) if selected else None

    def populate(self, employee_id=None):
        if employee_id is None:
            employee_id = self.selected_employee_id()
        report = self.report
        self.rows.clear()
        self.active_row = None
        self.employees.delete(*self.employees.get_children())
        self.registry_button.state(["!disabled"] if report and report["total_count"] else ["disabled"])
        if not report:
            self.summary.set("Проверку не удалось выполнить.")
            self.totals.set("")
        else:
            counts, totals = report["counts"], report["totals"]
            if report["total_count"]:
                self.summary.set(
                    f"Исправить {counts['blocked']} · сверить {counts['review']} · без замечаний {counts['ready']}"
                )
                payable, clean = totals["payable"], totals["clean_payable"]
                checked_money = f"{format_money(clean)} ₽" if clean is not None else "—"
                self.totals.set(
                    f"Рассчитано {totals['calculated_count']} из {report['total_count']} · "
                    f"к выплате по расчётам {format_money(payable)} ₽ · "
                    f"по строкам без замечаний {checked_money}"
                    if payable is not None else
                    f"Рассчитано {totals['calculated_count']} из {report['total_count']} · суммы к выплате пока нет"
                )
            else:
                self.summary.set("В выбранной области нет сотрудников.")
                self.totals.set("")
            visible = (("blocked", "review"), ("blocked",), ("review",), tuple(STATUS))[self.filter.current()]
            for status in visible:
                for row in report["rows"]:
                    if row["status"] != status:
                        continue
                    employee = row["employee"]
                    identifier = employee["id"]
                    self.rows[identifier] = row
                    name = employee["name"] + (f" · № {employee['number']}" if employee.get("number") else "")
                    self.employees.insert("", "end", iid=str(identifier),
                                          values=(name, format_money(row["amount"]), STATUS[status]), tags=(status,))
        if candidates := self.employees.get_children():
            selected = str(employee_id) if str(employee_id) in candidates else candidates[0]
            self.employees.selection_set(selected)
            self.employees.focus(selected)
            self.employees.see(selected)
        self.employee_selected()

    def employee_selected(self, _event=None):
        identifier = self.selected_employee_id()
        if self.active_row == identifier and self.issues.get_children():
            return
        self.active_row = identifier
        self.issues.delete(*self.issues.get_children())
        row = self.rows.get(identifier)
        result = row["result"] if row else None
        amounts = [(label, result.get(key)) for key, label in AMOUNTS] if result else []
        self.amount_text.set(" · ".join(f"{label} {format_money(value)} ₽" for label, value in amounts if value is not None))
        if row:
            for index, issue in enumerate(row["issues"]):
                severity = issue["severity"]
                self.issues.insert("", "end", iid=str(index), values=(issue["text"], STATUS[severity]), tags=(severity,))
        if candidates := self.issues.get_children():
            self.issues.selection_set(candidates[0])
            self.issues.focus(candidates[0])
        self.issue_selected()

    def selected_issue(self):
        row = self.rows.get(self.selected_employee_id())
        selected = self.issues.selection()
        return (row, row["issues"][int(selected[0])]) if row and selected else (row, None)

    def issue_selected(self, _event=None):
        row, issue = self.selected_issue()
        if issue:
            caption = issue["text"]
            if (day := issue["day"]) is not None:
                when = date(self.sheet["year"], self.sheet["month"], day)
                if not caption.startswith(f"{when:%d.%m}"):
                    caption = f"{when:%d.%m} · {caption}"
            self.issue_text.set(caption)
        elif row:
            self.issue_text.set("По доступным данным замечаний нет.")
        elif self.report and self.report["total_count"]:
            self.issue_text.set("Строк по выбранному фильтру нет.")
        else:
            self.issue_text.set("")
        action = ACTION.get(issue["action"]) if issue else None
        self.fix_button.configure(text=action or "Открыть")
        self.fix_button.state(["!disabled"] if action else ["disabled"])

    def open_issue(self):
        row, issue = self.selected_issue()
        if issue is None:
            return
        employee = row["employee"]
        identifier = employee["id"]
        action = issue["action"]
        target = None
        if action == "day" and issue["day"] is not None:
            target = self.app.edit_day({"record": employee}, issue["day"], parent=self.window)
        elif action == "staff":
            target = self.app.staff_details({"record": employee}, parent=self.window)
        elif action == "benefits":
            from absence_pay_ui import open_absence_pay

            editor = open_absence_pay(self.app, self.sheet, identifier, parent=self.window)
            target = editor.window if editor else None
        elif action == "payroll":
            from payroll_ui import open_payroll

            editor = open_payroll(self.app, row_id=identifier, parent=self.window, from_registry=True)
            if editor:
                target = editor.window
        if target is not None:
            self.window.wait_window(target)
            self.refresh(identifier)

    def open_registry(self):
        from payroll_registry_ui import open_payroll_registry

        _, scope, group_id = self.scopes[self.scope.current()]
        self.window.destroy()
        return open_payroll_registry(self.app, group_context=0 if scope == "ungrouped" else group_id)
