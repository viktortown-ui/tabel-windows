"""Resolve absence pay from a timesheet archive and supply protected payroll entries."""

from datetime import date
from decimal import Decimal, InvalidOperation
import json
import re

from absence_pay import basis_months, basis_years, calculate_absence_pay
from absences import federal_holidays, included_days
from domain import MONTHS, month_days
from payroll import _money, _number, _payment_date, calculate_payroll


DEFAULT_SETTINGS = {
    "mode": "auto", "posting_sheet_id": None, "manual_employer": "", "manual_sfr": "",
    "ordinary_sick": False, "service_months": "", "part_time": "1", "regional_factor": "1",
    "regional_amount": "", "confirmed_minimum_2027": "",
}
NAMES = {"ОТ": "Отпускные", "Б": "Больничный"}
WORK_CODES = {"", "Я", "Н", "В", "РВ", "С"}
LEGACY = {
    "ОТ": re.compile(r"отпускные(?:\s*[·:(].*)?$", re.IGNORECASE),
    "Б": re.compile(r"(?:больничный|больничные|пособие по временной нетрудоспособности)(?:\s*[·:(].*)?$", re.IGNORECASE),
}


def _identity(value):
    return " ".join(value.casefold().replace("ё", "е").split())


def _case_record(store, absence):
    return store.db.execute("SELECT sheet_id,payload FROM absence_payroll WHERE absence_id=?",
                            (absence["id"],)).fetchone()


def _sheet_options(store, absence):
    start = date.fromisoformat(absence["start_on"])
    matches = []
    for row in store.db.execute(
        "SELECT s.id,s.year,s.month,s.title,s.organization,s.department,count(*) AS rows "
        "FROM sheets s JOIN sheet_rows r ON r.sheet_id=s.id WHERE r.person_id=? GROUP BY s.id",
        (absence["person_id"],),
    ):
        if row["rows"] == 1 and (_identity(row["organization"]), _identity(row["department"])) == (
                absence["organization"], absence["department"]):
            key = (row["year"], row["month"])
            caption = f"{MONTHS[row['month']].capitalize()} {row['year']} · {row['title']} · № {row['id']}"
            matches.append({"id": row["id"], "label": caption, "period": key})
    return sorted(matches, key=lambda item: (
        abs((item["period"][0] - start.year) * 12 + item["period"][1] - start.month), -item["id"]))


def _default_posting(absence, options):
    start = date.fromisoformat(absence["start_on"])
    matches = [item["id"] for item in options if item["period"] == (start.year, start.month)]
    return matches[0] if len(matches) == 1 else None


def _settings(store, absence, record, options):
    defaults = dict(DEFAULT_SETTINGS)
    if record:
        defaults.update({key: value for key, value in json.loads(record["payload"]).items() if key in DEFAULT_SETTINGS})
        defaults["posting_sheet_id"] = record["sheet_id"]
    else:
        target = _default_posting(absence, options)
        defaults["posting_sheet_id"] = target
        row = store.db.execute("SELECT rate FROM sheet_rows WHERE sheet_id=? AND person_id=?",
                               (target, absence["person_id"])).fetchone() if target else None
        if row:
            try:
                part = _number(row["rate"], "Доля рабочего времени", maximum=1)
            except ValueError:
                part = None
            if part:
                defaults["part_time"] = str(part)
    return defaults


def settings_for(store, absence):
    return _settings(store, absence, _case_record(store, absence), _sheet_options(store, absence))


def _settings_values(values, options):
    if not isinstance(values, dict):
        raise ValueError("Проверьте параметры оплаты периода.")
    clean = DEFAULT_SETTINGS | {key: value for key, value in values.items() if key in DEFAULT_SETTINGS}
    if clean["mode"] not in ("auto", "manual"):
        raise ValueError("Выберите автоматический или ручной расчёт.")
    target = clean["posting_sheet_id"]
    if target is not None and (type(target) is not int or target not in {row["id"] for row in options}):
        raise ValueError("Выберите табель этого сотрудника для начисления.")
    clean["ordinary_sick"] = clean["ordinary_sick"] is True
    for key in ("manual_employer", "manual_sfr", "service_months", "part_time", "regional_factor",
                "regional_amount", "confirmed_minimum_2027"):
        clean[key] = str(clean[key] if clean[key] is not None else "").strip()
    return clean


