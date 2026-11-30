"""Choose the worksheet and columns of a payroll export."""

import tkinter as tk
from tkinter import ttk

from benefit_history_import import HEADER_KEYS, resolve_benefit_mapping, stable_benefit_mapping
from exchange import _key, column_labels
from importer import clean
from ui import FONT, actions, add_button, dialog


TITLE = "Столбцы выгрузки"
NO_COLUMN = "—"
FIELDS = (
    ("name", "ФИО сотрудника"),
    ("number", "Табельный номер"),
    ("period", "Период в одном столбце"),
    ("year", "Год отдельным столбцом"),
    ("month", "Месяц отдельным столбцом"),
    ("vacation_amount", "Заработок для отпускных"),
    ("excluded_days", "Исключённые дни"),
    ("sick_amount", "Заработок для больничных"),
    ("organization", "Организация"),
)


def _detected_fields(table, header):
    matches = {}
    for index, cell in table.rows.get(header, {}).items():
        key = HEADER_KEYS.get(_key(cell.value))
        if key:
            matches.setdefault(key, []).append(index)
    return {key: candidates[0] for key, candidates in matches.items() if len(candidates) == 1}


def _suggest_header(table):
    def score(row):
        fields = _detected_fields(table, row)
        labels = [clean(cell.value) for cell in table.rows[row].values()]
        words = sum(any(char.isalpha() for char in label) for label in labels)
        return (4 * bool(fields.keys() & {"name", "number"}) +
                3 * bool(fields.keys() & {"period", "year", "month"}) + len(fields), min(words, 16))

    return max(sorted(table.rows)[:80], key=score, default=1)


