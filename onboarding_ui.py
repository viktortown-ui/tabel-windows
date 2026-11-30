"""Create a timesheet employee, preview a schedule, and optionally start payroll."""

from datetime import date, datetime
import tkinter as tk
from tkinter import ttk
from uuid import uuid4

from domain import day_label, format_hours, month_days, total_minutes
from payroll import calculate_payroll
from positions import load_positions, position_pay_inputs
from schedules import load_schedules, normalize_schedule, plan_schedule, schedule_minutes
from ui import FONT, WEEKDAYS, actions, add_button, dialog, form_field, period_text


PAY_MODES = {"Без черновика оплаты": None, "Почасовая ставка": "hourly", "Оклад": "salary"}


def open_onboarding(app, parent=None, on_saved=None):
    if app.sheet:
        return OnboardingDialog(app, parent or app.root, on_saved)


class OnboardingDialog:
    def __init__(self, app, parent, on_saved):
        self.app = app
        self.sheet = app.sheet
        self.year, self.month = self.sheet["year"], self.sheet["month"]
        self.limit = month_days(self.year, self.month)
        self.calendar = app.store.calendar_for(self.year, self.month)
        self.on_saved = on_saved
        self.schedules = load_schedules(app.store)
        self.positions = load_positions(app.store)
        self.role_inputs = {}
        self.preview = None
        width = min(900, max(715, app.root.winfo_screenwidth() - 36))
        height = min(550, max(435, app.root.winfo_screenheight() - 76))
        self.window, body, reveal = dialog(parent, "Новый сотрудник в табеле", width=width, height=height)
        body.configure(width=width, height=height)
        body.pack_propagate(False)
        ttk.Label(body, text=f"Новый сотрудник · {period_text(self.sheet)}", font=(FONT, 15, "bold")).pack(anchor="w")

        self.person = {key: tk.StringVar(self.window) for key in ("name", "position", "number")}
        self.start_day = tk.StringVar(self.window, "1")
        self.anchor = tk.StringVar(self.window)
        self.pay_mode = tk.StringVar(self.window, next(iter(PAY_MODES)))
        self.rate = tk.StringVar(self.window)
        self.norm = tk.StringVar(self.window)
        self.auto_norm = tk.BooleanVar(self.window)
        self.open_pay = tk.BooleanVar(self.window)
        self.feedback = tk.StringVar(self.window)
        self.pay_feedback = tk.StringVar(self.window)

        role = ttk.Frame(body)
        role.pack(fill="x", pady=(7, 0))
        ttk.Label(role, text="Условия должности").pack(side="left", padx=(0, 8))
        self.position = ttk.Combobox(role, state="readonly", width=30)
        self.position.pack(side="left")
        self.position.bind("<<ComboboxSelected>>", lambda _event: self.position_changed())
        add_button(role, "Должности и условия…", self.edit_positions, side="right", compact=True)

        sections = ttk.Frame(body)
        sections.pack(fill="x", pady=(9, 6))
        sections.columnconfigure(0, weight=1, uniform="onboard")
        sections.columnconfigure(1, weight=1, uniform="onboard")
        identity = ttk.Frame(sections)
        identity.grid(row=0, column=0, sticky="nsew", padx=(0, 13))
        name = form_field(identity, 0, "ФИО", self.person["name"])
        form_field(identity, 1, "Должность", self.person["position"])
        form_field(identity, 2, "Табельный №", self.person["number"])
        self.groups = [("Без группы", None), *((item["name"], item["id"]) for item in self.sheet.get("groups", []))]
        ttk.Label(identity, text="Группа").grid(row=3, column=0, sticky="w", padx=(0, 10), pady=4)
        self.group = ttk.Combobox(identity, values=[label for label, _ in self.groups], state="readonly")
        self.group.grid(row=3, column=1, sticky="ew", pady=4)
        self.group.current(next((i for i, (_, gid) in enumerate(self.groups) if gid == self.app.group_filter), 0))
        self.group.bind("<<ComboboxSelected>>", lambda _event: self.invalidate())

        schedule = ttk.Frame(sections)
        schedule.grid(row=0, column=1, sticky="nsew")
        schedule.columnconfigure(1, weight=1)
        ttk.Label(schedule, text="График").grid(row=0, column=0, sticky="w", padx=(0, 10), pady=4)
        schedule_choice = ttk.Frame(schedule)
        schedule_choice.grid(row=0, column=1, sticky="ew")
        self.schedule = ttk.Combobox(schedule_choice, state="readonly", width=18)
        self.schedule.pack(side="left", fill="x", expand=True)
        add_button(schedule_choice, "Свой…", self.edit_template, side="right", compact=True)
        ttk.Label(schedule, text="С какого числа").grid(row=1, column=0, sticky="w", padx=(0, 10), pady=4)
        self.start_box = ttk.Spinbox(schedule, textvariable=self.start_day, from_=1, to=self.limit, width=5)
        self.start_box.grid(row=1, column=1, sticky="w", pady=4)
        self.anchor_box = form_field(schedule, 2, "Начало цикла", self.anchor, width=14)
        self.schedule.bind("<<ComboboxSelected>>", lambda _event: self.schedule_changed())

        pay = ttk.Frame(body)
        pay.pack(fill="x", pady=(0, 7))
        ttk.Label(pay, text="Оплата").pack(side="left", padx=(0, 8))
        ttk.Combobox(pay, textvariable=self.pay_mode, values=tuple(PAY_MODES), state="readonly", width=19).pack(side="left")
        self.rate_caption = tk.StringVar(self.window, "Сумма, ₽")
        ttk.Label(pay, textvariable=self.rate_caption).pack(side="left", padx=(11, 5))
        self.rate_box = ttk.Entry(pay, textvariable=self.rate, width=11)
        self.rate_box.pack(side="left")
        ttk.Label(pay, text="Норма, ч").pack(side="left", padx=(11, 5))
        self.norm_box = ttk.Entry(pay, textvariable=self.norm, width=8)
        self.norm_box.pack(side="left")
        self.auto_norm_box = ttk.Checkbutton(pay, text="Из графика", variable=self.auto_norm, command=self.payment_changed)
        self.auto_norm_box.pack(side="left", padx=(9, 0))
        self.open_pay_box = ttk.Checkbutton(pay, text="Открыть расчёт", variable=self.open_pay)
        self.open_pay_box.pack(side="right")

        ttk.Label(body, textvariable=self.feedback, wraplength=width - 48).pack(anchor="w", pady=(0, 5))
        footer = actions(body)
        self.save_button = add_button(footer, "Добавить в табель", self.save, side="right", primary=True)
        add_button(footer, "Предпросмотр", self.make_preview, side="right", compact=True)
        add_button(footer, "Отмена", self.window.destroy, side="right", compact=True)
        ttk.Label(body, textvariable=self.pay_feedback, style="Muted.TLabel", wraplength=width - 48).pack(
            side="bottom", fill="x", pady=(5, 0))
        self.table = app.table(body, (("when", "Дата", 104, False), ("weekday", "День", 62, False),
                                      ("mark", "Отметка", 105, False), ("details", "Часы и обозначения", 390, True)))

        for value in (*self.person.values(), self.start_day, self.anchor, self.rate, self.norm):
            value.trace_add("write", lambda *_: self.invalidate())
        self.pay_mode.trace_add("write", lambda *_: self.payment_changed())
        self.refresh_positions()
        self.refresh_schedules()
        self.payment_changed()
        self.window.bind("<Control-Return>", lambda _event: self.make_preview())
        reveal(name)

    def refresh_positions(self, identifier=None):
        self.position.configure(values=("Указать вручную", *(item["name"] for item in self.positions)))
        index = next((i + 1 for i, row in enumerate(self.positions) if row["id"] == identifier), 0)
        self.position.current(index)

    def current_position(self):
        index = self.position.current()
        return self.positions[index - 1] if index > 0 else None

    def position_changed(self):
        role = self.current_position()
        self.role_inputs = position_pay_inputs(role) if role else {}
        if role:
            self.person["position"].set(role["name"])
            self.refresh_schedules(role.get("template_id"))
            mode = self.role_inputs.get("pay_mode") if "rate" in self.role_inputs else None
            self.pay_mode.set(next((label for label, value in PAY_MODES.items() if value == mode), next(iter(PAY_MODES))))
            self.rate.set(self.role_inputs.get("rate", ""))
            self.norm.set(self.role_inputs.get("norm_hours", ""))
            self.auto_norm.set(bool(role.get("norm_from_schedule")))
        self.payment_changed()

    def edit_positions(self):
        from position_ui import open_positions

        current = self.current_position()
        known = {item["id"] for item in self.positions}
        open_positions(self.app, parent=self.window)
        if self.window.winfo_exists():
            self.positions = load_positions(self.app.store)
            added = [item for item in self.positions if item["id"] not in known]
            identifier = added[0]["id"] if len(added) == 1 else current["id"] if current else None
            self.refresh_positions(identifier)
            if self.current_position() != current:
                self.position_changed()

    def refresh_schedules(self, selected_id=None):
        self.schedule.configure(values=("Без графика", *[item["name"] for item in self.schedules]))
        choice = next((i + 1 for i, item in enumerate(self.schedules) if item["id"] == selected_id), 0)
        self.schedule.current(choice)
        self.schedule_changed()

    def current_template(self):
        index = self.schedule.current()
        return self.schedules[index - 1] if index > 0 else None

    def schedule_changed(self):
        template = self.current_template()
        rotating = template is not None and template["kind"] == "cycle"
        self.start_box.state(["!disabled"] if template else ["disabled"])
        self.anchor_box.state(["!disabled"] if rotating else ["disabled"])
        self.anchor.set(date.fromisoformat(template["anchor"]).strftime("%d.%m.%Y") if rotating and template["anchor"] else "")
        self.invalidate()

    def payment_changed(self):
        mode = PAY_MODES[self.pay_mode.get()]
        self.rate_caption.set("₽/час" if mode == "hourly" else "Оклад, ₽" if mode == "salary" else "Сумма, ₽")
        self.rate_box.state(["!disabled"] if mode else ["disabled"])
        self.norm_box.state(["!disabled", "readonly" if self.auto_norm.get() else "!readonly"] if mode == "salary" else ["disabled"])
        self.auto_norm_box.state(["!disabled"] if mode == "salary" else ["disabled"])
        self.open_pay_box.state(["!disabled"] if mode else ["disabled"])
        self.pay_feedback.set("Черновик хранит ставку или оклад. Проверьте налог, взносы и удержания в меню «Зарплата»." if mode else "")
        self.invalidate()

    def invalidate(self):
        self.preview = None
        self.save_button.state(["disabled"])
        self.table.delete(*self.table.get_children())
        template = self.current_template()
        if template and template["kind"] == "cycle" and not self.anchor.get().strip():
            self.feedback.set("Пустое начало цикла означает, что первый шаг приходится на первое число заполнения.")
        else:
            self.feedback.set("Предпросмотр покажет даты, часы и параметры оплаты перед добавлением.")

    def edit_template(self):
        from planner_ui import TemplateEditor

        template = self.current_template()
        draft = {**template, "steps": list(template["steps"]), "name": ""} if template else {
            "name": "", "kind": "weekly", "anchor": "", "steps": [{} for _ in WEEKDAYS],
        }
        draft["id"] = uuid4().hex
        TemplateEditor(self, draft).show()

    def save_template(self, template):
        snapshot = normalize_schedule(template)
        self.schedules.append(snapshot)
        self.refresh_schedules(snapshot["id"])

    def _draft(self):
        person = {key: " ".join(value.get().split()) for key, value in self.person.items()}
        if not person["name"]:
            raise ValueError("Укажите ФИО сотрудника.")
        person["group_id"] = self.groups[self.group.current()][1]
        template = self.current_template()
        profile, start, days = None, 1, {}
        row = {"id": 0, **person, "days": {}}
        if template:
            raw = self.start_day.get().strip()
            if not raw.isdecimal() or not 1 <= int(raw) <= self.limit:
                raise ValueError(f"Выберите число заполнения от 1 до {self.limit}.")
            start = int(raw)
            profile = dict(template)
            if profile["kind"] == "cycle":
                raw_anchor = self.anchor.get().strip()
                try:
                    anchor = datetime.strptime(raw_anchor, "%d.%m.%Y").date() if "." in raw_anchor else (
                        date.fromisoformat(raw_anchor) if raw_anchor else date(self.year, self.month, start))
                except ValueError:
                    raise ValueError("Укажите начало цикла в формате ДД.ММ.ГГГГ.") from None
                profile["anchor"] = anchor.isoformat()
            profile = normalize_schedule(profile)
            draft_sheet = dict(self.sheet, rows=[row])
            report = plan_schedule(draft_sheet, profile, [0], start, self.limit, holidays=self.calendar)
            days = report["changes"].get(0, {})
        mode = PAY_MODES[self.pay_mode.get()]
        pay_inputs = None
        if mode:
            value = self.rate.get().strip()
            norm = self.norm.get().strip() if mode == "salary" else ""
            if mode == "salary" and self.auto_norm.get():
                if not profile:
                    raise ValueError("Выберите график для расчёта месячной нормы.")
                norm = format_hours(schedule_minutes(self.year, self.month, profile, holidays=self.calendar))
            if not value:
                raise ValueError("Укажите сумму ставки или оклада.")
            if mode == "salary" and not norm:
                raise ValueError("Укажите норму часов за месяц для оклада.")
            pay_inputs = dict(self.role_inputs, pay_mode=mode, rate=value, norm_hours=norm,
                              norm_from_schedule=mode == "salary" and self.auto_norm.get())
            result = calculate_payroll(self.sheet, dict(row, days=days), pay_inputs)
            if result["hourly_rate"] is None:
                raise ValueError("Укажите положительную норму часов за месяц для оклада.")
        return person, profile, start, pay_inputs, days

    def make_preview(self):
        try:
            person, profile, start, pay_inputs, days = self._draft()
        except Exception as error:
            self.app.error(error, self.window, "Предпросмотр сотрудника")
            return
        if pay_inputs and pay_inputs["pay_mode"] == "salary" and self.auto_norm.get():
            self.norm.set(pay_inputs["norm_hours"])
        self.preview = (person, profile, start, pay_inputs)
        self.table.delete(*self.table.get_children())
        for day, entry in sorted(days.items()):
            when = date(self.year, self.month, day)
            self.table.insert("", "end", values=(f"{when:%d.%m.%Y}", WEEKDAYS[when.weekday()],
                                                  day_label(entry), self.app.describe_day(entry)))
        parts = [person["position"]] if person["position"] else []
        if profile:
            parts.append(f"{profile['name']} · отметок {len(days)} · {format_hours(sum(map(total_minutes, days.values())))} ч")
            if profile["anchor"]:
                parts.append(f"первый шаг {date.fromisoformat(profile['anchor']):%d.%m.%Y}")
        else:
            parts.append("Будет добавлен в состав")
        if pay_inputs:
            parts.append(f"Черновик оплаты: {pay_inputs['rate']} ₽/ч" if pay_inputs["pay_mode"] == "hourly"
                         else f"Черновик оплаты: {pay_inputs['rate']} ₽ за {pay_inputs['norm_hours']} ч")
        self.feedback.set(" · ".join(parts))
        self.save_button.state(["!disabled"])

    def save(self):
        if not self.preview:
            return
        person, profile, start, pay_inputs = self.preview
        self.save_button.state(["disabled"])
        try:
            row_id = self.app.store.onboard_employee(self.sheet["id"], person, profile=profile,
                                                       start_day=start, pay_inputs=pay_inputs)
        except Exception as error:
            self.save_button.state(["!disabled"])
            self.app.error(error, self.window, "Добавить сотрудника")
            return
        open_payment = bool(pay_inputs and self.open_pay.get())
        self.window.destroy()
        if self.on_saved:
            self.on_saved()
        if self.app.group_filter is not None and self.app.group_filter != (person.get("group_id") or 0):
            self.app.group_filter = None
        self.app.search.set("")
        self.app.reload("Сотрудник добавлен в табель")
        row = next(index for index, item in enumerate(self.app.grid.rows) if item["id"] == row_id)
        self.app.grid.select(row, -1)
        self.app.grid.canvas.focus_set()
        if open_payment:
            self.app.open_payroll(row_id)
