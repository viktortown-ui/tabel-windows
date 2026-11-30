"""Monthly payroll reporting, based on one timesheet and its saved calculations."""

from decimal import Decimal

from payroll import calculate_payroll


REGISTRY_FIELDS = (
    ("worked_minutes", "Часы"), ("gross", "Начислено"), ("tax", "НДФЛ"),
    ("withholding", "Прочие удержания"), ("deductions", "Удержано всего"),
    ("take_home", "На руки за месяц"), ("advance", "Уже выплачено"), ("due", "Осталось выплатить"),
)
EMPLOYER_FIELDS = (
    ("insurance", "Единые взносы"), ("injury", "На травматизм"),
    ("additional", "Дополнительные взносы"), ("employer_cost", "Расход работодателя"),
)
MONEY_FIELDS = tuple(key for key, _ in REGISTRY_FIELDS if key != "worked_minutes")


def payroll_status(result):
    if result is None or any(result.get(key) is None for key in MONEY_FIELDS):
        return "missing"
    return "ready"


def _verify_amounts(result):
    gross, tax, withholding, advance = (result[key] for key in ("gross", "tax", "withholding", "advance"))
    if (sum((amount for _, amount in result["lines"]), Decimal(0)) != gross
            or tax + withholding != result["deductions"]
            or gross - result["deductions"] != result["take_home"]
            or result["take_home"] - advance != result["due"]):
        raise ValueError("Суммы начислений, удержаний и выплаты не сходятся. Пересчитайте сотрудника.")
    values = tuple(result.get(key) for key in ("insurance", "injury", "additional"))
    if all(value is not None for value in values) and result.get("employer_cost") != gross + sum(values):
        raise ValueError("Сумма взносов не сходится с расходом работодателя. Пересчитайте сотрудника.")


def require_pay_slip(result):
    if payroll_status(result) != "ready":
        issues = result.get("missing", []) if result else []
        detail = "\n" + "\n".join(issues) if issues else ""
        raise ValueError(f"Для листка заполните расчёт начислений и удержаний сотрудника.{detail}")
    _verify_amounts(result)
    if result["withholding"] and not result.get("withholding_basis", "").strip():
        raise ValueError("Укажите основание для прочих удержаний в расчёте сотрудника и сохраните его.")
    return result


def _employees(sheet, scope, group_id):
    if scope == "all":
        return sheet["rows"], "Все сотрудники"
    if scope == "ungrouped":
        return [row for row in sheet["rows"] if row.get("group_id") is None], "Без группы"
    if scope == "group":
        group = next((value for value in sheet.get("groups", []) if value["id"] == group_id), None)
        if group is not None:
            return [row for row in sheet["rows"] if row.get("group_id") == group_id], f"Группа «{group['name']}»"
    raise ValueError("Выберите группу из открытого табеля.")


def build_payroll_registry(sheet, inputs_loader, scope="all", group_id=None):
    """Keep all selected people visible and total only determined employee amounts."""
    employees, caption = _employees(sheet, scope, group_id)
    rows, ready = [], []
    for employee in employees:
        try:
            result = calculate_payroll(sheet, employee, inputs_loader(employee["id"]) or {})
            status = payroll_status(result)
            issues = [*result["missing"], *result["warnings"]]
            if status == "ready":
                _verify_amounts(result)
                ready.append(result)
        except ValueError as error:
            result, status, issues = None, "error", [str(error)]
        rows.append(dict(employee=employee, result=result, status=status, issues=issues))

    totals = {key: (sum((result[key] for result in ready), Decimal(0)) if ready else None) for key in MONEY_FIELDS}
    totals["worked_minutes"] = sum(result["hours"]["total"] for result in ready)
    totals["payable"] = sum((max(Decimal(0), result["due"]) for result in ready), Decimal(0)) if ready else None
    totals["overpaid"] = sum((max(Decimal(0), -result["due"]) for result in ready), Decimal(0)) if ready else None
    for key, _ in EMPLOYER_FIELDS:
        values = [result[key] for result in ready]
        totals[key] = sum(values, Decimal(0)) if values and all(value is not None for value in values) else None
    return dict(scope=caption, rows=rows, totals=totals, total_count=len(rows), ready_count=len(ready),
                missing_count=len(rows) - len(ready))
