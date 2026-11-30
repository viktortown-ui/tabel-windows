"""Schedule templates and the preview for filling a monthly timesheet."""

from datetime import date, datetime
import json
import tkinter as tk
from tkinter import messagebox, ttk
from uuid import uuid4

from domain import day_label, format_hours, month_days, total_minutes
from schedules import load_schedules, plan_schedule, save_schedules


WEEK = ("Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье")
KINDS = {"weekly": "По дням недели", "cycle": "Повторяющийся цикл"}
ANCHORS_KEY = "schedule_person_anchors"


def open_planner(app):
    """Choose a schedule before choosing whose calendar to fill."""
    ScheduleCatalog(app).show()


def _date_value(text):
    text = text.strip()
    try:
        if "." in text:
            return datetime.strptime(text, "%d.%m.%Y").date()
        return date.fromisoformat(text)
    except ValueError:
        raise ValueError("Введите дату начала цикла, например 01.02.2026.") from None


def _display_date(value):
    return f"{_date_value(value):%d.%m.%Y}" if value else ""


def _fill_table(table, rows):
    table.delete(*table.get_children())
    for iid, values in rows:
        table.insert("", "end", iid=iid, values=values)


class ScheduleCatalog:
    def __init__(self, app):
        from ui import actions, add_button, dialog

        self.app = app
        self.schedules = load_schedules(app.store)
        self.window, body, self.reveal = dialog(app.root, "Шаблоны графиков", width=770, height=465)
        ttk.Label(body, text="Выберите график работы", font=("Segoe UI", 15, "bold")).pack(anchor="w")
        ttk.Label(body, text="Дальше выберите сотрудника и посмотрите, какие дни заполнятся.",
                  style="Muted.TLabel", wraplength=700).pack(anchor="w", pady=(4, 10))
        footer = actions(body)
        self.apply_button = add_button(footer, "Применить к сотруднику…", self.apply, side="right", primary=True)
        add_button(footer, "Закрыть", self.window.destroy, side="right")
        tools = ttk.Frame(body)
        tools.pack(fill="x", pady=(0, 8))
        add_button(tools, "Свой шаблон…", lambda: self.edit_template("new"), primary=True)
        self.edit_button = add_button(tools, "Изменить", lambda: self.edit_template("edit"))
        self.copy_button = add_button(tools, "Копировать", lambda: self.edit_template("copy"))
        self.delete_button = add_button(tools, "Удалить…", self.delete_template)
        self.explainer = tk.StringVar(self.window)
        ttk.Label(body, textvariable=self.explainer, style="Muted.TLabel", wraplength=700).pack(side="bottom", fill="x", pady=(8, 0))
        self.table = app.table(body, (("name", "Шаблон", 290, True), ("kind", "Тип", 130, False),
                                      ("pattern", "Последовательность смен", 290, True)))
        self.table.bind("<<TreeviewSelect>>", self.explain)
        self.table.bind("<Double-1>", lambda event: self.apply() if self.table.identify_row(event.y) else None)
        self.table.bind("<Return>", lambda _event: self.apply())
        self.refresh()

    def show(self):
        self.reveal(self.table)

    def current(self):
        selection = self.table.selection()
        return next((item for item in self.schedules if selection and item["id"] == selection[0]), None)

    @staticmethod
    def pattern(template):
        return " · ".join(day_label(step) or "—" for step in template["steps"])

    def refresh(self, selected=None):
        _fill_table(self.table, ((item["id"], (item["name"], "По неделе" if item["kind"] == "weekly"
                    else f"Цикл {len(item['steps'])} дней", self.pattern(item))) for item in self.schedules))
        if self.schedules:
            first = selected if selected and self.table.exists(selected) else self.schedules[0]["id"]
            self.table.selection_set(first)
            self.table.see(first)
        self.explain()

    def explain(self, _event=None):
        template = self.current()
        for button in (self.apply_button, self.edit_button, self.copy_button, self.delete_button):
            allowed = bool(template) and (button != self.apply_button or bool(self.app.sheet and self.app.sheet["rows"]))
            button.state(["!disabled"] if allowed else ["disabled"])
        if template:
            text = f"{self.pattern(template)}. В — выходной. Числа — часы смены."
            if not self.app.sheet or not self.app.sheet["rows"]:
                text += " Для применения откройте табель с сотрудниками."
        else:
            text = "Создайте свой шаблон с помощью кнопки сверху."
        self.explainer.set(text)

    def apply(self):
        template = self.current()
        if template and self.app.sheet and self.app.sheet["rows"]:
            Planner(self.app, template, parent=self.window).show()

    def edit_template(self, mode):
        template = self.current()
        if mode == "new":
            draft = {"id": uuid4().hex, "name": "", "kind": "weekly", "anchor": "", "steps": [{} for _ in WEEK]}
        elif template is not None:
            draft = {**template, "steps": list(template["steps"])}
            if mode == "copy":
                draft["id"] = uuid4().hex
                original = template["name"]
                existing = {item["name"].casefold() for item in self.schedules}
                number = 1
                while True:
                    suffix = " — копия" + (f" {number}" if number > 1 else "")
                    draft["name"] = original[:64 - len(suffix)] + suffix
                    if draft["name"].casefold() not in existing:
                        break
                    number += 1
        else:
            return
        TemplateEditor(self, draft).show()

    def save_template(self, template):
        templates = list(self.schedules)
        index = next((i for i, item in enumerate(templates) if item["id"] == template["id"]), len(templates))
        templates[index:index + 1] = [template]
        self.schedules = save_schedules(self.app.store, templates)
        self.refresh(template["id"])

    def delete_template(self):
        template = self.current()
        if not template or not messagebox.askyesno("Удалить шаблон",
                f"Удалить шаблон «{template['name']}» из списка?", parent=self.window):
            return
        try:
            self.schedules = save_schedules(self.app.store, [item for item in self.schedules if item["id"] != template["id"]])
            self.refresh()
        except ValueError as error:
            self.app.error(error, self.window, "Графики работы")