class BenefitHistoryMappingWindow:
    def __init__(self, app, parent, source, on_submit, mapping=None, profile_name=""):
        self.app = app
        self.source = source
        self.on_submit = on_submit
        self.tables = list(source.tables)
        self.columns = {}
        self.boxes = {}
        self.window, body, reveal = dialog(parent, TITLE, width=890, height=500)
        self.window.minsize(700, 430)

        chosen = self.tables[0]
        header = _suggest_header(chosen)
        initial = {}
        if mapping:
            try:
                chosen, header, initial = resolve_benefit_mapping(source, mapping)
            except ValueError:
                chosen = next((table for table in self.tables if table.title == mapping.get("sheet")), chosen)
                header = _suggest_header(chosen)

        self.header = tk.StringVar(self.window, str(header))
        self.carry_period = tk.BooleanVar(self.window, bool(mapping and mapping.get("carry_period")))
        self.full_months = tk.BooleanVar(self.window, bool(mapping and mapping.get("vacation_full_months")))
        self.remember = tk.BooleanVar(self.window, True)
        self.profile_name = tk.StringVar(self.window, profile_name or "Выгрузка 1С")

        ttk.Label(body, text=TITLE, font=(FONT, 15, "bold")).pack(anchor="w")
        controls = ttk.Frame(body)
        controls.pack(fill="x", pady=(8, 6))
        ttk.Label(controls, text="Лист").pack(side="left", padx=(0, 6))
        self.sheet = ttk.Combobox(controls, state="readonly", values=[table.title for table in self.tables], width=25)
        self.sheet.pack(side="left", padx=(0, 16))
        self.sheet.current(self.tables.index(chosen))
        self.sheet.bind("<<ComboboxSelected>>", self.change_sheet)
        ttk.Label(controls, text="Строка заголовков").pack(side="left", padx=(0, 6))
        ttk.Spinbox(controls, from_=1, to=1048576, textvariable=self.header, width=7).pack(side="left")

        form = ttk.Frame(body)
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)
        form.columnconfigure(3, weight=1)
        for i, (key, label) in enumerate(FIELDS):
            row = i if i < 5 else i - 5
            column = 0 if i < 5 else 2
            ttk.Label(form, text=label).grid(row=row, column=column, sticky="w",
                                            padx=(16 if column else 0, 7), pady=2)
            box = ttk.Combobox(form, state="readonly", width=18)
            box.grid(row=row, column=column + 1, sticky="ew", pady=2)
            box.bind("<<ComboboxSelected>>", self.update_options)
            self.boxes[key] = box

        options = ttk.Frame(body)
        options.pack(fill="x", pady=(5, 2))
        ttk.Checkbutton(options, text="Подставлять период из предыдущей строки группы",
                        variable=self.carry_period).pack(side="left")
        self.full_months_check = ttk.Checkbutton(options, text="В файле только полностью отработанные месяцы",
                                                 variable=self.full_months)
        self.full_months_check.pack(side="left", padx=(12, 0))
        ttk.Label(body, text="Выберите источники сумм, пригодных для каждого расчёта. "
                  "Для отпускных нужны исключённые дни либо подтверждение полных месяцев.",
                  style="Muted.TLabel", wraplength=835).pack(anchor="w", pady=(2, 6))

        footer = actions(body)
        add_button(footer, "Назад", self.window.destroy, compact=True)
        add_button(footer, "К предпросмотру", self.submit, side="right", primary=True)
        keep = ttk.Frame(body)
        keep.pack(side="bottom", fill="x", pady=(7, 0))
        ttk.Checkbutton(keep, text="Запомнить схему", variable=self.remember,
                        command=self.update_options).pack(side="left", padx=(0, 8))
        self.profile_entry = ttk.Entry(keep, textvariable=self.profile_name, width=32)
        self.profile_entry.pack(side="left")

        sample_frame = ttk.Frame(body)
        sample_frame.pack(fill="both", expand=True)
        self.sample = ttk.Treeview(sample_frame, show="headings", selectmode="none", height=4)
        scrollbar = ttk.Scrollbar(sample_frame, orient="horizontal", command=self.sample.xview)
        self.sample.configure(xscrollcommand=scrollbar.set)
        scrollbar.pack(side="bottom", fill="x")
        self.sample.pack(fill="both", expand=True)
        self.header.trace_add("write", self.update_columns)
        self.update_columns(initial=initial or _detected_fields(chosen, header))
        reveal(self.sheet)

    @property
    def table(self):
        return self.tables[max(0, self.sheet.current())]

    def change_sheet(self, _event=None):
        header = _suggest_header(self.table)
        if self.header.get() == str(header):
            self.update_columns()
        else:
            self.header.set(str(header))

    def update_columns(self, *_args, initial=None):
        try:
            header = int(self.header.get())
            if header < 1:
                raise ValueError
        except ValueError:
            header = 0
        self.columns = column_labels(self.table, header) if header else {}
        labels = (NO_COLUMN, *self.columns.values())
        indices = {column: i for i, column in enumerate(self.columns, start=1)}
        selected = _detected_fields(self.table, header) if initial is None else initial
        for key, box in self.boxes.items():
            box.configure(values=labels)
            box.current(indices.get(selected.get(key), 0))
        self.update_options()
        self.render_sample(header)

    def selected_columns(self):
        indices = {label: number for number, label in self.columns.items()}
        return {key: indices[box.get()] for key, box in self.boxes.items() if box.get() in indices}

    def update_options(self, _event=None):
        fields = self.selected_columns()
        full_months_enabled = "vacation_amount" in fields and "excluded_days" not in fields
        self.full_months_check.state(["!disabled"] if full_months_enabled else ["disabled"])
        if not full_months_enabled:
            self.full_months.set(False)
        self.profile_entry.state(["!disabled"] if self.remember.get() else ["disabled"])

    def render_sample(self, header):
        self.sample.delete(*self.sample.get_children())
        columns = tuple(self.columns)
        names = ("row", *(f"column_{key}" for key in columns))
        self.sample.configure(columns=names)
        self.sample.heading("row", text="Строка")
        self.sample.column("row", width=60, stretch=False)
        for number, name in zip(columns, names[1:], strict=True):
            label = self.columns[number]
            self.sample.heading(name, text=label)
            self.sample.column(name, width=min(220, max(104, len(label) * 7 + 8)), stretch=False)
        for row in [number for number in sorted(self.table.rows) if number > header][:6]:
            self.sample.insert("", "end", values=(row, *(clean(self.table.value(row, number)) for number in columns)))

    def submit(self):
        try:
            header = int(self.header.get())
        except ValueError:
            self.app.error(ValueError("Укажите номер строки заголовков."), self.window, TITLE)
            return
        options = {"carry_period": self.carry_period.get(), "vacation_full_months": self.full_months.get()}
        fields = self.selected_columns()
        remember = self.remember.get()
        name = self.profile_name.get().strip() if remember else None
        try:
            if remember and not name:
                raise ValueError("Введите название схемы.")
            if remember:
                mapping = stable_benefit_mapping(self.table, header, fields, **options)
            else:
                mapping = dict(sheet=self.table.title, header_row=header, columns=fields, **options)
            resolve_benefit_mapping(self.source, mapping)
            self.on_submit(mapping, name)
        except (ValueError, OSError) as error:
            self.app.error(error, self.window, TITLE)
            return
        self.window.destroy()
