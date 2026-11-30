"""Assign shared work conditions directly in the open timesheet."""

from datetime import date
from tkinter import ttk

from bulk_conditions_ui import edit_bulk_conditions
from ui import FONT, actions, add_button, dialog, period_text


def open_current_conditions(app):
    sheet = app.sheet
    rows = [entry["record"] for entry in app.grid.rows]

    def review(conditions):
        plan = app.store.preview_month_conditions(sheet["id"], conditions)
        result = preview(app, editor.window, sheet, conditions, plan)
        if result is None:
            return False
        app.undo_data = app.undo_profiles = None
        app.reload(f"Условия сохранены у {result['employees']} · новых отметок {result['added']} · защищено {result['protected']}")
        return True

    editor = edit_bulk_conditions(app, app.root, rows, sheet["year"], sheet["month"], review)
    return editor


def preview(app, parent, sheet, conditions, plan):
    window, body, reveal = dialog(parent, "Предпросмотр условий", width=780, height=420)
    ttk.Label(body, text=f"Предпросмотр условий · {period_text(sheet)}", font=(FONT, 15, "bold")).pack(anchor="w")
    ttk.Label(body, text=f"Сотрудников {plan['employees']} · новых отметок {plan['added']} · защищено {plan['protected']}",
              wraplength=730).pack(anchor="w", pady=(8, 4))
    summary = "Пустые дни заполнятся по выбранному графику. Уже внесённые часы, коды и примечания сохранятся."
    if plan["absences"]:
        summary += f" Среди новых отметок дней отсутствия — {plan['absences']}."
    ttk.Label(body, text=summary, style="Muted.TLabel", wraplength=730).pack(anchor="w", pady=(0, 8))
    result = None

    def apply():
        nonlocal result
        save.state(["disabled"])
        try:
            result = app.store.apply_month_conditions(sheet["id"], conditions)
        except Exception as error:
            save.state(["!disabled"])
            app.error(error, window, "Условия для сотрудников")
            return
        window.destroy()

    footer = actions(body)
    save = add_button(footer, "Применить и заполнить", apply, side="right", primary=True)
    add_button(footer, "Назад", window.destroy, side="right", compact=True)
    details = ttk.Label(body, style="Muted.TLabel", wraplength=725)
    details.pack(side="bottom", fill="x", pady=(7, 0))
    table = app.table(body, (("name", "Сотрудник", 148, True), ("position", "Должность", 115, True),
                             ("schedule", "График", 128, True), ("pay", "Оплата", 92, True),
                             ("added", "Новых", 68, False), ("protected", "Защищено", 87, False)))
    for key in ("added", "protected"):
        table.column(key, anchor="e")

    captions = {}
    for entry in plan["rows"]:
        row_id = entry["row_id"]
        assigned = conditions[row_id]
        position = assigned.get("position", "")
        profile = assigned.get("profile", {})
        schedule = profile.get("name", "")
        pay = assigned.get("pay", {})
        salary = pay.get("pay_mode") == "salary"
        rate = f"{pay['rate']} {'₽' if salary else '₽/ч'}" if pay else ""
        table.insert("", "end", iid=str(row_id), values=(entry["name"], position or "—", schedule or "—",
                     rate or "—", entry["added"], entry["protected"]))
        parts = [entry["name"], position, schedule, rate]
        if anchor := profile.get("anchor"):
            parts.append(f"первый день цикла {date.fromisoformat(anchor):%d.%m.%Y}")
        if salary and pay.get("norm_hours"):
            parts.append(f"норма {pay['norm_hours']} ч")
        captions[str(row_id)] = " · ".join(filter(None, parts))

    def update_detail(_event=None):
        row_ids = table.selection()
        details.configure(text=captions[row_ids[0]] if row_ids else "")

    table.bind("<<TreeviewSelect>>", update_detail)
    if items := table.get_children():
        table.selection_set(items[0])
        table.focus(items[0])
        update_detail()
    reveal(table)
    parent.wait_window(window)
    return result
