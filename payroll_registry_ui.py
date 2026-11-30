"""Monthly payroll summaries and the personal pay-slip workflow."""

from pathlib import Path
import re
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from domain import format_hours, summarize
from payroll import format_money
from payroll_registry import EMPLOYER_FIELDS, REGISTRY_FIELDS, build_payroll_registry, require_pay_slip
from ui import FONT, INK, LINE, MUTED, PAPER, actions, add_button, dialog, identity_text, period_text


USE_CURRENT_GROUP = object()
CARD_FIELDS = (("gross", "Начислено"), ("deductions", "Все удержания"),
               ("take_home", "На руки за месяц"), ("payable", "Осталось выплатить"))
DETAIL_FIELDS = (*REGISTRY_FIELDS[1:], *EMPLOYER_FIELDS)
STATUS_NAMES = {"ready": "Готово", "missing": "Нужны данные", "error": "Проверить"}


def _safe_filename(text, limit=64):
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", text)[:limit].strip(" .")


def _search_text(text):
    return str(text or "").casefold().replace("ё", "е")


def open_pay_slip(app, parent, sheet, employee, result):
    from payroll_print import export_pay_slip, preview_pay_slip

    title = "Расчётный листок"
    try:
        require_pay_slip(result)
    except ValueError as error:
        messagebox.showinfo(title, str(error), parent=parent)
        return
    window, body, reveal = dialog(parent, title, width=530)
    ttk.Label(body, text=employee["name"], font=(FONT, 13, "bold"), wraplength=480).pack(anchor="w")
    ttk.Label(body, text=period_text(sheet), style="Muted.TLabel").pack(anchor="w", pady=(3, 8))
    due = result["due"]
    caption = "Переплата" if due < 0 else "Осталось выплатить"
    ttk.Label(body, text=f"{caption}  {format_money(abs(due))} ₽", font=(FONT, 12, "bold")).pack(anchor="w")
    if payments := result.get("benefit_sfr"):
        amount = sum(value for _, value in payments)
        ttk.Label(body, text=f"Пособие СФР · справочно {format_money(amount)} ₽ до НДФЛ",
                  style="Muted.TLabel", wraplength=465).pack(anchor="w", pady=(5, 0))
    ttk.Label(body, text="Для печати откройте предпросмотр и нажмите Ctrl+P в окне PDF.",
              style="Muted.TLabel", wraplength=465).pack(anchor="w", pady=(8, 0))

    def preview():
        try:
            preview_pay_slip(sheet, employee, result)
            app.status.set("Расчётный листок открыт для печати")
            window.destroy()
        except Exception as error:
            app.error(error, window, title)

    def save():
        name = _safe_filename(employee["name"]) or "Сотрудник"
        month = f"{sheet['year']:04}-{sheet['month']:02}"
        destination = filedialog.asksaveasfilename(parent=window, title="Сохранить личный расчётный листок",
                                                  initialfile=f"Расчётный листок {month} — {name}.pdf",
                                                  defaultextension=".pdf", filetypes=(("PDF", "*.pdf"),))
        if not destination:
            return
        try:
            export_pay_slip(sheet, employee, result, Path(destination))
            app.status.set(f"Расчётный листок сохранён · {Path(destination).name}")
            window.destroy()
        except Exception as error:
            app.error(error, window, title)

    footer = actions(body)
    add_button(footer, "Сохранить PDF…", save)
    button = add_button(footer, "Предпросмотр и печать", preview, side="right", primary=True)
    reveal(button)


def open_payroll_registry(app, group_context=USE_CURRENT_GROUP, row_id=None):
    if app.sheet is None:
        messagebox.showinfo("Сводная ведомость", "Сначала откройте табель за нужный месяц.", parent=app.root)
        return
    return RegistryDialog(app, app.group_filter if group_context is USE_CURRENT_GROUP else group_context, row_id)


