"""Compare two monthly payroll calculations using saved employee identities."""

from collections import defaultdict
from decimal import Decimal

from domain import summarize
from payroll_registry import _employees, build_payroll_registry


ZERO = Decimal(0)
BRIDGE = (
    ("gross", "Начислено", 1),
    ("tax", "НДФЛ", -1),
    ("withholding", "Прочие удержания", -1),
    ("advance", "Уже выплачено", -1),
)
ACCRUAL_LABELS = {
    "regular": "Явка",
    "night": "Ночные по ставке",
    "night_premium": "Доплата за ночные",
    "overtime": "Сверхурочные",
    "holiday": "Работа в выходные и праздники",
    "holiday_premium": "Доплата за РВ внутри смены",
    "regional": "Районный коэффициент и надбавка",
}
FACTS = (
    ("total", "Учтено времени", "hours"),
    ("regular", "Явка", "hours"),
    ("night", "Ночные", "hours"),
    ("overtime", "Сверхурочные", "hours"),
    ("holiday", "Часы РВ", "hours"),
    ("hourly_rate", "Расчётная ставка за час, ₽", "money"),
    ("benefit_sfr", "Пособие СФР до НДФЛ, ₽ · справочно", "money"),
)


def _scope(sheet):
    return tuple(" ".join((sheet.get(key) or "").casefold().replace("ё", "е").split())
                 for key in ("organization", "department"))


def _month(sheet):
    return sheet["year"], sheet["month"]


def comparison_candidates(current, archive):
    scope = _scope(current)
    return sorted((item for item in archive if _month(item) < _month(current) and _scope(item) == scope),
                  key=lambda item: (_month(item), item["id"]), reverse=True)


def default_comparison(candidates, linked_id=None):
    if linked_id is not None and any(item["id"] == linked_id for item in candidates):
        return linked_id
    if candidates and (len(candidates) == 1 or _month(candidates[0]) != _month(candidates[1])):
        return candidates[0]["id"]
    return None


def _identity(entry, side):
    row = entry["employee"]
    if row.get("person_id") is not None:
        return "person", row["person_id"]
    return side, row["id"]


def _index(entries, side):
    result = defaultdict(list)
    for entry in entries:
        result[_identity(entry, side)].append(entry)
    return result


def _amounts(result):
    grouped = defaultdict(Decimal)
    for item in result["line_details"]:
        kind, title = item["kind"], item["label"]
        if kind == "benefit":
            prefix = title.partition(" · ")[0]
            if prefix == "Отпускные":
                title = "Отпускные"
            elif prefix == "Больничный":
                title = "Больничный за счёт работодателя"
        name = ACCRUAL_LABELS.get(kind, title)
        grouped[kind, name] += item["amount"]
    return grouped


def _delta(old, new):
    return new - old if old is not None and new is not None else None


def _facts(prior, current):
    def sources(entry):
        if not entry:
            return {}, {}
        calculation = entry["result"] or {}
        return calculation.get("hours") or summarize(entry["employee"]), calculation

    def value(hours, calculation, key, unit):
        if unit == "hours":
            return hours.get(key)
        if key == "benefit_sfr":
            return sum((amount for _, amount in calculation["benefit_sfr"]), ZERO) if calculation else None
        return calculation.get(key)

    prior_hours, prior_pay = sources(prior)
    current_hours, current_pay = sources(current)
    rows = []
    for key, title, unit in FACTS:
        old = value(prior_hours, prior_pay, key, unit)
        new = value(current_hours, current_pay, key, unit)
        if key == "benefit_sfr" and not (old or new):
            continue
        rows.append(dict(title=title, unit=unit, old=old, new=new, delta=_delta(old, new)))
    return rows


def _problem(entry, period):
    details = entry["issues"]
    if details:
        return f"{period} · {details[0]}"
    return f"{period} · рассчитайте сумму сотрудника."


