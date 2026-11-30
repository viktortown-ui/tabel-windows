"""Reusable position-specific schedule and payroll defaults."""

import json
from uuid import uuid4

from domain import format_hours
from payroll import _duration, _number


PREFERENCE = "position_defaults"
PAY_MODES = {"hourly": "Почасовая оплата", "salary": "Месячный оклад"}
SUPPLEMENTS = (
    ("night_pct", "Доплата за ночные, %", 1000),
    ("ot_first", "Первые сверхурочные, коэффициент", 20),
    ("ot_next", "Последующие сверхурочные, коэффициент", 20),
    ("holiday_factor", "Работа в выходной или праздник, коэффициент", 20),
    ("injury_pct", "Тариф на травматизм, %", 100),
)
COEFFICIENTS = frozenset(("ot_first", "ot_next", "holiday_factor"))


def _decimal_text(value, label, maximum):
    number = _number(value, label, maximum=maximum)
    return format(number.normalize(), "f") if number is not None else ""


def normalize_position(entry):
    name = " ".join(str(entry.get("name") or "").split())
    if not name:
        raise ValueError("Введите название должности.")
    mode = entry.get("pay_mode", "hourly")
    if mode not in PAY_MODES:
        raise ValueError("Выберите почасовую оплату или оклад.")
    from_schedule = entry.get("norm_from_schedule", False)
    if not isinstance(from_schedule, bool):
        raise ValueError("Проверьте вариант месячной нормы у должности.")
    from_schedule = mode == "salary" and from_schedule
    norm = None
    if mode == "salary" and not from_schedule:
        norm = _duration(entry.get("norm_hours"), "Месячная норма")
        if norm == 0:
            raise ValueError("Для оклада месячная норма должна быть больше нуля.")
    rate_label = "Ставка за час" if mode == "hourly" else "Оклад за норму"
    rate = _decimal_text(entry.get("rate"), rate_label, 1_000_000_000)
    clean = {"id": str(entry.get("id") or uuid4().hex), "name": name,
             "template_id": str(entry.get("template_id") or "").strip(), "pay_mode": mode, "rate": rate,
             "norm_hours": format_hours(norm) if norm is not None else "", "norm_from_schedule": from_schedule}
    for key, label, maximum in SUPPLEMENTS:
        number = _number(entry.get(key), label, maximum=maximum)
        if key in COEFFICIENTS and number is not None and number < 1:
            raise ValueError(f"{label}. Коэффициент должен быть не меньше 1.")
        clean[key] = format(number.normalize(), "f") if number is not None else ""
    return clean


def _validated(entries):
    if not isinstance(entries, (list, tuple)) or any(not isinstance(entry, dict) for entry in entries):
        raise ValueError("В справочнике должностей обнаружен неверный формат.")
    result = [normalize_position(entry) for entry in entries]
    if len({entry["name"].casefold() for entry in result}) != len(result):
        raise ValueError("Должность с таким названием уже есть.")
    if len({entry["id"] for entry in result}) != len(result):
        raise ValueError("В справочнике повторяются записи должностей.")
    return result


def load_positions(store):
    try:
        entries = json.loads(store.get_preference(PREFERENCE, "[]"))
    except (TypeError, ValueError):
        raise ValueError("Не удалось прочитать справочник должностей из базы.") from None
    if isinstance(entries, list) and any(isinstance(entry, dict) and not entry.get("id") for entry in entries):
        raise ValueError("В сохранённой должности отсутствует идентификатор.")
    return _validated(entries)


def save_positions(store, entries):
    result = _validated(entries)
    store.set_preference(PREFERENCE, json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return result


def position_pay_inputs(position):
    """Convert shared defaults into input keys used by the payroll calculator."""
    values = normalize_position(position)
    keys = ("pay_mode", "rate", "norm_hours", *(key for key, _, _ in SUPPLEMENTS))
    return {key: values[key] for key in keys if values[key]}
