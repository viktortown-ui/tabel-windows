"""Preview and apply an Excel import of confirmed benefit bases."""

from decimal import Decimal, InvalidOperation
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from benefit_history_import import export_benefit_history_template, inspect_benefit_history, resolve_benefit_mapping
from payroll import format_money
from ui import FONT, actions, add_button, dialog


TITLE = "История начислений из Excel"
STATUS_LABELS = {
    "add": "К записи",
    "replace": "К замене",
    "unchanged": "Уже в базе",
    "preserved": "Прежняя сумма",
    "duplicate": "Повтор",
    "error": "Проверьте строку",
}
APPLIED_LABELS = {"add": "Загружено", "replace": "Заменено"}
KIND_LABELS = {
    "vacation": "Отпускные",
    "sick_month": "Больничные · месяц",
    "sick_year": "Больничные · год",
}
REVIEW_STATUSES = {"preserved", "duplicate", "error"}
AUTO_PROFILE = "Авто по заголовкам"
CHOOSE_BATCH_PROFILE = "Выберите сохранённую схему"
TEMPORARY_PROFILE = "Столбцы для этого файла"


def open_benefit_history_import(app, parent=None, on_change=None, *, sheet_id=None):
    parent = parent if parent is not None else app.root
    sheet = app.store.get_sheet(sheet_id) if sheet_id is not None else app.sheet
    if not sheet:
        messagebox.showinfo(TITLE, "Откройте любой табель нужной организации из архива.", parent=parent)
        return None
    return BenefitHistoryImportWindow(app, parent, sheet, on_change)


def _money(value):
    if value is None or value == "":
        return "—"
    try:
        return format_money(Decimal(str(value).replace(",", ".")))
    except (ValueError, InvalidOperation):
        return str(value)


