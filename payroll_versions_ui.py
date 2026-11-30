"""Create, inspect and export saved payroll versions."""

from datetime import date, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from exchange import _safe_write
from payroll import format_money
from ui import FONT, actions, add_button, dialog, form_field, identity_text, period_text


TITLE = "Версии и выдача"
ISSUE_TITLE = "Зафиксировать выдачу"
STATUSES = {
    "changed": "Изменился расчёт",
    "unchanged": "Без изменений",
    "added": "Добавлен сотрудник",
    "removed": "Вне текущего состава",
    "unavailable": "Сумма требует расчёта",
    "duplicate": "Проверьте строки",
}
MONEY_FIELDS = {
    "gross": "Начислено",
    "tax": "НДФЛ",
    "withholding": "Другие удержания",
    "deductions": "Удержано всего",
    "take_home": "На руки",
    "advance": "Уже выдано",
    "due": "Остаток",
}
_pdf_dir = None


def _as_date(text):
    for pattern in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text.strip(), pattern).date()
        except ValueError:
            continue
    raise ValueError("Укажите дату в формате ДД.ММ.ГГГГ.")


def _display_date(text):
    return date.fromisoformat(text).strftime("%d.%m.%Y")


def _money(value, signed=False):
    return ("+" if signed and value is not None and value > 0 else "") + format_money(value)


def _scopes(sheet):
    result = [("Весь табель", "all", None)]
    result.extend(((group["name"] + " · группа") if group["name"] in ("Весь табель", "Без группы") else group["name"],
                   "group", group["id"]) for group in sheet.get("groups", []))
    if any(row.get("group_id") is None for row in sheet["rows"]):
        result.append(("Без группы", "ungrouped", None))
    return result


def _version_filename(header, label, extension):
    return f"{label} {header['year']:04}-{header['month']:02} — версия {header['id']}{extension}"


def open_payroll_versions(app, *, parent=None, sheet_id=None, scope=None, group_id=None):
    parent = parent or app.root
    sheet = app.store.get_sheet(sheet_id) if sheet_id is not None else app.sheet
    if scope is None:
        group_id = app.group_filter
        scope = "ungrouped" if group_id == 0 else "group" if group_id is not None else "all"
        if scope != "group":
            group_id = None
    return PayrollVersionsDialog(app, parent, sheet, scope, group_id)


