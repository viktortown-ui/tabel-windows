"""Private per-employee payroll inputs and monthly results."""

import csv
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import webbrowser

from domain import format_hours, summarize
from payroll import DEFAULT_INPUTS, INSURANCE_MODES, SOURCES, TAX_MODES, calculate_payroll, format_money
from payroll_registry import payroll_status, require_pay_slip
from ui import FONT, actions, add_button, dialog, form_field, period_text


PAY_LABELS = {"hourly": "Почасовая оплата", "salary": "Месячный оклад"}
EXTRA_TAX_LABELS = {"main": "Основная база", "regional": "Районная/северная база", "none": "Не облагается"}
CHOICES = {"pay_mode": PAY_LABELS, "tax_mode": TAX_MODES, "insurance_mode": INSURANCE_MODES}
SAVED_CAPTIONS = {"Проверить": "Данные сохранены, расчёт нужно проверить", "Черновик": "Черновик сохранён",
                  "Выплата": "Сохранён расчёт выплаты", "Сохранён": "Расчёт сохранён"}
HISTORY_FIELDS = {"ot_ytd_hours": ("Сверхурочные с начала года", "ч"),
                  "tax_ytd": ("Основная база НДФЛ", "₽"),
                  "regional_ytd": ("База РК/СН", "₽"),
                  "insurance_ytd": ("База взносов", "₽")}
RESULT_FIELDS = (("hourly_rate", "Расчётная ставка, ₽/ч"), ("gross", "Начислено"), ("tax", "НДФЛ"),
                 ("withholding", "Прочие удержания"), ("deductions", "Все удержания"), ("net", "После НДФЛ"),
                 ("take_home", "На руки за месяц"), ("advance", "Ранее выплачено"),
                 ("due", "Остаток расчёта"), ("insurance", "Страховые взносы"),
                 ("injury", "Взнос на травматизм"), ("additional", "Дополнительные взносы"),
                 ("employer_cost", "Расход работодателя"), ("main_base", "Основная база НДФЛ"),
                 ("regional_base", "Районная/северная база НДФЛ"), ("insurance_base", "База единых взносов"),
                 ("injury_base", "База взносов на травматизм"))


def _next_step(result, inputs, saved, error="", history_issues=None):
    history_issues = history_issues or {}
    if result is None:
        return error.splitlines()[0] if error else "Проверьте данные расчёта.", "Итог", None
    if result.get("benefit_missing"):
        return result["benefit_missing"][0], "Начисления и удержания", "benefits"
    if result["hourly_rate"] is None and result["gross"] is None:
        if inputs["pay_mode"] == "salary" and inputs["rate"].strip():
            return "Укажите норму часов за месяц для расчёта из оклада.", "Оплата", "norm_hours"
        return "Укажите ставку за час или месячный оклад. Часы уже взяты из табеля.", "Оплата", "rate"
    if result["gross"] is None:
        return history_issues.get("ot_ytd_hours") or result["missing"][0], "Оплата", "ot_ytd_hours"
    if result["tax"] is None:
        if result.get("benefit_tax_missing"):
            return result["benefit_tax_missing"][0], "Начисления и удержания", "benefits"
        field = {"resident": "tax_mode", "flat": "tax_pct", "fixed": "tax_fixed"}[inputs["tax_mode"]]
        for key, label in (("tax_ytd", "Основная база НДФЛ"), ("regional_ytd", "Отдельная база РК/СН")):
            if key in history_issues and any(message.startswith(label) for message in result["missing"]):
                return history_issues[key], "НДФЛ", key
        return result["missing"][0], "НДФЛ", field
    if result["withholding"] and not result["withholding_basis"]:
        return "Для расчётного листка укажите основание прочих удержаний.", "Начисления и удержания", "withholding_basis"
    counts = result["hours"]["absences"]
    if ((counts.get("ОТ") or counts.get("Б")) and not inputs["extras"]
            and not (result.get("benefit_employer") or result.get("benefit_sfr"))):
        return "Проверьте начисления за оформленный отпуск или больничный.", "Начисления и удержания", "benefits"
    if result["missing"]:
        if result["insurance"] is None and "insurance_ytd" in history_issues and any(
                "База взносов с начала года" in message for message in result["missing"]):
            return history_issues["insurance_ytd"], "Взносы", "insurance_ytd"
        field = "injury_pct" if result["insurance"] is not None else "insurance_mode"
        return f"Выплата рассчитана. Заполните данные по взносам. {result['missing'][0]}", "Взносы", field
    text = "Расчёт сохранён. Можно открыть итог или расчётный листок." if saved else "Сумма рассчитана. Сверьте итог и нажмите «Сохранить»."
    return text, "Итог", None


