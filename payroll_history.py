"""Find verified opening balances for a monthly payroll calculation."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
import json

import benefit_store
from domain import NONWORK_CODES, format_hours, summarize, total_minutes
from payroll import DEFAULT_INPUTS, ZERO, _duration, _number, calculate_payroll
from payroll_versions import _snapshot


TAX_KEYS = ("tax_ytd", "regional_ytd")
ACCRUAL_KEYS = ("ot_ytd_hours", "insurance_ytd")
MONTH_INPUT_KEYS = (*TAX_KEYS, *ACCRUAL_KEYS, "tax_payment_date", "advance")


@dataclass
class Period:
    start: date
    inputs: dict
    result: dict | None = None
    source: str = ""
    issue: str = ""
    overtime: int | None = None


def _label(period):
    return period.strftime("%m.%Y")


def _filled(inputs, key):
    return inputs.get(key) is not None and bool(str(inputs[key]).strip())


def _opening(entry, key, parse):
    if key in (entry.inputs.get("history_sources") or {}) or not _filled(entry.inputs, key):
        return None
    try:
        return parse(entry.inputs[key], key)
    except ValueError:
        return None


def _same_employer(current, other, identity):
    name = identity(current["organization"])
    same_name = bool(name) and name == identity(other["organization"])
    code, other_code = current["okpo"], other["okpo"]
    if code and other_code:
        return code == other_code and (same_name or len(code) in (8, 10) and code.isascii() and code.isdigit())
    return same_name


def _early_payment(inputs, payment):
    if payment is None or not _filled(inputs, "tax_payment_date"):
        return False
    try:
        actual = date.fromisoformat(inputs["tax_payment_date"])
    except (TypeError, ValueError):
        return False
    return actual.year == payment.year and actual <= payment


def _candidates(store, current, identity, payment):
    current_start = date(current["year"], current["month"], 1)
    rows = store.db.execute(
        "SELECT r.id,r.sheet_id,s.organization,s.okpo,s.year,s.month,p.payload FROM sheet_rows r "
        "JOIN sheets s ON s.id=r.sheet_id LEFT JOIN payroll_inputs p ON p.row_id=r.id WHERE r.person_id=? "
        "AND (s.year<? OR (s.year=? AND s.month<=?) OR (? AND p.payload IS NOT NULL))",
        (current["person_id"], current_start.year, current_start.year, current_start.month, payment is not None),
    )
    grouped = defaultdict(dict)
    employer_codes = set()
    for row in rows:
        if not _same_employer(current, row, identity):
            continue
        start = date(row["year"], row["month"], 1)
        if start > current_start and not _early_payment(json.loads(row["payload"]), payment):
            continue
        grouped[start][(row["sheet_id"], row["id"], False)] = row["id"]
        if row["okpo"]:
            employer_codes.add(row["okpo"])

    # A released version uses its frozen dates and organization even if the working sheet was edited or deleted.
    versions = store.db.execute(
        "SELECT id,sheet_id,snapshot,snapshot_sha256 FROM payroll_versions ORDER BY id DESC"
    )
    frozen = set()
    for record in versions:
        snapshot = _snapshot(record)
        basis = snapshot["basis"]
        sheet = basis["sheet"]
        start = date(sheet["year"], sheet["month"], 1)
        if not _same_employer(current, sheet, identity):
            continue
        for employee in basis["employees"]:
            if employee["person_id"] != current["person_id"]:
                continue
            key = (sheet["id"], employee["row_id"], record["sheet_id"] is None)
            if key in frozen:
                continue
            frozen.add(key)
            saved_inputs = employee["inputs"] or {}
            if start > current_start and key not in grouped.get(start, {}) and not _early_payment(saved_inputs, payment):
                continue
            if sheet["okpo"]:
                employer_codes.add(sheet["okpo"])
            result = employee["result"]
            grouped[start][key] = Period(start, saved_inputs, result, f"версия № {record['id']}",
                                         overtime=result["hours"]["overtime"])

    ambiguous = not current["okpo"] and len(employer_codes) > 1
    return grouped, ambiguous


def _saved_period(store, start, row_id, overtime_before, load_overtime):
    raw = store.load_payroll(row_id)
    entry = Period(start, raw, issue=f"Сохраните расчёт сотрудника за {_label(start)} или версию ведомости.")
    monthly = any(key in raw for key in MONTH_INPUT_KEYS)
    if not (monthly or load_overtime):
        return entry
    days = {day["day"]: dict(day) for day in store.db.execute("SELECT * FROM days WHERE row_id=?", (row_id,))}
    if load_overtime and _actual_marks(store, row_id, days, raw, monthly):
        entry.overtime = summarize({"days": days})["overtime"]
        entry.source = f"отметки табеля за {_label(start)}"
    if not monthly:
        return entry  # A carried position, schedule or rate is not a saved monthly calculation.
    effective = benefit_store.calculation_inputs(store, row_id, raw)
    if not days and not any(effective.get(key) for key in ("extras", "benefit_extras", "benefit_sfr")):
        entry.issue = f"В табеле за {_label(start)} нет отметок сотрудника."
        return entry
    absences = {day["code"] for day in days.values()} & benefit_store.LEGACY.keys()
    benefits = [item for key in ("extras", "benefit_extras", "benefit_sfr")
                for item in (effective.get(key) or ()) if isinstance(item, dict)]
    if any(not any(benefit_store.LEGACY[code].fullmatch(str(item.get("name") or "").strip())
                   for item in benefits) for code in absences):
        entry.issue = f"Проверьте отпускные или больничные в расчёте за {_label(start)}."
        return entry
    if overtime_before is not None and not _filled(raw, "ot_ytd_hours"):
        effective = effective | {"ot_ytd_hours": format_hours(overtime_before)}
    sheet = {"year": start.year, "month": start.month, "holidays": store.calendar_for(start.year, start.month)}
    try:
        result = calculate_payroll(sheet, {"days": days}, effective)
    except (ValueError, InvalidOperation):
        entry.issue = f"Проверьте сохранённый расчёт за {_label(start)}."
        return entry
    if result["gross"] is not None:
        entry.result = result
        entry.source = f"табель за {_label(start)}"
        entry.issue = ""
    return entry


def _actual_marks(store, row_id, days, raw, monthly):
    if not summarize({"days": days})["marked_days"]:
        return False
    if any(total_minutes(day) > 1440
           or (day["code"] in NONWORK_CODES and (total_minutes(day) or day["holiday"]))
           or (day["overtime"] and day["holiday"] and not raw.get("ot_separate"))
           for day in days.values()):
        return False
    if monthly:
        return True
    source_id, profile_id = store.db.execute(
        "SELECT s.source_id,p.row_id FROM sheet_rows r JOIN sheets s ON s.id=r.sheet_id "
        "LEFT JOIN schedule_profiles p ON p.row_id=r.id WHERE r.id=?", (row_id,),
    ).fetchone()
    return source_id is not None or profile_id is None


def _source(entry):
    return f"{entry.source} ({_label(entry.start)})" if entry.source.startswith("версия") else entry.source


def _sum_history(keys, entries, read_values):
    totals = dict.fromkeys(keys, ZERO)
    issues = dict.fromkeys(keys, "")
    sources = {key: [] for key in keys}
    for entry in entries:
        try:
            values, parse = read_values(entry)
        except (TypeError, ValueError, InvalidOperation):
            values, parse = None, _number
        for key in keys:
            if values is not None and values[key] is not None:
                opening = _opening(entry, key, parse)
                if opening is not None:
                    totals[key], issues[key] = opening, ""
                    sources[key] = [f"сохранённый остаток до {_label(entry.start)}"]
            if values is None or values[key] is None:
                totals[key] = None
                issues[key] = entry.issue or f"Проверьте накопительную базу за {_label(entry.start)}."
            elif totals[key] is not None:
                totals[key] += values[key]
                sources[key].append(_source(entry))
    return totals, issues, sources


def _has_late_payment(store, matches, tax_year):
    for match in matches:
        inputs = match.inputs if isinstance(match, Period) else store.load_payroll(match)
        if _filled(inputs, "tax_payment_date") and str(inputs["tax_payment_date"]).startswith(str(tax_year)):
            return True
    return False


def _periods(store, grouped, start, tax_year):
    overtime = 0
    previous_december = date(start.year - 1, 12, 1)
    starts = sorted(month for month, matches in grouped.items() if tax_year is not None and month.year < start.year
                    and (month == previous_december or _has_late_payment(store, matches.values(), tax_year)))
    starts += [date(start.year, month, 1) for month in range(1, start.month)]
    for month in starts:
        matches = list(grouped.get(month, {}).values())
        if not matches:
            entry = Period(month, {}, issue=f"Нет табеля сотрудника за {_label(month)}.")
        elif len(matches) > 1:
            entry = Period(month, {}, issue=f"За {_label(month)} найдено несколько табелей сотрудника. Сверьте историю.")
        elif isinstance(matches[0], Period):
            entry = matches[0]
        elif month.year != start.year:
            entry = _saved_period(store, month, matches[0], None, False)
        else:
            entry = _saved_period(store, month, matches[0], overtime, True)
        if month.year == start.year:
            opening = _opening(entry, "ot_ytd_hours", _duration) if entry.overtime is not None else None
            if opening is not None:
                overtime = opening
            if entry.overtime is None:
                overtime = None
            elif overtime is not None:
                overtime += entry.overtime
        yield entry


def _overtime_values(entry):
    return ({"ot_ytd_hours": entry.overtime} if entry.overtime is not None else None, _duration)


def _insurance_values(entry):
    return ({"insurance_ytd": Decimal(entry.result["insurance_base"])}
            if entry.result is not None and entry.result.get("insurance_base") is not None else None, _number)


def _date_of_payment(start, inputs):
    return date.fromisoformat(inputs["tax_payment_date"]) if _filled(inputs, "tax_payment_date") else start


def _tax_values(entry):
    result = entry.result
    if (result is None or result.get("main_base") is None or result.get("regional_base") is None
            or entry.inputs.get("tax_mode", "resident") != "resident" or not result.get("tax_basis_resolved", True)):
        return None, _number
    payment = _date_of_payment(entry.start, entry.inputs)
    if payment.year != entry.start.year and _number(entry.inputs.get("advance"), "Аванс", default=ZERO):
        return None, _number
    if payment.year >= 2026 and _number(entry.inputs.get("regional_pct"), "РК/СН", default=ZERO):
        keys = ("extras",) if "tax_basis_resolved" in result else ("extras", "benefit_extras")
        vacation = [item for key in keys for item in (entry.inputs.get(key) or ())
                    if isinstance(item, dict) and benefit_store.LEGACY["ОТ"].fullmatch(str(item.get("name") or "").strip())]
        if vacation and not any(item.get("tax") == "regional" for item in vacation):
            return None, _number
    main, regional = Decimal(result["main_base"]), Decimal(result["regional_base"])
    if payment.year < 2025:
        main, regional = main + regional, ZERO
    deduction = _number(entry.inputs.get("deduction"), "Вычет", default=ZERO)
    return {"tax_ytd": main - deduction, "regional_ytd": regional}, _number


def _tax_periods(periods, start, payment):
    if payment < start or (payment.year * 12 + payment.month) - (start.year * 12 + start.month) > 1:
        return (), "Сверьте базы НДФЛ для выплаты за пределами месяца начисления и следующего месяца."
    dated, issue = [], ""
    for entry in periods:
        accrual = entry.start
        if accrual.year < start.year and not _filled(entry.inputs, "tax_payment_date"):
            gross = entry.result.get("gross") if entry.result is not None else None
            if gross is None or Decimal(gross) != ZERO:
                issue = f"Укажите дату выплаты в сохранённом расчёте за {_label(accrual)} или введите базы до выплаты."
            continue
        try:
            actual = _date_of_payment(accrual, entry.inputs)
        except (TypeError, ValueError):
            issue = f"Проверьте дату выплаты в сохранённом расчёте за {_label(accrual)}."
            continue
        if actual > payment:
            try:
                if _number(entry.inputs.get("advance"), "Аванс", default=ZERO):
                    issue = f"Дата аванса за {_label(accrual)} неизвестна. Сверьте базы НДФЛ до выплаты."
            except ValueError:
                issue = f"Проверьте аванс за {_label(accrual)} для базы НДФЛ."
            continue
        if actual.year != payment.year:
            continue
        if actual == payment:
            issue = f"Определите порядок выплат с одной датой {payment:%d.%m.%Y} и укажите базы НДФЛ вручную."
            continue
        dated.append((actual, entry))
    counts = Counter(actual for actual, _ in dated)
    if any(count > 1 for count in counts.values()):
        issue = "В архиве несколько расчётов с одной датой выплаты. Сверьте базы НДФЛ."
    return [entry for _, entry in sorted(dated, key=lambda pair: pair[0])], issue


def _payroll_prepaid_before(store, grouped, start, payment):
    for period, entries in sorted(grouped.items()):
        if period <= start:
            continue
        for entry in entries.values():
            inputs = entry.inputs if isinstance(entry, Period) else store.load_payroll(entry)
            if _early_payment(inputs, payment):
                return f"В табеле за {_label(period)} есть ранняя выплата. Укажите подтверждённые базы НДФЛ до выплаты."
    return ""


def calculation_inputs(store, row_id, inputs, identity):
    current = store.db.execute(
        "SELECT r.person_id,s.id AS sheet_id,s.year,s.month,s.organization,s.okpo FROM sheet_rows r "
        "JOIN sheets s ON s.id=r.sheet_id WHERE r.id=?", (row_id,),
    ).fetchone()
    if current is None:
        return inputs
    start = date(current["year"], current["month"], 1)
    tax = inputs.get("tax_mode", DEFAULT_INPUTS["tax_mode"]) == "resident"
    insurance = inputs.get("insurance_mode", DEFAULT_INPUTS["insurance_mode"]) not in ("flat", "fixed")
    requested = {key for key in TAX_KEYS if tax and not _filled(inputs, key)}
    if start.month > 1:
        requested.update(key for key in ACCRUAL_KEYS if (key != "insurance_ytd" or insurance) and not _filled(inputs, key))
    if not requested:
        return inputs
    try:
        payment = _date_of_payment(start, inputs) if requested.intersection(TAX_KEYS) else None
    except (TypeError, ValueError):
        payment = None             # Let the payroll form report the invalid date itself.
        requested.difference_update(TAX_KEYS)
    if not requested:
        return inputs

    sources, issues, values = {}, {}, {}
    required = []

    def apply(keys, resolution, force=False):
        totals, unresolved, labels = resolution
        for key in requested.intersection(keys):
            total = totals[key]
            if total is None:
                issues[key] = unresolved[key]
                if force:
                    required.append(key)
            elif labels[key]:
                values[key] = format_hours(int(total)) if key == "ot_ytd_hours" else format(total, "f")
                sources[key] = ", ".join(labels[key])

    if not identity(current["organization"]):
        if start.month > 1 or payment is not None and payment != start:
            issues.update(dict.fromkeys(requested, "Укажите организацию в табеле, чтобы сопоставить историю."))
            if payment is not None and payment.month == 1 and (payment.year, payment.month) != (start.year, start.month):
                required.extend(requested.intersection(TAX_KEYS))
    else:
        grouped, ambiguous = _candidates(store, current, identity, payment)
        if ambiguous or len(grouped.get(start, ())) > 1:
            message = ("Проверьте код ОКПО работодателя в табелях." if ambiguous else
                       f"За {_label(start)} найдено несколько табелей сотрудника. Сверьте базы и часы вручную.")
            issues.update(dict.fromkeys(requested, message))
            required.extend(requested.intersection(TAX_KEYS))
        else:
            periods = list(_periods(store, grouped, start, payment.year if payment else None))
            accrual = [entry for entry in periods if entry.start.year == start.year]
            apply(("ot_ytd_hours",), _sum_history(("ot_ytd_hours",), accrual, _overtime_values))
            apply(("insurance_ytd",), _sum_history(("insurance_ytd",), accrual, _insurance_values))
            if requested.intersection(TAX_KEYS):
                dated, issue = _tax_periods(periods, start, payment)
                issue = issue or _payroll_prepaid_before(store, grouped, start, payment)
                if issue:
                    apply(TAX_KEYS, (dict.fromkeys(TAX_KEYS), dict.fromkeys(TAX_KEYS, issue), {}), force=True)
                elif not dated and payment.month > 1:
                    note = "в архиве нет выплат за этот год до указанной даты"
                    apply(TAX_KEYS, (dict.fromkeys(TAX_KEYS, ZERO), {}, {key: [note] for key in TAX_KEYS}))
                else:
                    apply(TAX_KEYS, _sum_history(TAX_KEYS, dated, _tax_values), force=True)
    if not (values or issues):
        return inputs
    return inputs | values | dict(history_sources=sources, history_issues=issues, tax_history_requires_input=required)