class BenefitHistoryImportWindow:
    def __init__(self, app, parent, sheet, on_change=None):
        self.app, self.sheet_id, self.on_change = app, sheet["id"], on_change
        self.paths = ()
        self.workbooks = ()
        self.preview = None
        self.applied = False
        self.profiles = {}
        self.profile_options = ()
        self.temporary_mapping = None
        self.profile_required = False
        self.row_details = {}
        self.window, body, reveal = dialog(parent, TITLE, width=900, height=500)

        self.summary = tk.StringVar(self.window, "Выберите один или несколько файлов с заработком за прошлые периоды.")
        self.source = tk.StringVar(self.window)
        self.detail = tk.StringVar(self.window)
        self.replace = tk.BooleanVar(self.window)
        self.review_only = tk.BooleanVar(self.window)
        organization = sheet.get("organization", "").strip() or "организация без названия"
        ttk.Label(body, text=TITLE, font=(FONT, 16, "bold")).pack(anchor="w")
        ttk.Label(body, text=f"Организация · {organization}", wraplength=840,
                  style="Muted.TLabel").pack(anchor="w", pady=(3, 7))

        tools = ttk.Frame(body)
        tools.pack(fill="x", pady=(0, 7))
        choose = add_button(tools, "Открыть файлы…", self.choose_file, compact=True)
        self.columns_button = add_button(tools, "Настроить столбцы…", self.configure_columns, compact=True)
        self.columns_button.state(["disabled"])
        add_button(tools, "Сохранить шаблон XLSX…", self.save_template, compact=True)
        ttk.Label(tools, textvariable=self.source, style="Muted.TLabel", width=35).pack(side="left", fill="x", expand=True)

        profiles = ttk.Frame(body)
        profiles.pack(fill="x", pady=(0, 7))
        ttk.Label(profiles, text="Схема столбцов").pack(side="left", padx=(0, 6))
        self.profile_box = ttk.Combobox(profiles, state="readonly", width=30)
        self.profile_box.pack(side="left", padx=(0, 7))
        self.profile_box.bind("<<ComboboxSelected>>", self.change_profile)
        self.delete_button = add_button(profiles, "Удалить схему…", self.delete_profile, compact=True)
        self.load_profiles()

        options = ttk.Frame(body)
        options.pack(fill="x", pady=(0, 7))
        ttk.Checkbutton(options, text="Заменить ранее сохранённые базы", variable=self.replace,
                        command=self.refresh_preview).pack(side="left")
        ttk.Checkbutton(options, text="Только замечания", variable=self.review_only,
                        command=self.render_rows).pack(side="right")
        ttk.Label(body, textvariable=self.summary, wraplength=840).pack(anchor="w", pady=(0, 5))

        footer = actions(body)
        add_button(footer, "Закрыть", self.window.destroy, compact=True)
        self.apply_button = add_button(footer, "Загрузить в базу", self.apply, side="right", primary=True)
        self.apply_button.state(["disabled"])

        table_frame = ttk.Frame(body)
        table_frame.pack(fill="both", expand=True)
        columns = (
            ("file", "Файл", 140, True),
            ("source", "Строка", 54, False),
            ("person", "Сотрудник", 146, True),
            ("period", "Период", 70, False),
            ("kind", "База", 125, False),
            ("amount", "Сумма, ₽", 84, False),
            ("days", "Искл. дни", 66, False),
            ("status", "Статус", 113, True),
        )
        self.table = ttk.Treeview(table_frame, columns=[column[0] for column in columns], show="headings",
                                  selectmode="browse", height=7)
        for key, label, width, stretch in columns:
            self.table.heading(key, text=label)
            self.table.column(key, width=width, minwidth=56, stretch=stretch,
                              anchor="e" if key in ("amount", "days") else "w")
        xbar = ttk.Scrollbar(table_frame, orient="horizontal", command=self.table.xview)
        ybar = ttk.Scrollbar(table_frame, orient="vertical", command=self.table.yview)
        self.table.configure(xscrollcommand=xbar.set, yscrollcommand=ybar.set)
        xbar.pack(side="bottom", fill="x")
        ybar.pack(side="right", fill="y")
        self.table.pack(fill="both", expand=True)
        self.table.tag_configure("error", background="#FBE4E1")
        self.table.tag_configure("preserved", background="#FFF0CD")
        self.table.tag_configure("replace", background="#FFF0CD")
        self.table.bind("<<TreeviewSelect>>", self.show_detail)
        ttk.Label(body, textvariable=self.detail, wraplength=840, style="Muted.TLabel").pack(fill="x", pady=(6, 0))
        reveal(choose)

    def choose_file(self):
        paths = filedialog.askopenfilenames(
            parent=self.window, title="Выбрать файлы с историей начислений",
            filetypes=(("Excel и таблицы с разделителями", "*.xlsx *.xlsm *.csv *.tsv"),
                       ("Книги Excel", "*.xlsx *.xlsm"), ("CSV и TSV", "*.csv *.tsv")),
        )
        if paths:
            self.open_paths(paths)

    def open_path(self, path):
        self.open_paths((path,))

    @property
    def is_batch(self):
        return len(self.paths) > 1

    def open_paths(self, paths):
        paths = tuple(dict.fromkeys(Path(path) for path in paths))
        if not paths:
            return
        self.paths = paths
        self.source.set(f"Выбрано файлов · {len(paths)}" if self.is_batch else paths[0].name)
        self.temporary_mapping = None
        self.profile_required = False
        self.columns_button.state(["disabled"])
        self.load_profiles()
        inspected, load_errors = [], []
        for path in paths:
            try:
                inspected.append(inspect_benefit_history(path))
            except Exception as error:
                inspected.append(None)
                load_errors.append((path, error))
        self.workbooks = tuple(inspected)
        if load_errors and not self.is_batch:
            _, error = load_errors[0]
            self.preview = None
            self.apply_button.state(["disabled"])
            self.summary.set("Книга не открылась. Проверьте файл и его формат.")
            self.render_rows()
            self.detail.set(str(error))
            self.app.error(error, self.window, TITLE)
            return
        if any(self.workbooks):
            self.columns_button.state(["!disabled"])
        matching = self.compatible_profiles()
        if len(matching) == 1:
            self.select_profile(matching[0])
        elif self.is_batch and not matching and len(self.profiles) == 1:
            self.select_profile(next(iter(self.profiles)))
        elif self.is_batch or len(matching) > 1:
            self.profile_required = True
            self.profile_box.set(CHOOSE_BATCH_PROFILE if self.is_batch else "Выберите подходящую схему")
        self.refresh_preview()
        if load_errors and self.preview is None and self.is_batch:
            path, error = load_errors[0]
            self.detail.set(f"{path.name} · {error}")

    def load_profiles(self, selected=None):
        self.profiles = {item["id"]: item for item in self.app.store.list_benefit_history_profiles(self.sheet_id)}
        options = [(None, CHOOSE_BATCH_PROFILE if self.is_batch else AUTO_PROFILE)]
        if not self.is_batch and self.temporary_mapping is not None:
            options.append((TEMPORARY_PROFILE, TEMPORARY_PROFILE))
        options.extend((identifier, f"Схема «{item['name']}»") for identifier, item in self.profiles.items())
        self.profile_options = tuple(identifier for identifier, _ in options)
        self.profile_box.configure(values=[label for _, label in options])
        self.select_profile(selected)

    def selected_profile(self):
        index = self.profile_box.current()
        return self.profile_options[index] if index >= 0 else None

    def select_profile(self, identifier):
        self.profile_box.current(self.profile_options.index(identifier) if identifier in self.profile_options else 0)
        self.update_profile_button()

    def update_profile_button(self):
        self.delete_button.state(["!disabled"] if self.selected_profile() in self.profiles else ["disabled"])

    def change_profile(self, _event=None):
        self.profile_required = False
        self.update_profile_button()
        self.refresh_preview()

    def compatible_profiles(self):
        sources = [workbook for workbook in self.workbooks if workbook is not None]
        if not sources:
            return []
        matching = []
        for identifier, profile in self.profiles.items():
            try:
                for workbook in sources:
                    resolve_benefit_mapping(workbook, profile["mapping"])
            except ValueError:
                continue
            matching.append(identifier)
        return matching

    def configure_columns(self):
        workbook = next((item for item in self.workbooks if item is not None), None)
        if workbook is None:
            return
        from benefit_history_mapping_ui import BenefitHistoryMappingWindow

        selected = self.selected_profile()
        profile = self.profiles.get(selected)
        mapping = profile["mapping"] if profile else self.temporary_mapping if selected == TEMPORARY_PROFILE else None

        def save_mapping(chosen, name):
            if self.is_batch and name is None:
                raise ValueError("Для нескольких файлов включите «Запомнить схему».")
            self.app.store.preview_benefit_history_import(
                workbook.path, sheet_id=self.sheet_id, replace=self.replace.get(), mapping=chosen,
                expected_digest=workbook.digest,
            )
            if name is None:
                self.temporary_mapping = chosen
                identifier = TEMPORARY_PROFILE
            else:
                edit_id = selected if profile and profile["name"].casefold() == name.casefold() else None
                saved = self.app.store.save_benefit_history_profile(self.sheet_id, name, chosen, profile_id=edit_id)
                identifier = saved["id"]
            self.profile_required = False
            self.load_profiles(identifier)
            self.refresh_preview()

        window = BenefitHistoryMappingWindow(self.app, self.window, workbook, save_mapping,
                                             mapping=mapping, profile_name=profile["name"] if profile else "")
        if self.is_batch:
            window.window.title(f"Сопоставление столбцов · {workbook.path.name}")
        return window

    def delete_profile(self):
        profile = self.profiles.get(self.selected_profile())
        if not profile or not messagebox.askyesno(TITLE, f"Удалить схему «{profile['name']}»?",
                                                  parent=self.window, default="no"):
            return
        try:
            self.app.store.delete_benefit_history_profile(self.sheet_id, profile["id"])
        except Exception as error:
            self.app.error(error, self.window, TITLE)
            return
        self.load_profiles()
        self.change_profile()

    def save_template(self):
        path = filedialog.asksaveasfilename(
            parent=self.window, title="Сохранить шаблон истории начислений", defaultextension=".xlsx",
            initialfile="История начислений.xlsx", filetypes=(("Книга Excel", "*.xlsx"),),
        )
        if not path:
            return
        try:
            export_benefit_history_template(path)
        except Exception as error:
            self.app.error(error, self.window, TITLE)
            return
        self.detail.set(f"Шаблон сохранён · {Path(path).name}")

    def refresh_preview(self):
        self.preview = None
        self.applied = False
        self.apply_button.state(["disabled"])
        if not self.paths:
            return
        selected = self.selected_profile()
        if self.is_batch and (self.profile_required or selected is None):
            summary = ("Выберите сохранённую схему для этих файлов."
                       if self.profiles else "Настройте столбцы на первом читаемом файле и запомните схему для всей группы.")
            self.summary.set(summary)
            self.render_rows()
            return
        if self.profile_required:
            self.summary.set("Подошло несколько схем. Выберите схему столбцов для этой книги.")
            self.render_rows()
            return
        options = {}
        if selected == TEMPORARY_PROFILE:
            options["mapping"] = self.temporary_mapping
        elif selected is not None:
            options["profile_id"] = selected
        try:
            if self.is_batch:
                digests = tuple(workbook.digest if workbook is not None else None for workbook in self.workbooks)
                self.preview = self.app.store.preview_benefit_history_batch(
                    self.paths, sheet_id=self.sheet_id, replace=self.replace.get(), expected_digests=digests, **options)
            elif self.workbooks[0] is not None:
                self.preview = self.app.store.preview_benefit_history_import(
                    self.paths[0], sheet_id=self.sheet_id, replace=self.replace.get(),
                    expected_digest=self.workbooks[0].digest, **options)
            else:
                return
        except Exception as error:
            self.summary.set("Предпросмотр недоступен. Проверьте столбцы книги или выберите другую схему.")
            self.render_rows()
            self.detail.set(str(error))
            return
        data = self.preview
        if not data["input_rows"] and selected is None:
            self.summary.set("Для выгрузки со своими заголовками нажмите «Настроить столбцы…».")
        else:
            files = (f"Файлов {data['file_count']} · с ошибками {data['failed_files']} · " if self.is_batch else "")
            self.summary.set(
                f"{files}Строк {data['input_rows']} · к записи {data['adds']} · к замене {data['replacements']} · "
                f"уже в базе {data['unchanged']} · пропущено {data['skipped']}"
            )
        self.render_rows()
        if data["ready_count"]:
            self.apply_button.state(["!disabled"])

    def render_rows(self):
        selection = self.table.selection()
        self.table.delete(*self.table.get_children())
        self.row_details.clear()
        if self.preview is None:
            self.detail.set("")
            return
        warnings = self.preview["warnings"]
        self.detail.set(warnings[0] if warnings else "Выберите строку, чтобы проверить детали.")
        for index, row in enumerate(self.preview["rows"]):
            status = row["status"]
            if self.review_only.get() and status not in REVIEW_STATUSES:
                continue
            filename = row.get("file") or self.paths[0].name
            location = " · ".join(filter(None, (row.get("file_path") or filename, row["sheet"],
                                                 f"строка {row['row']}" if row["row"] else "")))
            excluded = row["excluded_days"] if row["excluded_days"] is not None else "—"
            self.row_details[str(index)] = f"{location} · {row['message']}" if row["message"] else location
            label = STATUS_LABELS.get(status, status)
            if self.applied:
                label = APPLIED_LABELS.get(status, label)
            self.table.insert("", "end", iid=str(index), values=(
                filename, row["row"] or "—", row["person"] or "—", row["period"] or "—",
                KIND_LABELS.get(row["type"], row["type"]) or "—", _money(row["amount"]), excluded,
                label,
            ), tags=(status,))
        if selection and selection[0] in self.row_details:
            self.table.selection_set(selection[0])
            self.show_detail()

    def show_detail(self, _event=None):
        selection = self.table.selection()
        if selection:
            self.detail.set(self.row_details.get(selection[0], ""))

    def apply(self):
        if self.applied or self.preview is None or not self.preview["ready_count"]:
            return
        count = self.preview["replacements"]
        if count and not messagebox.askyesno(
            TITLE, f"Заменить сохранённые базы по {count} строкам значениями из Excel?", parent=self.window,
            default="no",
        ):
            return
        self.apply_button.state(["disabled"])
        try:
            if self.is_batch:
                result = self.app.store.apply_benefit_history_batch(self.paths, self.preview)
            else:
                result = self.app.store.apply_benefit_history_import(self.paths[0], self.preview)
        except Exception as error:
            self.app.error(error, self.window, TITLE)
            self.refresh_preview()
            return
        caption = f"История загружена · добавлено {result['adds']} · заменено {result['replacements']}"
        if self.is_batch:
            caption += f" · файлов {result['file_count'] - result['failed_files']} из {result['file_count']}"
        if result["skipped"]:
            caption += f" · пропущено {result['skipped']}"
        self.preview = result
        self.applied = True
        self.summary.set(caption)
        self.render_rows()
        self.app.status.set(caption)
        if self.on_change:
            try:
                self.on_change()
            except Exception as error:
                self.app.error(error, self.window, TITLE)
