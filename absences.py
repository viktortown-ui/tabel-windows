"""Calendar rules for recorded annual leave and sick leave."""

from datetime import date, timedelta


FEDERAL_HOLIDAYS = {(1, day): "Новогодние каникулы" for day in range(1, 9)} | {
    (1, 7): "Рождество Христово", (2, 23): "День защитника Отечества",
    (3, 8): "Международный женский день", (5, 1): "Праздник Весны и Труда",
    (5, 9): "День Победы", (6, 12): "День России", (11, 4): "День народного единства",
}
ABSENCE_NAMES = {"ОТ": "Ежегодный оплачиваемый отпуск", "Б": "Больничный"}


def federal_holidays(year, month):
    if year < 2013:
        return {}
    return {day: {"name": title, "kind": "holiday"}
            for (number, day), title in FEDERAL_HOLIDAYS.items() if number == month}


def normalize_period(data):
    try:
        start, end = (date.fromisoformat(str(data[key])) for key in ("start_on", "end_on"))
    except (KeyError, ValueError):
        raise ValueError("Укажите даты начала и окончания периода.") from None
    if not 1900 <= start.year <= end.year <= 2200 or end < start:
        raise ValueError("Дата окончания должна быть не раньше начала, годы с 1900 по 2200.")
    if (end - start).days >= 3660:
        raise ValueError("Выберите период длительностью менее десяти лет.")
    code = data.get("code")
    if code not in ABSENCE_NAMES:
        raise ValueError("Выберите отпуск или больничный.")
    note = str(data.get("note") or "").strip()
    if len(note) > 500:
        raise ValueError("Примечание должно быть не длиннее 500 символов.")
    return {"code": code, "start_on": start.isoformat(), "end_on": end.isoformat(), "note": note}


def included_days(period, extra_holidays=()):
    start = date.fromisoformat(period["start_on"])
    end = date.fromisoformat(period["end_on"])
    all_days = (start + timedelta(days=offset) for offset in range((end - start).days + 1))
    return [day for day in all_days if period["code"] == "Б" or
            (day not in extra_holidays and not (day.year >= 2013 and (day.month, day.day) in FEDERAL_HOLIDAYS))]
