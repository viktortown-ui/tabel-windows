"""File import and export windows for the desktop application."""

from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from domain import day_label, format_hours
from exchange import (ENTRY_FIELDS, FIELDS, calendar_period_hint, column_labels, convert_table,
                      detect_mapping, export_csv, export_template, export_xlsx, guess_header, load_exchange, preview_totals)
from importer import _address, clean


LAYOUTS = {"По датам": "daily", "По дням месяца": "calendar"}
UNITS = {"Часы · 8,25 или 8:15": "hours", "Длительность Excel · 0,5 = 12 ч": "excel-time", "Целые минуты · 480 = 8 ч": "minutes"}
FILE_FILTER = (("Excel и текстовые таблицы", "*.xlsx *.xlsm *.csv *.tsv"), ("Все файлы", "*.*"))


def open_exchange(app):
    ExchangeWindow(app).show()


def _dialog_size(root, width, height):
    return min(width, max(580, root.winfo_screenwidth() - 34)), min(height, max(355, root.winfo_screenheight() - 80))


def _scroll_form(parent):
    from ui import BG

    tab = ttk.Frame(parent)
    view = tk.Canvas(tab, borderwidth=0, highlightthickness=0, background=BG)
    scrollbar = ttk.Scrollbar(tab, orient="vertical", command=view.yview)
    view.configure(yscrollcommand=scrollbar.set)
    scrollbar.pack(side="right", fill="y")
    view.pack(side="left", fill="both", expand=True)
    form = ttk.Frame(view, padding=(11, 8))
    item = view.create_window(0, 0, anchor="nw", window=form)
    view.bind("<Configure>", lambda event: view.itemconfigure(item, width=event.width))
    form.bind("<Configure>", lambda _event: view.configure(scrollregion=view.bbox("all")))
    view.bind("<MouseWheel>", lambda event: view.yview_scroll(-event.delta // 120, "units"))
    return tab, form


class ExchangeWindow:
    def __init__(self, app):
        from ui import dialog

        self.app = app
        self.source = None
        self.queue = {}
        self.columns = {}
        width, height = _dialog_size(app.root, 960, 705)
        self.compact = height < 610
        self.window, body, self.reveal = dialog(app.root, "Обмен файлами", width=width, height=height)
        self.window.minsize(min(900, width), min(500, height))
        self.filename = tk.StringVar(self.window, "Файл не выбран")
        self.automatic = tk.BooleanVar(self.window, True)
        self.layout = tk.StringVar(self.window, next(iter(LAYOUTS)))
        self.unit = tk.StringVar(self.window, next(iter(UNITS)))
        self.header = tk.StringVar(self.window, "1")
        self.year = tk.StringVar(self.window)
        self.month = tk.StringVar(self.window)
        self.organization = tk.StringVar(self.window)
        self.department = tk.StringVar(self.window)
        self.include_rate = tk.BooleanVar(self.window, False)
        self.include_auto = tk.BooleanVar(self.window, False)
        self.export_scope = tk.BooleanVar(self.window, False)
        self.import_status = tk.StringVar(self.window)
        self.export_status = tk.StringVar(self.window)
        self.selected_columns = {key: tk.StringVar(self.window) for key in FIELDS}

        tabs = ttk.Notebook(body)
        tabs.pack(fill="both", expand=True)
        imp = ttk.Frame(tabs, padding=14)
        exp = ttk.Frame(tabs, padding=18)
        tabs.add(imp, text="Импорт")
        tabs.add(exp, text="Экспорт")
        self.build_import(imp)
        self.build_export(exp)
        self.header.trace_add("write", lambda *_: self.update_columns())
        self.update_mode()

    def build_import(self, parent):
        from ui import add_button

        footer = ttk.Frame(parent)
        footer.pack(fill="x", side="bottom", pady=(9, 0))
        self.preview_button = add_button(footer, "Предпросмотр импорта", self.preview, primary=True, side="right")
        add_button(footer, "Закрыть", self.window.destroy, side="right")
        self.queue_button = add_button(footer, "Добавить лист в подборку", self.enqueue)
        self.clear_button = add_button(footer, "Очистить подборку", self.clear_queue)
        self.queue_status = ttk.Label(parent, textvariable=self.import_status, style="Muted.TLabel", wraplength=800)

        source = ttk.Frame(parent)
        self.top_source = source
        source.pack(fill="x")
        self.open_button = add_button(source, "Открыть файл…", self.choose_file)
        add_button(source, "Сохранить шаблон XLSX…", self.save_template, side="right")
        ttk.Label(source, textvariable=self.filename, wraplength=450).pack(side="left", padx=(5, 0))
        self.format_tip = ttk.Label(parent, text="XLSX, XLSM, CSV, TSV. Файлы XLS и ODS можно пересохранить в XLSX в Excel или LibreOffice Calc.",
                                    style="Muted.TLabel", wraplength=850)
        self.format_tip.pack(anchor="w", pady=(5, 9))

        self.modes = ttk.Frame(parent)
        self.modes.pack(fill="x")
        self.auto_radio = ttk.Radiobutton(self.modes, variable=self.automatic, value=True, text="Распознанные табели", command=self.update_mode)
        self.auto_radio.pack(side="left", padx=(0, 18))
        ttk.Radiobutton(self.modes, variable=self.automatic, value=False, text="Сопоставить столбцы", command=self.update_mode).pack(side="left")
        self.keep_auto = ttk.Checkbutton(self.modes, variable=self.include_auto, text="Добавить остальные распознанные листы")

        self.auto_panel = ttk.Frame(parent)
        self.auto_info = tk.StringVar(self.window, "")
        ttk.Label(self.auto_panel, textvariable=self.auto_info, wraplength=850).pack(anchor="w", pady=(12, 0))
        self.mapping_panel = ttk.Frame(parent)
        controls = ttk.Frame(self.mapping_panel)
        controls.pack(fill="x")
        ttk.Label(controls, text="Лист").pack(side="left", padx=(0, 5))
        self.table_picker = ttk.Combobox(controls, values=(), state="readonly", width=19)
        self.table_picker.pack(side="left", padx=(0, 13))
        self.table_picker.bind("<<ComboboxSelected>>", lambda _event: self.table_selected())
        ttk.Label(controls, text="Заголовки в строке").pack(side="left", padx=(0, 5))
        ttk.Spinbox(controls, textvariable=self.header, from_=1, to=1048576, width=4).pack(side="left", padx=(0, 13))
        layout = ttk.Combobox(controls, textvariable=self.layout, values=list(LAYOUTS), state="readonly", width=18)
        layout.pack(side="left", padx=(0, 6))
        layout.bind("<<ComboboxSelected>>", lambda _event: self.show_layout())
        add_button(controls, "Исходные строки…", self.source_rows, side="right")

        defaults = ttk.Frame(self.mapping_panel)
        defaults.pack(fill="x", pady=(5, 5))
        self.period_frame = ttk.Frame(defaults)
        ttk.Label(self.period_frame, text="Месяц").pack(side="left", padx=(0, 5))
        ttk.Spinbox(self.period_frame, textvariable=self.month, from_=1, to=12, width=4).pack(side="left", padx=(0, 12))
        ttk.Label(self.period_frame, text="Год").pack(side="left", padx=(0, 5))
        ttk.Entry(self.period_frame, textvariable=self.year, width=7).pack(side="left", padx=(0, 12))
        self.unit_label = ttk.Label(defaults, text="Единицы чисел")
        self.unit_label.pack(side="left", padx=(0, 5))
        ttk.Combobox(defaults, textvariable=self.unit, values=list(UNITS), state="readonly", width=28).pack(side="left")
        self.caption = tk.StringVar(self.window)
        ttk.Label(self.mapping_panel, textvariable=self.caption, style="Muted.TLabel", wraplength=850).pack(anchor="w", pady=(1, 6))

        self.mapboxes = {}
        self.data_tabs = ttk.Notebook(self.mapping_panel)
        self.data_tabs.pack(fill="both", expand=True)
        main_tab, main = _scroll_form(self.data_tabs)
        extra_tab, extra = _scroll_form(self.data_tabs)
        self.data_tabs.add(main_tab, text="Отметки и сотрудники")
        self.data_tabs.add(extra_tab, text="Реквизиты и группы")
        self.map_field(main, "name", 0, 0, "ФИО *")
        self.map_field(main, "number", 1, 0)
        self.map_field(main, "position", 2, 0)
        self.map_field(main, "date", 3, 0, "Дата *")
        self.map_field(main, "code", 4, 0)
        self.map_field(main, "note", 5, 0)
        for row, key in enumerate(("regular", "night", "overtime", "holiday", "holiday_included")):
            self.map_field(main, key, row, 2)
        for row, key in enumerate(("group_name", "organization", "department", "key", "title")):
            self.map_field(extra, key, row, 0)
        ttk.Label(extra, text="Для строк без реквизитов").grid(row=0, column=2, columnspan=2, sticky="w", padx=(18, 0))
        for row, (name, variable) in enumerate((("Организация", self.organization), ("Подразделение", self.department)), start=1):
            ttk.Label(extra, text=name).grid(row=row, column=2, sticky="w", padx=(18, 7))
            ttk.Entry(extra, textvariable=variable).grid(row=row, column=3, sticky="ew", pady=4)
        main.columnconfigure(1, weight=1)
        main.columnconfigure(3, weight=1)
        extra.columnconfigure(1, weight=1)
        extra.columnconfigure(3, weight=1)

    def map_field(self, parent, key, row, column, label=None):
        name = ttk.Label(parent, text=label or FIELDS[key])
        name.grid(row=row, column=column, sticky="w", padx=(18 if column else 0, 8), pady=3)
        box = ttk.Combobox(parent, textvariable=self.selected_columns[key], state="readonly", width=21)
        box.grid(row=row, column=column + 1, sticky="ew", pady=3)
        self.mapboxes[key] = (name, box)

    def build_export(self, parent):
        from ui import add_button

        ttk.Label(parent, text="Какие табели выгрузить").pack(anchor="w", pady=(0, 6))
        self.one_sheet = ttk.Radiobutton(parent, text="Текущий табель", value=False, variable=self.export_scope)
        self.one_sheet.pack(anchor="w")
        ttk.Radiobutton(parent, text="Весь архив табелей", value=True, variable=self.export_scope).pack(anchor="w", pady=(2, 10))
        if not self.app.sheet:
            self.one_sheet.state(["disabled"])
            self.export_scope.set(True)
        ttk.Checkbutton(parent, text="Включить оклады в книгу XLSX", variable=self.include_rate).pack(anchor="w")
        ttk.Separator(parent).pack(fill="x", pady=14)
        add_button_row = ttk.Frame(parent)
        add_button_row.pack(fill="x", pady=(0, 8))
        add_button(add_button_row, "Сохранить XLSX…", lambda: self.save_export("xlsx"), primary=True)
        add_button(add_button_row, "Сохранить CSV…", lambda: self.save_export("csv"))
        add_button(add_button_row, "Закрыть", self.window.destroy, side="right")
        ttk.Label(parent, text="XLSX сохраняет состав табеля, отметки, реквизиты, группы и ручные даты календаря.",
                  style="Muted.TLabel", wraplength=850).pack(anchor="w")
        ttk.Label(parent, text="CSV содержит плоскую таблицу отметок и сотрудников. Параметры календаря и цвета групп сохраняются в XLSX.",
                  style="Muted.TLabel", wraplength=850).pack(anchor="w", pady=(3, 10))
        ttk.Label(parent, textvariable=self.export_status, wraplength=850).pack(anchor="w")

    def show(self):
        self.reveal(self.open_button)

    def choose_file(self):
        path = filedialog.askopenfilename(parent=self.window, title="Открыть таблицу", filetypes=FILE_FILTER)
        if not path:
            return
        try:
            source = load_exchange(path)
        except (OSError, ValueError) as error:
            self.app.error(error, self.window, "Открытие файла")
            return
        self.source = source
        self.filename.set(source.path.name)
        self.queue.clear()
        self.include_auto.set(False)
        self.automatic.set(bool(source.automatic))
        titles = [table.title for table in source.tables]
        self.table_picker.configure(values=titles)
        if titles:
            self.table_picker.current(0)
            self.table_selected()
        self.update_mode()

    def current_table(self):
        index = self.table_picker.current()
        if self.source and 0 <= index < len(self.source.tables):
            return self.source.tables[index]
        return None

    def table_selected(self):
        table = self.current_table()
        if table is None:
            return
        header = guess_header(table)
        guessed = detect_mapping(table, header)
        self.layout.set("По датам" if guessed["date"] else "По дням месяца")
        period = calendar_period_hint(table, header)
        self.year.set(str(period[0]) if period else "")
        self.month.set(str(period[1]) if period else "")
        self.header.set(str(header))
        self.show_layout()

    def update_mode(self):
        can_auto = bool(self.source and self.source.automatic)
        self.auto_radio.state(["!disabled"] if can_auto else ["disabled"])
        guided = bool(self.source and not self.automatic.get())
        self.queue_button.state(["!disabled"] if guided else ["disabled"])
        self.clear_button.state(["!disabled"] if guided and self.queue else ["disabled"])
        self.preview_button.state(["!disabled"] if self.source else ["disabled"])
        if self.compact and self.source:
            self.format_tip.pack_forget()
        if can_auto:
            self.modes.pack(fill="x", after=self.top_source if self.compact else self.format_tip)
        else:
            self.modes.pack_forget()
        if guided:
            self.auto_panel.pack_forget()
            self.mapping_panel.pack(fill="both", expand=True, pady=(8, 0))
            if can_auto:
                self.keep_auto.pack(side="left", padx=(10, 0))
        else:
            self.keep_auto.pack_forget()
            self.mapping_panel.pack_forget()
            if can_auto:
                self.auto_panel.pack(fill="x")
                parsed = self.source.automatic
                self.auto_info.set(f"Табелей распознано — {len(parsed['sheets'])}. Откройте предпросмотр, чтобы увидеть состав импорта.")
            else:
                self.auto_panel.pack_forget()
        self.update_queue()

    def show_layout(self):
        daily = LAYOUTS[self.layout.get()] == "daily"
        for key in ENTRY_FIELDS:
            for widget in self.mapboxes[key]:
                widget.grid() if daily else widget.grid_remove()
        if daily:
            self.period_frame.pack_forget()
            self.caption.set("Одна строка на сотрудника и дату. Выберите ФИО, дату и хотя бы одно поле отметки.")
        else:
            self.period_frame.pack(side="left", before=self.unit_label)
            self.caption.set("Одна строка на сотрудника. Найдём столбцы 1–31 по заголовкам. Примеры отметок: 8,25, Н 8, РВ 8, ОТ, Б/С.")

    def header_number(self):
        try:
            row = int(self.header.get())
            if row <= 0:
                raise ValueError
            return row
        except ValueError:
            raise ValueError("Укажите номер строки, в которой находятся названия столбцов.") from None

    def update_columns(self):
        table = self.current_table()
        if not table:
            return
        try:
            header = self.header_number()
        except ValueError:
            return
        labels = column_labels(table, header)
        self.columns = {text: col for col, text in labels.items()}
        guessed = detect_mapping(table, header)
        for key, (_, box) in self.mapboxes.items():
            box.configure(values=("", *self.columns))
            self.selected_columns[key].set(labels.get(guessed.get(key), ""))

    def source_rows(self):
        from ui import actions, add_button, dialog

        table = self.current_table()
        if not table:
            return
        try:
            header = self.header_number()
        except ValueError as error:
            self.app.error(error, self.window, "Исходные строки")
            return
        width, height = _dialog_size(self.app.root, 920, 540)
        window, body, reveal = dialog(self.window, f"Исходные строки · {table.title}", width=width, height=height)
        add_button(actions(body), "Закрыть", window.destroy, side="right")
        area = ttk.Frame(body, width=width - 40, height=height - 100)
        area.pack_propagate(False)
        area.pack(fill="both", expand=True)
        numbers = sorted({column for row, cells in table.rows.items() if row <= max(header + 20, 32) for column in cells})
        ids = ("row", *map(str, numbers))
        tree = ttk.Treeview(area, columns=ids, show="headings")
        for key in ids:
            title = "Строка" if key == "row" else _address(1, int(key))[:-1]
            tree.heading(key, text=title)
            tree.column(key, width=63 if key == "row" else 118, stretch=False)
        tree.tag_configure("header", background="#DDF4E8")
        xbar = ttk.Scrollbar(area, orient="horizontal", command=tree.xview)
        ybar = ttk.Scrollbar(area, orient="vertical", command=tree.yview)
        tree.configure(xscrollcommand=xbar.set, yscrollcommand=ybar.set)
        xbar.pack(side="bottom", fill="x")
        ybar.pack(side="right", fill="y")
        tree.pack(fill="both", expand=True)
        for row in range(1 if header < 15 else header - 5, max(header + 21, 31)):
            tree.insert("", "end", values=[row, *[clean(table.value(row, column)) for column in numbers]],
                        tags=("header",) if row == header else ())
        reveal(tree)

    def current_conversion(self):
        table = self.current_table()
        if table is None:
            raise ValueError("Выберите лист для импорта.")
        mapping = {field: self.columns.get(var.get()) for field, var in self.selected_columns.items()}
        defaults = dict(year=self.year.get(), month=self.month.get(), organization=self.organization.get(),
                        department=self.department.get())
        return convert_table(table, LAYOUTS[self.layout.get()], self.header_number(), mapping,
                             defaults, UNITS[self.unit.get()])

    def enqueue(self):
        try:
            parsed = self.current_conversion()
        except ValueError as error:
            self.app.error(error, self.window, "Сопоставление столбцов")
            return
        self.queue[self.current_table().title] = parsed
        self.update_mode()

    def clear_queue(self):
        self.queue.clear()
        self.update_mode()

    def update_queue(self):
        if self.queue and not self.automatic.get():
            self.import_status.set("В подборке: " + " · ".join(self.queue))
            self.queue_status.pack(anchor="w", side="bottom", pady=(5, 0), before=self.mapping_panel)
        else:
            self.queue_status.pack_forget()

    def result(self):
        if self.automatic.get():
            return self.source.automatic
        table = self.current_table()
        parts = dict(self.queue)
        if table and (not parts or self.selected_columns["name"].get()):
            parts[table.title] = self.current_conversion()
        sources = list(parts.values())
        if self.source.automatic and self.include_auto.get():
            automatic = self.source.automatic
            sources.insert(0, {**automatic, "sheets": [s for s in automatic["sheets"]
                            if (s.get("source_sheet") or s["title"]) not in parts]})
        if not sources:
            raise ValueError("Выберите хотя бы один лист.")
        return {key: [entry for part in sources for entry in part[key]] for key in ("sheets", "warnings", "supplemental")}

    def preview(self):
        try:
            parsed = self.result()
        except ValueError as error:
            self.app.error(error, self.window, "Предпросмотр импорта")
            return
        self.show_preview(parsed)

    def show_preview(self, parsed):
        from ui import actions, add_button, dialog

        width, height = _dialog_size(self.app.root, 910, 595)
        window, body, reveal = dialog(self.window, "Предпросмотр импорта", width=width, height=height)
        footer = actions(body)
        add_button(footer, "Импортировать в архив", lambda: self.commit(parsed, window), side="right", primary=True)
        add_button(footer, "Назад", window.destroy, side="right")
        totals = list(preview_totals(parsed))
        warnings = parsed["warnings"]
        ttk.Label(body, text=f"Табелей — {len(totals)} · Строк сотрудников — {sum(len(s['rows']) for s, _, _ in totals)} · "
                            f"Отметок — {sum(n for _, n, _ in totals)} · Замечаний — {len(warnings)}").pack(anchor="w", pady=(0, 8))
        tabs = ttk.Notebook(body)
        tabs.pack(fill="both", expand=True)
        summary, example, issues = (ttk.Frame(tabs, padding=5) for _ in range(3))
        for tab, title in ((summary, "Табели"), (example, "Пример отметок"), (issues, "Замечания")):
            tabs.add(tab, text=title)
        tab = self.app.table(summary, (("period", "Месяц", 77, False), ("name", "Название табеля", 210, True),
                                      ("dept", "Подразделение", 180, True), ("people", "Строк", 62, False),
                                      ("dates", "Отметок", 77, False), ("hours", "Всего часов", 93, False)))
        for sheet, marks, minutes in totals:
            tab.insert("", "end", values=(f"{sheet['month']:02d}.{sheet['year']}", sheet["title"], sheet["department"],
                                           len(sheet["rows"]), marks, format_hours(minutes)))
        samples = self.app.table(example, (("name", "Сотрудник", 235, True), ("date", "Дата", 86, False),
                                          ("mark", "Отметка", 88, False), ("detail", "Состав отметки", 370, True)))
        available = ((sheet, row, day, entry) for sheet, _, _ in totals for row in sheet["rows"] for day, entry in sorted(row["days"].items()))
        for index, (sheet, row, day, entry) in enumerate(available):
            if index == 120:
                break
            samples.insert("", "end", values=(row["name"], f"{day:02d}.{sheet['month']:02d}.{sheet['year']}",
                                               day_label(entry), self.app.describe_day(entry)))
        description = "\n\n".join(warnings) if warnings else "Замечаний при чтении файла нет."
        for supplement in parsed["supplemental"]:
            note = supplement["title"] + f" · строк {len(supplement['rows'])}"
            if "строки для проверки" in note:
                note += "\n" + "\n".join(" · ".join(part for part in row if part) for row in supplement["rows"][:100])
            description += "\n\n" + note
        text = tk.Text(issues, wrap="word", relief="flat", padx=8, pady=8)
        scroll = ttk.Scrollbar(issues, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        text.pack(fill="both", expand=True)
        text.insert("1.0", description)
        text.configure(state="disabled")
        reveal(tab)

    def commit(self, parsed, preview):
        if any("строки для проверки" in supplement["title"] for supplement in parsed["supplemental"]):
            if not messagebox.askyesno("Импорт с замечаниями", "Некоторые отметки требуют проверки и останутся в замечаниях. Импортировать распознанные данные?", parent=preview):
                return
        try:
            result = self.app.store.import_parsed(self.source.path, parsed, expected_digest=self.source.digest)
        except (OSError, ValueError) as error:
            self.app.error(error, preview, "Импорт файла")
            return
        if result["duplicate"]:
            messagebox.showinfo("Импорт файла", "Этот файл уже сохранён в архиве.", parent=preview)
            return
        if result["added"]:
            added = [sheet for sheet in self.app.store.list_sheets() if sheet["id"] in set(result["added"])]
            latest = max(added, key=lambda row: (row["year"], row["month"], row["id"]))
            self.app.load(latest["id"])
        self.app.status.set(f"Импортировано табелей — {len(result['added'])} · {self.source.path.name}")
        preview.destroy()
        self.window.destroy()

    def output_path(self, suffix, suggested):
        name = filedialog.asksaveasfilename(parent=self.window, defaultextension=f".{suffix}", initialfile=suggested,
                                            filetypes=((suffix.upper(), f"*.{suffix}"),))
        if self.source and name and Path(name).resolve() == self.source.path.resolve():
            raise ValueError("Для выгрузки выберите другой файл. Открытый оригинал должен сохраниться.")
        return name

    def save_template(self):
        try:
            path = self.output_path("xlsx", "Шаблон табеля.xlsx")
            if path:
                export_template(path)
                self.app.status.set(f"Шаблон сохранён · {Path(path).name}")
                messagebox.showinfo("Шаблон табеля", f"Шаблон сохранён.\n{path}", parent=self.window)
        except (OSError, ValueError) as error:
            self.app.error(error, self.window, "Шаблон табеля")

    def save_export(self, suffix):
        try:
            if self.export_scope.get():
                sheets = [self.app.store.get_sheet(sheet["id"]) for sheet in self.app.store.list_sheets()]
                filename = f"Архив табелей.{suffix}"
            else:
                sheets = [self.app.sheet] if self.app.sheet else []
                filename = f"Табель {self.app.sheet['year']}-{self.app.sheet['month']:02d}.{suffix}" if sheets else ""
            if not sheets:
                raise ValueError("В архиве пока нет табелей для выгрузки.")
            path = self.output_path(suffix, filename)
            if not path:
                return
            if suffix == "xlsx":
                export_xlsx(path, sheets, include_rate=self.include_rate.get())
            else:
                export_csv(path, sheets)
        except (OSError, ValueError) as error:
            self.app.error(error, self.window, "Экспорт табеля")
            return
        self.export_status.set(f"Файл сохранён · {path}")
        self.app.status.set(f"Экспорт сохранён · {Path(path).name}")