class PayrollVersionsDialog:
    def __init__(self, app, parent, sheet, scope, group_id):
        self.app, self.sheet = app, sheet
        self.scope, self.group_id = scope, group_id
        self.versions = {}
        self.window, body, reveal = dialog(parent, TITLE, width=830, height=480)
        ttk.Label(body, text="Сохранённые версии ведомостей", font=(FONT, 16, "bold")).pack(anchor="w")
        filter_bar = ttk.Frame(body)
        filter_bar.pack(fill="x", pady=(10, 6))
        self.all_versions = tk.BooleanVar(self.window, value=sheet is None)
        if sheet is not None:
            ttk.Checkbutton(filter_bar, text="Показать версии всех табелей", variable=self.all_versions,
                            command=self.refresh).pack(side="left")
            ttk.Label(filter_bar, text=period_text(sheet), style="Muted.TLabel").pack(side="right")

        footer = actions(body)
        self.create_button = add_button(footer, "Зафиксировать выдачу…", self.create_version)
        if sheet is None or not sheet["rows"]:
            self.create_button.state(["disabled"])
        add_button(footer, "Закрыть", self.window.destroy, side="right", compact=True)
        self.open_button = add_button(footer, "Открыть версию…", self.open_version, side="right", primary=True)
        self.hint = tk.StringVar(self.window)
        ttk.Label(body, textvariable=self.hint, wraplength=755,
                  style="Muted.TLabel").pack(side="bottom", fill="x", pady=(7, 0))
        self.table = app.table(body, (("version", "Версия", 70, False), ("date", "Дата выдачи", 103, False),
                                      ("period", "Месяц", 118, False), ("scope", "Состав", 210, True),
                                      ("rows", "Человек", 65, False), ("amount", "К выплате, ₽", 122, False)))
        for key in ("version", "rows", "amount"):
            self.table.column(key, anchor="e")
        self.table.bind("<<TreeviewSelect>>", lambda _event: self.update_selection())
        self.table.bind("<Double-Button-1>", lambda event: self.open_version() if self.table.identify_row(event.y) else None)
        self.table.bind("<Return>", lambda _event: self.open_version())
        self.refresh()
        reveal(self.table)

    def refresh(self, selected_id=None):
        if selected_id is None:
            selected_id = self.app.selected_id(self.table)
        sheet_id = None if self.all_versions.get() or self.sheet is None else self.sheet["id"]
        try:
            records = self.app.store.list_payroll_versions(sheet_id)
        except Exception as error:
            self.app.error(error, self.window, TITLE)
            return
        self.versions = {row["id"]: row for row in records}
        self.table.delete(*self.table.get_children())
        for header in records:
            key = header["id"]
            self.table.insert("", "end", iid=str(key), values=(
                f"№ {key}", _display_date(header["issued_on"]), period_text(header),
                header["scope_label"], header["employee_count"], _money(header["payable"]),
            ))
        if records:
            selected = str(selected_id if selected_id in self.versions else records[0]["id"])
            self.table.selection_set(selected)
            self.table.focus(selected)
            self.table.see(selected)
        self.update_selection()

    def update_selection(self):
        selected = self.versions.get(self.app.selected_id(self.table))
        self.open_button.state(["!disabled"] if selected else ["disabled"])
        if selected:
            values = [identity_text(selected), selected.get("label"), selected.get("note")]
            self.hint.set(" · ".join(text for text in values if text))
        elif self.sheet and self.sheet["rows"]:
            self.hint.set("Ведомость и листки появятся здесь после фиксации выдачи.")
        else:
            self.hint.set("Откройте табель с расчётами, чтобы зафиксировать выдачу.")

    def create_version(self):
        if self.sheet is None:
            return
        return IssueDialog(self.app, self.window, self.sheet, self.scope, self.group_id, self.version_created)

    def version_created(self, header):
        key = header["id"]
        if header.get("reused"):
            self.app.status.set(f"Такой комплект уже сохранён · версия № {key}")
        else:
            self.app.status.set(f"Выдача зафиксирована · версия № {key}")
        self.refresh(key)

    def open_version(self):
        key = self.app.selected_id(self.table)
        if key is None:
            return
        try:
            header = self.app.store.get_payroll_version(key)
            return VersionDetailDialog(self.app, self.window, header)
        except Exception as error:
            self.app.error(error, self.window, TITLE)