def _basis_keys(absence):
    start = date.fromisoformat(absence["start_on"])
    return basis_months(start) if absence["code"] == "ОТ" else tuple((year, 0) for year in basis_years(start))


def _row_history(store, absence, years):
    low, high = min(years), max(years)
    by_period = {}
    for row in store.db.execute(
        "SELECT r.id,r.sheet_id,s.year,s.month,s.organization,p.payload FROM sheet_rows r JOIN sheets s ON s.id=r.sheet_id "
        "JOIN payroll_inputs p ON p.row_id=r.id WHERE r.person_id=? AND s.year BETWEEN ? AND ?",
        (absence["person_id"], low, high),
    ):
        if _identity(row["organization"]) == absence["organization"]:
            by_period.setdefault((row["year"], row["month"]), []).append(row)
    return by_period


def _archive_earnings(store, rows, vacation):
    if len(rows) != 1:
        return None
    saved = rows[0]
    sheet = store.get_sheet(saved["sheet_id"])
    employee = next(item for item in sheet["rows"] if item["id"] == saved["id"])
    pay = store.load_payroll(saved["id"])
    if vacation and (pay.get("extras") or any(day["code"].strip().upper() not in WORK_CODES
                                              for day in employee["days"].values())):
        return None
    if vacation and not any(day["regular"] or day["night"] or day["overtime"] or day["holiday"]
                           for day in employee["days"].values()):
        return None
    try:
        result = calculate_payroll(sheet, employee, pay)
    except (ValueError, InvalidOperation):
        return None
    key = "gross" if vacation else "insurance_base"
    return result.get(key) if result.get("gross") is not None else None


def _has_leave_posted_in_year(store, absence, year):
    left = f"{year:04d}-01-01"
    right = f"{year:04d}-12-31"
    records = store.db.execute(
        "SELECT 1 FROM absence_periods a LEFT JOIN absence_payroll p ON p.absence_id=a.id "
        "LEFT JOIN sheets s ON s.id=p.sheet_id WHERE a.person_id=? AND a.organization=? AND a.code='ОТ' "
        "AND (s.year=? OR (p.sheet_id IS NULL AND a.start_on<=? AND a.end_on>=?)) LIMIT 1",
        (absence["person_id"], absence["organization"], year, right, left),
    )
    return records.fetchone() is not None


def _basis_rows(store, absence):
    keys = tuple(_basis_keys(absence))
    manual = {(year, month): (amount, days, origin) for year, month, amount, days, origin in store.db.execute(
        "SELECT year,month,amount,excluded_days,origin FROM benefit_history WHERE person_id=? AND organization=?",
        (absence["person_id"], absence["organization"]),
    )}
    insurance_months = {}
    if absence["code"] == "Б":
        for year, month, amount in store.db.execute(
            "SELECT year,month,amount FROM benefit_sick_months WHERE person_id=? AND organization=?",
            (absence["person_id"], absence["organization"]),
        ):
            insurance_months.setdefault(year, {})[month] = Decimal(amount)
    unsourced = {year for year, month in keys if (year, month) not in manual and (month or year not in insurance_months)}
    saved_rows = _row_history(store, absence, unsourced) if unsourced else {}
    for year, month in keys:
        key = year, month
        amount, excluded = "", None
        source, detail, needs_confirmation = "Нет данных", "", False
        if key in manual:
            amount, excluded, origin = manual[key]
            source = "Из Excel" if origin == "excel" else "Подтверждено"
        elif month:
            value = _archive_earnings(store, saved_rows.get(key, ()), vacation=True)
            if value is not None:
                amount, excluded, source = str(value), 0, "Из архива · подтвердите"
                detail = "Сверьте, что месяц отработан полностью и учтены нужные начисления."
                needs_confirmation = True
            else:
                detail = "Укажите учитываемые начисления и исключённые календарные дни."
        elif year in insurance_months:
            amounts = insurance_months[year]
            if len(amounts) == 12:
                amount, source = str(sum(amounts.values(), Decimal(0))), "Из Excel · 12 месяцев"
            else:
                missing = ", ".join(MONTHS[i] for i in range(1, 13) if i not in amounts)
                source = f"Из Excel · {len(amounts)} из 12"
                detail = f"Нет данных за месяцы: {missing}. Загрузите пропуски или укажите подтверждённую сумму за год."
        else:
            if not _has_leave_posted_in_year(store, absence, year):
                values = [_archive_earnings(store, saved_rows.get((year, number), ()), vacation=False)
                          for number in range(1, 13)]
                if all(value is not None for value in values):
                    amount, source = str(sum(values, Decimal(0))), "Из архива · подтвердите"
                    needs_confirmation = True
            detail = ("Укажите годовой заработок для расчёта пособия, включая подтверждённые сведения от других "
                      "работодателей, если они учитываются.")
        yield dict(year=year, month=month, label=f"{MONTHS[month].capitalize()} {year}" if month else str(year),
                   amount=amount, excluded_days=excluded if month else None, source=source, detail=detail,
                   needs_confirmation=needs_confirmation)


