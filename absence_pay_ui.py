"""Enter or review a saved absence's benefit and its earnings basis."""

from datetime import date
import tkinter as tk
from tkinter import messagebox, ttk

from absence_pay import FEDERAL_MINIMUM_WAGE, PENDING_MINIMUM_WAGE_YEAR
from absence_ui import LABELS, _display_date, _table
from payroll import format_money
from ui import FONT, actions, add_button, dialog, form_field


TITLE = "Отпускные и больничные"
MODES = {"auto": "Авторасчёт", "manual": "Ручная сумма"}
SOURCE_LABELS = {"manual": "Введено вручную", "archive": "Из табеля", "database": "Из базы",
                 "missing": "Нужны данные", "confirmed": "Подтверждено", "saved": "Сохранено"}


def _period_caption(period):
    return f"{LABELS[period['code']]} · {_display_date(period['start_on'])} – {_display_date(period['end_on'])}"


def open_absence_pay(app, sheet, row_id, *, parent=None, absence_id=None, on_change=None):
    parent = parent or app.root
    try:
        periods = app.store.list_absences(sheet["id"], row_id)
        employee = next(row for row in sheet["rows"] if row["id"] == row_id)
    except Exception as error:
        app.error(error, parent, TITLE)
        return
    if not periods:
        messagebox.showinfo(TITLE, "Сначала сохраните даты в меню «Табель» → «Отпуск и больничный…».",
                            parent=parent)
        return
    if absence_id is None:
        year, month = sheet["year"], sheet["month"]
        first = date(year, month, 1).isoformat()
        following = date(year + (month == 12), month % 12 + 1, 1).isoformat()
        absence_id = next((value["id"] for value in periods
                           if value["start_on"] < following and value["end_on"] >= first), periods[0]["id"])
    return AbsencePayWindow(app, parent, sheet["id"], employee, periods, absence_id, on_change)


