"""Windows editor for shared position defaults."""

import tkinter as tk
from tkinter import messagebox, ttk

from positions import PAY_MODES, SUPPLEMENTS, load_positions, save_positions
from schedules import load_schedules


FIELD_LABELS = {
    "night_pct": "Ночные, %", "ot_first": "Первые сверхурочные, коэфф.",
    "ot_next": "Последующие сверхурочные, коэфф.", "holiday_factor": "Выходные и праздники, коэфф.",
    "injury_pct": "Тариф на травматизм, %",
}


def open_positions(app, parent=None):
    """Open the position editor and return after the modal is closed."""
    try:
        editor = PositionDialog(app, parent or app.root)
    except ValueError as error:
        app.error(error, parent, "Должности и условия оплаты")
        return
    editor.show()


class PositionDialog:
    def __init__(self, app, parent):
        from ui import actions, add_button, dialog

        self.app = app
        self.entries = load_positions(app.store)
        self.templates = load_schedules(app.store)
        self.template_names = {item["id"]: item["name"] for item in self.templates}
        width = min(870, max(640, app.root.winfo_screenwidth() - 42))
        height = min(540, max(390, app.root.winfo_screenheight() - 84))
        self.window, body, self.reveal = dialog(parent, "Должности и условия оплаты", width=width, height=height)
        self.window.minsize(min(760, width), min(370, height))
        footer = actions(body)
        self.add = add_button(footer, "Добавить", self.edit, primary=True)
        self.edit_button = add_button(footer, "Изменить", lambda: self.edit(self.selected()))
        self.copy_button = add_button(footer, "Дублировать", lambda: self.edit(self.selected(), duplicate=True))
        self.delete_button = add_button(footer, "Удалить…", self.delete)
        add_button(footer, "Закрыть", self.window.destroy, side="right")

        ttk.Label(body, text="Выберите должность при добавлении сотрудника, чтобы подставить график и общие условия оплаты.",
                  style="Muted.TLabel", wraplength=width - 55).pack(anchor="w", pady=(0, 8))
        self.status = tk.StringVar(self.window)
        ttk.Label(body, textvariable=self.status, style="Muted.TLabel", wraplength=width - 55).pack(
            side="bottom", anchor="w", pady=(7, 0))
        self.table = app.table(body, (("name", "Должность", 195, True), ("schedule", "График", 165, True),
                                      ("mode", "Вид оплаты", 135, False), ("rate", "Ставка / оклад", 100, False),
                                      ("norm", "Месячная норма", 113, False)))
        self.table.bind("<<TreeviewSelect>>", lambda _event: self.update_buttons())
        self.table.bind("<Double-1>", self.open_row)
        self.table.bind("<Return>", self.open_row)
        self.refresh()

    def show(self):
        self.reveal(self.table if self.entries else self.add)
        self.window.wait_window()

    def selected(self):
        selection = self.table.selection()
        return selection[0] if selection else None

    def update_buttons(self):
        state = ["!disabled"] if self.selected() else ["disabled"]
        for button in (self.edit_button, self.copy_button, self.delete_button):
            button.state(state)

    def open_row(self, event):
        row = self.table.identify_row(event.y) if event.type == tk.EventType.ButtonPress else self.selected()
        if row:
            self.edit(row)
        return "break"

    def refresh(self, selected=None, message=""):
        self.table.delete(*self.table.get_children())
        for item in self.entries:
            template_id = item["template_id"]
            template = self.template_names.get(template_id, "Шаблон недоступен" if template_id else "—")
            rate = item["rate"].replace(".", ",")
            if rate:
                rate += " ₽/ч" if item["pay_mode"] == "hourly" else " ₽"
            norm = "По графику" if item["norm_from_schedule"] else (item["norm_hours"] or "—")
            self.table.insert("", "end", iid=item["id"], values=(item["name"], template, PAY_MODES[item["pay_mode"]], rate or "—", norm))
        if self.entries:
            selected = selected if selected and self.table.exists(selected) else self.entries[0]["id"]
            self.table.selection_set(selected)
            self.table.focus(selected)
            self.table.see(selected)
        self.status.set(message or ("" if self.entries else "Справочник пока пуст. Нажмите «Добавить», чтобы создать первую должность."))
        self.update_buttons()

    def delete(self):
        selected = self.selected()
        item = next((entry for entry in self.entries if entry["id"] == selected), None)
        if not item or not messagebox.askyesno("Удалить должность", f"Удалить «{item['name']}» из справочника?", parent=self.window):
            return
        try:
            self.entries = save_positions(self.app.store, [entry for entry in self.entries if entry["id"] != selected])
        except (OSError, ValueError) as error:
            self.app.error(error, self.window, "Должности и условия оплаты")
            return
        self.refresh(message="Должность удалена из справочника.")

    def edit(self, identifier=None, duplicate=False):
        from ui import actions, add_button, dialog

        original = next((entry for entry in self.entries if entry["id"] == identifier), {})
        replacing = bool(original and not duplicate)
        title = "Изменить должность" if replacing else "Новая должность"
        card, body, reveal = dialog(self.window, title, width=700)
        footer = actions(body)

        form = ttk.Frame(body)
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)
        form.columnconfigure(3, weight=1)
        name = tk.StringVar(card, original.get("name", "") + (" (копия)" if duplicate else ""))
        template_choice = tk.StringVar(card)
        pay_mode = tk.StringVar(card, PAY_MODES[original.get("pay_mode", "hourly")])
        from_schedule = tk.BooleanVar(card, original.get("norm_from_schedule", False))
        values = {key: tk.StringVar(card, original.get(key, "")) for key in ("rate", "norm_hours", *FIELD_LABELS)}
        suggestions = sorted({row["position"] for row in (self.app.sheet or {}).get("rows", []) if row.get("position")}, key=str.casefold)

        ttk.Label(form, text="Название должности").grid(row=0, column=0, sticky="w", padx=(0, 10), pady=4)
        focus = ttk.Combobox(form, textvariable=name, values=suggestions)
        focus.grid(row=0, column=1, columnspan=3, sticky="ew", pady=4)

        options = [("", "Без шаблона"), *((item["id"], item["name"]) for item in self.templates)]
        prior = original.get("template_id", "")
        if prior and prior not in self.template_names:
            options.append((prior, "Прежний шаблон недоступен"))
        ttk.Label(form, text="График по умолчанию").grid(row=1, column=0, sticky="w", padx=(0, 10), pady=4)
        template_box = ttk.Combobox(form, textvariable=template_choice, values=[caption for _, caption in options], state="readonly")
        template_box.grid(row=1, column=1, columnspan=3, sticky="ew", pady=4)
        template_box.current(next(i for i, (key, _) in enumerate(options) if key == prior))

        ttk.Label(form, text="Вид оплаты").grid(row=2, column=0, sticky="w", padx=(0, 10), pady=4)
        mode_box = ttk.Combobox(form, textvariable=pay_mode, values=list(PAY_MODES.values()), state="readonly", width=17)
        mode_box.grid(row=2, column=1, sticky="ew", pady=4)
        rate_label = tk.StringVar(card)
        ttk.Label(form, textvariable=rate_label).grid(row=2, column=2, sticky="w", padx=(14, 9), pady=4)
        ttk.Entry(form, textvariable=values["rate"], width=12).grid(row=2, column=3, sticky="ew", pady=4)

        ttk.Label(form, text="Месячная норма, ч").grid(row=3, column=0, sticky="w", padx=(0, 10), pady=4)
        norm = ttk.Entry(form, textvariable=values["norm_hours"], width=13)
        norm.grid(row=3, column=1, sticky="ew", pady=4)
        derive = ttk.Checkbutton(form, text="Брать норму из графика", variable=from_schedule)
        derive.grid(row=3, column=2, columnspan=2, sticky="w", padx=(14, 0), pady=4)

        ttk.Separator(body).pack(fill="x", pady=9)
        supplements = ttk.Frame(body)
        supplements.pack(fill="x")
        supplements.columnconfigure(1, weight=1)
        supplements.columnconfigure(3, weight=1)
        for index, (field, _, _) in enumerate(SUPPLEMENTS):
            row, column = divmod(index, 2)
            ttk.Label(supplements, text=FIELD_LABELS[field]).grid(row=row, column=column * 2, sticky="w",
                                                                  padx=(14 if column else 0, 9), pady=4)
            ttk.Entry(supplements, textvariable=values[field], width=10).grid(row=row, column=column * 2 + 1, sticky="ew", pady=4)

        ttk.Label(body, text="Для пустых доплат используются параметры расчёта по умолчанию. "
                            "НДФЛ, удержания и начисления за оплачиваемые неявки задаются в расчёте сотрудника.",
                  wraplength=655, style="Muted.TLabel").pack(anchor="w", pady=(9, 0))

        def update_mode(*_args):
            salary = pay_mode.get() == PAY_MODES["salary"]
            rate_label.set("Оклад, ₽" if salary else "Ставка, ₽/ч")
            derive.state(["!disabled"] if salary else ["disabled"])
            norm.state(["!disabled"] if salary and not from_schedule.get() else ["disabled"])

        def save():
            try:
                entry = {key: value.get() for key, value in values.items()}
                entry.update(name=name.get(), pay_mode=next(key for key in PAY_MODES if PAY_MODES[key] == pay_mode.get()),
                             template_id=options[template_box.current()][0], norm_from_schedule=from_schedule.get())
                pending = list(self.entries)
                if replacing:
                    entry["id"] = identifier
                    index = next(i for i, value in enumerate(pending) if value["id"] == identifier)
                    pending[index] = entry
                else:
                    index = len(pending)
                    pending.append(entry)
                self.entries = save_positions(self.app.store, pending)
            except (OSError, ValueError) as error:
                self.app.error(error, card, title)
                return
            self.refresh(self.entries[index]["id"], "Условия должности сохранены.")
            card.destroy()

        add_button(footer, "Сохранить", save, primary=True, side="right")
        add_button(footer, "Отмена", card.destroy, side="right")
        pay_mode.trace_add("write", update_mode)
        from_schedule.trace_add("write", update_mode)
        update_mode()
        reveal(focus)
