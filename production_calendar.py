"""Russian production calendar for a Monday–Friday working week."""

from calendar import monthrange
from datetime import date, timedelta

from absences import FEDERAL_HOLIDAYS, federal_holidays


# Government decrees No. 1314 (2024), 1335 (2025), 1466 (2026), and 1187 (2027).
# Includes weekend collisions under Art. 112 of the Labor Code.
# Official annual lists: https://www.cbr.ru/other/holidays/
TRANSFERRED_DAYS_OFF = {
    2024: {(4, 29), (4, 30), (5, 10), (12, 30), (12, 31)},
    2025: {(5, 2), (5, 8), (6, 13), (11, 3), (12, 31)},
    2026: {(1, 9), (3, 9), (5, 11), (12, 31)},
    2027: {(2, 22), (5, 3), (5, 10), (6, 14), (11, 5), (12, 31)},
}

# The former weekend uses the schedule of the weekday it replaces (Order No. 588н).
WORKING_WEEKENDS = {
    2024: {(4, 27): (4, 29), (11, 2): (4, 30), (12, 28): (12, 30)},
    2025: {(11, 1): (11, 3)},
    2027: {(2, 20): (2, 22)},
}


def production_calendar(year, month, overrides=None):
    entries = federal_holidays(year, month)
    if year not in TRANSFERRED_DAYS_OFF:
        return entries | (overrides or {})

    transfers = WORKING_WEEKENDS.get(year, {})
    for day in range(1, monthrange(year, month)[1] + 1):
        month_day = month, day
        if day in entries:
            continue
        if month_day in TRANSFERRED_DAYS_OFF[year]:
            entries[day] = {"kind": "holiday", "name": "Перенесённый выходной", "transferred": True}
            continue
        when = date(year, month, day)
        moved_to = transfers.get(month_day)
        if when.weekday() >= 5 and moved_to is None:
            continue
        original_workday = date(year, *moved_to) if moved_to else when
        next_day = original_workday + timedelta(days=1)
        shortened = (next_day.month, next_day.day) in FEDERAL_HOLIDAYS
        if moved_to:
            name = f"Рабочий день за {original_workday:%d.%m}"
            if shortened:
                name += " · на 1 ч короче"
            entries[day] = {"kind": "working", "name": name, "transferred": True,
                            "source_weekday": original_workday.weekday()}
        elif shortened:
            entries[day] = {"kind": "working", "name": "Предпраздничный день · на 1 ч короче"}
        if shortened:
            entries[day]["shortened_minutes"] = 60

    for day, mark in (overrides or {}).items():
        source_weekday = entries.get(day, {}).get("source_weekday")
        # A full working day still follows the weekday it replaces.
        entries[day] = (dict(mark, source_weekday=source_weekday)
                        if mark["kind"] == "working" and source_weekday is not None else mark)
    return entries


def calendar_mark(record):
    """Compact mark for a calendar cell or a timesheet header."""
    if not record:
        return ""
    if record["kind"] == "holiday":
        return "В" if record.get("transferred") else "П"
    if record.get("shortened_minutes"):
        return "−1"
    return "Р"