class Planner:
    def __init__(self, app, template, parent=None):
        from ui import actions, add_button, dialog, period_text

        self.app = app
        self.sheet = app.sheet
        self.template = template
        self.saved_anchors = json.loads(app.store.get_preference(ANCHORS_KEY, "{}"))
        self.anchor_drafts = {}
        self.preview = None
        self.rows = {r["id"]: r for r in self.sheet["rows"]} if self.sheet else {}
        self.limit = month_days(self.sheet["year"], self.sheet["month"]) if self.sheet else 1
        self.first_date = date(self.sheet["year"], self.sheet["month"], 1) if self.sheet else date.today()
        height = min(645, max(495, app.root.winfo_screenheight() - 77))
        self.window, body, self.reveal = dialog(parent or app.root, "Применить график", width=928, height=height)
        self.window.minsize(885, min(505, height))
        self.start = tk.StringVar(self.window, "1")
        self.end = tk.StringVar(self.window, str(self.limit))
        self.overwrite = tk.BooleanVar(self.window, False)
        self.remember = tk.BooleanVar(self.window, True)
        self.anchor_text = tk.StringVar(self.window)
        self.common_anchor = tk.StringVar(self.window)
        self.selected_count = tk.StringVar(self.window)
        self.schedule_help = tk.StringVar(self.window)
        self.preview_text = tk.StringVar(self.window)
        self.preview_days = {}
        footer = actions(body)

        top = ttk.Frame(body)
        top.pack(fill="x")
        ttk.Label(top, text=template["name"], font=("Segoe UI", 14, "bold")).pack(side="left", padx=(0, 8))
        ttk.Checkbutton(top, text="Запомнить для следующих месяцев", variable=self.remember).pack(side="right")
        ttk.Label(body, textvariable=self.schedule_help, wraplength=865, style="Muted.TLabel").pack(
            anchor="w", pady=(5, 11))

        range_bar = ttk.Frame(body)
        self.range_bar = range_bar
        range_bar.pack(fill="x")
        ttk.Label(range_bar, text=period_text(self.sheet) if self.sheet else "Табель не выбран").pack(side="left", padx=(0, 14))
        for label, variable in (("С числа", self.start), ("По число", self.end)):
            ttk.Label(range_bar, text=label).pack(side="left", padx=(0, 6))
            ttk.Spinbox(range_bar, from_=1, to=self.limit, textvariable=variable, width=4).pack(side="left", padx=(0, 14))
        ttk.Checkbutton(range_bar, text="Заменять существующие отметки", variable=self.overwrite).pack(side="left")

        self.common_anchor_bar = ttk.Frame(body)
        ttk.Label(self.common_anchor_bar, text="Общее начало цикла").pack(side="left", padx=(0, 6))
        ttk.Entry(self.common_anchor_bar, textvariable=self.common_anchor, width=12).pack(side="left", padx=(0, 7))
        add_button(self.common_anchor_bar, "Первое число месяца",
                   lambda: self.common_anchor.set(f"{self.first_date:%d.%m.%Y}"))

        content = ttk.Frame(body)
        content.pack(fill="both", expand=True, pady=(12, 0))
        content.columnconfigure(0, weight=4, uniform="planner")
        content.columnconfigure(1, weight=6, uniform="planner")
        content.rowconfigure(0, weight=1)
        roster_box = ttk.Frame(content)
        roster_box.grid(row=0, column=0, padx=(0, 12), sticky="nsew")
        right = ttk.Frame(content)
        right.grid(row=0, column=1, sticky="nsew")

        staff_bar = ttk.Frame(roster_box)
        staff_bar.pack(fill="x", pady=(0, 6))
        ttk.Label(staff_bar, textvariable=self.selected_count).pack(side="left")
        add_button(staff_bar, "Снять выбор", lambda: self.roster.selection_remove(self.roster.selection()), side="right")
        add_button(staff_bar, "Все", lambda: self.roster.selection_set(self.roster.get_children()), side="right")
        anchors = ttk.Frame(roster_box)
        self.anchors = anchors
        ttk.Label(anchors, text="Начало цикла для выбранных", style="Muted.TLabel").pack(anchor="w")
        anchor_controls = ttk.Frame(anchors)
        anchor_controls.pack(fill="x", pady=(4, 0))
        ttk.Entry(anchor_controls, textvariable=self.anchor_text, width=12).pack(side="left", padx=(0, 6))
        add_button(anchor_controls, "Задать", lambda: self.assign_anchor())
        add_button(anchor_controls, "Как в шаблоне", lambda: self.assign_anchor(reset=True))
        self.roster = app.table(roster_box, (("who", "Сотрудник", 235, True), ("anchor", "Старт цикла", 100, False)))
        self.roster.configure(selectmode="extended")
        self.roster.bind("<<TreeviewSelect>>", lambda _event: self.roster_selected())
        _fill_table(self.roster, ((str(rid), (row["name"], "")) for rid, row in self.rows.items()))

        ttk.Label(right, textvariable=self.preview_text, wraplength=520).pack(anchor="w", pady=(0, 8))
        preview_tabs = ttk.Notebook(right)
        preview_tabs.pack(fill="both", expand=True)
        totals = ttk.Frame(preview_tabs, padding=4)
        details = ttk.Frame(preview_tabs, padding=4)
        preview_tabs.add(totals, text="По сотрудникам")
        preview_tabs.add(details, text="Подробно по дням")
        self.totals = app.table(totals, (("name", "Сотрудник", 157, True), ("new", "Новые", 53, False),
                                         ("replace", "Замены", 62, False), ("skip", "Пропуск", 66, False),
                                         ("before", "Было, ч", 69, False), ("after", "Будет, ч", 70, False)))
        self.details = app.table(details, (("when", "Дата", 82, False), ("name", "Сотрудник", 160, True),
                                           ("before", "Было", 90, True), ("after", "Будет", 90, True),
                                           ("action", "Действие", 76, False)))
        self.details.bind("<Double-1>", self.detail_clicked)
        self.details.bind("<Return>", self.detail_clicked)

        self.apply_button = add_button(footer, "Заполнить табель", self.apply, side="right", primary=True)
        self.preview_button = add_button(footer, "Предпросмотр", self.make_preview, side="right")
        add_button(footer, "Закрыть", self.window.destroy, side="right")
        selection = self.initial_selection()
        self.roster.selection_set(selection)
        if selection:
            self.roster.see(selection[0])
        for var in (self.start, self.end, self.overwrite, self.common_anchor, self.remember):
            var.trace_add("write", lambda *_: self.invalidate())
        self.template_selected()

    def initial_selection(self):
        selected = {self.app.grid.rows[r]["record"]["id"] for r, _ in self.app.grid.selected_cells()}
        record = self.app.grid.staff_selected()
        if not selected and record:
            selected.add(record["record"]["id"])
        return [str(rid) for rid in self.rows if rid in selected]

    def show(self):
        self.reveal(self.roster)

    def current(self):
        return self.template

    def template_selected(self):
        template = self.current()
        if template and template["kind"] == "cycle":
            anchor = _display_date(template.get("anchor"))
            cycle_text = f"Дней в цикле — {len(template['steps'])}."
            if anchor:
                self.schedule_help.set(f"{cycle_text} Первый шаг — {anchor}. Цикл повторяется до и после этой даты.")
                self.common_anchor_bar.pack_forget()
                self.common_anchor.set("")
            else:
                self.schedule_help.set(f"{cycle_text} Укажите дату первого шага. Цикл повторяется до и после этой даты.")
                self.common_anchor_bar.pack(fill="x", pady=(7, 0), after=self.range_bar)
                self.common_anchor.set(_display_date(self.saved_anchors.get(template["id"], {}).get("common")))
            self.anchors.pack(fill="x", side="bottom", pady=(8, 0), before=self.roster.master)
            self.roster.column("anchor", width=100, minwidth=80)
            self.roster.configure(displaycolumns=("who", "anchor"))
        else:
            self.schedule_help.set("Шаги идут с понедельника по воскресенье." if template else "Создайте первый шаблон графика.")
            self.common_anchor_bar.pack_forget()
            self.anchors.pack_forget()
            self.roster.configure(displaycolumns=("who",))
        self.anchor_text.set("")
        self.update_anchor_column()
        self.roster_selected()

    def anchor_map(self, template):
        schedule_id = template["id"]
        if schedule_id not in self.anchor_drafts:
            self.anchor_drafts[schedule_id] = dict(self.saved_anchors.get(schedule_id, {}).get("people", {}))
        return self.anchor_drafts[schedule_id]

    def update_anchor_column(self):
        template = self.current()
        anchors = self.anchor_map(template) if template and template["kind"] == "cycle" else {}
        for row in self.rows.values():
            own_anchor = anchors.get(str(row["person_id"]))
            self.roster.set(str(row["id"]), "anchor", _display_date(own_anchor))

    def selected_rows(self):
        return [int(rid) for rid in self.roster.selection()]

    def roster_selected(self):
        count = len(self.roster.selection())
        self.selected_count.set(f"Выбрано {count} из {len(self.rows)}")
        template = self.current()
        if template and template["kind"] == "cycle":
            draft = self.anchor_map(template)
            assigned = {draft.get(str(self.rows[rid]["person_id"]), "") for rid in self.selected_rows()}
            self.anchor_text.set(_display_date(next(iter(assigned))) if len(assigned) == 1 else "")
        self.invalidate()

    def assign_anchor(self, reset=False):
        selected = self.selected_rows()
        if not selected:
            self.app.error("Выберите хотя бы одного сотрудника.", self.window, "Графики работы")
            return
        try:
            when = "" if reset else _date_value(self.anchor_text.get()).isoformat()
        except ValueError as error:
            self.app.error(error, self.window, "Графики работы")
            return
        draft = self.anchor_map(self.current())
        for rid in selected:
            person_id = str(self.rows[rid]["person_id"])
            if when:
                draft[person_id] = when
            else:
                draft.pop(person_id, None)
        self.update_anchor_column()
        self.roster_selected()

    def persist_anchors(self, template, selected, common):
        if template["kind"] != "cycle":
            return
        key = template["id"]
        profile = self.saved_anchors.get(key, {})
        anchors = dict(profile.get("people", {}))
        draft = self.anchor_map(template)
        for rid in selected:
            person = str(self.rows[rid]["person_id"])
            if person in draft:
                anchors[person] = draft[person]
            else:
                anchors.pop(person, None)
        self.saved_anchors[key] = {"people": anchors, "common": common if not template["anchor"] else profile.get("common", "")}
        self.app.store.set_preference(ANCHORS_KEY, json.dumps(self.saved_anchors, ensure_ascii=False))

    def invalidate(self):
        self.preview = None
        self.apply_button.state(["disabled"])
        ready = bool(self.current() and self.selected_rows())
        self.preview_button.state(["!disabled"] if ready else ["disabled"])
        self.preview_text.set("Нажмите «Предпросмотр», чтобы увидеть дни и часы." if ready else "Выберите сотрудника слева.")
        self.preview_days.clear()
        _fill_table(self.totals, ())
        _fill_table(self.details, ())

    def make_preview(self):
        template = self.current()
        selected = self.selected_rows()
        if not template or not selected:
            return
        try:
            start, end = int(self.start.get()), int(self.end.get())
        except ValueError:
            self.app.error("Введите первое и последнее число диапазона.", self.window, "Предпросмотр графика")
            return
        if template["kind"] == "cycle":
            raw_anchor = self.common_anchor.get().strip() if not template["anchor"] else ""
            try:
                common = _date_value(raw_anchor).isoformat() if raw_anchor else ""
            except ValueError as error:
                self.app.error(error, self.window, "Предпросмотр графика")
                return
            draft = self.anchor_map(template)
        else:
            common, draft = "", {}
        anchors = {rid: draft[str(self.rows[rid]["person_id"])] for rid in selected
                   if str(self.rows[rid]["person_id"]) in draft}
        try:
            plan_template = {**template, "anchor": common or template["anchor"]}
            year, month = self.sheet["year"], self.sheet["month"]
            absences = self.app.store.scheduled_absences(self.sheet["id"], year, month)
            protected = {rid: set(absences.get(self.rows[rid]["person_id"], {})) for rid in selected}
            result = plan_schedule(self.sheet, plan_template, selected, start, end,
                                   overwrite=self.overwrite.get(), anchors=anchors, protected=protected,
                                   holidays=self.app.store.calendar_for(year, month))
        except ValueError as error:
            self.app.error(error, self.window, "Предпросмотр графика")
            return
        profiles = {rid: {**plan_template, "anchor": anchors.get(rid, plan_template["anchor"])}
                    for rid in selected} if self.remember.get() else {}
        self.preview = (template, selected, common, result, profiles)
        self.render_preview(result, start, end)

    def render_preview(self, result, start, end):
        summary = []
        details = []
        self.preview_days.clear()
        all_before = all_after = 0
        changes = result["changes"]
        for stats in result["rows"]:
            rid = stats["id"]
            row = self.rows[rid]
            old = row["days"]
            new = changes.get(rid, {})
            before = sum(total_minutes(old.get(day, {})) for day in range(start, end + 1))
            after = sum(total_minutes(new.get(day, old.get(day, {}))) for day in range(start, end + 1))
            all_before += before
            all_after += after
            summary.append((str(rid), (row["name"], stats["added"], stats["replaced"], stats["skipped"],
                                       format_hours(before), format_hours(after))))
            for day, value in sorted(new.items()):
                key = f"{rid}-{day}"
                old_day = old.get(day, {})
                when = self.first_date.replace(day=day)
                change = "Замена" if old_day else "Новая"
                details.append((key, (f"{when:%d.%m.%Y}", row["name"], day_label(old_day) or "—", day_label(value) or "—", change)))
                self.preview_days[key] = (when, row["name"], old_day, value)
        _fill_table(self.totals, summary)
        _fill_table(self.details, details)
        keep = bool(self.preview[-1])
        self.apply_button.state(["!disabled"] if details or keep else ["disabled"])
        self.apply_button.configure(text="Заполнить табель" if details else "Запомнить график")
        if details:
            self.preview_text.set(f"Изменится {len(details)} отметок, из них замен — {result['replaced']}. "
                                  f"Часы за выбранные дни {format_hours(all_before)} → {format_hours(all_after)}.")
        else:
            self.preview_text.set("Изменений в текущем табеле нет. Можно запомнить график для следующих месяцев."
                                  if keep else "Изменений по выбранному графику нет.")

    def detail_clicked(self, _event):
        selected = self.details.selection()
        if not selected or selected[0] not in self.preview_days:
            return
        when, name, old, new = self.preview_days[selected[0]]
        text = f"{name}\n{when:%d.%m.%Y}\n\nБыло — {self.app.describe_day(old)}\nБудет — {self.app.describe_day(new)}"
        messagebox.showinfo("Изменение отметки", text, parent=self.window)

    def apply(self):
        if not self.preview or self.app.sheet["id"] != self.sheet["id"]:
            self.invalidate()
            return
        template, selected, common, result, profiles = self.preview
        replaced = result["replaced"]
        if replaced and not messagebox.askyesno("Заменить отметки",
                f"Будет заменено отметок — {replaced}. Применить просмотренные изменения?", parent=self.window):
            return
        try:
            self.app.apply_changes(result["changes"], profiles=profiles)
        except Exception as error:
            self.app.error(error, self.window, "Заполнение по графику")
            return
        try:
            self.persist_anchors(template, selected, common)
        except Exception as error:
            self.app.error(f"Отметки записаны. Не удалось сохранить индивидуальные даты цикла.\n{error}", self.window)
        parent = self.window.master
        self.window.destroy()
        if parent != self.app.root:
            parent.destroy()
        self.app.grid.canvas.focus_set()