class AbsencePayWindow:
    def __init__(self, app, parent, sheet_id, employee, periods, absence_id, on_change):
        self.app, self.store, self.sheet_id = app, app.store, sheet_id
        self.periods = periods
        self.period_id = absence_id
        self.on_change = on_change
        self.initial = {}
        self.plan = None
        self.posting_ids = []
        self.basis_rows = {}
        self.changed = False
        self.window, body, reveal = dialog(parent, TITLE, width=770, height=545)

        self.mode = tk.StringVar(self.window)
        self.ordinary = tk.BooleanVar(self.window)
        self.values = {key: tk.StringVar(self.window) for key in (
            "manual_employer", "manual_sfr", "service_months", "part_time", "regional_factor",
            "regional_amount", "confirmed_minimum_2027")}
        self.employer = tk.StringVar(self.window)
        self.sfr = tk.StringVar(self.window)
        self.days = tk.StringVar(self.window)
        self.basis_hint = tk.StringVar(self.window)
        self.info = tk.StringVar(self.window)

        ttk.Label(body, text=employee["name"], font=(FONT, 15, "bold"), wraplength=700).pack(anchor="w")
        context = ttk.Frame(body)
        context.pack(fill="x", pady=(6, 8))
        ttk.Label(context, text="Период отсутствия").pack(side="left", padx=(0, 9))
        self.period = ttk.Combobox(context, values=[_period_caption(period) for period in periods], state="readonly")
        self.period.pack(side="left", fill="x", expand=True)
        self.period.bind("<<ComboboxSelected>>", self._select_period)

        footer = actions(body)
        add_button(footer, "Закрыть", self.close, compact=True)
        add_button(footer, "Пересчитать", self.refresh, compact=True)
        add_button(footer, "Сохранить", self.save, side="right", primary=True)

        self.tabs = ttk.Notebook(body)
        self.tabs.pack(fill="both", expand=True)
        self.calculation = ttk.Frame(self.tabs, padding=9)
        self.history = ttk.Frame(self.tabs, padding=9)
        self.tabs.add(self.calculation, text="Начисление")
        self.tabs.add(self.history, text="Заработок для формулы")
        self._build_calculation()
        self._build_history()

        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind("<Escape>", lambda _event: self.close())
        self.select_id(absence_id)
        reveal(self.period)

    def _build_calculation(self):
        tab = self.calculation
        modes = ttk.Frame(tab)
        modes.pack(fill="x", pady=(0, 5))
        for key, label in MODES.items():
            ttk.Radiobutton(modes, text=label, value=key, variable=self.mode, command=self._mode_changed).pack(
                side="left", padx=(0, 14))
        ttk.Button(modes, text="К данным для формулы", command=lambda: self.tabs.select(self.history),
                   style="Compact.TButton").pack(side="right")

        posting = ttk.Frame(tab)
        posting.pack(fill="x", pady=(0, 5))
        ttk.Label(posting, text="Табель начисления").pack(side="left", padx=(0, 9))
        self.posting = ttk.Combobox(posting, state="readonly")
        self.posting.pack(side="left", fill="x", expand=True)
        self.posting.bind("<<ComboboxSelected>>", lambda _event: self.refresh())

        self.entries_frame = ttk.Frame(tab)
        self.entries_frame.pack(fill="x")
        self.manual_frame = ttk.Frame(self.entries_frame)
        form_field(self.manual_frame, 0, "Работодатель, ₽ до НДФЛ", self.values["manual_employer"], width=13)
        self.manual_sfr = form_field(self.manual_frame, 1, "СФР, ₽ до НДФЛ", self.values["manual_sfr"], width=13)
        self.manual_sfr_label = self.manual_frame.grid_slaves(row=1, column=0)[0]

        self.auto_frame = ttk.Frame(self.entries_frame)
        self.sick_frame = ttk.Frame(self.auto_frame)
        self.sick_frame.grid(row=0, column=0, sticky="ew")
        ttk.Checkbutton(self.sick_frame, text="Новый случай болезни или бытовой травмы самого сотрудника",
                        variable=self.ordinary, command=self.refresh).grid(row=0, column=0, columnspan=2, sticky="w")
        form_field(self.sick_frame, 1, "Страховой стаж, полных месяцев", self.values["service_months"], width=11)
        inputs = ttk.Frame(self.auto_frame)
        inputs.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        ttk.Label(inputs, text="Доля рабочего времени").pack(side="left", padx=(0, 7))
        ttk.Entry(inputs, textvariable=self.values["part_time"], width=7).pack(side="left")
        ttk.Label(inputs, text="1 — полный день", style="Muted.TLabel").pack(side="left", padx=(7, 0))
        self.sick_factor = ttk.Frame(inputs)
        ttk.Label(self.sick_factor, text="Районный коэффициент").pack(side="left", padx=(13, 7))
        ttk.Entry(self.sick_factor, textvariable=self.values["regional_factor"], width=7).pack(side="left")

        self.minimum_frame = ttk.Frame(self.auto_frame)
        self.minimum_frame.grid(row=2, column=0, sticky="ew")
        form_field(self.minimum_frame, 0, f"Федеральный МРОТ на {PENDING_MINIMUM_WAGE_YEAR} по закону, ₽",
                   self.values["confirmed_minimum_2027"], width=11)

        self.regional_frame = ttk.Frame(tab)
        form_field(self.regional_frame, 0, "Из суммы работодателя по РК/СН, ₽", self.values["regional_amount"], width=13)

        metrics = ttk.Frame(tab)
        metrics.pack(fill="x", pady=(8, 4))
        self.metrics = metrics
        for column, (text, var) in enumerate((("Начисление работодателя", self.employer), ("Часть СФР", self.sfr),
                                              ("Оплачиваемые дни", self.days))):
            box = ttk.Frame(metrics)
            box.grid(row=0, column=column, sticky="ew", padx=(0, 9))
            metrics.columnconfigure(column, weight=1, uniform="benefit-result")
            ttk.Label(box, text=text, style="Muted.TLabel").pack(anchor="w")
            ttk.Label(box, textvariable=var, font=(FONT, 13, "bold")).pack(anchor="w")

        status = ttk.Frame(tab)
        status.pack(fill="both", expand=True)
        self.details = tk.Text(status, height=4, wrap="word", relief="flat", padx=5, pady=3,
                               font=(FONT, 9), state="disabled")
        scroll = ttk.Scrollbar(status, orient="vertical", command=self.details.yview)
        self.details.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.details.pack(side="left", fill="both", expand=True)

    def _build_history(self):
        tab = self.history
        ttk.Label(tab, textvariable=self.basis_hint, wraplength=680, style="Muted.TLabel").pack(anchor="w")
        controls = ttk.Frame(tab)
        controls.pack(fill="x", pady=(5, 5))
        self.edit_basis = add_button(controls, "Ввести или исправить строку…", self.edit_basis_row, compact=True)
        self.confirm_basis = add_button(controls, "Подтвердить суммы из архива", self.confirm_basis_rows, compact=True)
        add_button(controls, "Обновить из базы", self.refresh, compact=True)
        add_button(controls, "Загрузить Excel…", self.import_history, side="right", compact=True)
        table = ttk.Frame(tab)
        table.pack(fill="both", expand=True)
        self.basis = _table(table, (("period", "Период", 112, False), ("amount", "Заработок, ₽", 120, False),
                                    ("excluded", "Исключено дней", 126, False), ("source", "Источник", 250, True)))
        self.basis.tag_configure("proposed", background="#FFF0CD")
        ttk.Label(tab, textvariable=self.info, wraplength=680, style="Muted.TLabel").pack(anchor="w", pady=(4, 0))
        self.basis.bind("<<TreeviewSelect>>", self._basis_selected)
        self.basis.bind("<Double-Button-1>", lambda event: self.edit_basis_row() if self.basis.identify_row(event.y) else None)

    def _current_period(self):
        return next(item for item in self.periods if item["id"] == self.period_id)

    def _settings(self):
        index = self.posting.current()
        return {"mode": self.mode.get(), "ordinary_sick": self.ordinary.get(),
                "posting_sheet_id": self.posting_ids[index] if index >= 0 else None,
                **{key: variable.get() for key, variable in self.values.items()}}

    def select_id(self, identifier):
        self.period_id = identifier
        self.period.current(next(i for i, item in enumerate(self.periods) if item["id"] == identifier))
        try:
            plan = self.store.preview_absence_pay(self.sheet_id, identifier)
        except (ValueError, KeyError) as error:
            self.app.error(error, self.window, TITLE)
            return
        settings = plan["settings"]
        self.mode.set(settings["mode"])
        self.ordinary.set(bool(settings["ordinary_sick"]))
        for key, variable in self.values.items():
            variable.set(settings.get(key, ""))
        self._select_posting(plan, settings.get("posting_sheet_id"))
        self.initial = self._settings()
        self._show_fields()
        self._render(plan)

    def _select_posting(self, plan, identifier):
        self.posting_ids = [item["id"] for item in plan["sheets"]]
        self.posting.configure(values=[item["label"] for item in plan["sheets"]])
        if identifier in self.posting_ids:
            self.posting.current(self.posting_ids.index(identifier))
        else:
            self.posting.set("")

    def _show_fields(self):
        period = self._current_period()
        sick = period["code"] == "Б"
        start = date.fromisoformat(period["start_on"]).year
        end = date.fromisoformat(period["end_on"]).year
        pending = PENDING_MINIMUM_WAGE_YEAR
        for frame in (self.manual_frame, self.auto_frame):
            frame.pack_forget()
        if self.mode.get() == "manual":
            self.manual_frame.pack(fill="x")
        else:
            if sick:
                self.sick_frame.grid()
                self.sick_factor.pack(side="left")
            else:
                self.sick_frame.grid_remove()
                self.sick_factor.pack_forget()
            if pending not in FEDERAL_MINIMUM_WAGE and (start == pending or sick and start < pending <= end):
                self.minimum_frame.grid()
            else:
                self.minimum_frame.grid_remove()
            self.auto_frame.pack(fill="x")
        for widget in (self.manual_sfr_label, self.manual_sfr):
            widget.grid() if sick else widget.grid_remove()
        self.basis_hint.set(
            "Два предыдущих календарных года. Укажите заработок по базе взносов на временную нетрудоспособность."
            if sick else "Двенадцать месяцев до отпуска. Укажите учитываемый заработок и календарные дни исключаемых периодов.")

    def _mode_changed(self):
        if self.mode.get() == "manual" and self.plan and self.plan["settings"]["mode"] == "auto":
            for key, result_key in (("manual_employer", "employer"), ("manual_sfr", "sfr")):
                amount = self.plan[result_key]
                if not self.values[key].get().strip() and amount is not None:
                    self.values[key].set(str(amount).replace(".", ","))
        self._show_fields()
        self.refresh()

    def _select_period(self, _event):
        index = self.period.current()
        if index < 0:
            return
        target = self.periods[index]["id"]
        if target == self.period_id:
            return
        if self._confirm_leave():
            self.select_id(target)
        else:
            self.period.current(next(i for i, item in enumerate(self.periods) if item["id"] == self.period_id))

    def refresh(self):
        try:
            settings = self._settings()
            plan = self.store.preview_absence_pay(self.sheet_id, self.period_id,
                                                  None if settings == self.initial else settings)
        except (ValueError, KeyError) as error:
            self.plan = None
            self.employer.set("—")
            self.sfr.set("—")
            self.days.set("—")
            self._set_details(str(error))
            return
        self._render(plan)

    def _render(self, plan):
        self.plan = plan

        def money(value):
            return f"{format_money(value)} ₽" if value is not None else "—"

        self.employer.set(money(plan["employer"]))
        self.sfr.set(money(plan["sfr"]))
        self.days.set(str(plan["days"]) if plan["days"] is not None else "—")
        lines = [*plan["issues"], *plan["tax_issues"]]
        if plan["regional_applicable"]:
            self.regional_frame.pack(fill="x", before=self.metrics)
            if plan["regional_amount"]:
                lines.append(f"В отдельную базу НДФЛ по РК/СН · {money(plan['regional_amount'])}")
            elif not plan["tax_issues"]:
                lines.append("Если в сумме работодателя есть районные коэффициенты и северные надбавки, "
                             "укажите их часть в рублях по расчёту среднего заработка.")
        else:
            self.regional_frame.pack_forget()
        if plan["average"] is not None:
            lines.append(f"Средний дневной заработок · {money(plan['average'])}")
        if plan["posting"]:
            lines.append(f"Табель начисления · {plan['posting']}")
        if self._current_period()["code"] == "Б":
            lines.append("В начисления работодателя входит его часть. Сумма СФР показывается отдельно.")
            if plan["settings"]["mode"] == "auto":
                lines.append("При продлении одного больничного измените даты исходного периода. "
                             "Первые три дня за счёт работодателя считаются один раз за случай.")
        if not lines:
            lines.append("Укажите исходные данные или выберите ручную сумму.")
        self._set_details("\n".join(lines))

        selected = self.basis.selection()
        self.basis.delete(*self.basis.get_children())
        self.basis_rows = {}
        for row in plan["basis"]:
            key = f"{row['year']}-{row['month']}"
            source = SOURCE_LABELS.get(row["source"], row["source"]) or "Нужны данные"
            self.basis_rows[key] = row
            self.basis.insert("", "end", iid=key, values=(row["label"], row["amount"] or "—",
                row["excluded_days"] if row["excluded_days"] is not None else "—", source),
                tags=("proposed",) if row.get("needs_confirmation") else ())
        self.confirm_basis.state(["!disabled"] if any(row.get("needs_confirmation") for row in plan["basis"])
                                 else ["disabled"])
        if selected and selected[0] in self.basis_rows:
            self.basis.selection_set(selected[0])
        elif self.basis_rows:
            self.basis.selection_set(next(iter(self.basis_rows)))
        self._basis_selected()

    def _set_details(self, value):
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        self.details.insert("1.0", value)
        self.details.configure(state="disabled")

    def _basis_selected(self, _event=None):
        keys = self.basis.selection()
        row = self.basis_rows.get(keys[0]) if keys else None
        self.edit_basis.state(["!disabled"] if row else ["disabled"])
        self.info.set(row.get("detail", "") if row else "")

    def import_history(self):
        from benefit_history_import_ui import open_benefit_history_import

        open_benefit_history_import(self.app, parent=self.window, on_change=self._history_imported,
                                    sheet_id=self.sheet_id)

    def _history_imported(self):
        self.changed = True
        self.refresh()

    def confirm_basis_rows(self):
        if not any(row.get("needs_confirmation") for row in self.basis_rows.values()):
            return
        if not messagebox.askyesno(
            TITLE,
            "Подтвердить найденные в архиве суммы? Перед подтверждением сверьте заработок и исключённые дни "
            "по выделенным строкам. Отдельную строку можно поправить перед сохранением.",
            parent=self.window,
            default="no",
        ):
            return
        try:
            count = self.store.confirm_benefit_basis(self.sheet_id, self.period_id)
        except (ValueError, KeyError) as error:
            self.app.error(error, self.window, TITLE)
            return
        self.changed = self.changed or bool(count)
        self.refresh()

    def edit_basis_row(self):
        selection = self.basis.selection()
        if not selection or selection[0] not in self.basis_rows:
            return
        row = self.basis_rows[selection[0]]
        window, body, reveal = dialog(self.window, "Заработок для расчёта", width=520)
        ttk.Label(body, text=row["label"], font=(FONT, 13, "bold")).pack(anchor="w")
        instructions = "Введите подтверждённый доход. Пустая сумма уберёт ручное значение. Ноль указывает, что дохода точно не было."
        ttk.Label(body, text=instructions, style="Muted.TLabel", wraplength=460).pack(anchor="w", pady=(5, 6))
        form = ttk.Frame(body)
        form.pack(fill="x")
        amount = tk.StringVar(window, str(row["amount"] or ""))
        excluded = tk.StringVar(window, str(row["excluded_days"] or 0))
        entry = form_field(form, 0, "Заработок для расчёта, ₽", amount)
        if row["month"]:
            form_field(form, 1, "Исключено календарных дней", excluded)

        def persist():
            try:
                days = int(excluded.get().strip()) if amount.get().strip() and row["month"] else 0
            except ValueError:
                self.app.error(ValueError("Укажите число исключённых календарных дней."), window, TITLE)
                return
            try:
                self.store.save_benefit_basis(self.sheet_id, self.period_id, row["year"], row["month"],
                                              amount.get().strip(), excluded_days=days)
            except (ValueError, KeyError) as error:
                self.app.error(error, window, TITLE)
                return
            self.changed = True
            window.destroy()
            self.refresh()

        footer = actions(body)
        add_button(footer, "Отмена", window.destroy, compact=True)
        add_button(footer, "Сохранить", persist, side="right", primary=True)
        window.bind("<Return>", lambda _event: persist())
        reveal(entry)

    def save(self):
        try:
            plan = self.store.save_absence_pay(self.sheet_id, self.period_id, self._settings())
        except (ValueError, KeyError) as error:
            self.app.error(error, self.window, TITLE)
            return False
        self.initial = self._settings()
        self.changed = True
        self._render(plan)
        caption = ("Данные сохранены. Для завершения проверьте сообщение ниже."
                   if plan["issues"] or plan["tax_issues"] else "Оплата периода сохранена.")
        self._set_details(caption + "\n" + self.details.get("1.0", "end-1c"))
        return True

    def _confirm_leave(self):
        if self.initial and self.initial != self._settings():
            answer = messagebox.askyesnocancel(TITLE, "Сохранить изменённые условия оплаты периода?",
                                              parent=self.window)
            return answer is False or (answer is True and self.save())
        return True

    def close(self):
        if self._confirm_leave():
            self.window.destroy()
            if self.changed and self.on_change:
                self.on_change()