def _table(parent, columns, height=8):
    table = ttk.Treeview(parent, columns=[key for key, _, _ in columns], show="headings",
                         height=height, selectmode="browse")
    scroll = ttk.Scrollbar(parent, orient="vertical", command=table.yview)
    scroll.pack(side="right", fill="y")
    table.configure(yscrollcommand=scroll.set)
    table.pack(side="left", fill="both", expand=True)
    for key, title, width in columns:
        table.heading(key, text=title)
        table.column(key, width=width, minwidth=min(width, 65), stretch=key == "name",
                     anchor="e" if key == "amount" else "w")
    return table


def _safe_csv_text(text):
    value = str(text or "")
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")) else value


def _write_csv(destination, sheet, employee, result):
    def amount(value):
        return "" if value is None else str(value).replace(".", ",")

    target = Path(destination)
    temporary = None
    try:
        with NamedTemporaryFile(dir=target.parent, suffix=".csv", delete=False, mode="w",
                                encoding="utf-8-sig", newline="") as file:
            temporary = Path(file.name)
            writer = csv.writer(file, delimiter=";")
            writer.writerows([
                ("Период", f"{sheet['year']:04}-{sheet['month']:02}"),
                ("Сотрудник", _safe_csv_text(employee["name"])),
                ("Табельный номер", _safe_csv_text(employee.get("number"))),
                ("Группа", _safe_csv_text(employee.get("group_name"))),
                ("Часы по табелю", format_hours(result["hours"]["total"])),
                ("Дата выплаты для НДФЛ", result["payment_date"] or ""),
                (), ("Расчёт", "Рубли"),
            ])
            writer.writerows((_safe_csv_text(name), amount(value)) for name, value in result["lines"])
            writer.writerows((label, amount(result[key])) for key, label in RESULT_FIELDS)
            writer.writerows((_safe_csv_text(f"{name} · СФР справочно, до НДФЛ"), amount(value))
                             for name, value in result.get("benefit_sfr", ()))
            if result["warnings"]:
                writer.writerows(("Проверка", _safe_csv_text(warning)) for warning in result["warnings"])
        temporary.replace(target)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


def open_payroll(app, row_id=None, *, parent=None, from_registry=False):
    sheet = app.sheet
    if not sheet or not sheet["rows"]:
        messagebox.showinfo("Расчёт оплаты", "Откройте табель с сотрудниками.", parent=parent or app.root)
        return
    return PayrollDialog(app, sheet, row_id, parent or app.root, from_registry)