class TemplateEditor:
    def __init__(self, planner, template):
        from ui import actions, add_button, dialog, form_field

        self.planner = planner
        self.app = planner.app
        self.template_id = template["id"]
        self.steps = list(template["steps"]) + [{} for _ in range(31 - len(template["steps"]))]
        self.dirty = False
        height = min(575, max(480, self.app.root.winfo_screenheight() - 77))
        self.window, body, self.reveal = dialog(planner.window, "Шаблон графика", width=700, height=height)
        self.window.minsize(700, min(490, height))
        self.name = tk.StringVar(self.window, template["name"])
        self.mode = tk.StringVar(self.window, KINDS[template["kind"]])
        self.count = tk.StringVar(self.window, str(len(template["steps"])))
        self.anchor = tk.StringVar(self.window, _display_date(template.get("anchor")))
        self.hint = tk.StringVar(self.window)
        footer = actions(body)

        form = ttk.Frame(body)
        form.pack(fill="x")
        self.focus = form_field(form, 0, "Название", self.name)
        ttk.Label(form, text="Вид графика").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Combobox(form, textvariable=self.mode, values=list(KINDS.values()), state="readonly").grid(
            row=1, column=1, sticky="ew", pady=4)
        self.cycle = ttk.Frame(form)
        self.cycle.grid(row=2, column=0, columnspan=2, sticky="ew", pady=4)
        ttk.Label(self.cycle, text="Дней в цикле").pack(side="left", padx=(0, 6))
        ttk.Spinbox(self.cycle, from_=1, to=31, textvariable=self.count, width=4).pack(side="left", padx=(0, 12))
        ttk.Label(self.cycle, text="Дата первого шага").pack(side="left", padx=(0, 6))
        ttk.Entry(self.cycle, textvariable=self.anchor, width=12).pack(side="left")
        ttk.Label(body, textvariable=self.hint, style="Muted.TLabel", wraplength=630).pack(anchor="w", pady=(6, 8))

        bar = ttk.Frame(body)
        bar.pack(fill="x", pady=(0, 6))
        add_button(bar, "Изменить отметку…", self.edit_step)
        add_button(bar, "Явка 8 ч", lambda: self.set_step({"regular": 480}))
        add_button(bar, "Выходной", lambda: self.set_step({"code": "В"}))
        add_button(bar, "Пропуск", lambda: self.set_step({}))

        self.tree = self.app.table(body, (("step", "День или шаг", 130, False), ("mark", "Отметка", 107, False),
                                         ("details", "Часы, код и примечание", 290, True)))
        self.tree.configure(selectmode="extended")
        self.tree.bind("<Double-1>", lambda _event: self.edit_step())
        self.tree.bind("<Return>", lambda _event: self.edit_step())

        add_button(footer, "Сохранить шаблон", self.save, side="right", primary=True)
        add_button(footer, "Отмена", self.close, side="right")
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind("<Escape>", lambda _event: self.close())
        for var in (self.name, self.mode, self.count, self.anchor):
            var.trace_add("write", lambda *_: self.changed())
        self.refresh_steps()
        self.tree.selection_set("0")

    def show(self):
        self.reveal(self.focus)

    def kind(self):
        return next(key for key in KINDS if KINDS[key] == self.mode.get())

    def count_value(self):
        if self.kind() == "weekly":
            return len(WEEK)
        try:
            count = int(self.count.get())
        except ValueError:
            return 0
        return count if 1 <= count <= 31 else 0

    def changed(self):
        self.dirty = True
        self.refresh_steps()

    def refresh_steps(self):
        selected = self.tree.selection()
        weekly = self.kind() == "weekly"
        if weekly:
            self.cycle.grid_remove()
        else:
            self.cycle.grid()
        if not self.count_value():
            self.hint.set("Укажите длину цикла от 1 до 31 дня.")
        elif weekly:
            self.hint.set("Выберите один или несколько дней. Пустой шаг пропускает ячейку табеля.")
        else:
            self.hint.set("Цикл продолжается через границы месяцев. Дату первого шага можно указать при заполнении табеля.")
        rows = []
        for index, step in enumerate(self.steps[:self.count_value()]):
            mark = step.get("code", "")
            label = WEEK[index] if weekly else f"Шаг {index + 1}"
            rows.append((str(index), (label, mark or ("Явка" if total_minutes(step) else "—"),
                                     self.app.describe_day(step) if any(step.values()) else "Пропуск")))
        _fill_table(self.tree, rows)
        self.tree.selection_set([key for key in selected if self.tree.exists(key)])

    def selected(self):
        selected = [int(step) for step in self.tree.selection()]
        if not selected:
            self.app.error("Выберите дни или шаги в списке.", self.window, "Шаблон графика")
        return selected

    def set_step(self, value):
        selected = self.selected()
        for index in selected:
            self.steps[index] = dict(value)
        if selected:
            self.changed()

    def edit_step(self):
        from ui import actions, add_button, dialog

        selected = self.selected()
        if not selected:
            return
        title = "Отметка шаблона" if len(selected) == 1 else f"Отметка для выбранных шагов ({len(selected)})"
        window, body, reveal = dialog(self.window, title)
        panel = ttk.Frame(body)
        panel.pack(fill="x")
        read, focus = self.app.day_fields(panel, self.steps[selected[0]])

        def save():
            try:
                value = read()
            except ValueError as error:
                self.app.error(error, window, title)
                return
            self.set_step(value if any(value.values()) else {})
            window.destroy()

        footer = actions(body)
        add_button(footer, "Готово", save, side="right", primary=True)
        add_button(footer, "Отмена", window.destroy, side="right")
        reveal(focus)

    def save(self):
        try:
            count = self.count_value()
            if not count:
                raise ValueError("Укажите длину цикла от 1 до 31 дня.")
            anchor_text = self.anchor.get().strip()
            anchor = _date_value(anchor_text).isoformat() if self.kind() == "cycle" and anchor_text else ""
            name = self.name.get().strip()
            if not name:
                raise ValueError("Введите название шаблона.")
            if any(item["id"] != self.template_id and item["name"].casefold() == name.casefold()
                   for item in self.planner.schedules):
                raise ValueError("Шаблон с таким названием уже есть.")
            if not any(any(step.values()) for step in self.steps[:count]):
                raise ValueError("Добавьте часы или код отметки хотя бы для одного дня.")
            self.planner.save_template({"id": self.template_id, "name": name, "kind": self.kind(),
                                        "anchor": anchor, "steps": self.steps[:count]})
        except Exception as error:
            self.app.error(error, self.window, "Шаблон графика")
            return
        self.window.destroy()

    def close(self):
        if not self.dirty or messagebox.askyesno("Закрыть шаблон",
                "Закрыть редактор без сохранения изменений?", parent=self.window):
            self.window.destroy()
