"""Select the people to include in a monthly PDF or printout."""

from pathlib import Path
import re
import tkinter as tk
from tkinter import filedialog, ttk

from domain import format_hours, summarize
from printing import export_pdf, preview_pdf, select_print_sheet


def open_print(app):
    from ui import FONT, actions, add_button, dialog, period_text

    sheet = app.sheet
    if not sheet:
        return
    rows = sheet["rows"]
    by_id = {row["id"]: row for row in rows}
    totals = {row["id"]: summarize(row)["total"] for row in rows}
    current = app.grid.staff_selected()
    current_row = by_id.get(current["id"]) if current else None
    groups_with_people = {row.get("group_id") for row in rows}
    groups = [(group["id"], group["name"]) for group in sheet.get("groups", [])
              if group["id"] in groups_with_people]
    if groups and None in groups_with_people:
        groups.append((None, "Без группы"))
    group_labels = [name for _, name in groups]
    if groups and groups[-1][0] is None and any(name.casefold() == "без группы" for name in group_labels[:-1]):
        group_labels[:-1] = [f"Группа «{name}»" for name in group_labels[:-1]]

    checked = {app.grid.rows[r]["id"] for r, _ in app.grid.selected_cells()}
    if current_row:
        checked.add(current_row["id"])
    checked.intersection_update(by_id)
    initial_mode = "all"
    active_group = getattr(app, "group_filter", None)
    group_index = 0
    if active_group is not None:
        wanted = active_group or None
        for index, (identifier, _) in enumerate(groups):
            if wanted == identifier:
                group_index = index
                initial_mode = "group"
                break
    app_search = getattr(app, "search", None)
    if app_search is not None and app_search.get().strip() and rows:
        checked = {row["id"] for row in app.grid.rows}.intersection(by_id)
        initial_mode = "custom"

    height = min(550, max(400, app.root.winfo_screenheight() - 70))
    window, body, reveal = dialog(app.root, "Печать табеля", width=760, height=height)
    ttk.Label(body, text=period_text(sheet), font=(FONT, 16, "bold")).pack(anchor="w")
    selector = ttk.Frame(body)
    selector.pack(fill="x", pady=(10, 8))
    scope = tk.StringVar(window, initial_mode)
    modes = (("all", "Весь табель", True), ("current", "Выбранный сотрудник", bool(current_row)),
             ("group", "Группа", bool(groups)), ("custom", "Отметить сотрудников", bool(rows)))
    for value, label, enabled in modes:
        option = ttk.Radiobutton(selector, text=label, variable=scope, value=value)
        option.pack(side="left", padx=(0, 17))
        if not enabled:
            option.state(["disabled"])

    controls = ttk.Frame(body)
    controls.pack(fill="x", pady=(0, 8))
    group_controls = ttk.Frame(controls)
    ttk.Label(group_controls, text="Группа").pack(side="left", padx=(0, 8))
    group_combo = ttk.Combobox(group_controls, values=group_labels,
                               state="readonly", width=26)
    group_combo.pack(side="left", padx=(0, 8))
    if groups:
        group_combo.current(group_index)
    custom_controls = ttk.Frame(controls)
    ttk.Label(custom_controls, text="Поиск").pack(side="left", padx=(0, 8))
    query = tk.StringVar(window)
    search = ttk.Entry(custom_controls, textvariable=query)
    search.pack(side="left", expand=True, fill="x", padx=(0, 8))
    add_button(custom_controls, "Отметить видимых", lambda: mark_visible(True))
    add_button(custom_controls, "Снять отметки", lambda: mark_visible(False))

    footer = actions(body)
    add_button(footer, "Отмена", window.destroy)
    save_button = add_button(footer, "Сохранить PDF", lambda: write_report(False), side="right")
    preview_button = add_button(footer, "Предпросмотр и печать", lambda: write_report(True), side="right", primary=True)
    feedback = ttk.Frame(body)
    feedback.pack(side="bottom", fill="x", pady=(9, 0))
    selection_status = tk.StringVar(window)
    ttk.Label(feedback, textvariable=selection_status, font=(FONT, 10, "bold")).pack(side="left")
    ttk.Label(feedback, text="В окне PDF нажмите Ctrl+P", style="Muted.TLabel").pack(side="right")

    list_frame = ttk.Frame(body)
    list_frame.pack(expand=True, fill="both")
    tree = ttk.Treeview(list_frame, columns=("mark", "name", "number", "position", "group", "hours"),
                        show="headings", selectmode="browse", height=8)
    scrollbar = ttk.Scrollbar(list_frame, orient="vertical", command=tree.yview)
    scrollbar.pack(side="right", fill="y")
    tree.configure(yscrollcommand=scrollbar.set)
    tree.pack(side="left", expand=True, fill="both")
    for field, title, width, minimum in (
        ("mark", "✓", 35, 35), ("name", "ФИО", 218, 152), ("number", "Таб. №", 65, 62),
        ("position", "Должность", 170, 98), ("group", "Группа", 122, 80), ("hours", "Часы", 58, 58),
    ):
        tree.heading(field, text=title)
        tree.column(field, width=width, minwidth=minimum, stretch=field in ("name", "position", "group"),
                    anchor="center" if field in ("mark", "number", "hours") else "w")

    def group_choice():
        index = group_combo.current()
        return groups[index] if index >= 0 else (None, "")

    def chosen():
        mode = scope.get()
        if mode == "all":
            return rows
        if mode == "current":
            return [current_row] if current_row else []
        if mode == "group":
            group_id, group_name = group_choice()
            return [row for row in rows if group_name and row.get("group_id") == group_id]
        return [row for row in rows if row["id"] in checked]

    def visible():
        if scope.get() != "custom":
            return chosen()
        terms = query.get().casefold().replace("ё", "е").split()
        return [row for row in rows if all(term in searchable[row["id"]] for term in terms)]

    searchable = {row["id"]: " ".join(row.get(key, "") or "" for key in ("name", "position", "number", "group_name"))
                  .casefold().replace("ё", "е") for row in rows}

    def update_count():
        selected = chosen()
        total = sum(totals[row["id"]] for row in selected)
        status = f"К печати {len(selected)} из {len(rows)} · {format_hours(total)} ч"
        if scope.get() == "custom":
            status += f"   |   В списке {len(tree.get_children())}"
        selection_status.set(status)
        for button in (save_button, preview_button):
            button.state(["!disabled"] if scope.get() == "all" or selected else ["disabled"])

    def row_mark(identifier):
        return ("☑" if identifier in checked else "☐") if scope.get() == "custom" else "✓"

    def populate(*_args):
        group_controls.pack_forget()
        custom_controls.pack_forget()
        if scope.get() == "custom":
            custom_controls.pack(fill="x")
        elif scope.get() == "group":
            group_controls.pack(fill="x")
        tree.delete(*tree.get_children())
        for row in visible():
            identifier = row["id"]
            tree.insert("", "end", iid=str(identifier), values=(row_mark(identifier), row["name"], row.get("number", ""),
                        row.get("position", ""), row.get("group_name", ""), format_hours(totals[identifier])))
        update_count()

    def mark_visible(mark):
        identifiers = {int(item) for item in tree.get_children()}
        if mark:
            checked.update(identifiers)
        else:
            checked.difference_update(identifiers)
        for identifier in identifiers:
            tree.set(str(identifier), "mark", row_mark(identifier))
        update_count()

    def toggle(item):
        if not item or scope.get() != "custom":
            return
        identifier = int(item)
        if identifier in checked:
            checked.remove(identifier)
        else:
            checked.add(identifier)
        tree.set(item, "mark", row_mark(identifier))
        update_count()
        return "break"

    def mouse_toggle(event):
        if scope.get() == "custom" and tree.identify_region(event.x, event.y) == "cell":
            item = tree.identify_row(event.y)
            if item:
                tree.focus_set()
                tree.focus(item)
                tree.selection_set(item)
                return toggle(item)

    def write_report(preview):
        mode = scope.get()
        selected = chosen()
        if mode != "all" and not selected:
            return
        suffix = ""
        if mode == "group":
            group_id, name = group_choice()
            group_label = "Сотрудники без группы" if group_id is None else f"Группа «{name}»"
            caption = f"{group_label} · {len(selected)} чел."
            suffix = name
        elif len(selected) == 1 and mode != "all":
            caption = "Индивидуальный табель"
            suffix = selected[0]["name"]
        elif mode == "custom":
            caption = f"Выбранные сотрудники · {len(selected)} чел."
            suffix = "подборка"
        else:
            caption = ""
        try:
            report = select_print_sheet(sheet, None if mode == "all" else (row["id"] for row in selected), caption)
            if preview:
                preview_pdf(report)
                app.status.set("Макет открыт. Ctrl+P в программе PDF открывает печать.")
            else:
                safe = re.sub(r'[\\/:*?"<>|]+', " ", suffix)[:75].strip(" .")
                initial = f"Табель {sheet['year']:04}-{sheet['month']:02}" + (f" — {safe}" if safe else "")
                path = filedialog.asksaveasfilename(parent=window, title="Сохранить табель в PDF",
                                                   initialfile=f"{initial}.pdf", defaultextension=".pdf",
                                                   filetypes=(("PDF", "*.pdf"),))
                if not path:
                    return
                export_pdf(report, path)
                app.status.set(f"PDF сохранён · {Path(path).name}")
            window.destroy()
        except Exception as error:
            app.error(error, window, "Предпросмотр PDF" if preview else "Сохранить PDF")

    scope.trace_add("write", populate)
    query.trace_add("write", populate)
    group_combo.bind("<<ComboboxSelected>>", populate)
    tree.bind("<Button-1>", mouse_toggle)
    tree.bind("<space>", lambda _event: toggle(tree.focus()))
    populate()
    reveal(preview_button)
