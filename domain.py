"""Working-time rules shared by the editor, the archive and the printout."""

from calendar import monthrange
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation
from operator import eq, ge, gt, le, lt
import re


MONTHS = dict(enumerate(("январь", "февраль", "март", "апрель", "май", "июнь",
                         "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь"), 1))
CODES = {
    "В": "Выходной", "ОТ": "Отпуск", "ОД": "Дополнительный отпуск",
    "Б": "Больничный", "Т": "Больничный без пособия", "ДО": "Отпуск без оплаты",
    "Б/С": "Без содержания",
    "ОЗ": "Отпуск без оплаты по закону", "К": "Командировка", "У": "Учебный отпуск",
    "Р": "Отпуск по беременности и родам", "ОЖ": "Отпуск по уходу за ребёнком",
    "ПР": "Прогул", "НН": "Причина отсутствия не выяснена", "ОВ": "Дополнительный выходной",
    "Г": "Государственные обязанности", "Я": "Явка", "Н": "Ночные часы",
    "РВ": "Работа в выходной или праздник", "С": "Сверхурочная работа",
    "0": "Отмечено без часов", "-": "Прочерк в источнике",
}
BUCKETS = ("regular", "night", "overtime", "holiday")
ABSENCES = frozenset(("ОТ", "ОД", "Б", "Т", "ДО", "Б/С", "ОЗ", "У", "Р", "ОЖ", "ПР", "НН", "Г"))
NONWORK_CODES = ABSENCES | {"В", "ОВ", "0"}
RULE_METRICS = (*BUCKETS, "total", "worked_days", "absences")
RULE_OPERATORS = {"gt": gt, "gte": ge, "lt": lt, "lte": le, "eq": eq}


def month_days(year, month):
    return monthrange(int(year), int(month))[1]


def calendar_kind(when, holidays):
    mark = holidays.get(when.day)
    if mark:
        return mark["kind"]
    return "weekend" if when.weekday() >= 5 else "workday"


def normalize_rule(rule):
    name = " ".join(str(rule.get("name", "")).split())
    scope, metric, op = (rule.get(key) for key in ("scope", "metric", "operator"))
    threshold, color = rule.get("threshold"), str(rule.get("color", "")).upper()
    if not name or len(name) > 80:
        raise ValueError("Укажите название правила длиной до 80 символов.")
    if scope not in ("cell", "employee", "day") or metric not in RULE_METRICS or op not in RULE_OPERATORS:
        raise ValueError("Проверьте область, показатель и условие правила.")
    if type(threshold) is not int or not 0 <= threshold <= 100_000_000:
        raise ValueError("Укажите неотрицательный порог для правила.")
    if not re.fullmatch(r"#[A-F0-9]{6}", color):
        raise ValueError("Выберите цвет в формате #RRGGBB.")
    return dict(name=name, scope=scope, metric=metric, operator=op, threshold=threshold,
                color=color, enabled=bool(rule.get("enabled", True)))


def rule_matches(rules, scope, totals):
    for rule in rules:
        if not rule["enabled"] or rule["scope"] != scope:
            continue
        measure = totals.get(rule["metric"], 0)
        if isinstance(measure, dict):
            measure = sum(measure.values())
        if RULE_OPERATORS[rule["operator"]](measure, rule["threshold"]):
            return rule
    return None


def format_hours(minutes):
    """Use decimal hours when exact to two places, otherwise hours and minutes."""
    number = int(minutes or 0)
    if number < 0:
        return "−" + format_hours(-number)
    hours, remainder = divmod(number, 60)
    if not remainder:
        return str(hours)
    if remainder % 3:
        return f"{hours}:{remainder:02}"
    return f"{hours},{(remainder * 100 // 60):02}".rstrip("0")