class IssueDialog:
    def __init__(self, app, parent, sheet, scope, group_id, done):
        self.app, self.sheet, self.done = app, sheet, done
        self.scopes = _scopes(sheet)
        self.preview = None
        self.window, body, reveal = dialog(parent, ISSUE_TITLE, width=670, height=460)
        ttk.Label(body, text=f"Зафиксировать выдачу · {period_text(sheet)}",
                  font=(FONT, 15, "bold"), wraplength=625).pack(anchor="w")
        ttk.Label(body, text="Выбранные ведомость Excel и личные листки PDF сохранятся в одной версии.",
                  style="Muted.TLabel", wraplength=625).pack(anchor="w", pady=(5, 8))
        form = ttk.Frame(body)
        form.pack(fill="x")
        ttk.Label(form, text="Состав").grid(row=0, column=0, sticky="w", padx=(0, 14), pady=4)
        self.scope = ttk.Combobox(form, values=[item[0] for item in self.scopes], state="readonly")
        self.scope.grid(row=0, column=1, sticky="ew", pady=4)
        self.scope.current(next((i for i, item in enumerate(self.scopes) if item[1:] == (scope, group_id)), 0))
        self.scope.bind("<<ComboboxSelected>>", lambda _event: self.refresh())
        self.date_value = tk.StringVar(self.window, value=date.today().strftime("%d.%m.%Y"))
        self.note = tk.StringVar(self.window)
        entry = form_field(form, 1, "Дата выдачи", self.date_value)
        form_field(form, 2, "Примечание", self.note)
        self.summary = tk.StringVar(self.window)
        ttk.Label(body, textvariable=self.summary, font=(FONT, 10, "bold"),
                  wraplength=625).pack(anchor="w", pady=(9, 5))
        footer = actions(body)
        add_button(footer, "Отмена", self.window.destroy, side="right", compact=True)
        self.save_button = add_button(footer, "Сохранить версию", self.save, side="right", primary=True)

        area = ttk.Frame(body)
        area.pack(fill="both", expand=True)
        self.messages = tk.Text(area, height=5, wrap="word", relief="flat", padx=9, pady=7,
                                font=(FONT, 9), state="disabled")
        scrollbar = ttk.Scrollbar(area, orient="vertical", command=self.messages.yview)
        self.messages.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.messages.pack(side="left", fill="both", expand=True)
        self.refresh()
        reveal(entry)

    def refresh(self):
        _, scope, group_id = self.scopes[self.scope.current()]
        try:
            self.preview = self.app.store.preview_payroll_version(self.sheet["id"], scope=scope, group_id=group_id)
        except Exception as error:
            self.preview = None
            self.summary.set("Проверьте выбранный состав.")
            text = str(error)
        else:
            preview = self.preview
            amount = _money(preview["payable"]) + " ₽" if preview["payable"] is not None else "—"
            self.summary.set(f"Человек {preview['employee_count']} · к выплате {amount}")
            messages = []
            if preview["problems"]:
                messages.extend(["Исправьте расчёты перед фиксацией", *preview["problems"]])
            if preview["warnings"]:
                if messages:
                    messages.append("")
                messages.extend(["Сверьте замечания", *preview["warnings"]])
            text = "\n".join(messages) or "Комплект готов к сохранению."
        self.messages.configure(state="normal")
        self.messages.delete("1.0", "end")
        self.messages.insert("1.0", text)
        self.messages.configure(state="disabled")
        self.save_button.state(["!disabled"] if self.preview and not self.preview["problems"] else ["disabled"])

    def save(self):
        if not self.preview or self.preview["problems"]:
            return
        try:
            issued_on = _as_date(self.date_value.get()).isoformat()
            _, scope, group_id = self.scopes[self.scope.current()]
            self.save_button.state(["disabled"])
            self.window.configure(cursor="watch")
            self.window.update_idletasks()
            saved = self.app.store.create_payroll_version(
                self.sheet["id"], scope=scope, group_id=group_id, issued_on=issued_on,
                note=self.note.get(), expected_fingerprint=self.preview["fingerprint"],
            )
        except Exception as error:
            self.window.configure(cursor="")
            self.app.error(error, self.window, ISSUE_TITLE)
            self.refresh()
            return
        self.window.destroy()
        self.done(saved)