class PayrollDialog:
    def __init__(self, app, sheet, row_id, parent=None, from_registry=False):
        self.app = app
        self.sheet = sheet
        self.by_id = {row["id"]: row for row in sheet["rows"]}
        self.saved = {identifier: app.store.load_payroll(identifier) for identifier in self.by_id}
        self.saved_states = {identifier: self._saved_state(identifier) for identifier in self.by_id}
        self.extras = []
        self.current = None
        self.initial = {}
        self.loading = False
        self.pending = None
        width = min(1080, max(690, app.root.winfo_screenwidth() - 36))
        height = min(660, max(420, app.root.winfo_screenheight() - 76))
        self.compact = width < 1024 or height < 620
        self.window, body, reveal = dialog(parent or app.root, "Расчёт оплаты", width=width, height=height)
        body.configure(width=width, height=height)
        body.pack_propagate(False)
        self.variables = {key: (tk.BooleanVar(self.window) if isinstance(value, bool) else tk.StringVar(self.window))
                          for key, value in DEFAULT_INPUTS.items() if key != "extras"}
        self.entries = {}
        self.pages = {}
        self.history_captions = {}
        self.next_target = ("Оплата", "rate")
        self.search = tk.StringVar(self.window)
        self.staff_title = tk.StringVar(self.window)
        self.staff_info = tk.StringVar(self.window)
        self.next_text = tk.StringVar(self.window)
        self.save_status = tk.StringVar(self.window)
        self.values = {key: tk.StringVar(self.window, "—") for key in ("gross", "take_home", "due")}
        self.due_caption = tk.StringVar(self.window, "Осталось выплатить")

        badge = ttk.Frame(body)
        badge.pack(fill="x", pady=(0, 12))
        ttk.Label(badge, text=f"Расчёт оплаты · {period_text(sheet)}", font=(FONT, 17, "bold")).pack(side="left")
        add_button(badge, "Правила и источники", self.show_sources, side="right", compact=True)
        if not from_registry:
            add_button(badge, "Сводная ведомость…", self.open_registry, side="right", compact=True)

        footer = actions(body)
        add_button(footer, "Закрыть", self.close, compact=True)
        add_button(footer, "Расчётный листок…", self.open_slip, compact=True)
        add_button(footer, "Выгрузить CSV…", self.export, compact=True)
        self.remove_button = add_button(footer, "Удалить расчёт", self.remove, compact=True)
        add_button(footer, "Сохранить", self.save, side="right", primary=True)
        ttk.Label(footer, textvariable=self.save_status, style="Muted.TLabel").pack(side="right", padx=(5, 9))

        panels = ttk.Panedwindow(body, orient="horizontal")
        panels.pack(fill="both", expand=True)
        roster = ttk.Frame(panels, padding=(0, 0, 9, 0))
        editor = ttk.Frame(panels, padding=(10, 0, 0, 0))
        panels.add(roster, weight=0)
        panels.add(editor, weight=1)
        self._build_roster(roster)

        info_width = max(360, width - (285 if self.compact else 335))
        ttk.Label(editor, textvariable=self.staff_title, font=(FONT, 13, "bold"), wraplength=info_width).pack(anchor="w")
        ttk.Label(editor, textvariable=self.staff_info, style="Muted.TLabel", wraplength=info_width).pack(anchor="w", pady=(3, 5))
        guide = ttk.Frame(editor)
        guide.pack(fill="x", pady=(0, 8))
        self.next_button = add_button(guide, "К полю", self.go_to_next_input, side="right", compact=True)
        ttk.Label(guide, textvariable=self.next_text, font=(FONT, 10, "bold"),
                  wraplength=max(260, info_width - 148)).pack(side="left", fill="x", expand=True)
        self.notebook = ttk.Notebook(editor)
        self.notebook.pack(fill="both", expand=True)
        self._build_pay()
        self._build_tax()
        self._build_insurance()
        self._build_extras()
        self._build_summary()

        for variable in self.variables.values():
            variable.trace_add("write", self._changed)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind("<Escape>", lambda _event: self.close())
        self.window.bind("<Control-s>", lambda _event: self.save())
        self._fill_roster()
        selected = app.grid.staff_selected()
        initial_id = row_id if row_id in self.by_id else (selected or {}).get("id")
        self._load_row(initial_id if initial_id in self.by_id else next(iter(self.by_id)))
        reveal(self.staff)

    def _build_roster(self, parent):
        ttk.Label(parent, text="Сотрудники", font=(FONT, 11, "bold")).pack(anchor="w", pady=(0, 5))
        all_groups = {row.get("group_id"): row.get("group_name", "") for row in self.by_id.values()}
        self.groups = [(identifier, name or "Без группы") for identifier, name in all_groups.items()]
        self.groups.sort(key=lambda item: (item[0] is None, item[1].casefold()))
        self.group_filter = ttk.Combobox(parent, values=["Все группы", *(name for _, name in self.groups)],
                                         state="readonly", width=21 if self.compact else 28)
        self.group_filter.current(0)
        self.group_filter.pack(fill="x")
        self.group_filter.bind("<<ComboboxSelected>>", self._fill_roster)
        search = ttk.Frame(parent)
        search.pack(fill="x", pady=(7, 7))
        ttk.Label(search, text="Поиск").pack(side="left", padx=(0, 6))
        ttk.Entry(search, textvariable=self.search, width=15).pack(side="left", fill="x", expand=True)
        table_frame = ttk.Frame(parent)
        table_frame.pack(fill="both", expand=True)
        name_width = 135 if self.compact else 170
        status_width = 79 if self.compact else 92
        self.staff = _table(table_frame, (("name", "ФИО", name_width), ("status", "Расчёт", status_width)),
                            height=8 if self.compact else 11)
        self.staff.bind("<<TreeviewSelect>>", self._select_row)
        self.search.trace_add("write", self._fill_roster)

    def _new_tab(self, title):
        frame = ttk.Frame(self.notebook, padding=12)
        self.notebook.add(frame, text=title)
        self.pages[title] = frame
        return frame

    def _columns(self, tab, left_label, right_label):
        panels = []
        for index, label in enumerate((left_label, right_label)):
            frame = ttk.Frame(tab, padding=(0 if index == 0 else 12, 0, 12 if index == 0 else 0, 0))
            frame.grid(row=0, column=index, sticky="nsew")
            tab.grid_columnconfigure(index, weight=1, uniform="payroll-section")
            ttk.Label(frame, text=label, font=(FONT, 10, "bold")).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 9))
            panels.append(frame)
        return panels

    def _fields(self, parent, fields, first=1):
        for index, (key, label) in enumerate(fields, first):
            ttk.Label(parent, text=label, wraplength=145 if self.compact else 0).grid(
                row=index, column=0, sticky="w", padx=(0, 10), pady=4)
            if key in CHOICES:
                entry = ttk.Combobox(parent, textvariable=self.variables[key], values=tuple(CHOICES[key].values()),
                                     state="readonly", width=14 if self.compact else 17)
            else:
                entry = ttk.Entry(parent, textvariable=self.variables[key], width=11 if self.compact else 13)
            entry.grid(row=index, column=1, sticky="ew", pady=4)
            parent.grid_columnconfigure(1, weight=1)
            self.entries[key] = entry

    def _build_pay(self):
        tab = self._new_tab("Оплата")
        base, extras = self._columns(tab, "Основная оплата", "Доплаты за часы")
        self._fields(base, (("pay_mode", "Основа"), ("rate", "Ставка или оклад, ₽"),
                            ("norm_hours", "Норма месяца, ч"), ("premium_rate", "База доплат, ₽/ч"),
                            ("regional_pct", "Районные и северные, %")))
        self._fields(extras, (("night_pct", "Ночные, %"), ("ot_first", "Первые 2 сверхурочных, ×"),
                              ("ot_next", "Следующие сверхурочные, ×"), ("holiday_factor", "РВ, ×"),
                              ("ot_ytd_hours", "Сверхурочные ранее в году, ч")))
        ttk.Checkbutton(tab, text="Сверхурочные и РВ в один день записаны за разные часы",
                        variable=self.variables["ot_separate"]).grid(row=1, column=0, columnspan=2, sticky="w", pady=(9, 0))
        ttk.Label(tab, text="Оплата берётся за рабочие часы табеля. При окладе программа делит оклад на норму часов месяца.",
                  style="Muted.TLabel", wraplength=545 if self.compact else 690).grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(9, 0))
        self._history_caption(tab, 3, ("ot_ytd_hours",))

    def _build_tax(self):
        tab = self._new_tab("НДФЛ")
        method, bases = self._columns(tab, "Способ расчёта", "Базы до этой выплаты")
        self._fields(method, (("tax_mode", "Режим"), ("tax_payment_date", "Дата выплаты"),
                              ("tax_pct", "Ставка, %"), ("tax_fixed", "Сумма НДФЛ, ₽")))
        self._fields(bases, (("tax_ytd", "Основная база, ₽"), ("regional_ytd", "Районная/северная, ₽"),
                            ("deduction", "Вычет к выплате, ₽")))
        ttk.Label(tab, text="Укажите дату фактической выплаты в формате ГГГГ-ММ-ДД. При пустой дате используется первый день месяца табеля.",
                  style="Muted.TLabel", wraplength=680).grid(row=1, column=0, columnspan=2, sticky="w", pady=(12, 0))
        self._history_caption(tab, 2, ("tax_ytd", "regional_ytd"))

    def _build_insurance(self):
        tab = self._new_tab("Взносы")
        method, tariffs = self._columns(tab, "Единый тариф", "Отдельные взносы")
        self._fields(method, (("insurance_mode", "Режим"), ("insurance_ytd", "База до месяца, ₽"),
                              ("insurance_pct", "Ставка, %"), ("insurance_fixed", "Сумма взносов, ₽")))
        self._fields(tariffs, (("injury_pct", "Травматизм, %"), ("additional_pct", "Дополнительный тариф, %")))
        ttk.Label(tab, text="Взносы работодателя показываются отдельно от выплаты сотруднику.",
                  style="Muted.TLabel", wraplength=680).grid(row=1, column=0, columnspan=2, sticky="w", pady=(12, 0))
        self._history_caption(tab, 2, ("insurance_ytd",))

    def _history_caption(self, tab, row, fields):
        caption = tk.StringVar(self.window)
        self.history_captions[fields] = caption
        ttk.Label(tab, textvariable=caption, style="Muted.TLabel", wraplength=480 if self.compact else 650).grid(
            row=row, column=0, columnspan=2, sticky="w", pady=(8, 0))

    def _build_extras(self):
        tab = self._new_tab("Начисления и удержания")
        fields = ttk.Frame(tab)
        fields.pack(fill="x", pady=(0, 8))
        self._fields(fields, (("advance", "Ранее выплачено, ₽"), ("withholding", "Прочие удержания, ₽"),
                              ("withholding_basis", "Основание удержания")))
        buttons = ttk.Frame(tab)
        buttons.pack(fill="x", pady=(0, 8))
        self.absence_pay_button = add_button(buttons, "Отпускные и больничные…", self.open_absence_pay, compact=True)
        self.extra_add_button = add_button(buttons, "Добавить начисление", lambda: self.edit_extra(None), compact=True)
        add_button(buttons, "Изменить", self.edit_selected_extra, compact=True)
        add_button(buttons, "Убрать", self.remove_extra, compact=True)
        table_frame = ttk.Frame(tab)
        table_frame.pack(fill="both", expand=True)
        self.extra_table = _table(table_frame, (("name", "Начисление", 205), ("amount", "Сумма, ₽", 86),
                                  ("tax", "База НДФЛ", 163), ("insurance", "Взносы", 68),
                                  ("injury", "Травматизм", 91)), height=5)
        self.extra_table.bind("<Double-Button-1>", lambda _event: self.edit_selected_extra())

    def _build_summary(self):
        tab = self._new_tab("Итог")
        cards = ttk.Frame(tab)
        cards.pack(fill="x", pady=(0, 10))
        for index, (key, label) in enumerate((("gross", "Начислено"), ("take_home", "На руки за месяц"), ("due", "Осталось выплатить"))):
            box = ttk.Frame(cards, padding=(0 if index == 0 else 12, 0, 0, 0))
            box.grid(row=0, column=index, sticky="w")
            cards.grid_columnconfigure(index, weight=1, uniform="payroll-summary")
            caption = ttk.Label(box, textvariable=self.due_caption, style="Muted.TLabel") if key == "due" else ttk.Label(box, text=label, style="Muted.TLabel")
            caption.pack(anchor="w")
            ttk.Label(box, textvariable=self.values[key], font=(FONT, 16, "bold")).pack(anchor="w")
        tables = ttk.Panedwindow(tab, orient="horizontal")
        tables.pack(fill="both", expand=True)
        lines = ttk.Frame(tables)
        issues = ttk.Frame(tables, padding=(9, 0, 0, 0))
        tables.add(lines, weight=1)
        tables.add(issues, weight=0)
        self.summary = _table(lines, (("name", "Расчёт", 205), ("amount", "Рубли", 93)), height=10)
        ttk.Label(issues, text="Проверка данных", font=(FONT, 10, "bold")).pack(anchor="w", pady=(0, 4))
        self.issues = tk.Text(issues, font=(FONT, 10), width=25 if self.compact else 32, height=8 if self.compact else 10,
                              wrap="word", relief="flat",
                              padx=8, pady=7, state="disabled")
        scroll = ttk.Scrollbar(issues, orient="vertical", command=self.issues.yview)
        self.issues.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.issues.pack(side="left", fill="both", expand=True)

    def _fill_roster(self, *_args):
        terms = self.search.get().casefold().replace("ё", "е").split()
        choice = self.group_filter.current()
        group = self.groups[choice - 1][0] if choice > 0 else None
        self.staff.delete(*self.staff.get_children())
        for identifier, row in sorted(self.by_id.items(), key=lambda pair: pair[1]["name"].casefold()):
            values = " ".join(row.get(key) or "" for key in ("name", "position", "number", "group_name"))
            if choice > 0 and row.get("group_id") != group:
                continue
            if not all(term in values.casefold().replace("ё", "е") for term in terms):
                continue
            self.staff.insert("", "end", iid=str(identifier), values=(row["name"], self.saved_states[identifier]))
        self._focus_current()

    def _saved_state(self, identifier):
        payload = self.saved[identifier]
        try:
            inputs = self.app.store.calculation_inputs(identifier, payload)
            if not (payload or any(inputs.get(key) for key in ("benefit_extras", "benefit_sfr", "benefit_missing"))):
                return "Нет данных"
            result = calculate_payroll(self.sheet, self.by_id[identifier], inputs)
        except ValueError:
            return "Проверить"
        return self._calculation_status(result)

    @staticmethod
    def _calculation_status(result):
        if payroll_status(result) != "ready":
            return "Черновик"
        return "Выплата" if result["missing"] else "Сохранён"

    def _focus_current(self):
        item = str(self.current)
        if self.staff.exists(item):
            self.staff.selection_set(item)
            self.staff.focus(item)
            self.staff.see(item)

    def _input(self):
        values = {key: var.get() for key, var in self.variables.items()}
        for key, options in CHOICES.items():
            values[key] = next((name for name, label in options.items() if values[key] == label), DEFAULT_INPUTS[key])
        saved = self.saved.get(self.current, {})
        if saved.get("norm_from_schedule") and values.get("norm_hours") != saved.get("norm_hours"):
            values["norm_from_schedule"] = False
        return {**saved, **values, "extras": [dict(item) for item in self.extras]}

    def _load_row(self, identifier):
        self.current = identifier
        employee = self.by_id[identifier]
        snapshot = {**DEFAULT_INPUTS, **self.saved[identifier]}
        self.loading = True
        for key, var in self.variables.items():
            value = snapshot[key]
            if key in CHOICES:
                value = CHOICES[key].get(value, CHOICES[key][DEFAULT_INPUTS[key]])
            var.set(value)
        self.extras = [dict(item) for item in snapshot["extras"]]
        self.loading = False
        self.initial = self._input()
        self.staff_title.set(employee["name"])
        total = summarize(employee)
        info = [employee.get("position"), employee.get("group_name"),
                f"таб. № {employee['number']}" if employee.get("number") else "",
                f"Отработано {format_hours(total['total'])} ч · {total['worked_days']} дн."]
        counts = total["absences"]
        info.extend(f"{label} {counts[code]} дн." for code, label in (("ОТ", "Отпуск"), ("Б", "Больничный"))
                    if counts[code])
        self.staff_info.set(" · ".join(filter(None, info)))
        self._focus_current()
        self._render_extras()
        self._refresh()

    def _select_row(self, _event=None):
        selection = self.staff.selection()
        if not selection or int(selection[0]) == self.current:
            return
        if self._confirm_leave():
            self._load_row(int(selection[0]))
        else:
            self._focus_current()

    def _changed(self, *_args):
        if self.loading or self.current is None:
            return
        if self.pending is not None:
            self.window.after_cancel(self.pending)
        self.pending = self.window.after(140, self._refresh)

    def _refresh(self):
        if self.pending is not None:
            self.window.after_cancel(self.pending)
            self.pending = None
        if self.current is None:
            return
        inputs = self._input()
        mode = inputs["tax_mode"]
        tariff = inputs["insurance_mode"]
        enabled = {"norm_hours": inputs["pay_mode"] == "salary", "tax_ytd": mode == "resident",
                   "regional_ytd": mode == "resident", "tax_pct": mode == "flat", "tax_fixed": mode == "fixed",
                   "insurance_ytd": tariff not in ("flat", "fixed"), "insurance_pct": tariff == "flat",
                   "insurance_fixed": tariff == "fixed"}
        for key, active in enabled.items():
            self.entries[key].state(["!disabled"] if active else ["disabled"])
        saved = bool(self.saved[self.current])
        self.remove_button.state(["!disabled"] if saved else ["disabled"])
        self.save_status.set("Изменения не сохранены" if inputs != self.initial else
                             SAVED_CAPTIONS[self.saved_states[self.current]] if saved else "Данные ещё не сохранены")
        self._evaluate(inputs, show_error=False)

    def _evaluate(self, inputs, show_error):
        try:
            effective = self.app.store.calculation_inputs(self.current, inputs)
            history_notes = self._show_history(effective, inputs)
            result = calculate_payroll(self.sheet, self.by_id[self.current], effective)
        except ValueError as error:
            self._show_history({}, inputs)
            self._render_summary(None, error=str(error))
            self._render_next_step(None, inputs, error=str(error))
            if show_error:
                self.app.error(error, self.window, "Расчёт оплаты")
            return None
        self._render_summary(result, history_notes=history_notes)
        self._render_next_step(result, inputs, history_issues=effective.get("history_issues"))
        return result

    def _show_history(self, effective, inputs):
        sources = effective.get("history_sources", {})
        issues = effective.get("history_issues", {})
        details = []
        for fields, caption in self.history_captions.items():
            applied = []
            for key in fields:
                label, unit = HISTORY_FIELDS[key]
                if key in sources:
                    amount = str(effective[key]).replace(".", ",")
                    applied.append(f"{label} · {amount} {unit}")
                    details.append(f"{label} · {amount} {unit} · {sources[key]}")
                elif key in issues:
                    details.append(f"{label} · {issues[key]}")
            empty = any(not str(inputs[key]).strip() and not self.entries[key].instate(["disabled"]) for key in fields)
            hints = []
            if applied:
                hints.append("Из истории — " + " · ".join(applied))
            if empty:
                hints.append("Пустое поле использует историю. Ручное значение, включая 0, имеет приоритет.")
            caption.set("\n".join(hints))
        return details

    def _render_next_step(self, result, inputs, error="", history_issues=None):
        saved = bool(self.saved[self.current]) and inputs == self.initial
        message, tab, field = _next_step(result, inputs, saved, error, history_issues)
        self.next_text.set(message)
        self.next_target = tab, field
        button_text = "Открыть итог" if tab == "Итог" else "Перейти к полю"
        if field == "benefits":
            button_text = "Открыть расчёт отсутствий"
        self.next_button.configure(text=button_text)

    def go_to_next_input(self):
        tab, field = self.next_target
        self.notebook.select(self.pages[tab])
        if field == "benefits":
            self.open_absence_pay()
            return
        widget = self.extra_add_button if field == "extras" else self.entries.get(field, self.issues)
        self.window.after_idle(widget.focus_set)

    def _render_summary(self, result, error="", history_notes=()):
        for key, var in self.values.items():
            amount = result[key] if result else None
            var.set(format_money(abs(amount) if key == "due" and amount is not None else amount))
        overpaid = bool(result and result["due"] is not None and result["due"] < 0)
        self.due_caption.set("Переплата" if overpaid else "Осталось выплатить")
        self.summary.delete(*self.summary.get_children())
        if result:
            for name, amount in result["lines"]:
                self.summary.insert("", "end", values=(name, format_money(amount)))
            for key, label in RESULT_FIELDS:
                self.summary.insert("", "end", values=(label, format_money(result[key])))
            for name, amount in result.get("benefit_sfr", ()):
                self.summary.insert("", "end", values=(f"{name} · СФР справочно, до НДФЛ", format_money(amount)))
            messages = [*result["missing"], *result["warnings"], *history_notes]
            feedback = "\n\n".join(messages) or "Проверка пройдена."
        else:
            feedback = error
        self.issues.configure(state="normal")
        self.issues.delete("1.0", "end")
        self.issues.insert("1.0", feedback)
        self.issues.configure(state="disabled")

    def _render_extras(self):
        self.extra_table.delete(*self.extra_table.get_children())
        for index, item in enumerate(self.extras):
            tax = EXTRA_TAX_LABELS.get(item.get("tax", "main"), "Проверить")
            self.extra_table.insert("", "end", iid=str(index), values=(item.get("name", ""), item.get("amount", ""),
                                    tax, "Да" if item.get("insurance", True) else "—",
                                    "Да" if item.get("injury", True) else "—"))

    def edit_selected_extra(self):
        selection = self.extra_table.selection()
        if selection:
            self.edit_extra(int(selection[0]))

    def edit_extra(self, index):
        data = self.extras[index] if index is not None else {}
        window, body, reveal = dialog(self.window, "Дополнительное начисление", width=530)
        name = tk.StringVar(window, data.get("name", ""))
        amount = tk.StringVar(window, data.get("amount", ""))
        tax = tk.StringVar(window, EXTRA_TAX_LABELS[data.get("tax", "main")])
        insurance = tk.BooleanVar(window, data.get("insurance", True))
        injury = tk.BooleanVar(window, data.get("injury", True))
        form = ttk.Frame(body)
        form.pack(fill="x")
        field = form_field(form, 0, "Название", name)
        form_field(form, 1, "Сумма, ₽", amount)
        ttk.Label(form, text="База НДФЛ").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Combobox(form, textvariable=tax, values=tuple(EXTRA_TAX_LABELS.values()), state="readonly").grid(row=2, column=1, sticky="ew", pady=4)
        ttk.Checkbutton(form, text="Включить в базу страховых взносов", variable=insurance).grid(row=3, column=0, columnspan=2, sticky="w", pady=(5, 0))
        ttk.Checkbutton(form, text="Включить в базу взносов на травматизм", variable=injury).grid(row=4, column=0, columnspan=2, sticky="w")

        def apply():
            title = name.get().strip()
            number = amount.get().strip()
            if not 1 <= len(title) <= 100 or not re.fullmatch(r"\d{1,10}(?:[,.]\d{1,2})?", number):
                self.app.error(ValueError("Укажите название до 100 символов и сумму с точностью до копеек."), window, "Начисление")
                return
            category = next(key for key, label in EXTRA_TAX_LABELS.items() if label == tax.get())
            item = {"name": title, "amount": number, "tax": category, "insurance": insurance.get(), "injury": injury.get()}
            if index is None:
                self.extras.append(item)
            else:
                self.extras[index] = item
            self._render_extras()
            self._refresh()
            window.destroy()

        footer = actions(body)
        add_button(footer, "Отмена", window.destroy)
        add_button(footer, "Применить", apply, side="right", primary=True)
        reveal(field)

    def remove_extra(self):
        selection = self.extra_table.selection()
        if selection:
            del self.extras[int(selection[0])]
            self._render_extras()
            self._refresh()

    def save(self):
        inputs = self._input()
        result = self._evaluate(inputs, show_error=False)
        try:
            self.app.store.save_payroll(self.current, inputs)
        except Exception as error:
            self.save_status.set("Сохранить не удалось")
            self.app.error(error, self.window, "Сохранить расчёт")
            return False
        self.saved[self.current] = inputs
        self.initial = inputs
        state = self._calculation_status(result) if result is not None else "Проверить"
        self.saved_states[self.current] = state
        if self.staff.exists(str(self.current)):
            self.staff.set(str(self.current), "status", self.saved_states[self.current])
        self.remove_button.state(["!disabled"])
        self.save_status.set(SAVED_CAPTIONS[state])
        if result is not None:
            self._refresh()
        return True

    def _confirm_leave(self):
        if self.current is None or self._input() == self.initial:
            return True
        answer = messagebox.askyesnocancel("Сохранить изменения", "Сохранить изменения расчёта сотрудника?", parent=self.window)
        return answer is False or (answer is True and self.save())

    def close(self):
        if not self._confirm_leave():
            return False
        if self.pending is not None:
            self.window.after_cancel(self.pending)
        self.window.destroy()
        return True

    def open_registry(self):
        from payroll_registry_ui import open_payroll_registry

        index = self.group_filter.current()
        group_context = (self.groups[index - 1][0] or 0) if index > 0 else self.app.group_filter
        identifier = self.current
        if self.close():
            open_payroll_registry(self.app, group_context=group_context, row_id=identifier)

    def open_slip(self):
        from payroll_registry_ui import open_pay_slip

        inputs = self._input()
        result = self._evaluate(inputs, show_error=True)
        if result is None:
            return
        try:
            require_pay_slip(result)
        except ValueError as error:
            self.app.error(error, self.window, "Расчётный листок")
            return
        if not self.saved[self.current] or inputs != self.initial:
            if not messagebox.askyesno("Сохранить расчёт",
                    "Сохранить данные сотрудника перед открытием расчётного листка?",
                    parent=self.window, default="no") or not self.save():
                return
        open_pay_slip(self.app, self.window, self.sheet, self.by_id[self.current], result)

    def open_absence_pay(self):
        from absence_pay_ui import open_absence_pay

        identifier = self.current
        if identifier is None:
            return

        def changed():
            self.saved_states[identifier] = self._saved_state(identifier)
            if self.staff.exists(str(identifier)):
                self.staff.set(str(identifier), "status", self.saved_states[identifier])
            if self.current == identifier:
                self._refresh()

        open_absence_pay(self.app, self.sheet, identifier, parent=self.window, on_change=changed)

    def remove(self):
        employee = self.by_id[self.current]
        if not messagebox.askyesno("Удалить расчёт", f"Удалить сохранённый расчёт за этот месяц для {employee['name']}?",
                                   parent=self.window):
            return
        try:
            self.app.store.remove_payroll(self.current)
        except Exception as error:
            self.app.error(error, self.window, "Удалить расчёт")
            return
        self.saved[self.current] = {}
        self.saved_states[self.current] = self._saved_state(self.current)
        self._fill_roster()
        self._load_row(self.current)

    def export(self):
        inputs = self._input()
        result = self._evaluate(inputs, show_error=True)
        self.notebook.select(self.notebook.tabs()[-1])
        if result is None:
            return
        if result["missing"] or result["due"] is None:
            messagebox.showinfo("Выгрузить расчёт", "Заполните недостающие поля из проверки данных.", parent=self.window)
            return
        employee = self.by_id[self.current]
        name = re.sub(r'[\\/:*?"<>|]+', " ", employee["name"])[:55].strip(" .")
        period = f"{self.sheet['year']:04}-{self.sheet['month']:02}"
        destination = filedialog.asksaveasfilename(parent=self.window, title="Сохранить личный расчёт сотрудника",
                                                   initialfile=f"Расчёт {period} — {name}.csv", defaultextension=".csv",
                                                   filetypes=(("CSV", "*.csv"),))
        if destination:
            try:
                _write_csv(destination, self.sheet, employee, result)
                self.save_status.set(f"CSV сохранён · {Path(destination).name}")
            except Exception as error:
                self.app.error(error, self.window, "Выгрузить расчёт")

    def show_sources(self):
        window, body, reveal = dialog(self.window, "Правила и источники", width=650)
        instructions = (
            "Указывайте фактическую дату выплаты. Если зарплату за месяц выплатили в разные даты, внесите готовую сумму НДФЛ, "
            "рассчитанную бухгалтерией по этим выплатам. Базы с начала года вводите по сотруднику у того же работодателя.",
            "Встроенные тарифы зависят от года и режима. Для специальных случаев выберите свою ставку или готовую сумму. "
            "Календарь показывает праздники, а часы для оплаты берутся из отметок табеля.",
            "Сверхурочные до месяца можно ввести числом 119,5 или в формате 119:30. Коэффициенты доплат можно изменить в соответствии с условиями оплаты.",
        )
        for paragraph in instructions:
            ttk.Label(body, text=paragraph, wraplength=590).pack(anchor="w", pady=(0, 8))
        for label, url in SOURCES:
            link = ttk.Button(body, text=label, command=lambda target=url: webbrowser.open_new_tab(target),
                              style="Compact.TButton")
            link.pack(anchor="w", pady=(0, 4))
        buttons = actions(body)
        close = add_button(buttons, "Закрыть", window.destroy, side="right", primary=True)
        reveal(close)
