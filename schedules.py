"""Saved shortcuts and repeatable work patterns. Planning never writes a timesheet."""

from datetime import date
import json
import re
from uuid import uuid4

from domain import ABSENCES, BUCKETS, NONWORK_CODES, month_days, normalize_day, total_minutes


PALETTE = {
    "work": "#DDFAEF", "night": "#E4E2FA", "overtime": "#FFE8B7",
    "holiday": "#FFDCD5", "absence": "#FCE2EC", "off": "#E8EBF0", "weekend": "#E5E9F4",
}
PALETTE_NAMES = {
    "work": "Явка", "night": "Ночные часы", "overtime": "Сверхурочные",
    "holiday": "Работа в выходной или праздник (РВ)", "absence": "Неявка",
    "off": "Выходной или нулевая отметка", "weekend": "Суббота и воскресенье в календаре",
}


def day_kind(entry):
    code = entry.get("code", "")
    if code in ABSENCES:
        return "absence"
    if entry.get("holiday") or code == "РВ":
        return "holiday"
    if entry.get("overtime") or code == "С":
        return "overtime"
    if entry.get("night") or code == "Н":
        return "night"
    if entry.get("regular") or code in ("Я", "К"):
        return "work"
    if code in ("В", "ОВ", "0", "-"):
        return "off"
    return "absence" if code else ""


def _color(value):
    result = str(value or "").upper()
    if not re.fullmatch(r"#[A-F0-9]{6}", result):
        raise ValueError("Выберите цвет в формате #RRGGBB.")
    return result


def text_color(background):
    values = (int(background[i:i + 2], 16) / 255 for i in (1, 3, 5))
    luminance = sum(weight * (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4)
                    for weight, v in zip((0.2126, 0.7152, 0.0722), values))
    if luminance >= 0.26:
        return "#142539"
    # At the crossover, white and black each provide about 4.58:1 contrast.
    return "#FFFFFF" if luminance < 0.17913 else "#000000"


def default_actions():
    return [
        {"name": "Явка 8 ч", "color": PALETTE["work"], "entry": {"regular": 480}},
        {"name": "Выходной", "color": PALETTE["off"], "entry": {"code": "В"}},
        {"name": "Отпуск", "color": PALETTE["absence"], "entry": {"code": "ОТ"}},
        {"name": "Больничный", "color": PALETTE["absence"], "entry": {"code": "Б"}},
        {"name": "Ночная 8 ч", "color": PALETTE["night"], "entry": {"night": 480}},
        {"name": "Сверхурочные +2 ч", "color": PALETTE["overtime"], "entry": {"overtime": 120}},
        {"name": "РВ 8 ч", "color": PALETTE["holiday"], "entry": {"holiday": 480}},
        {"name": "Командировка", "color": PALETTE["work"], "entry": {"code": "К"}},
        {"name": "Без оплаты", "color": PALETTE["absence"], "entry": {"code": "ДО"}},
    ]


def _defaults_schedules():
    off = {"code": "В"}
    return [
        {"id": "weekly-5-2", "name": "5/2 · по 8 ч", "kind": "weekly", "anchor": "",
         "steps": [{"regular": 480}] * 5 + [off] * 2},
        {"id": "cycle-2-2", "name": "2/2 · по 12 ч", "kind": "cycle", "anchor": "",
         "steps": [{"regular": 720}] * 2 + [off] * 2},
        {"id": "cycle-2-2-675", "name": "2/2 · по 11 ч 15 мин", "kind": "cycle", "anchor": "",
         "steps": [{"regular": 675}] * 2 + [off] * 2},
        {"id": "cycle-4-4-675", "name": "4/4 · по 11 ч 15 мин", "kind": "cycle", "anchor": "",
         "steps": [{"regular": 675}] * 4 + [off] * 4},
        {"id": "day-night-2", "name": "День · ночь · два выходных", "kind": "cycle", "anchor": "",
         "steps": [{"regular": 720}, {"regular": 240, "night": 480}, off, off]},
        {"id": "24-3", "name": "Сутки · трое выходных", "kind": "cycle", "anchor": "",
         "steps": [{"regular": 960, "night": 480}, off, off, off]},
    ]


def _get_json(store, key, default):
    content = store.get_preference(key)
    return json.loads(content) if content is not None else default