def _row(prior, current, label):
    previous = prior[0] if len(prior) == 1 else None
    present = current[0] if len(current) == 1 else None
    result = dict(employee=label["employee"], previous=previous, current=present,
                  before=None, after=None, delta=None, status="", note="", bridge=[], accruals=[], facts=[])
    for entry, key in ((previous, "before"), (present, "after")):
        if entry and entry["status"] == "ready":
            result[key] = entry["result"]["due"]

    if len(prior) > 1 or len(current) > 1:
        result.update(status="ambiguous", note="У сотрудника несколько строк в одном из табелей. Сверьте состав.")
        return result

    result["facts"] = _facts(previous, present)
    if not previous:
        status = "current_only"
        note = ("Сверьте карточку сотрудника, чтобы связать записи между месяцами."
                if present["employee"].get("person_id") is None else "Сотрудник есть только в открытом табеле.")
    elif not present:
        status = "previous_only"
        note = ("Сверьте карточку сотрудника, чтобы связать записи между месяцами."
                if previous["employee"].get("person_id") is None else "Сотрудник есть только в выбранном прошлом табеле.")
    elif previous["status"] != "ready" or present["status"] != "ready":
        status = "incomplete"
        note = " ".join(_problem(entry, period) for entry, period in (
            (previous, "Прошлый месяц"), (present, "Текущий месяц")) if entry["status"] != "ready")
    else:
        old, new = previous["result"], present["result"]
        before, after = _amounts(old), _amounts(new)
        bridge = [dict(title=title, old=old[key], new=new[key], effect=sign * (new[key] - old[key]))
                  for key, title, sign in BRIDGE]
        accruals = []
        for key in dict.fromkeys([*before, *after]):
            earlier, later = before.get(key, ZERO), after.get(key, ZERO)
            if earlier != later:
                title = f"Доплата · {key[1]}" if key[0] == "extra" else key[1]
                accruals.append(dict(title=title, old=earlier, new=later, delta=later - earlier))
        difference = new["due"] - old["due"]
        if (sum((item["effect"] for item in bridge), ZERO) != difference
                or sum((item["delta"] for item in accruals), ZERO) != new["gross"] - old["gross"]):
            raise ValueError("Суммы сравнения расходятся. Проверьте оба расчёта.")
        changed = (any(item["effect"] for item in bridge) or bool(accruals)
                   or any(item["delta"] for item in result["facts"]))
        status, note = ("changed", "") if changed else ("same", "В суммах, часах и расчётной ставке изменений нет.")
        result.update(bridge=bridge, accruals=accruals, delta=difference,
                      previous_take_home=old["take_home"], current_take_home=new["take_home"])
    return result | {"status": status, "note": note}


def build_payroll_comparison(current, previous, inputs_loader, *, scope="all", group_id=None):
    if _scope(current) != _scope(previous) or _month(previous) >= _month(current):
        raise ValueError("Выберите более ранний табель этой же организации и подразделения.")
    scoped, caption = _employees(current, scope, group_id)
    allowed = {row["id"] for row in scoped}
    now = build_payroll_registry(current, inputs_loader)["rows"]
    then = build_payroll_registry(previous, inputs_loader)["rows"]
    index_before, index_now = _index(then, "previous"), _index(now, "current")
    labels = {_identity(entry, "current"): entry for entry in now if entry["employee"]["id"] in allowed}
    if scope == "all":
        for entry in then:
            labels.setdefault(_identity(entry, "previous"), entry)
    rows = [_row(index_before.get(key, []), index_now.get(key, []), entry) for key, entry in labels.items()]
    compared = [row for row in rows if row["delta"] is not None]
    return dict(scope=caption, rows=rows, count=len(rows), compared=len(compared),
                changed=sum(row["status"] == "changed" for row in compared),
                payable_before=sum((max(ZERO, row["before"]) for row in compared), ZERO) if compared else None,
                payable_after=sum((max(ZERO, row["after"]) for row in compared), ZERO) if compared else None)