def _month_description(absence):
    start = date.fromisoformat(absence["start_on"])
    end = date.fromisoformat(absence["end_on"])
    return f"{NAMES[absence['code']]} · {start:%d.%m.%Y}–{end:%d.%m.%Y}"


def _signature(absence):
    return [absence["code"], absence["start_on"], absence["end_on"]]


def _manual_amount(raw, label):
    value = _number(raw, label)
    return _money(value) if value is not None else None


def _regional_amount(value, employer):
    label = "Часть начисления работодателя по РК/СН"
    amount = _manual_amount(value, label)
    if amount is not None and employer is not None and amount > employer:
        raise ValueError(f"{label} превышает полную сумму начисления.")
    return amount


def _has_regional_pay(pay):
    regional = _number(pay.get("regional_pct"), "Районные и северные надбавки", maximum=1000)
    return bool(regional or any(isinstance(extra, dict) and extra.get("tax") == "regional"
                                for extra in pay.get("extras") or ()))


def _archive_has_regional_pay(store, absence):
    basis = set(_basis_keys(absence))
    history = _row_history(store, absence, {year for year, _ in basis})
    return any(_has_regional_pay(json.loads(row["payload"]))
               for key, records in history.items() if absence["code"] == "Б" or key in basis
               for row in records)


def _regional_tax_split(store, absence, selected, option, record, employer, payroll_inputs):
    if not option:
        return False, None, []
    start = date(*option["period"], 1)
    if payroll_inputs is None:
        row = store.db.execute("SELECT id FROM sheet_rows WHERE sheet_id=? AND person_id=?",
                               (option["id"], absence["person_id"])).fetchone()
        payroll_inputs = store.load_payroll(row["id"])
    try:
        if _payment_date(payroll_inputs, start).year < 2026:
            return False, Decimal(0), []
        amount = _regional_amount(selected["regional_amount"], employer)
        if amount is not None:
            if record:
                confirmed = json.loads(record["payload"])
                if confirmed.get("period") != _signature(absence):
                    return True, None, ["Даты или вид отсутствия изменились. Сверьте и заново сохраните часть по РК/СН."]
                if (employer is not None and "regional_gross" in confirmed
                        and (confirmed["regional_gross"] is None or Decimal(confirmed["regional_gross"]) != employer)):
                    return True, None, ["Сумма работодателя изменилась. Сверьте и заново сохраните часть по РК/СН."]
            return True, amount, []
        if employer:
            factor = _number(selected["regional_factor"], "Районный коэффициент", default=Decimal(1), maximum=10)
            applicable = (factor > 1 or _has_regional_pay(payroll_inputs)
                          or _archive_has_regional_pay(store, absence))
            if applicable:
                return True, None, ["Укажите в оплате отсутствия сумму РК/СН из расчёта среднего заработка. "
                                    "Если РК/СН в начислении нет, укажите 0."]
    except (ValueError, InvalidOperation) as error:
        return True, None, [str(error)]
    return True, Decimal(0), []


