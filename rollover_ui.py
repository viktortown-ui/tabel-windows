"""Next-month schedule preview and navigation among archived monthly sheets."""

from datetime import date
import tkinter as tk
from tkinter import messagebox, ttk

from domain import day_label, format_hours, month_days, total_minutes
from schedules import normalize_schedule
from storage import same_rollover_unit
from ui import FONT, actions, add_button, dialog, identity_text, period_text


def _month_index(sheet):
    return 12 * sheet["year"] + sheet["month"] - 1


def _shift_month(sheet, shift):
    year, offset = divmod(_month_index(sheet) + shift, 12)
    return year, offset + 1


def _matching_months(sheet, records):
    return [record for record in records if record["id"] != sheet["id"] and same_rollover_unit(record, sheet)]


def _caption(sheet):
    period = period_text(sheet)
    title = sheet.get("title") or sheet.get("source_sheet") or ""
    values = [period]
    if title and title.casefold() != period.casefold():
        values.append(title)
    values.append(f"№ {sheet['id']}")
    return " · ".join(values)


def open_adjacent_month(app, direction):
    source = app.sheet
    if not source:
        return
    store = app.store
    year, month = _shift_month(source, direction)
    target = 12 * year + month - 1
    records = store.list_sheets()
    if direction < 0:
        source_id = store.rollover_source(source["id"])
        if source_id is not None and any(record["id"] == source_id for record in records):
            app.load(source_id)
            app.status.set("Открыт исходный табель переноса")
            return
    matching = _matching_months(source, records)
    adjacent = [record for record in matching if _month_index(record) == target]
    nearest = False
    if direction < 0 and not adjacent:
        earlier = [_month_index(record) for record in matching if _month_index(record) < target]
        if earlier:
            nearest = True
            adjacent = [record for record in matching if _month_index(record) == max(earlier)]
    if direction > 0 and len(adjacent) > 1:
        linked = [record for record in adjacent if store.rollover_source(record["id"]) == source["id"]]
        if linked:
            adjacent = linked

    def load(record):
        app.load(record["id"])
        if nearest:
            app.status.set(f"Открыт ближайший предыдущий табель · {period_text(record)}")

    if not adjacent:
        title = "Предыдущий месяц" if direction < 0 else "Следующий месяц"
        message = ("Для этого подразделения раньше открытого месяца табелей нет. Другие подразделения можно найти в архиве."
                   if direction < 0 else "Табеля на следующий месяц пока нет. Кнопка «Следующий месяц» откроет предпросмотр переноса.")
        messagebox.showinfo(title, message, parent=app.root)
    elif len(adjacent) == 1:
        load(adjacent[0])
    else:
        _choose_month(app, adjacent, load, direction, nearest)


def _choose_month(app, records, open_record, direction, nearest):
    title = "Предыдущий месяц" if direction < 0 else "Открыть следующий месяц"
    window, body, reveal = dialog(app.root, title, width=720, height=385)
    prefix = "Ближайший предыдущий период" if nearest else "Табели за период"
    ttk.Label(body, text=f"{prefix} · {period_text(records[0])}", font=(FONT, 12, "bold")).pack(anchor="w", pady=(0, 9))
    footer = actions(body)
    table = app.table(body, (("title", "Табель", 430, True), ("rows", "Сотрудников", 100, False)))
    by_id = {record["id"]: record for record in records}
    for record in records:
        table.insert("", "end", iid=str(record["id"]), values=(_caption(record), record["row_count"]))
    table.selection_set(str(records[0]["id"]))

    def open_selected():
        selected = table.selection()
        if selected:
            open_record(by_id[int(selected[0])])
            window.destroy()

    add_button(footer, "Открыть", open_selected, side="right", primary=True)
    add_button(footer, "Отмена", window.destroy, side="right")
    table.bind("<Double-Button-1>", lambda event: open_selected() if table.identify_row(event.y) else None)
    table.bind("<Return>", lambda _event: open_selected())
    reveal(table)