def _set_json(store, key, value):
    store.set_preference(key, json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def _name(value):
    result = " ".join(str(value or "").split())
    if not 1 <= len(result) <= 64:
        raise ValueError("Укажите название длиной до 64 символов.")
    return result


def _valid_entry(data, partial=False):
    clean = normalize_day(data)
    if total_minutes(clean) > 1440:
        raise ValueError("Сумма рабочего времени за день должна быть не больше 24 часов.")
    if not partial and clean["holiday_included"] and clean["holiday"] > clean["regular"] + clean["night"]:
        raise ValueError("Включённые часы РВ не могут превышать явку и ночные часы этого дня.")
    if clean["code"] in NONWORK_CODES and (total_minutes(clean) or clean["holiday"]):
        raise ValueError("Выберите рабочие часы либо код отсутствия, выходного или нулевой отметки.")
    return clean


def normalize_action(data):
    day = _valid_entry(data.get("entry", {}), partial=True)
    if not any(day.values()):
        raise ValueError("Укажите в быстрой отметке часы, код или примечание.")
    return {"name": _name(data.get("name")), "color": _color(data.get("color") or PALETTE.get(day_kind(day), PALETTE["work"])),
            "entry": day}


def load_actions(store):
    return [normalize_action(item) for item in _get_json(store, "quick_actions", default_actions())]


def _valid_actions(actions):
    items = [normalize_action(action) for action in actions]
    if len(items) > 40:
        raise ValueError("Можно сохранить до 40 быстрых отметок.")
    if len({item["name"].casefold() for item in items}) != len(items):
        raise ValueError("Названия быстрых отметок должны отличаться.")
    return items


def save_actions(store, actions):
    items = _valid_actions(actions)
    _set_json(store, "quick_actions", items)
    return items


def load_palette(store):
    stored = _get_json(store, "day_palette", {})
    return {key: _color(stored.get(key, color)) for key, color in PALETTE.items()}


def save_settings(store, actions, colors):
    values = {
        "quick_actions": _valid_actions(actions),
        "day_palette": {key: _color(colors.get(key, color)) for key, color in PALETTE.items()},
    }
    store.set_preferences({key: json.dumps(value, ensure_ascii=False, separators=(",", ":")) for key, value in values.items()})


def _anchor(value):
    if not value:
        return ""
    clean = str(value).strip()
    try:
        return date.fromisoformat(clean).isoformat()
    except ValueError:
        raise ValueError("Укажите дату начала цикла в формате ГГГГ-ММ-ДД.") from None


def normalize_schedule(data):
    kind = data.get("kind")
    steps = [_valid_entry(item) for item in data.get("steps", [])]
    if kind not in ("weekly", "cycle"):
        raise ValueError("Выберите недельный или сменный график.")
    if kind == "weekly" and len(steps) != 7:
        raise ValueError("В недельном графике должно быть семь дней.")
    if kind == "cycle" and not 1 <= len(steps) <= 31:
        raise ValueError("Цикл должен содержать от 1 до 31 дня.")
    if not any(any(step.values()) for step in steps):
        raise ValueError("Заполните хотя бы один день графика.")
    return {"id": str(data.get("id") or uuid4()), "name": _name(data.get("name")), "kind": kind,
            "anchor": _anchor(data.get("anchor")) if kind == "cycle" else "", "steps": steps}


def load_schedules(store):
    return [normalize_schedule(item) for item in _get_json(store, "work_schedules", _defaults_schedules())]


def save_schedules(store, schedules):
    items = [normalize_schedule(item) for item in schedules]
    if len({item["id"] for item in items}) != len(items) or len({item["name"].casefold() for item in items}) != len(items):
        raise ValueError("Названия графиков должны отличаться.")
    _set_json(store, "work_schedules", items)
    return items


def _merge_day(old, extra):
    if old.get("holiday") and extra["holiday"] and bool(old.get("holiday_included")) != extra["holiday_included"]:
        raise ValueError("В одной ячейке смешиваются включённые и отдельные часы РВ. Уточните РВ в редакторе дня.")
    if old.get("code") in ABSENCES and (total_minutes(extra) or extra["holiday"]):
        raise ValueError("В ячейке стоит неявка. Для внесения часов выберите замену отметки.")
    if old.get("code") and extra["code"] and old["code"] != extra["code"] and old["code"] != "0":
        raise ValueError("В ячейке уже есть другой код. Замените отметку или измените код в редакторе дня.")
    result = {key: old.get(key, 0) + extra[key] for key in BUCKETS}
    result["holiday_included"] = extra["holiday_included"] if extra["holiday"] else old.get("holiday_included", False)
    result["code"] = extra["code"] or old.get("code", "")
    has_hours = bool(total_minutes(result) or result["holiday"])
    working_on_day_off = result["code"] in ("В", "ОВ") and bool(extra["holiday"])
    if has_hours and (result["code"] == "0" or working_on_day_off):
        result["code"] = ""
    result["note"] = "\n".join(dict.fromkeys(value for value in (old.get("note"), extra["note"]) if value))
    return _valid_entry(result)


def _plan(sheet, cell_entries, mode):
    if mode not in ("blank", "replace", "add"):
        raise ValueError("Выберите способ заполнения ячеек.")
    limit = month_days(sheet["year"], sheet["month"])
    all_rows = {row["id"]: row for row in sheet["rows"]}
    report = {"changes": {}, "rows": [], "skipped": 0, "replaced": 0, "added": 0, "total": 0,
              "previous_total": 0, "delta": 0, "worked_days": 0}
    for row_id, entries in cell_entries.items():
        row = all_rows.get(row_id)
        if row is None:
            raise ValueError("В выбранном табеле отсутствует один из сотрудников.")
        summary = {"id": row_id, "name": row["name"], "skipped": 0, "replaced": 0, "added": 0,
                   "total": 0, "previous_total": 0, "delta": 0, "worked_days": 0}
        for day, found in sorted(entries.items()):
            if not 1 <= day <= limit:
                raise ValueError(f"В выбранном месяце {limit} дней.")
            old = row["days"].get(day, {})
            if not any(found.values()) or (old and mode == "blank"):
                summary["skipped"] += 1
                continue
            try:
                new = _merge_day(old, found) if old and mode == "add" else _valid_entry(found)
            except ValueError as error:
                raise ValueError(f"{row['name']}, {day:02d}.{sheet['month']:02d}. {error}") from None
            if old and normalize_day(old) == new:
                summary["skipped"] += 1
                continue
            report["changes"].setdefault(row_id, {})[day] = new
            summary["replaced" if old else "added"] += 1
            summary["total"] += total_minutes(new)
            summary["previous_total"] += total_minutes(old)
            summary["worked_days"] += int(bool(total_minutes(new) or new.get("holiday")))
        summary["delta"] = summary["total"] - summary["previous_total"]
        for key in ("skipped", "replaced", "added", "total", "previous_total", "delta", "worked_days"):
            report[key] += summary[key]
        report["rows"].append(summary)
    return report


def plan_action(sheet, targets, action, mode="blank"):
    entry = normalize_action(action)["entry"]
    return _plan(sheet, {row_id: {day: entry for day in days} for row_id, days in targets.items()}, mode)


def _calendar_entries(template, dates, anchor, holidays):
    steps = template["steps"]
    if template["kind"] == "cycle":
        if not anchor:
            raise ValueError("Укажите календарную дату первого дня цикла.")
        first = date.fromisoformat(_anchor(anchor))
        return {day: steps[(when - first).days % len(steps)] for day, when in dates.items()}
    five_days = all(total_minutes(step) for step in steps[:5]) and not any(total_minutes(step) for step in steps[5:])
    same_shift = all(step == steps[0] for step in steps[:5])
    entries = {}
    for day, when in dates.items():
        calendar_entry = (holidays or {}).get(day, {}) if five_days else {}
        kind = calendar_entry.get("kind")
        if kind == "holiday":
            entries[day] = normalize_day({"code": "В"})
            continue
        weekday = calendar_entry.get("source_weekday", when.weekday())
        if same_shift and kind == "working" and weekday >= 5:
            weekday = 0
        entry = steps[weekday]
        shortened = calendar_entry.get("shortened_minutes", 0)
        if shortened:
            regular = max(0, entry["regular"] - shortened)
            night = max(0, entry["night"] - max(0, shortened - entry["regular"]))
            holiday = min(entry["holiday"], regular + night) if entry["holiday_included"] else entry["holiday"]
            entry = dict(entry, regular=regular, night=night, holiday=holiday)
            if not total_minutes(entry):
                entry = normalize_day({"code": "В", "note": entry["note"]})
        entries[day] = entry
    return entries


def schedule_minutes(year, month, profile, holidays=None):
    """Ordinary and night minutes in the full schedule, independent of personal absences."""
    template = normalize_schedule(profile)
    dates = {day: date(year, month, day) for day in range(1, month_days(year, month) + 1)}
    entries = _calendar_entries(template, dates, template["anchor"], holidays)
    return sum(entry["regular"] + entry["night"] for entry in entries.values())


def plan_schedule(sheet, template, row_ids, start, end, overwrite=False, anchors=None, protected=None, holidays=None):
    template = normalize_schedule(template)
    year, month = sheet["year"], sheet["month"]
    limit = month_days(year, month)
    if not 1 <= start <= end <= limit:
        raise ValueError(f"Укажите диапазон дней от 1 до {limit}.")
    dates = {day: date(year, month, day) for day in range(start, end + 1)}
    entries = {}
    for row_id in row_ids:
        blocked = (protected or {}).get(row_id, ())
        anchor = (anchors or {}).get(row_id) or template["anchor"]
        planned = _calendar_entries(template, dates, anchor, holidays)
        entries[row_id] = {day: {} if day in blocked else entry for day, entry in planned.items()}
    return _plan(sheet, entries, "replace" if overwrite else "blank")