def _calculation(store, absence, selected, rows, issues):
    employer = fund = total = days = average = None
    try:
        if selected["mode"] == "manual":
            employer = _manual_amount(selected["manual_employer"], "Сумма работодателя")
            if absence["code"] == "Б":
                fund = _manual_amount(selected["manual_sfr"], "Сумма СФР")
            if employer is None:
                issues.append("Укажите сумму работодателя до удержаний. Если её нет, введите 0.")
            if employer is not None and (fund is not None or absence["code"] == "ОТ"):
                total = employer + (fund or Decimal(0))
        elif absence["code"] == "Б" and not selected["ordinary_sick"]:
            issues.append("Подтвердите обычный больничный либо выберите ручную сумму.")
        elif absence["code"] == "ОТ" and not included_days(absence):
            return Decimal(0), Decimal(0), Decimal(0), 0, Decimal(0)
        elif any(row["amount"] == "" for row in rows):
            issues.append("Заполните расчётную базу. Пустой период отличается от подтверждённой суммы 0.")
        elif any(row["needs_confirmation"] for row in rows):
            issues.append("Сверьте и подтвердите предложенные суммы из архива.")
        else:
            vacation = {(row["year"], row["month"]): {"amount": row["amount"], "excluded_days": row["excluded_days"]}
                        for row in rows if row["month"]}
            sick = {row["year"]: row["amount"] for row in rows if not row["month"]}
            start, end = absence["start_on"], absence["end_on"]
            marked = [date.fromisoformat(day) for day, in store.db.execute(
                "SELECT day FROM calendar_days WHERE kind='holiday' AND day BETWEEN ? AND ?", (start, end),
            )] if absence["code"] == "ОТ" else ()
            if any(day.day not in federal_holidays(day.year, day.month) for day in marked):
                raise ValueError("В периоде есть дополнительные отметки календаря. Сверьте оплачиваемые дни и укажите сумму вручную.")
            value = calculate_absence_pay(absence, vacation_months=vacation, sick_years=sick,
                                          service_months=selected["service_months"], part_time=selected["part_time"],
                                          regional_factor=selected["regional_factor"],
                                          confirmed_minimum_2027=selected["confirmed_minimum_2027"])
            employer, fund, total, days, average = (value[key] for key in ("employer", "fund", "total", "paid_days", "average"))
    except (ValueError, InvalidOperation) as error:
        issues.append(str(error) or "Проверьте числа в расчёте.")
    return employer, fund, total, days, average


def preview(store, absence, settings=None, *, payroll_inputs=None):
    record = _case_record(store, absence)
    options = _sheet_options(store, absence)
    if settings is None:
        loaded = _settings(store, absence, record, options)
        if loaded["posting_sheet_id"] not in {item["id"] for item in options}:
            loaded["posting_sheet_id"] = None
        selected = _settings_values(loaded, options)
    else:
        selected = _settings_values(settings, options)
    rows = list(_basis_rows(store, absence))
    issues = []
    target = selected["posting_sheet_id"]
    option = next((item for item in options if item["id"] == target), None)
    if not option:
        issues.append("Выберите табель, в ведомость которого нужно включить начисление.")
    if record and settings is None and selected["mode"] == "manual":
        signature = json.loads(record["payload"]).get("period")
        if signature != _signature(absence):
            issues.append("Даты или вид отсутствия изменились. Сверьте и заново сохраните ручную сумму.")
    employer, fund, total, days, average = _calculation(store, absence, selected, rows, issues)
    regional_applicable, regional_amount, tax_issues = _regional_tax_split(
        store, absence, selected, option, record if settings is None else None, employer, payroll_inputs)
    return dict(settings=selected, period=absence, basis=rows, issues=issues, employer=employer, sfr=fund,
                total=total, days=days, average=average, sheets=options, posting=option["label"] if option else "",
                regional_applicable=regional_applicable, regional_amount=regional_amount, tax_issues=tax_issues)


def save_case(store, absence, settings):
    result = preview(store, absence, settings)
    clean = result["settings"]
    _regional_amount(clean["regional_amount"], result["employer"])
    payload = {key: value for key, value in clean.items() if key != "posting_sheet_id"} | {"period": _signature(absence)}
    if clean["regional_amount"]:
        payload["regional_gross"] = None if result["employer"] is None else str(result["employer"])
    store.db.execute(
        "INSERT INTO absence_payroll(absence_id,sheet_id,payload) VALUES(?,?,?) "
        "ON CONFLICT(absence_id) DO UPDATE SET sheet_id=excluded.sheet_id,payload=excluded.payload",
        (absence["id"], clean["posting_sheet_id"], json.dumps(payload, ensure_ascii=False)),
    )
    return result