def open_next_month(app):
    source = app.sheet
    if not source:
        return
    year, month = _shift_month(source, 1)
    if year > 2200:
        messagebox.showinfo("Следующий месяц", "Архив поддерживает периоды до декабря 2200 года.", parent=app.root)
        return
    return RolloverDialog(app, source, year, month)


class RolloverDialog:
    def __init__(self, app, source, year, month):
        self.app = app
        self.source = source
        self.year, self.month = year, month
        self.limit = month_days(year, month)
        self.calendar = app.store.calendar_for(year, month)
        self.known = app.store.schedule_profiles(source["id"])
        self.absences = app.store.scheduled_absences(source["id"], year, month)
        self.plan = None
        self.pending = []
        self.added_cells = 0
        self.retained_cells = 0
        self.absence_cells = 0
        self.details_by_id = {}
        self.target_sheet = None
        self.cache = {}
        self.include_review = set()
        self.conditions = {}
        width = min(910, max(720, app.root.winfo_screenwidth() - 36))
        height = min(545, max(435, app.root.winfo_screenheight() - 76))
        self.window, body, reveal = dialog(app.root, "Следующий месяц", width=width, height=height)
        body.configure(width=width, height=height)
        body.pack_propagate(False)
        ttk.Label(body, text=f"{period_text(source)}  →  {period_text({'year': year, 'month': month})}",
                  font=(FONT, 16, "bold")).pack(anchor="w")
        if caption := identity_text(source):
            ttk.Label(body, text=caption, style="Muted.TLabel", wraplength=width - 48).pack(anchor="w")

        controls = ttk.Frame(body)
        controls.pack(fill="x", pady=(9, 0))
        controls.columnconfigure(1, weight=1)
        ttk.Label(controls, text="Сотрудники").grid(row=0, column=0, sticky="w", padx=(0, 10), pady=3)
        visible = tuple(item["id"] for item in app.grid.rows)
        count = len(source["rows"])
        self.cohorts = [(f"Весь табель · {count}", None)]
        if 0 < len(visible) < count:
            self.cohorts.append((f"По текущему фильтру · {len(visible)}", visible))
        self.cohort = ttk.Combobox(controls, values=[name for name, _ in self.cohorts], state="readonly", width=26)
        self.cohort.grid(row=0, column=1, sticky="w", pady=3)
        self.cohort.current(0)
        self.cohort.bind("<<ComboboxSelected>>", lambda _event: self.refresh())
        ttk.Label(controls, text="Назначение").grid(row=1, column=0, sticky="w", padx=(0, 10), pady=3)
        self.destinations = [("Создать новый табель", None)]
        matching = [record for record in _matching_months(source, app.store.list_sheets())
                    if (record["year"], record["month"]) == (year, month)
                    and app.store.rollover_source(record["id"]) in (None, source["id"])]
        if len(matching) > 1:
            self.destinations.insert(0, ("Выберите табель назначения", -1))
        self.destinations.extend((f"Существующий · {_caption(record)} · {record['row_count']} строк", record["id"])
                                 for record in matching)
        self.destination = ttk.Combobox(controls, values=[name for name, _ in self.destinations], state="readonly")
        self.destination.grid(row=1, column=1, sticky="ew", pady=3)
        self.destination.current(1 if len(matching) == 1 else 0)
        self.destination.bind("<<ComboboxSelected>>", lambda _event: self.refresh())

        modes = ttk.Frame(body)
        modes.pack(fill="x", pady=(6, 5))
        self.mode = tk.StringVar(self.window, "schedule")
        ttk.Radiobutton(modes, text="По графику", variable=self.mode, value="schedule", command=self.refresh).pack(side="left", padx=(0, 18))
        ttk.Radiobutton(modes, text="Только состав", variable=self.mode, value="roster", command=self.refresh).pack(side="left")
        self.open_graphs = tk.BooleanVar(self.window)
        self.graphs_check = ttk.Checkbutton(modes, text="Открыть «Графики» после переноса", variable=self.open_graphs)
        self.graphs_check.pack(side="right")
        self.summary = tk.StringVar(self.window)
        ttk.Label(body, textvariable=self.summary, wraplength=width - 48).pack(anchor="w", pady=(1, 6))
        ttk.Label(body, text="Сверьте плановые отметки с фактическими часами. Даты отпуска и больничного задаются в меню «Табель».",
                  style="Muted.TLabel", wraplength=width - 48).pack(anchor="w", pady=(0, 6))

        footer = actions(body)
        self.detail_button = add_button(footer, "По дням…", self.open_details, compact=True)
        self.bulk_button = add_button(footer, "Назначить условия нескольким…", self.open_bulk_conditions, compact=True)
        self.bulk_all = tk.BooleanVar(self.window)
        self.bulk_all_check = ttk.Checkbutton(footer, text="Показать всех", variable=self.bulk_all,
                                             command=self.update_bulk_controls)
        self.bulk_all_check.pack(side="left", padx=(2, 5))
        self.commit_button = add_button(footer, "Создать табель", self.commit, side="right", primary=True)
        add_button(footer, "Отмена", self.window.destroy, side="right", compact=True)
        self.hint = tk.StringVar(self.window)
        ttk.Label(body, textvariable=self.hint, wraplength=width - 48, style="Muted.TLabel").pack(side="bottom", fill="x", pady=(5, 0))
        self.table = app.table(body, (("employee", "Сотрудник", 190, True), ("status", "График", 230, True),
                                      ("adds", "Новых", 70, False), ("keep", "Занято", 75, False),
                                      ("hours", "Часы новых", 108, False)))
        for col in ("adds", "keep", "hours"):
            self.table.column(col, anchor="e")
        self.table.tag_configure("unresolved", background="#FFF1D7")
        self.table.tag_configure("review", background="#FFF1D7")
        self.table.tag_configure("included", background="#E3EBFE")
        self.table.tag_configure("ready", background="#E4F4EC")
        self.table.bind("<<TreeviewSelect>>", lambda _event: self.update_selection())
        self.table.bind("<Double-Button-1>", lambda event: self.open_details() if self.table.identify_row(event.y) else None)
        self.table.bind("<Return>", lambda _event: self.open_details())
        self.refresh()
        reveal(self.destination)

    def _selected(self):
        selected = self.table.selection()
        return self.details_by_id.get(int(selected[0])) if selected else None

    def _build_plan(self, row_ids):
        from rollover import build_rollover

        if self.mode.get() == "roster":
            rows = [dict(row_id=record["id"], employee=record, status="roster", label="Только состав", reason="", days={})
                    for record in self.source["rows"] if row_ids is None or record["id"] in row_ids]
            return dict(rows=rows, changes={}, profiles={})
        destination_id = self.target_sheet["id"] if self.target_sheet else None
        cache_key = row_ids, destination_id
        if cache_key not in self.cache:
            assigned = {row_id: value["profile"] for row_id, value in self.conditions.items() if value.get("profile")}
            existing = {}
            if self.target_sheet:
                profiles = self.app.store.schedule_profiles(destination_id)
                by_person = {row["person_id"]: profiles[row["id"]] for row in self.target_sheet["rows"] if row["id"] in profiles}
                existing = {row["id"]: by_person[row["person_id"]] for row in self.source["rows"] if row["person_id"] in by_person}
            self.cache[cache_key] = build_rollover(self.source, self.year, self.month, row_ids=row_ids,
                                                  known=self.known | existing | assigned, calendar=self.calendar)
        return self.cache[cache_key]

    def _conditions_for_plan(self):
        if self.mode.get() == "roster" or self.plan is None:
            return {}
        return {entry["row_id"]: self.conditions[entry["row_id"]]
                for entry in self.plan["rows"] if entry["row_id"] in self.conditions}

    def _bulk_candidates(self):
        if self.mode.get() == "roster" or self.plan is None:
            return []
        if self.bulk_all.get():
            entries = self.plan["rows"]
        else:
            entries = [entry for entry in self.pending if entry["status"] == "unresolved"] or self.pending
        return [entry["employee"] for entry in entries if entry["row_id"] in self.details_by_id]

    def update_bulk_controls(self):
        available = self.mode.get() == "schedule" and bool(self.details_by_id)
        self.bulk_all_check.state(["!disabled"] if available else ["disabled"])
        self.bulk_button.state(["!disabled"] if self._bulk_candidates() else ["disabled"])

    def open_bulk_conditions(self):
        from bulk_conditions_ui import edit_bulk_conditions

        rows = self._bulk_candidates()
        if rows:
            edit_bulk_conditions(self.app, self.window, rows, self.year, self.month, self.stage_conditions)

    def stage_conditions(self, assignments):
        pending = {}
        for row_id, values in assignments.items():
            if row_id not in self.details_by_id:
                raise ValueError("Общий набор условий содержит сотрудника вне выбранного состава.")
            original = self.conditions.get(row_id, {})
            merged = {**original, **values}
            if values.get("profile"):
                merged["profile"] = normalize_schedule(values["profile"])
            if "pay" in values:
                merged["pay"] = {**original.get("pay", {}), **values["pay"]}
            pending[row_id] = merged
        self.conditions.update(pending)
        self.include_review.difference_update(row_id for row_id, values in pending.items() if values.get("profile"))
        self.cache.clear()
        self.refresh()

    def _conditions_description(self, row_id):
        if self.mode.get() == "roster" or row_id not in self.conditions:
            return ""
        values = self.conditions[row_id]
        clauses = []
        if values.get("position"):
            clauses.append(f"Должность — {values['position']}")
        if profile := values.get("profile"):
            clauses.append(f"График — {profile['name']}")
        pay = values.get("pay", {})
        if rate := str(pay.get("rate") or "").strip():
            salary = pay.get("pay_mode") == "salary"
            label, unit = ("Оклад", "₽") if salary else ("Ставка", "₽/ч")
            clauses.append(f"{label} — {rate.replace('.', ',')} {unit}")
        if pay.get("norm_from_schedule"):
            clauses.append("Норма по графику")
        elif pay.get("norm_hours"):
            clauses.append(f"Норма — {pay['norm_hours']} ч")
        return " · ".join(clauses) or "Условия оплаты подготовлены к переносу."

    def _suggestion(self, entry):
        return self.plan.get("suggested_changes", {}).get(entry["row_id"], {})

    def _planned(self, entry):
        if entry["status"] == "review":
            return self._suggestion(entry) if entry["row_id"] in self.include_review else {}
        return entry["days"]

    def refresh(self):
        selected = self.table.selection()
        _, row_ids = self.cohorts[self.cohort.current()]
        _, target = self.destinations[self.destination.current()]
        try:
            self.target_sheet = self.app.store.get_sheet(target) if target and target != -1 else None
            self.plan = self._build_plan(row_ids)
        except Exception as error:
            self.plan = None
            self.app.error(error, self.window, "Предпросмотр графиков")
        self.table.delete(*self.table.get_children())
        self.details_by_id.clear()
        self.commit_button.configure(text="Заполнить табель" if self.target_sheet else "Создать табель")
        if not self.plan:
            self.commit_button.state(["disabled"])
            self.summary.set("Предпросмотр недоступен.")
            self.update_selection()
            self.update_bulk_controls()
            return
        existing = self.target_sheet["rows"] if self.target_sheet else ()
        current = {}
        for row in existing:
            current.setdefault(row["person_id"], []).append(row["days"])
        self.pending = []
        self.added_cells = 0
        self.absence_cells = 0
        self.retained_cells = sum(len(row["days"]) for row in existing)
        included = 0
        duplicates = []
        assigned = self._conditions_for_plan()
        for entry in self.plan["rows"]:
            person = entry["employee"]
            slots = current.get(person["person_id"], [])
            if len(slots) > 1:
                duplicates.append(person["name"])
                self.table.insert("", "end", iid=str(entry["row_id"]), values=(person["name"], "Есть две строки назначения", "—", "—", "—"),
                                  tags=("unresolved",))
                continue
            booked = slots.pop() if slots else {}
            planned = self._planned(entry)
            absence = self.absences.get(person["person_id"], {})
            additions = {day: value for day, value in (planned | absence).items() if day not in booked}
            self.added_cells += len(additions)
            self.absence_cells += len(absence.keys() - booked.keys())
            self.details_by_id[entry["row_id"]] = entry, booked
            status = entry["status"]
            caption = entry.get("label") or "График найден"
            if status == "review" and planned:
                included += 1
                status, caption = "included", "Вариант включён · " + caption
            elif status in ("review", "unresolved"):
                if len(booked.keys() | absence.keys()) == self.limit:
                    status, caption = "ready", "Месяц заполнен"
                else:
                    self.pending.append(entry)
                    caption = "Есть вариант · проверьте по дням" if status == "review" else "Нужно выбрать график"
            if entry["row_id"] in assigned:
                caption = f"Назначено · {caption}" if assigned[entry["row_id"]].get("profile") else f"Условия · {caption}"
                if planned:
                    status = "included"
            values = (entry["employee"]["name"], caption, len(additions), len(booked),
                      format_hours(sum(total_minutes(value) for value in additions.values())))
            self.table.insert("", "end", iid=str(entry["row_id"]), values=values, tags=(status,))
        recognized = sum(entry["status"] == "ready" for entry in self.plan["rows"])
        if self.mode.get() == "roster":
            description = f"Состав · {len(self.plan['rows'])} сотрудников"
        else:
            description = f"График найден: {recognized} · Новых отметок: {self.added_cells}"
            if included:
                description += f" · Вариантов принято: {included}"
            if assigned:
                description += f" · Условия назначены: {len(assigned)}"
            if self.pending:
                description += f" · Нужен график: {len(self.pending)}"
        if self.target_sheet:
            description += f" · Сохранится отметок: {self.retained_cells}"
        if self.absence_cells:
            description += f" · Отпуск / больничный: {self.absence_cells}"
        if duplicates:
            description = f"Уточните состав следующего табеля: несколько строк для «{duplicates[0]}»."
        self.summary.set(description)
        can_write = target != -1 and not duplicates and (not target or self.target_sheet is not None)
        self.commit_button.state(["!disabled"] if can_write else ["disabled"])
        self.graphs_check.state(["!disabled"] if self.pending or self.mode.get() == "roster" else ["disabled"])
        candidates = self.table.get_children()
        if candidates:
            chosen = selected[0] if selected and selected[0] in candidates else candidates[0]
            self.table.selection_set(chosen)
            self.table.focus(chosen)
            self.table.see(chosen)
        self.update_selection()
        self.update_bulk_controls()

    def update_selection(self):
        selected = self._selected()
        self.detail_button.state(["!disabled"] if selected else ["disabled"])
        _, target = self.destinations[self.destination.current()]
        if target == -1:
            self.hint.set("Выберите табель назначения.")
        elif selected and (description := self._conditions_description(selected[0]["row_id"]) or selected[0].get("reason")):
            self.hint.set(description)
        elif self.mode.get() == "schedule":
            self.hint.set("Сверьте будущие отметки с фактическими часами перед расчётом оплаты.")
        else:
            self.hint.set("График можно настроить после переноса состава.")

    def open_details(self):
        selected = self._selected()
        if not selected:
            return
        entry, booked = selected
        suggestion = self._suggestion(entry)
        accepted = entry["row_id"] in self.include_review
        reviewing = entry["status"] == "review" and bool(suggestion)
        planned = suggestion if reviewing else self._planned(entry)
        absence = self.absences.get(entry["employee"]["person_id"], {})
        window, body, reveal = dialog(self.window, "График по дням", width=740, height=485)
        ttk.Label(body, text=entry["employee"]["name"], font=(FONT, 13, "bold"), wraplength=680).pack(anchor="w")
        if reviewing:
            caption = "Вариант включён в перенос" if accepted else "Вариант для проверки. Его можно включить после просмотра."
            ttk.Label(body, text=caption, font=(FONT, 10, "bold"), wraplength=680).pack(anchor="w", pady=(4, 0))
        description = self._conditions_description(entry["row_id"]) or entry.get("reason") or entry.get("label") or ""
        if description:
            ttk.Label(body, text=description, style="Muted.TLabel", wraplength=680).pack(anchor="w", pady=(4, 9))
        footer = actions(body)
        if self.mode.get() == "schedule" and entry["row_id"] in self.conditions:
            def remove_assignment():
                self.conditions.pop(entry["row_id"], None)
                self.cache.clear()
                window.destroy()
                self.refresh()

            add_button(footer, "Снять назначение", remove_assignment, compact=True)
        if reviewing:
            def toggle():
                if accepted:
                    self.include_review.discard(entry["row_id"])
                else:
                    self.include_review.add(entry["row_id"])
                window.destroy()
                self.refresh()

            add_button(footer, "Убрать вариант" if accepted else "Включить вариант", toggle, side="right", primary=True)
        add_button(footer, "Закрыть", window.destroy, side="right", primary=not reviewing)
        after = "Вариант" if reviewing and not accepted else "После переноса"
        table = self.app.table(body, (("when", "Дата", 116, False), ("before", "Сейчас", 145, True),
                                      ("after", after, 150, True), ("action", "Действие", 172, True)))
        for day in range(1, self.limit + 1):
            old = booked.get(day)
            new = absence.get(day, planned.get(day))
            when = date(self.year, self.month, day)
            if old is not None:
                caption = "Сохранится"
            elif day in absence:
                caption = "По датам отсутствия"
            elif new is not None:
                caption = "Предлагается" if reviewing and not accepted else "Добавится"
            else:
                caption = "Пусто"
            table.insert("", "end", values=(f"{when:%d.%m.%Y}", day_label(old) or "—", day_label(old or new) or "—", caption))
        reveal(table)

    def commit(self):
        if self.commit_button.instate(["disabled"]):
            return
        _, target = self.destinations[self.destination.current()]
        if self.plan is None or target == -1 or (target and self.target_sheet is None):
            return
        _, row_ids = self.cohorts[self.cohort.current()]
        data = {key: self.source.get(key, "") for key in ("organization", "department", "okpo")}
        data.update(year=self.year, month=self.month)
        changes = dict(self.plan["changes"])
        profiles = dict(self.plan["profiles"])
        suggestions = self.plan.get("suggested_changes", {})
        conditions = self._conditions_for_plan()
        for row_id in self.include_review.intersection(suggestions):
            changes[row_id] = suggestions[row_id]
            if profile := self.plan.get("suggested_profiles", {}).get(row_id):
                profiles[row_id] = profile
        self.commit_button.state(["disabled"])
        try:
            identifier = self.app.store.rollover_sheet(data, self.source["id"], changes, copy_row_ids=row_ids,
                                                       existing_id=target, profiles=profiles, conditions=conditions)
        except Exception as error:
            self.commit_button.state(["!disabled"])
            self.app.error(error, self.window, "Перенос на следующий месяц")
            return
        pending = len(self.pending)
        roster_only = self.mode.get() == "roster"
        open_graphs = self.open_graphs.get() and (pending or roster_only)
        self.window.destroy()
        self.app.load(identifier)
        message = "Состав перенесён" if roster_only else f"Перенос завершён · новых отметок {self.added_cells}"
        if conditions:
            message += f" · условий назначено {len(conditions)}"
        if roster_only and self.absence_cells:
            message += f" · дат отсутствия {self.absence_cells}"
        if pending:
            message += f" · график для {pending} можно задать в «Графики»"
        self.app.status.set(message)
        if open_graphs:
            self.app.open_planner()