def parse_hours(text):
    value = str(text if text is not None else "").strip()
    if not value:
        return 0
    try:
        if ":" in value:
            match = re.fullmatch(r"(\d{1,2}):(\d{2})", value)
            if not match or int(match[2]) > 59:
                raise ValueError
            minutes = int(match[1]) * 60 + int(match[2])
        else:
            if not re.fullmatch(r"\d{1,2}(?:[.,]\d{1,2})?", value):
                raise ValueError
            minutes = int((Decimal(value.replace(",", ".")) * 60).quantize(Decimal(1), rounding="ROUND_HALF_UP"))
        if minutes > 24 * 60:
            raise ValueError
        return minutes
    except (ValueError, InvalidOperation):
        raise ValueError("Укажите от 0 до 24 часов, например 8,25 или 8:15.") from None


def normalize_day(data):
    clean = {}
    for key in BUCKETS:
        value = data.get(key, 0)
        if not isinstance(value, int) or not 0 <= value <= 1440:
            raise ValueError("В каждой категории должно быть от 0 до 24 часов.")
        clean[key] = value
    clean["holiday_included"] = bool(data.get("holiday_included") and clean["holiday"])
    clean["code"] = str(data.get("code") or "").strip().upper()
    clean["note"] = str(data.get("note") or "").strip()
    if len(clean["code"]) > 24 or "\n" in clean["code"]:
        raise ValueError("Код отметки должен помещаться в одной строке, до 24 символов.")
    return clean


def total_minutes(data):
    return sum(data.get(key, 0) for key in BUCKETS if key != "holiday" or not data.get("holiday_included"))


def day_label(data):
    if not data:
        return ""
    minutes = total_minutes(data)
    label = format_hours(minutes) if minutes else ""
    code = data.get("code", "")
    if code and not (label and code == "0"):
        label = f"{label} {code}".strip()
    if not label and data.get("holiday"):
        label = "РВ"
    return label or ("•" if data.get("note") else "")


def _empty_totals():
    result = dict.fromkeys(BUCKETS, 0)
    result.update(total=0, worked_days=0, marked_days=0, absences=Counter())
    return result


def _count_day(totals, data):
    for key in BUCKETS:
        totals[key] += data.get(key, 0)
    minutes = total_minutes(data)
    worked = bool(minutes or data.get("holiday"))
    totals["total"] += minutes
    totals["worked_days"] += int(worked)
    totals["marked_days"] += int(worked or bool(data.get("code")))
    if data.get("code") in ABSENCES:
        totals["absences"][data["code"]] += 1


def summarize(row):
    return totals_for_rows((row,))


def totals_for_rows(rows):
    result = _empty_totals()
    for row in rows:
        for data in row.get("days", {}).values():
            _count_day(result, data)
    return result


def daily_totals(rows):
    result = {}
    for row in rows:
        for day, data in row.get("days", {}).items():
            if day not in result:
                result[day] = _empty_totals()
            _count_day(result[day], data)
    return result


def day_findings(data):
    minutes = total_minutes(data)
    if minutes > 1440:
        yield "hours_limit", "суммарно больше 24 часов."
    if data.get("holiday_included") and data.get("holiday", 0) > data.get("regular", 0) + data.get("night", 0):
        yield "holiday_overlap", "часы РВ превышают явку и ночные, в которые они включены."
    if data.get("code") in NONWORK_CODES and (minutes or data.get("holiday")):
        yield "nonwork_with_hours", f"одновременно указаны часы и код {data['code']}."
    if data.get("code") and data["code"] not in CODES:
        yield "unknown_code", f"нестандартный код {data['code']}."


def check_sheet(sheet):
    issues = []
    rows = sheet.get("rows", [])
    if not rows:
        issues.append("Табель пока без сотрудников.")
    count = month_days(sheet["year"], sheet["month"])
    repeated = Counter(row["number"].strip() for row in rows if row.get("number", "").strip())
    for number, uses in repeated.items():
        if uses > 1:
            issues.append(f"Табельный номер {number} встречается в {uses} строках.")
    for row in rows:
        days = row.get("days", {})
        missing = count - summarize(row)["marked_days"]
        if missing:
            issues.append(f"{row['name']} — без отметки {missing} из {count} дней.")
        for day, data in sorted(days.items()):
            label = f"{row['name']}, {date(sheet['year'], sheet['month'], day):%d.%m}"
            issues.extend(f"{label} — {text}" for _, text in day_findings(data))
    return issues