class RegistryDialog:
    def __init__(self, app, group_context, row_id):
        self.app = app
        self.sheet = app.sheet
        self.registry = None
        self.by_id = {}
        width = min(920, max(710, app.root.winfo_screenwidth() - 36))
        height = min(520, max(435, app.root.winfo_screenheight() - 76))
        self.window, body, reveal = dialog(app.root, "Сводная ведомость", width=width, height=height)
        body.configure(width=width, height=height)
        body.pack_propagate(False)
        ttk.Label(body, text=f"Сводная ведомость · {period_text(self.sheet)}", font=(FONT, 16, "bold")).pack(anchor="w")
        if caption := identity_text(self.sheet):
            ttk.Label(body, text=caption, style="Muted.TLabel", wraplength=width - 50).pack(anchor="w")

        scope_tools = ttk.Frame(body)
        scope_tools.pack(fill="x", pady=(9, 8))
        ttk.Label(scope_tools, text="Область").pack(side="left", padx=(0, 8))
        self.scopes = [("Весь табель", "all", None)]
        self.scopes += [((group["name"] + " · группа") if group["name"] in ("Весь табель", "Без группы") else group["name"],
                         "group", group["id"]) for group in self.sheet.get("groups", [])]
        if any(row.get("group_id") is None for row in self.sheet["rows"]):
            self.scopes.append(("Без группы", "ungrouped", None))
        self.scope = ttk.Combobox(scope_tools, values=[name for name, _, _ in self.scopes], state="readonly", width=25)
        self.scope.pack(side="left")
        initial = next((i for i, (_, kind, gid) in enumerate(self.scopes)
                        if (kind == "ungrouped" and group_context == 0) or (kind == "group" and gid == group_context)), 0)
        self.scope.current(initial)
        self.scope.bind("<<ComboboxSelected>>", lambda _event: self.refresh())
        self.query = tk.StringVar(self.window)
        search = ttk.Entry(scope_tools, textvariable=self.query, width=20)
        search.pack(side="right")
        ttk.Label(scope_tools, text="Поиск строки", style="Muted.TLabel").pack(side="right", padx=(0, 7))

        self.values = {}
        cards = ttk.Frame(body)
        cards.pack(fill="x", pady=(0, 6))
        for index, (key, label) in enumerate(CARD_FIELDS):
            card = tk.Frame(cards, background=PAPER, padx=10, pady=4, highlightbackground=LINE, highlightthickness=1)
            card.grid(row=0, column=index, sticky="ew", padx=(0 if index == 0 else 7, 0))
            cards.columnconfigure(index, weight=1, uniform="payroll-cards")
            ttk_label = tk.Label(card, text=label, font=(FONT, 9), background=PAPER, foreground=MUTED)
            ttk_label.pack(anchor="w")
            value = tk.StringVar(self.window, "—")
            tk.Label(card, textvariable=value, font=(FONT, 13, "bold"), background=PAPER, foreground=INK).pack(anchor="w")
            self.values[key] = value
        self.summary = tk.StringVar(self.window)
        ttk.Label(body, textvariable=self.summary, style="Muted.TLabel").pack(anchor="w", pady=(1, 6))

        footer = actions(body)
        self.calc_button = add_button(footer, "Открыть расчёт…", self.open_calculation, compact=True)
        self.slip_button = add_button(footer, "Расчётный листок…", self.open_slip, compact=True)
        self.details_button = add_button(footer, "Подробнее", self.show_details, compact=True)
        add_button(footer, "Версии и выдача…", self.open_versions, compact=True)
        self.export_button = add_button(footer, "Сохранить Excel…", self.export, side="right", primary=True)
        add_button(footer, "Закрыть", self.window.destroy, side="right", compact=True)
        self.selection_text = tk.StringVar(self.window)
        ttk.Label(body, textvariable=self.selection_text, wraplength=width - 50,
                  style="Muted.TLabel").pack(side="bottom", fill="x", pady=(7, 0))
        self.table = app.table(body, (("name", "Сотрудник", 189, True), ("group", "Группа", 98, True),
                                      ("hours", "Часы", 57, False), ("gross", "Начислено", 101, False),
                                      ("tax", "НДФЛ", 75, False), ("take_home", "На руки", 105, False),
                                      ("due", "Остаток", 104, False), ("status", "Расчёт", 108, False)))
        for key in ("hours", "gross", "tax", "take_home", "due"):
            self.table.column(key, anchor="e")
        self.table.tag_configure("missing", background="#FFF3DE")
        self.table.tag_configure("error", background="#FCE2E2")
        self.table.bind("<<TreeviewSelect>>", lambda _event: self.update_selection())
        self.table.bind("<Double-Button-1>", lambda event: self.open_calculation() if self.table.identify_row(event.y) else None)
        self.table.bind("<Return>", lambda _event: self.open_calculation())
        self.query.trace_add("write", lambda *_: self.populate())
        self.refresh(row_id)
        reveal(search)

    def refresh(self, employee_id=None):
        _, kind, gid = self.scopes[self.scope.current()]
        try:
            self.registry = build_payroll_registry(self.sheet, self.app.store.calculation_inputs, scope=kind, group_id=gid)
        except Exception as error:
            self.registry = None
            self.app.error(error, self.window, "Сводная ведомость")
        self.by_id = {entry["employee"]["id"]: entry for entry in self.registry["rows"]} if self.registry else {}
        self.populate(employee_id)

    def populate(self, employee_id=None):
        report = self.registry
        if employee_id is None and self.table.selection():
            employee_id = int(self.table.selection()[0])
        terms = _search_text(self.query.get()).split()
        self.table.delete(*self.table.get_children())
        for identifier, entry in self.by_id.items():
            employee = entry["employee"]
            searchable = _search_text(" ".join(str(employee.get(key) or "") for key in ("name", "number", "group_name")))
            if not all(term in searchable for term in terms):
                continue
            status = entry["status"]
            result = entry["result"] if status == "ready" else {}
            result = result or {}
            hours = summarize(employee)["total"]
            values = (employee["name"], employee.get("group_name") or "—", format_hours(hours),
                      *(format_money(result.get(key)) for key in ("gross", "tax", "take_home", "due")), STATUS_NAMES[status])
            self.table.insert("", "end", iid=str(identifier), values=values, tags=(status,))
        total_count = report["total_count"] if report else 0
        ready_count = report["ready_count"] if report else 0
        for key, var in self.values.items():
            total = report["totals"].get(key) if ready_count else None
            var.set(f"{format_money(total)} ₽" if total is not None else "—")
        summary = f"Готово по выплатам {ready_count} из {total_count} · суммы только по готовым расчётам"
        if report and (overpaid := report["totals"].get("overpaid")):
            summary += f" · переплата {format_money(overpaid)} ₽"
        if terms:
            summary += f" · найдено {len(self.table.get_children())}"
        self.summary.set(summary)
        self.export_button.state(["!disabled"] if total_count else ["disabled"])
        candidates = self.table.get_children()
        if candidates:
            selected = str(employee_id) if str(employee_id) in candidates else candidates[0]
            self.table.selection_set(selected)
            self.table.focus(selected)
            self.table.see(selected)
        self.update_selection()

    def selected(self):
        selection = self.table.selection()
        return self.by_id.get(int(selection[0])) if selection else None

    def update_selection(self):
        entry = self.selected()
        self.calc_button.state(["!disabled"] if entry else ["disabled"])
        self.details_button.state(["!disabled"] if entry else ["disabled"])
        self.slip_button.state(["!disabled"] if entry and entry["status"] == "ready" else ["disabled"])
        if not entry:
            self.selection_text.set("Выберите строку, чтобы открыть расчёт." if self.by_id else "В этой области нет сотрудников.")
            return
        messages = entry["issues"]
        if messages:
            more = f" · ещё {len(messages) - 1}" if len(messages) > 1 else ""
            self.selection_text.set(f"{messages[0]}{more}")
        else:
            self.selection_text.set("Двойной щелчок открывает расчёт сотрудника.")

    def open_calculation(self):
        from payroll_ui import open_payroll

        entry = self.selected()
        if entry:
            identifier = entry["employee"]["id"]
            editor = open_payroll(self.app, row_id=identifier, parent=self.window, from_registry=True)
            if editor:
                self.window.wait_window(editor.window)
                self.refresh(identifier)

    def open_slip(self):
        entry = self.selected()
        if entry and entry["status"] == "ready":
            open_pay_slip(self.app, self.window, self.sheet, entry["employee"], entry["result"])

    def open_versions(self):
        from payroll_versions_ui import open_payroll_versions

        _, scope, group_id = self.scopes[self.scope.current()]
        return open_payroll_versions(self.app, parent=self.window, sheet_id=self.sheet["id"], scope=scope, group_id=group_id)

    def show_details(self):
        entry = self.selected()
        if not entry:
            return
        result = entry["result"] or {}
        name = entry["employee"]["name"]
        parts = []
        if entry["status"] == "ready":
            for key, label in DETAIL_FIELDS:
                amount = result.get(key)
                if key == "due" and amount < 0:
                    label, amount = "Переплата", abs(amount)
                parts.append(f"{label}   {format_money(amount)}" + (" ₽" if amount is not None else ""))
        if result.get("benefit_employer"):
            parts.extend(["", "Начисления работодателя за дни отсутствия"])
            parts.extend(f"{name}   {format_money(amount)} ₽" for name, amount in result["benefit_employer"])
        if result.get("benefit_sfr"):
            parts.extend(["", "Пособие СФР · справочно, до НДФЛ"])
            parts.extend(f"{name}   {format_money(amount)} ₽" for name, amount in result["benefit_sfr"])
        if entry["issues"]:
            parts.append("")
            parts.extend(f"• {message}" for message in entry["issues"])
        text = "\n".join(parts).strip() or "Расчёт ещё не заполнен."
        self.app.text_window("Расчёт сотрудника", f"{name} · {period_text(self.sheet)}", text, parent=self.window)

    def export(self):
        from payroll_excel import export_payroll_xlsx

        registry = self.registry
        if not registry or not registry["rows"]:
            return
        period = f"{self.sheet['year']:04}-{self.sheet['month']:02}"
        scope = _safe_filename(registry["scope"]) or "Весь табель"
        destination = filedialog.asksaveasfilename(parent=self.window, title="Сохранить сводную ведомость",
                                                  initialfile=f"Ведомость {period} — {scope}.xlsx", defaultextension=".xlsx",
                                                  filetypes=(("Книга Excel", "*.xlsx"),))
        if not destination:
            return
        try:
            export_payroll_xlsx(self.sheet, registry, Path(destination))
            self.app.status.set(f"Ведомость сохранена · {Path(destination).name}")
            self.summary.set(f"Excel сохранён · строк {registry['total_count']} · готово {registry['ready_count']}")
        except Exception as error:
            self.app.error(error, self.window, "Сохранить ведомость")
