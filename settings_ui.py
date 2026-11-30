"""Manage the local quick actions and calendar colors."""

import tkinter as tk
from tkinter import colorchooser, ttk

from schedules import (PALETTE, PALETTE_NAMES, default_actions, load_actions, load_palette,
                       normalize_action, save_settings, text_color)


def open_settings(app):
    from ui import actions, add_button, dialog, form_field

    window, body, reveal = dialog(app.root, "Настройки Табеля", width=865, height=510)
    presets = load_actions(app.store)
    palette = load_palette(app.store)
    notebook = ttk.Notebook(body)
    notebook.pack(fill="both", expand=True)

    quick = ttk.Frame(notebook, padding=12)
    notebook.add(quick, text="Быстрые отметки")
    ttk.Label(quick, text="Расположите самые частые отметки первыми. Состав отметки можно изменить двойным щелчком.",
              style="Muted.TLabel", wraplength=760).pack(anchor="w", pady=(0, 8))
    quick_footer = actions(quick)
    table = app.table(quick, (("name", "Отметка", 195, False), ("contents", "Что подставляется", 410, True)))

    def active():
        selection = table.selection()
        return int(selection[0]) if selection else None

    def show(selected=None):
        table.delete(*table.get_children())
        for i, preset in enumerate(presets):
            color = preset["color"]
            tag = f"preset-{i}"
            table.tag_configure(tag, background=color, foreground=text_color(color))
            description = app.describe_day(preset["entry"])
            table.insert("", "end", iid=str(i), values=(preset["name"], description), tags=(tag,))
        if selected is not None and 0 <= selected < len(presets):
            table.selection_set(str(selected))
            table.focus(str(selected))
            table.see(str(selected))

    def edit(index=None, duplicate=False):
        original = presets[index] if index is not None else {}
        title = "Изменить отметку" if index is not None and not duplicate else "Новая быстрая отметка"
        child, card, show_card = dialog(window, title, width=610)
        name = tk.StringVar(child, original.get("name", "") + (" (копия)" if duplicate else ""))
        fields = ttk.Frame(card)
        fields.pack(fill="x")
        fields.columnconfigure(1, weight=1)
        focus = form_field(fields, 0, "Название", name)
        color = tk.StringVar(child, original.get("color", PALETTE["work"]))

        def choose_color():
            _, chosen = colorchooser.askcolor(color=color.get(), parent=child, title="Цвет отметки")
            if chosen:
                color.set(chosen.upper())
                swatch.configure(background=chosen, foreground=text_color(chosen))

        ttk.Label(fields, text="Цвет кнопки").grid(row=1, column=0, sticky="w", pady=4)
        swatch = tk.Button(fields, textvariable=color, background=color.get(), foreground=text_color(color.get()),
                           relief="groove", command=choose_color, padx=10)
        swatch.grid(row=1, column=1, sticky="w", pady=4)
        ttk.Separator(card).pack(fill="x", pady=9)
        values = ttk.Frame(card)
        values.pack(fill="x")
        read, _ = app.day_fields(values, original.get("entry"), partial=True)
        ttk.Label(card, text="Дополнительные часы задавайте в нужной категории. Если РВ уже входит в явку, "
                            "используйте эту отметку в режиме добавления к готовой явке или укажите полный состав смены.",
                  wraplength=550, style="Muted.TLabel").pack(anchor="w", pady=(8, 0))

        def commit():
            try:
                preset = normalize_action({"name": name.get(), "color": color.get(), "entry": read()})
                destination = len(presets) if index is None or duplicate else index
                if any(i != destination and item["name"].casefold() == preset["name"].casefold()
                       for i, item in enumerate(presets)):
                    raise ValueError("Отметка с таким названием уже есть.")
                if destination == len(presets):
                    if len(presets) >= 40:
                        raise ValueError("Можно сохранить до 40 быстрых отметок.")
                    presets.append(preset)
                else:
                    presets[destination] = preset
                show(destination)
                child.destroy()
            except ValueError as error:
                app.error(error, child, title)

        footer = actions(card)
        add_button(footer, "Применить", commit, primary=True, side="right")
        add_button(footer, "Отмена", child.destroy, side="right")
        child.bind("<Return>", lambda _event: commit())
        show_card(focus)

    def selected_edit(duplicate=False):
        selected = active()
        if selected is not None:
            edit(selected, duplicate)

    def remove():
        selected = active()
        if selected is not None:
            del presets[selected]
            show(min(selected, len(presets) - 1))

    def move(direction):
        selected = active()
        if selected is not None and 0 <= selected + direction < len(presets):
            other = selected + direction
            presets[other], presets[selected] = presets[selected], presets[other]
            show(other)

    def reset_presets():
        presets[:] = default_actions()
        show(0)

    add_button(quick_footer, "Добавить", edit)
    add_button(quick_footer, "Изменить", selected_edit)
    add_button(quick_footer, "Копировать", lambda: selected_edit(duplicate=True))
    add_button(quick_footer, "Убрать", remove)
    add_button(quick_footer, "Выше", lambda: move(-1))
    add_button(quick_footer, "Ниже", lambda: move(1))
    add_button(quick_footer, "Стандартные", reset_presets, side="right")
    table.bind("<Double-Button-1>", lambda event: selected_edit() if table.identify_row(event.y) else None)
    table.bind("<Return>", lambda _event: selected_edit())
    show(0)

    colors = ttk.Frame(notebook, padding=12)
    notebook.add(colors, text="Цвета календаря")
    ttk.Label(colors, text="Коды и часы остаются видны для любой палитры. Щёлкните по цвету, чтобы изменить его.",
              style="Muted.TLabel", wraplength=760).pack(anchor="w", pady=(0, 8))
    grid = ttk.Frame(colors)
    grid.pack(fill="x")
    swatches = {}

    def paint():
        for key, swatch in swatches.items():
            colour = palette[key]
            swatch.configure(background=colour, foreground=text_color(colour), text=colour)

    def color_for(key):
        _, chosen = colorchooser.askcolor(color=palette[key], parent=window, title=PALETTE_NAMES[key])
        if chosen:
            palette[key] = chosen.upper()
            paint()

    for index, (key, label) in enumerate(PALETTE_NAMES.items()):
        ttk.Label(grid, text=label).grid(row=index, column=0, sticky="w", padx=(0, 20), pady=3)
        swatches[key] = tk.Button(grid, command=lambda item=key: color_for(item), relief="groove", width=13)
        swatches[key].grid(row=index, column=1, sticky="w", pady=3)
    paint()

    def reset_palette():
        palette.update(PALETTE)
        paint()

    add_button(actions(colors), "Стандартные цвета", reset_palette)

    def save():
        try:
            save_settings(app.store, presets, palette)
            app.refresh_settings()
            app.status.set("Настройки сохранены")
            window.destroy()
        except (ValueError, OSError) as error:
            app.error(error, window)

    footer = actions(body)
    button = add_button(footer, "Сохранить настройки", save, side="right", primary=True)
    add_button(footer, "Отмена", window.destroy, side="right")
    reveal(button)