def save_basis(store, absence, year, month, amount, excluded_days):
    if type(year) is not int or type(month) is not int or (year, month) not in _basis_keys(absence):
        raise ValueError("Этот период не входит в расчётную базу.")
    key = (absence["person_id"], absence["organization"], year, month)
    value = _manual_amount(amount, "Учитываемый заработок")
    if value is None:
        store.db.execute("DELETE FROM benefit_history WHERE person_id=? AND organization=? AND year=? AND month=?", key)
        return
    if month:
        if not re.fullmatch(r"\d{1,2}", str(excluded_days).strip()):
            raise ValueError("Укажите количество исключённых календарных дней целым числом.")
        excluded_days = int(excluded_days)
        if excluded_days > month_days(year, month) or (excluded_days == month_days(year, month) and value):
            raise ValueError("Сверьте исключённые дни и сумму за месяц.")
    else:
        excluded_days = 0
    store.db.execute(
        "INSERT INTO benefit_history(person_id,organization,year,month,amount,excluded_days) VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(person_id,organization,year,month) DO UPDATE SET amount=excluded.amount,"
        "excluded_days=excluded.excluded_days,origin=''",
        (*key, str(value), excluded_days),
    )


def confirm_basis(store, absence):
    pending = [row for row in _basis_rows(store, absence) if row["needs_confirmation"]]
    for row in pending:
        save_basis(store, absence, row["year"], row["month"], row["amount"], row["excluded_days"])
    return len(pending)


def calculation_inputs(store, row_id, raw):
    info = store.db.execute(
        "SELECT r.person_id,s.id,s.year,s.month,s.organization,s.department FROM sheet_rows r "
        "JOIN sheets s ON s.id=r.sheet_id WHERE r.id=?", (row_id,),
    ).fetchone()
    if info is None:
        return raw
    person, sheet_id, year, month, organization, department = info
    cases = store.db.execute(
        "SELECT a.*, p.absence_id AS configured FROM absence_periods a LEFT JOIN absence_payroll p ON p.absence_id=a.id "
        "WHERE a.person_id=? AND a.organization=? AND a.department=? "
        "AND (p.sheet_id=? OR (p.sheet_id IS NULL AND substr(a.start_on,1,7)=?)) ORDER BY a.start_on,a.id",
        (person, _identity(organization), _identity(department), sheet_id, f"{year:04d}-{month:02d}"),
    ).fetchall()
    if not cases:
        return raw
    added, missing, sfr, tax_missing = [], [], [], []
    old_extras = [(str(item.get("name") or "").strip(), item.get("tax", "main"))
                  for item in (raw.get("extras") or ()) if isinstance(item, dict)]
    for case in map(dict, cases):
        name = _month_description(case)
        code = case["code"]
        legacy_taxes = [tax for label, tax in old_extras if LEGACY[code].fullmatch(label)]
        if legacy_taxes and case["configured"] is None:
            if ("regional" not in legacy_taxes and _payment_date(raw, date(year, month, 1)).year >= 2026
                    and (_has_regional_pay(raw) or _archive_has_regional_pay(store, case))):
                tax_missing.append(f"{name}. Сверьте ручное начисление по РК/СН. "
                                   "Перенесите сумму в оплату отсутствия или выделите часть РК/СН в доплатах.")
            continue
        try:
            result = preview(store, case, payroll_inputs=raw)
        except (ValueError, InvalidOperation) as error:
            missing.append(f"{name}. {error}")
            continue
        if legacy_taxes:
            missing.append(f"{name}. Такое начисление уже есть в ручных доплатах. Удалите дублирующую строку.")
        elif result["issues"]:
            missing.extend(f"{name}. {message}" for message in result["issues"])
        elif result["settings"]["posting_sheet_id"] == sheet_id:
            tax_missing.extend(f"{name}. {message}" for message in result["tax_issues"])
            regional = result["regional_amount"] or Decimal(0)
            employer = result["employer"]
            flags = dict(insurance=code == "ОТ", injury=code == "ОТ")
            if employer > regional or not regional:
                added.append(dict(name=name, amount=str(employer - regional), tax="main", **flags))
            if regional:
                added.append(dict(name=f"{name} · РК/СН", amount=str(regional), tax="regional", **flags))
            if result["sfr"]:
                sfr.append(dict(name=name, amount=str(result["sfr"])))
    return raw | {"benefit_extras": added, "benefit_missing": missing, "benefit_sfr": sfr,
                  "benefit_tax_missing": tax_missing}
