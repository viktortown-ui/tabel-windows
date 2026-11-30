"""Collect payroll and timesheet findings without altering pay or source data."""

from collections import Counter
from decimal import Decimal
import re

from domain import day_findings, summarize
from payroll_registry import build_payroll_registry


ZERO = Decimal(0)
WITHHOLDING_NOTICE = "Укажите основание прочих удержаний для расчётного листка."


def _issue(severity, kind, text, action="payroll", day=None):
    return dict(severity=severity, kind=kind, text=text, action=action, day=day)


def _date_from_message(text, sheet, row):
    parts = re.match(r"^(\d{2})\.(\d{2})\b", text)
    if parts:
        day, month = map(int, parts.groups())
        if month == sheet["month"] and day in row.get("days", {}):
            return day
    return None


def _time_issues(row, numbers, people):
    number = row.get("number", "").strip()
    person = row.get("person_id")
    if person is not None and people[person] > 1:
        yield _issue("review", "duplicate_person", "Сотрудник встречается в нескольких строках этого табеля. Сверьте состав.",
                     "staff")
    elif number and numbers[number.casefold()] > 1:
        yield _issue("review", "duplicate_number", f"Табельный номер {number} встречается в нескольких строках.", "staff")
    if not summarize(row)["marked_days"]:
        yield _issue("review", "no_marks", "За месяц пока нет отметок времени или отсутствия. Сверьте табель.", "staff")
    for day, data in sorted(row.get("days", {}).items()):
        for kind, text in day_findings(data):
            severity = "review" if kind == "unknown_code" else "blocked"
            yield _issue(severity, kind, text[0].upper() + text[1:], "day", day)


def _pay_issues(sheet, entry, time_issues):
    row, result, status = entry["employee"], entry["result"], entry["status"]
    if result is None:
        actual_days = {item["day"] for item in time_issues if item["severity"] == "blocked" and item["day"]}
        for text in entry["issues"]:
            day = _date_from_message(text, sheet, row)
            if day not in actual_days:
                yield _issue("blocked", "calculation_error", text, "day" if day else "payroll", day)
        return

    benefit_issues = set(result["benefit_missing"])
    employer_issues = set(result["missing_contributions"])
    for text in dict.fromkeys(result["missing"]):
        if text in benefit_issues:
            yield _issue("blocked", "benefit_missing", text, "benefits")
        elif text in employer_issues:
            yield _issue("review", "employer_inputs", text)
        else:
            yield _issue("blocked" if status != "ready" else "review", "payroll_input", text)
    if status != "ready" and not set(result["missing"]) - employer_issues:
        yield _issue("blocked", "calculation_incomplete", "Откройте личный расчёт и заполните данные для суммы к выплате.")

    missing_withholding_basis = bool(result["withholding"] and not result["withholding_basis"].strip())
    if missing_withholding_basis:
        yield _issue("blocked", "withholding_basis", WITHHOLDING_NOTICE)
    negative_take_home = result["take_home"] is not None and result["take_home"] < ZERO
    if negative_take_home:
        yield _issue("blocked", "negative_take_home", "Удержания превышают начисленную сумму. Проверьте расчёт и основание.")
    for text in dict.fromkeys(result["warnings"]):
        if text == WITHHOLDING_NOTICE or (negative_take_home and text.startswith("Получился отрицательный остаток")):
            continue
        day = _date_from_message(text, sheet, row)
        kind = "overpayment" if result["due"] is not None and result["due"] < ZERO and text.startswith(
            "Получился отрицательный остаток") else "payroll_warning"
        yield _issue("review", kind, text, "day" if day else "payroll", day)


def build_payroll_review(sheet, inputs_loader, *, scope="all", group_id=None):
    registry = build_payroll_registry(sheet, inputs_loader, scope, group_id)
    numbers = Counter(row["number"].strip().casefold() for row in sheet["rows"] if row.get("number", "").strip())
    people = Counter(row.get("person_id") for row in sheet["rows"])
    counts = dict.fromkeys(("blocked", "review", "ready"), 0)
    rows, clean_amounts = [], []
    for entry in registry["rows"]:
        employee = entry["employee"]
        time_issues = list(_time_issues(employee, numbers, people))
        issues = time_issues + list(_pay_issues(sheet, entry, time_issues))
        issues.sort(key=lambda item: item["severity"] != "blocked")
        status = issues[0]["severity"] if issues else "ready"
        counts[status] += 1
        result = entry["result"]
        amount = result["due"] if result else None
        if status == "ready" and amount is not None:
            clean_amounts.append(max(ZERO, amount))
        rows.append(dict(employee=employee, result=result, status=status, issues=issues, amount=amount))
    return dict(rows=rows, counts=counts, scope=registry["scope"], total_count=registry["total_count"],
                totals={"calculated_count": registry["ready_count"], "payable": registry["totals"]["payable"],
                        "clean_payable": sum(clean_amounts, ZERO) if clean_amounts else None})
