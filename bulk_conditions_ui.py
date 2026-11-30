"""Select employees and prepare shared work conditions."""

from datetime import date, datetime
import tkinter as tk
from tkinter import ttk

from domain import format_hours
from payroll import calculate_payroll
from positions import load_positions, position_pay_inputs
from schedules import load_schedules, normalize_schedule, schedule_minutes
from ui import FONT, actions, add_button, dialog, form_field, period_text


PAY_MODES = {"Почасовая ставка": "hourly", "Оклад": "salary"}


def edit_bulk_conditions(app, parent, rows, year, month, on_apply):
    return BulkConditionsDialog(app, parent, rows, year, month, on_apply)


def _parse_date(text):
    text = text.strip()
    try:
        return datetime.strptime(text, "%d.%m.%Y").date() if "." in text else date.fromisoformat(text)
    except ValueError:
        raise ValueError("Укажите дату первого шага цикла в формате ДД.ММ.ГГГГ.") from None


class BulkConditionsDialog:
    def __init__(self, app, parent, rows, year, month, on_apply):
        self.app = app
        self.year, self.month = year, month
        self.first = date(year, month, 1)
        self.on_apply = on_apply
        self.employees = {row["id"]: row for row in rows}
        self.checked = set()
        self.anchors = {}
        self.templates = load_schedules(app.store)
        self.positions = load_positions(app.store)
        self.role_inputs = {}
        width = min(915, max(710, app.root.winfo_screenwidth() - 36))
        height = min(535, max(440, app.root.winfo_screenheight() - 76))
        self.window, body, reveal = dialog(parent, "Условия для сотрудников", width=width, height=height)
        body.configure(width=width, height=height)
        body.pack_propagate(False)
        ttk.Label(body, text=f"Условия для сотрудников · {period_text({'year': year, 'month': month})}",
                  font=(FONT, 15, "bold")).pack(anchor="w")
        ttk.Label(body, text="Отметьте сотрудников. График заполнит свободные дни, занятые отметки сохранятся.",
                  style="Muted.TLabel", wraplength=width - 48).pack(anchor="w", pady=(4, 9))

        self.title = tk.StringVar(self.window)
        self.anchor = tk.StringVar(self.window)
        self.apply_pay = tk.BooleanVar(self.window, False)
        self.pay_mode = tk.StringVar(self.window, next(iter(PAY_MODES)))
        self.rate = tk.StringVar(self.window)
        self.norm = tk.StringVar(self.window)
        self.auto_norm = tk.BooleanVar(self.window, False)
        self.status = tk.StringVar(self.window)
        self.role_feedback = tk.StringVar(self.window)

        footer = actions(body)
        self.apply_button = add_button(footer, "К предпросмотру", self.apply, side="right", primary=True)
        add_button(footer, "Отмена", self.window.destroy, side="right", compact=True)
        ttk.Label(body, textvariable=self.status, style="Muted.TLabel", wraplength=width - 48).pack(
            side="bottom", fill="x", pady=(7, 0))

        content = ttk.Frame(body)
        content.pack(fill="both", expand=True)
        content.rowconfigure(0, weight=1)
        content.columnconfigure(0, weight=9, uniform="bulk")
        content.columnconfigure(1, weight=10, uniform="bulk")
        roster = ttk.Frame(content)
        roster.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        form = ttk.Frame(content)
        form.grid(row=0, column=1, sticky="nsew")
        form.columnconfigure(1, weight=1)

        tools = ttk.Frame(roster)
        tools.pack(fill="x", pady=(0, 5))
        add_button(tools, "Все", lambda: self.mark_all(True), compact=True)
        add_button(tools, "Снять все", lambda: self.mark_all(False), compact=True)
        self.row_anchor = add_button(tools, "Дата строки…", self.edit_anchor, side="right", compact=True)
        self.table = app.table(roster, (("mark", "✓", 46, False), ("name", "Сотрудник", 200, True),
                                        ("anchor", "Начало цикла", 111, False)))
        self.table.column("mark", anchor="center")
        self.table.bind("<Button-1>", self.click_mark)
        self.table.bind("<space>", self.toggle_focused)
        self.table.bind("<<TreeviewSelect>>", lambda _event: self.update_controls())
        self.table.bind("<Double-Button-1>", self.double_click)
        for identifier, row in self.employees.items():
            self.table.insert("", "end", iid=str(identifier), values=("☑", row["name"], "—"))
        if self.employees:
            first_id = str(next(iter(self.employees)))
            self.table.selection_set(first_id)
            self.table.focus(first_id)

        ttk.Label(form, text="Условия должности").grid(row=0, column=0, sticky="w", padx=(0, 9), pady=3)
        roles = ttk.Frame(form)
        roles.grid(row=0, column=1, sticky="ew", pady=3)
        self.role = ttk.Combobox(roles, state="readonly", width=15)
        self.role.pack(side="left", fill="x", expand=True)
        add_button(roles, "Должности…", self.open_positions, side="right", compact=True)
        self.role.bind("<<ComboboxSelected>>", lambda _event: self.role_changed())
        form_field(form, 1, "Новая должность", self.title)
        ttk.Label(form, text="График").grid(row=2, column=0, sticky="w", padx=(0, 9), pady=3)
        self.profile_box = ttk.Combobox(form, state="readonly", values=("Оставить как есть", *[item["name"] for item in self.templates]))
        self.profile_box.grid(row=2, column=1, sticky="ew", pady=3)
        self.profile_box.current(0)
        self.profile_box.bind("<<ComboboxSelected>>", lambda _event: self.template_changed())

        ttk.Label(form, text="Общий старт цикла").grid(row=3, column=0, sticky="w", padx=(0, 9), pady=3)
        phase = ttk.Frame(form)
        phase.grid(row=3, column=1, sticky="ew", pady=3)
        self.anchor_entry = ttk.Entry(phase, textvariable=self.anchor, width=13)
        self.anchor_entry.pack(side="left", fill="x", expand=True)
        self.first_button = add_button(phase, "1-е число", lambda: self.anchor.set(self.first.strftime("%d.%m.%Y")),
                                       side="right", compact=True)

        ttk.Separator(form).grid(row=4, column=0, columnspan=2, sticky="ew", pady=5)
        ttk.Checkbutton(form, text="Назначить оплату", variable=self.apply_pay,
                        command=self.update_controls).grid(row=5, column=0, columnspan=2, sticky="w", pady=(2, 4))
        ttk.Label(form, text="Вид оплаты").grid(row=6, column=0, sticky="w", pady=3)
        self.pay_box = ttk.Combobox(form, values=tuple(PAY_MODES), textvariable=self.pay_mode, state="readonly")
        self.pay_box.grid(row=6, column=1, sticky="ew", pady=3)
        self.rate_label = tk.StringVar(self.window, "Ставка, ₽/ч")
        ttk.Label(form, textvariable=self.rate_label).grid(row=7, column=0, sticky="w", pady=3)
        self.rate_box = ttk.Entry(form, textvariable=self.rate)
        self.rate_box.grid(row=7, column=1, sticky="ew", pady=3)
        ttk.Label(form, text="Норма месяца, ч").grid(row=8, column=0, sticky="w", pady=3)
        norm_fields = ttk.Frame(form)
        norm_fields.grid(row=8, column=1, sticky="ew", pady=3)
        self.norm_box = ttk.Entry(norm_fields, textvariable=self.norm, width=9)
        self.norm_box.pack(side="left", fill="x", expand=True)
        self.norm_check = ttk.Checkbutton(norm_fields, text="Из графика", variable=self.auto_norm, command=self.update_controls)
        self.norm_check.pack(side="right", padx=(6, 0))
        ttk.Label(form, textvariable=self.role_feedback, style="Muted.TLabel",
                  wraplength=max(260, width // 2 - 40)).grid(row=9, column=0, columnspan=2, sticky="w", pady=(5, 0))

        for value in (self.title, self.anchor, self.rate, self.norm, self.pay_mode):
            value.trace_add("write", lambda *_: self.update_controls())
        self.refresh_roles()
        self.update_controls()
        reveal(self.table)

    def template(self):
        selected = self.profile_box.current()
        return self.templates[selected - 1] if selected > 0 else None

    def selected_id(self):
        selected = self.table.selection()
        return int(selected[0]) if selected else None

    def refresh_roles(self, identifier=None):
        self.role.configure(values=("Указать вручную", *(item["name"] for item in self.positions)))
        current = next((i + 1 for i, item in enumerate(self.positions) if item["id"] == identifier), 0)
        self.role.current(current)

    def current_role(self):
        selected = self.role.current()
        return self.positions[selected - 1] if selected > 0 else None

    def open_positions(self):
        from position_ui import open_positions

        selected = self.current_role()
        known = {item["id"] for item in self.positions}
        open_positions(self.app, parent=self.window)
        self.positions = load_positions(self.app.store)
        added = [item for item in self.positions if item["id"] not in known]
        identifier = added[0]["id"] if len(added) == 1 else selected["id"] if selected else None
        self.refresh_roles(identifier)
        if selected != self.current_role():
            self.role_changed()

    def role_changed(self):
        role = self.current_role()
        self.role_inputs = position_pay_inputs(role) if role else {}
        if role:
            self.title.set(role["name"])
            index = next((i + 1 for i, item in enumerate(self.templates) if item["id"] == role.get("template_id")), 0)
            self.profile_box.current(index)
            self.template_changed()
            mode = self.role_inputs.get("pay_mode")
            self.pay_mode.set(next((key for key, value in PAY_MODES.items() if value == mode), next(iter(PAY_MODES))))
            self.rate.set(self.role_inputs.get("rate", ""))
            self.norm.set(self.role_inputs.get("norm_hours", ""))
            self.auto_norm.set(role.get("norm_from_schedule", False))
        self.update_controls()

    def template_changed(self):
        template = self.template()
        self.anchors.clear()
        self.anchor.set(date.fromisoformat(template["anchor"]).strftime("%d.%m.%Y")
                        if template and template.get("anchor") else "")
        self.update_controls()

    def mark_all(self, enabled):
        self.checked = set(self.employees) if enabled else set()
        self.update_controls()

    def toggle(self, identifier):
        if identifier in self.checked:
            self.checked.remove(identifier)
        else:
            self.checked.add(identifier)
        self.update_controls()
        return "break"

    def click_mark(self, event):
        item = self.table.identify_row(event.y)
        if item and self.table.identify_column(event.x) == "#1":
            self.table.selection_set(item)
            self.table.focus(item)
            self.table.focus_set()
            return self.toggle(int(item))

    def toggle_focused(self, _event):
        identifier = self.selected_id()
        if identifier is not None:
            return self.toggle(identifier)

    def double_click(self, event):
        if self.table.identify_row(event.y) and self.table.identify_column(event.x) != "#1":
            self.edit_anchor()
            return "break"

    def edit_anchor(self):
        identifier = self.selected_id()
        template = self.template()
        if identifier is None or not template or template["kind"] != "cycle":
            return
        entry = self.employees[identifier]
        window, body, reveal = dialog(self.window, "Начало цикла сотрудника", width=490)
        ttk.Label(body, text=entry["name"], font=(FONT, 11, "bold"), wraplength=440).pack(anchor="w", pady=(0, 7))
        form = ttk.Frame(body)
        form.pack(fill="x")
        selected = self.anchors.get(identifier)
        value = tk.StringVar(window, selected.strftime("%d.%m.%Y") if selected else self.anchor.get())
        field = form_field(form, 0, "Первый шаг цикла", value)

        def set_date(reset=False):
            if reset:
                self.anchors.pop(identifier, None)
            else:
                try:
                    self.anchors[identifier] = _parse_date(value.get())
                except ValueError as error:
                    self.app.error(error, window, "Дата начала цикла")
                    return
            window.destroy()
            self.update_controls()

        footer = actions(body)
        add_button(footer, "Как у группы", lambda: set_date(reset=True), compact=True)
        add_button(footer, "Задать дату", set_date, side="right", primary=True)
        add_button(footer, "Отмена", window.destroy, side="right", compact=True)
        reveal(field)

    def update_controls(self):
        profile = self.template()
        cycle = bool(profile and profile["kind"] == "cycle")
        for widget in (self.anchor_entry, self.first_button):
            widget.state(["!disabled"] if cycle else ["disabled"])
        self.row_anchor.state(["!disabled"] if cycle and self.selected_id() is not None else ["disabled"])
        apply_pay = self.apply_pay.get()
        salary = self.pay_mode.get() == "Оклад"
        self.pay_box.configure(state="readonly" if apply_pay else "disabled")
        self.rate_box.state(["!disabled"] if apply_pay else ["disabled"])
        self.norm_box.state(["!disabled"] if apply_pay and salary and not self.auto_norm.get() else ["disabled"])
        self.norm_check.state(["!disabled"] if apply_pay and salary else ["disabled"])
        self.rate_label.set("Оклад, ₽" if salary else "Ставка, ₽/ч")
        for identifier in self.employees:
            item = str(identifier)
            self.table.set(item, "mark", "☑" if identifier in self.checked else "☐")
            anchor = self.anchors.get(identifier)
            text = anchor.strftime("%d.%m.%Y") if cycle and anchor else "Общий" if cycle else "—"
            self.table.set(item, "anchor", text)
        state = f"Выбрано {len(self.checked)} из {len(self.employees)}"
        if profile:
            state += f" · {profile['name']}"
        if apply_pay:
            state += " · с оплатой"
        self.status.set(state)
        if apply_pay:
            self.role_feedback.set("Оплата обновится у отмеченных сотрудников. Ставки и коэффициенты проверьте перед переносом.")
        else:
            self.role_feedback.set("Оплата сохраняется. Пустое поле должности сохраняет прежнее название.")
        available = self.checked and (profile or apply_pay or self.title.get().strip())
        self.apply_button.state(["!disabled"] if available else ["disabled"])

    def _changes(self):
        if not self.checked:
            raise ValueError("Отметьте хотя бы одного сотрудника.")
        title = " ".join(self.title.get().split())
        template = self.template()
        common_text = self.anchor.get().strip()
        cycle = bool(template and template["kind"] == "cycle")
        if cycle and not common_text and any(identifier not in self.anchors for identifier in self.checked):
            raise ValueError("Задайте общий старт цикла или укажите дату для каждой строки.")
        common = _parse_date(common_text) if cycle and common_text else None
        apply_pay = self.apply_pay.get()
        mode = PAY_MODES[self.pay_mode.get()]
        rate = self.rate.get().strip()
        if apply_pay and not rate:
            raise ValueError("Укажите ставку или оклад либо снимите «Назначить оплату».")
        auto_norm = apply_pay and mode == "salary" and self.auto_norm.get()
        if auto_norm and template is None:
            raise ValueError("Выберите график для нормы или задайте норму вручную.")
        calendar = self.app.store.calendar_for(self.year, self.month) if auto_norm else {}
        changes = {}
        for identifier, employee in self.employees.items():
            if identifier not in self.checked:
                continue
            payload = {"position": title} if title else {}
            profile = None
            if template:
                anchor = self.anchors.get(identifier) or common
                profile = normalize_schedule(dict(template, anchor=anchor.isoformat() if cycle else ""))
                payload["profile"] = profile
            if apply_pay:
                norm = self.norm.get().strip() if mode == "salary" else ""
                if auto_norm:
                    norm = format_hours(schedule_minutes(self.year, self.month, profile, holidays=calendar))
                pay = dict(self.role_inputs, pay_mode=mode, rate=rate, norm_hours=norm,
                           norm_from_schedule=auto_norm)
                result = calculate_payroll({"year": self.year, "month": self.month}, dict(employee, days={}), pay)
                if result["hourly_rate"] is None:
                    raise ValueError("Укажите положительную месячную норму для оклада.")
                payload["pay"] = pay
            if payload:
                changes[identifier] = payload
        if not changes:
            raise ValueError("Укажите, какие условия нужно применить.")
        return changes

    def apply(self):
        try:
            changes = self._changes()
            if self.on_apply(changes) is False:
                return
        except Exception as error:
            self.app.error(error, self.window, "Условия для сотрудников")
            return
        self.window.destroy()