class VersionDetailDialog:
    def __init__(self, app, parent, header):
        self.app, self.header = app, header
        self.issued_people = {person["person_id"]: person for person in header["employees"]}
        self.comparison_error = ""
        try:
            self.comparison = app.store.compare_payroll_version(header["id"])
        except Exception as error:
            self.comparison = {"available": False, "rows": [], "message": ""}
            self.comparison_error = str(error)
        self.window, body, reveal = dialog(parent, f"Версия № {header['id']}", width=890, height=490)
        ttk.Label(body, text=f"Версия № {header['id']} · {period_text(header)}",
                  font=(FONT, 16, "bold")).pack(anchor="w")
        ttk.Label(body,
                  text=(f"{header['scope_label']} · дата выдачи {_display_date(header['issued_on'])} · "
                        f"человек {header['employee_count']} · к выплате {_money(header['payable'])} ₽"),
                  wraplength=800).pack(anchor="w", pady=(3, 4))
        caption = identity_text(header)
        if caption:
            ttk.Label(body, text=caption, style="Muted.TLabel", wraplength=800).pack(anchor="w")
        if note := header.get("note"):
            ttk.Label(body, text=note, style="Muted.TLabel", wraplength=800).pack(anchor="w", pady=(3, 0))
        self.status = tk.StringVar(self.window)
        ttk.Label(body, textvariable=self.status, style="Muted.TLabel", wraplength=800).pack(anchor="w", pady=(6, 5))
        footer = actions(body)
        add_button(footer, "Сохранить Excel…", self.export_excel, compact=True)
        add_button(footer, "Весь комплект ZIP…", self.export_bundle, compact=True)
        add_button(footer, "Проверить комплект", self.verify, compact=True)
        add_button(footer, "Закрыть", self.window.destroy, side="right", compact=True)
        self.slip_button = add_button(footer, "Листок сотрудника…", self.open_slip, side="right", primary=True)
        self.selection = tk.StringVar(self.window)
        ttk.Label(body, textvariable=self.selection, wraplength=800,
                  style="Muted.TLabel").pack(side="bottom", fill="x", pady=(7, 0))
        self.table = app.table(body, (("employee", "Сотрудник", 220, True), ("before", "В версии, ₽", 120, False),
                                      ("after", "Сейчас, ₽", 105, False), ("delta", "Разница, ₽", 100, False),
                                      ("comparison", "Сравнение", 160, True)))
        for key in ("before", "after", "delta"):
            self.table.column(key, anchor="e")
        self.table.tag_configure("changed", background="#FFF0D2")
        self.table.tag_configure("unavailable", background="#FCE6DF")
        self.table.tag_configure("duplicate", background="#FCE6DF")
        self.table.bind("<<TreeviewSelect>>", lambda _event: self.update_selection())
        self.table.bind("<Double-Button-1>", lambda event: self.open_slip() if self.table.identify_row(event.y) else None)
        self.table.bind("<Return>", lambda _event: self.open_slip())
        self.populate()
        reveal(self.table)

    def populate(self):
        content = self.comparison
        rows = content.get("rows", [])
        if not rows:
            rows = [dict(person_id=record["person_id"], name=record["name"], number=record["number"],
                         before=record.get("result", {}).get("due"), after=None, delta=None, status="")
                    for record in self.issued_people.values()]
        self.rows = {str(i): item for i, item in enumerate(rows)}
        for key, row in self.rows.items():
            person = row["name"] + (f" · № {row['number']}" if row.get("number") else "")
            self.table.insert("", "end", iid=key, values=(person, _money(row["before"]), _money(row["after"]),
                              _money(row["delta"], signed=True), STATUSES.get(row["status"], "—")),
                              tags=(row["status"],) if row["status"] else ())
        status = self.comparison_error or content.get("message")
        if not status and content["available"]:
            counts = content.get("counts", {})
            status = (f"Изменилось {counts.get('changed', 0)} · новые {counts.get('added', 0)} · "
                      f"вне текущего состава {counts.get('removed', 0)}")
            if content.get("delta") is not None:
                status += f" · разница по сопоставимым строкам {_money(content['delta'], signed=True)} ₽"
        self.status.set(status or "Доступен сохранённый комплект документов.")
        if items := self.table.get_children():
            self.table.selection_set(items[0])
            self.table.focus(items[0])
        self.update_selection()

    def selected(self):
        keys = self.table.selection()
        return self.rows.get(keys[0]) if keys else None

    def update_selection(self):
        row = self.selected()
        issued = self.issued_people.get(row["person_id"]) if row else None
        self.slip_button.state(["!disabled"] if issued else ["disabled"])
        if row:
            changes = []
            for key, change in row.get("fields", {}).items():
                if key in MONEY_FIELDS and isinstance(change, dict) and change.get("delta"):
                    changes.append(f"{MONEY_FIELDS[key]} {_money(change['delta'], signed=True)} ₽")
            self.selection.set(" · ".join(changes) if changes else
                               ("Выберите «Листок сотрудника…», чтобы открыть сохранённый PDF."
                                if issued else STATUSES.get(row["status"], "")))
        else:
            self.selection.set("")

    def verify(self):
        try:
            version = self.app.store.get_payroll_version(self.header["id"])
        except Exception as error:
            self.app.error(error, self.window, TITLE)
            return
        count = len(version["employees"])
        self.status.set(f"Контрольные суммы совпали · ведомость Excel и листки PDF ({count})")

    def export_excel(self):
        self._save_document("Ведомость.xlsx", _version_filename(self.header, "Ведомость", ".xlsx"),
                            "Книга Excel", self.window)

    def export_bundle(self):
        destination = filedialog.asksaveasfilename(parent=self.window, title="Сохранить комплект версии",
                                                  initialfile=_version_filename(self.header, "Комплект выдачи", ".zip"),
                                                  defaultextension=".zip", filetypes=(("Архив ZIP", "*.zip"),))
        if not destination:
            return
        try:
            saved = self.app.store.export_payroll_version(self.header["id"], Path(destination))
            self.app.status.set(f"Комплект сохранён · {Path(saved).name}")
        except Exception as error:
            self.app.error(error, self.window, TITLE)

    def _save_document(self, artifact, suggestion, label, parent):
        extension = Path(suggestion).suffix
        destination = filedialog.asksaveasfilename(parent=parent, title="Сохранить документ версии",
                                                  initialfile=suggestion, defaultextension=extension,
                                                  filetypes=((label, f"*{extension}"),))
        if not destination:
            return
        try:
            if Path(destination).resolve() == self.app.store.path.resolve():
                raise ValueError("Выберите отдельный файл для документа.")
            data = self.app.store.payroll_version_document(self.header["id"], artifact)
            _safe_write(destination, lambda temporary: temporary.write_bytes(data))
            self.app.status.set(f"Документ сохранён · {Path(destination).name}")
        except Exception as error:
            self.app.error(error, parent, TITLE)

    def open_slip(self):
        row = self.selected()
        issued = self.issued_people.get(row["person_id"]) if row else None
        if not issued:
            return
        artifact = issued["document"]
        window, body, reveal = dialog(self.window, "Сохранённый расчётный листок", width=510)
        ttk.Label(body, text=issued["name"], font=(FONT, 13, "bold"), wraplength=460).pack(anchor="w")
        ttk.Label(body, text=f"Версия № {self.header['id']} · {_display_date(self.header['issued_on'])}",
                  style="Muted.TLabel").pack(anchor="w", pady=(4, 8))
        ttk.Label(body, text="Для печати откройте PDF и нажмите Ctrl+P.", style="Muted.TLabel").pack(anchor="w")
        footer = actions(body)
        suggestion = _version_filename(self.header, f"Листок {Path(artifact).stem}", ".pdf")
        add_button(footer, "Сохранить PDF…",
                   lambda: self._save_document(artifact, suggestion, "PDF", window))
        open_button = add_button(footer, "Открыть PDF", lambda: self.preview_pdf(artifact, window),
                                 side="right", primary=True)
        reveal(open_button)
        return window

    def preview_pdf(self, artifact, parent):
        from printing import open_pdf

        global _pdf_dir
        filename = None
        try:
            data = self.app.store.payroll_version_document(self.header["id"], artifact)
            if _pdf_dir is None:
                _pdf_dir = TemporaryDirectory(prefix="Tabel-issued-", ignore_cleanup_errors=True)
            with NamedTemporaryFile(dir=_pdf_dir.name, prefix="Листок-", suffix=".pdf", delete=False) as handle:
                filename = Path(handle.name)
                handle.write(data)
            open_pdf(filename)
            self.app.status.set("Сохранённый листок открыт для печати")
        except Exception as error:
            if filename is not None:
                filename.unlink(missing_ok=True)
            self.app.error(error, parent, TITLE)
