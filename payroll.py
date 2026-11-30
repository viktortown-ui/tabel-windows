"""Hourly payroll estimate with separate tax and employer contribution bases."""

from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import re

from domain import NONWORK_CODES, format_hours, summarize, total_minutes


D = Decimal
ZERO = D(0)
CENT = D("0.01")
CAPS = {2023: 1_917_000, 2024: 2_225_000, 2025: 2_759_000, 2026: 2_979_000, 2027: 3_311_000}
SME_SPLIT = {2023: D(16242), 2024: D(19242), 2025: D(33660), 2026: D("40639.50")}
OLD_TAX = ((5_000_000, D("0.13")), (None, D("0.15")))
MAIN_TAX = ((2_400_000, D("0.13")), (5_000_000, D("0.15")), (20_000_000, D("0.18")),
            (50_000_000, D("0.20")), (None, D("0.22")))
TAX_MODES = {"resident": "Резидент РФ · шкала по году", "flat": "Своя ставка, %", "fixed": "Сумма из бухгалтерии"}
INSURANCE_MODES = {"general": "Общий тариф", "sme": "МСП · при наличии права", "manufacturing": "МСП · обрабатывающее производство",
                   "it": "ИТ · при наличии права", "flat": "Свой тариф, %", "fixed": "Сумма из бухгалтерии"}
DEFAULT_INPUTS = {
    "pay_mode": "hourly", "rate": "", "norm_hours": "", "premium_rate": "", "night_pct": "20", "ot_first": "1.5",
    "ot_next": "2", "holiday_factor": "2", "regional_pct": "0", "ot_ytd_hours": "", "ot_separate": False,
    "tax_mode": "resident", "tax_payment_date": "", "tax_ytd": "", "regional_ytd": "", "tax_pct": "", "tax_fixed": "",
    "deduction": "0", "insurance_mode": "general", "insurance_ytd": "", "insurance_pct": "", "insurance_fixed": "",
    "injury_pct": "", "additional_pct": "0", "advance": "0", "withholding": "0", "withholding_basis": "", "extras": [],
}
SOURCES = (
    ("ФНС · НДФЛ", "https://www.nalog.gov.ru/rn44/service/ndflcalc/"),
    ("ФНС · тарифы и базы страховых взносов", "https://www.nalog.gov.ru/rn77/taxation/insprem/"),
    ("ФНС · изменения 2026 года", "https://www.nalog.gov.ru/new2026/"),
    ("Статья 427 НК РФ · пониженные тарифы", "https://nalog.garant.ru/fns/nk/3c9c72380388b707a88dcf14d96be986/"),
    ("Правительство · предельная база взносов 2027", "https://publication.pravo.gov.ru/document/0001202611260044"),
    ("СФР · тариф взносов на травматизм", "https://sfr.gov.ru/employers/insurance_premiums_tariffs/~8297"),
    ("Закон № 144-ФЗ · сверхурочные с сентября 2026", "https://publication.pravo.gov.ru/document/0001202605250023"),
    ("Постановление № 436 · ночные часы", "https://publication.pravo.gov.ru/document/0001202504050018"),
)


def _money(value):
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _rubles(value):
    return value.quantize(D(1), rounding=ROUND_HALF_UP)


def format_money(amount):
    if amount is None:
        return "—"
    return f"{_money(D(amount)):,.2f}".replace(",", " ").replace(".", ",")


def _number(value, label, default=None, maximum=1_000_000_000):
    raw = "" if value is None else "".join(str(value).split())
    if not raw:
        return default
    if not re.fullmatch(r"\d{1,12}(?:[,.]\d{1,4})?", raw):
        raise ValueError(f"{label}. Введите неотрицательное число.")
    result = D(raw.replace(",", "."))
    if result > maximum:
        raise ValueError(f"{label}. Допустимое значение до {maximum}.")
    return result


def _duration(value, label):
    raw = str(value if value is not None else "").strip()
    if not raw:
        return None
    if ":" in raw:
        match = re.fullmatch(r"(\d{1,4}):([0-5]\d)", raw)
        if not match:
            raise ValueError(f"{label}. Введите часы числом или в формате 120:30.")
        return int(match[1]) * 60 + int(match[2])
    return int(_rubles(_number(raw, label, maximum=10_000) * 60))


def _progressive_tax(base, brackets):
    tax, lower = ZERO, ZERO
    for upper, rate in brackets:
        high = base if upper is None else min(base, upper)
        if high <= lower:
            break
        tax += (high - lower) * rate
        lower = high
    return _rubles(tax)


def _prior(inputs, key, month, label, missing):
    starts_at_zero = month == 1 and key not in inputs.get("tax_history_requires_input", ())
    value = _number(inputs[key], label, default=ZERO if starts_at_zero else None)
    if value is None:
        missing.append(label + " (укажите 0, если её не было).")
    return value


def _specified(inputs, key, label, missing, maximum=1_000_000_000):
    value = _number(inputs[key], label, maximum=maximum)
    if value is None:
        missing.append(label + ".")
    return value


def _payment_date(inputs, start):
    value = inputs.get("tax_payment_date")
    try:
        return date.fromisoformat(value) if value else start
    except (TypeError, ValueError):
        raise ValueError("Дата выплаты для НДФЛ вводится в формате ГГГГ-ММ-ДД.") from None


def _tax(inputs, payment, main, regional, missing):
    mode = inputs["tax_mode"]
    if mode not in TAX_MODES:
        raise ValueError("Выберите способ расчёта НДФЛ.")
    if mode == "fixed":
        value = _specified(inputs, "tax_fixed", "НДФЛ в рублях по данным бухгалтерии", missing)
        if value is not None and value != _rubles(value):
            raise ValueError("Сумма НДФЛ вводится в полных рублях.")
        return value
    if payment.year < 2025 or mode == "flat":
        main, regional = main + regional, ZERO
    deduction = _number(inputs["deduction"], "Вычет из основной базы текущей выплаты", default=ZERO)
    if deduction > main:
        raise ValueError("Вычет превышает основную базу текущей выплаты. Для перерасчёта укажите готовую сумму НДФЛ.")
    main -= deduction
    if mode == "flat":
        rate = _specified(inputs, "tax_pct", "Ставка НДФЛ в процентах", missing, 100)
        return _rubles(main * rate / 100) if rate is not None else None
    if payment.year not in CAPS:
        missing.append(f"Для {payment.year} года задайте свою ставку или сумму НДФЛ.")
        return None
    prior_main = _prior(inputs, "tax_ytd", payment.month, "Основная база НДФЛ с начала года до выплаты", missing) if main else ZERO
    prior_regional = _prior(inputs, "regional_ytd", payment.month, "Отдельная база РК/СН с начала года до выплаты", missing) if regional else ZERO
    if prior_main is None or prior_regional is None:
        return None
    brackets = MAIN_TAX if payment.year >= 2025 else OLD_TAX
    return (_progressive_tax(prior_main + main, brackets) - _progressive_tax(prior_main, brackets)
            + _progressive_tax(prior_regional + regional, OLD_TAX) - _progressive_tax(prior_regional, OLD_TAX))


def _insurance(inputs, start, base, missing):
    mode = inputs["insurance_mode"]
    if mode not in INSURANCE_MODES:
        raise ValueError("Выберите тариф страховых взносов.")
    if mode == "fixed":
        amount = _specified(inputs, "insurance_fixed", "Сумма единых взносов по данным бухгалтерии", missing)
        return _money(amount) if amount is not None else None
    if mode == "flat":
        rate = _specified(inputs, "insurance_pct", "Тариф единых взносов в процентах", missing, 100)
        return _money(base * rate / 100) if rate is not None else None
    if not base:
        return ZERO
    cap = CAPS.get(start.year)
    if cap is None or (mode in ("sme", "manufacturing") and start.year not in SME_SPLIT):
        missing.append(f"Для выбранного тарифа в {start.year} году укажите свой тариф или сумму взносов.")
        return None
    if mode in ("manufacturing", "it") and start.year < 2025:
        missing.append(f"Для выбранного тарифа в {start.year} году укажите свой тариф или сумму взносов.")
        return None
    if mode == "it" and start.year == 2025:
        return _money(base * D("0.076"))
    prior = _prior(inputs, "insurance_ytd", start.month, "База взносов с начала года до месяца", missing)
    if prior is None:
        return None
    if mode in ("sme", "manufacturing"):
        ordinary = min(base, SME_SPLIT[start.year])
        low_rate = D("0.076") if mode == "manufacturing" else D("0.15")
    else:
        ordinary, low_rate = base, ZERO
    below = min(ordinary, max(ZERO, D(cap) - prior))
    below_rate, above_rate = (D("0.15"), D("0.076")) if mode == "it" else (D("0.30"), D("0.151"))
    return _money(below * below_rate + (ordinary - below) * above_rate + (base - ordinary) * low_rate)


def _overtime_minutes(row, start, inputs, missing):
    has_overtime = any(value.get("overtime", 0) for value in row["days"].values())
    if not has_overtime:
        return 0, 0
    limit_in_force = start >= date(2026, 9, 1)
    before = _duration(inputs["ot_ytd_hours"], "Сверхурочные с начала года до месяца")
    if limit_in_force and before is None and start.month != 1:
        missing.append("Сверхурочные с начала года до месяца (0, если их не было).")
        return None
    first = second = 0
    before = before or 0
    for entry in (day for _, day in sorted(row["days"].items())):
        overtime = entry.get("overtime", 0)
        if overtime and entry.get("holiday", 0) and not inputs["ot_separate"]:
            raise ValueError("В один день указаны сверхурочные и РВ. Подтвердите, что это разные часы, или исправьте табель.")
        limit = max(0, 7200 - before) if limit_in_force else overtime
        first_chunk = min(overtime, limit, 120)
        first += first_chunk
        second += overtime - first_chunk
        before += overtime
    return first, second


def _extras(entries):
    for item in entries:
        label = " ".join(str(item.get("name") or "").split())
        if not 1 <= len(label) <= 100:
            raise ValueError("Укажите название дополнительного начисления (до 100 символов).")
        amount = _number(item.get("amount"), label)
        if amount is None:
            raise ValueError(f"Укажите сумму по начислению «{label}».")
        tax = item.get("tax", "main")
        if tax not in ("main", "regional", "none"):
            raise ValueError(f"Укажите вид базы НДФЛ по начислению «{label}».")
        yield label, _money(amount), tax, bool(item.get("insurance", True)), bool(item.get("injury", True))


def calculate_payroll(sheet, row, inputs):
    inputs = DEFAULT_INPUTS | inputs
    start = date(sheet["year"], sheet["month"], 1)
    hours = summarize(row)
    benefit_missing = list(inputs.get("benefit_missing", ()))
    benefit_tax_missing = list(inputs.get("benefit_tax_missing", ()))
    employer_benefits = list(_extras(inputs.get("benefit_extras", ())))
    sfr_benefits = [(label, amount) for label, amount, *_ in _extras(inputs.get("benefit_sfr", ()))]
    missing, warnings, lines = benefit_missing.copy(), [], []
    line_details = []
    missing_contributions = []
    result = dict.fromkeys(("hourly_rate", "gross", "tax", "insurance", "injury", "additional", "net", "due", "employer_cost",
                            "main_base", "regional_base", "insurance_base", "injury_base", "advance", "withholding", "payment_date",
                            "deductions", "take_home"))
    withholding_basis = " ".join(str(inputs["withholding_basis"] or "").split())
    if len(withholding_basis) > 500:
        raise ValueError("Укажите основание удержаний длиной до 500 символов.")
    result.update(hours=hours, missing=missing, missing_contributions=missing_contributions,
                  warnings=warnings, lines=lines, line_details=line_details, withholding_basis=withholding_basis,
                  benefit_tax_missing=benefit_tax_missing, tax_basis_resolved=not benefit_tax_missing,
                  benefit_missing=benefit_missing, benefit_employer=[(label, amount) for label, amount, *_ in employer_benefits],
                  benefit_sfr=sfr_benefits)
    if inputs["pay_mode"] not in ("hourly", "salary"):
        raise ValueError("Выберите почасовую ставку или оклад за норму.")
    salary = inputs["pay_mode"] == "salary"
    benefit_only = not hours["total"] and bool(employer_benefits or sfr_benefits)
    rate = ZERO if benefit_only else _specified(inputs, "rate", "Оклад за норму" if salary else "Ставка в рублях за час", missing)
    if salary and not benefit_only:
        norm = _duration(inputs["norm_hours"], "Норма часов за месяц")
        if not norm:
            missing.append("Норма часов за месяц для расчёта из оклада.")
        rate = rate * 60 / norm if rate is not None and norm else None
    manual_extras = list(_extras(inputs["extras"]))
    extras = manual_extras + employer_benefits

    def add_line(kind, label, amount, minutes=None):
        lines.append((label, amount))
        line_details.append(dict(kind=kind, label=label, amount=amount, minutes=minutes))

    def add_benefits():
        for label, amount in result["benefit_employer"]:
            add_line("benefit", label, amount)

    if rate is None:
        add_benefits()
        return result
    if not benefit_only:
        result["hourly_rate"] = rate

    included = 0
    for day, entry in row["days"].items():
        minutes = total_minutes(entry)
        if minutes > 1440 or (entry.get("code") in NONWORK_CODES and (minutes or entry.get("holiday"))):
            raise ValueError(f"{day:02d}.{start.month:02d}. Проверьте сочетание отметки и часов в табеле.")
        if entry.get("holiday_included"):
            holiday = entry.get("holiday", 0)
            if holiday > entry.get("regular", 0) + entry.get("night", 0):
                raise ValueError(f"{day:02d}.{start.month:02d}. Включённые часы РВ превышают явку и ночные.")
            included += holiday
        entry_date = sheet.get("holidays", {}).get(day, {})
        if entry_date.get("kind") == "holiday" and minutes and entry.get("holiday", 0) < minutes:
            warnings.append(f"{day:02d}.{start.month:02d} — праздник. Проверьте, сколько часов нужно отнести к РВ.")

    split = _overtime_minutes(row, start, inputs, missing)
    if split is None:
        add_benefits()
        return result
    premium_rate = _number(inputs["premium_rate"], "База для сверхурочных и РВ за час", default=rate)
    night_pct = _number(inputs["night_pct"], "Доплата за ночные в процентах", default=D(20), maximum=1000)
    first_factor = _number(inputs["ot_first"], "Коэффициент первых сверхурочных часов", default=D("1.5"), maximum=20)
    next_factor = _number(inputs["ot_next"], "Коэффициент последующих сверхурочных часов", default=D(2), maximum=20)
    holiday_factor = _number(inputs["holiday_factor"], "Коэффициент РВ", default=D(2), maximum=20)
    if min(first_factor, next_factor, holiday_factor) < 1:
        raise ValueError("Коэффициент оплаты сверхурочных и РВ должен быть не меньше 1.")
    if hours["night"] and night_pct < 20:
        warnings.append("Доплата за ночные ниже 20%. Проверьте применимость выбранной ставки.")
    if hours["overtime"] and (first_factor < D("1.5") or next_factor < 2):
        warnings.append("Применён пониженный коэффициент сверхурочных. Сверьте условия оплаты или отгула.")
    if hours["holiday"] and holiday_factor < 2:
        warnings.append("Применён коэффициент РВ ниже 2. Сверьте условия оплаты или отгула.")
    extra_included = premium_rate * holiday_factor - rate
    if included and extra_included < 0:
        raise ValueError("Оплата включённых часов РВ по заданной ставке ниже уже начисленной явки. Проверьте тарифы.")

    def add(kind, description, minutes, hourly):
        if minutes:
            add_line(kind, f"{description} · {format_hours(minutes)} ч", _money(hourly * minutes / 60), minutes)

    add("regular", "Явка", hours["regular"], rate)
    add("night", "Ночные по ставке", hours["night"], rate)
    add("night_premium", "Доплата за ночные", hours["night"], rate * night_pct / 100)
    add("overtime", f"Сверхурочные ×{first_factor}", split[0], premium_rate * first_factor)
    add("overtime", f"Сверхурочные ×{next_factor}", split[1], premium_rate * next_factor)
    add("holiday", "РВ · отдельные часы", hours["holiday"] - included, premium_rate * holiday_factor)
    add("holiday_premium", "Доплата за РВ внутри смены", included, extra_included)
    base_pay = sum((amount for _, amount in lines), ZERO)
    regional_pct = _number(inputs["regional_pct"], "Районный коэффициент и северная надбавка в процентах", default=ZERO, maximum=1000)
    regional_pay = _money(base_pay * regional_pct / 100)
    if regional_pay:
        add_line("regional", "Районный коэффициент / надбавка на оплату часов", regional_pay)
    for label, amount, _, _, _ in manual_extras:
        add_line("extra", label, amount)
    add_benefits()
    if benefit_missing:
        return result
    gross = sum((amount for _, amount in lines), ZERO)
    main_base = base_pay + sum((amount for _, amount, tax, _, _ in extras if tax == "main"), ZERO)
    regional_base = regional_pay + sum((amount for _, amount, tax, _, _ in extras if tax == "regional"), ZERO)
    insurance_base = base_pay + regional_pay + sum((amount for _, amount, _, covered, _ in extras if covered), ZERO)
    injury_base = base_pay + regional_pay + sum((amount for _, amount, _, _, covered in extras if covered), ZERO)
    payment = _payment_date(inputs, start)
    advance = _money(_number(inputs["advance"], "Ранее выплачено на руки", default=ZERO))
    if benefit_tax_missing and inputs["tax_mode"] == "resident":
        tax = None
        missing.extend(benefit_tax_missing)
    elif advance and payment.year != start.year and inputs["tax_mode"] == "resident":
        tax = None
        missing.append("Есть аванс и выплата в другом календарном году. Введите общую сумму НДФЛ из бухгалтерии.")
    else:
        tax = _tax(inputs, payment, main_base, regional_base, missing)
        warnings.extend(benefit_tax_missing)
        if advance and inputs["tax_mode"] == "resident":
            warnings.append("Аванс учтён в остатке к выплате. Если деньги выплачены в разные даты, сверьте итоговый НДФЛ с бухгалтерией.")
    insurance = _insurance(inputs, start, insurance_base, missing_contributions)
    injury_rate = (_specified(inputs, "injury_pct", "Тариф на травматизм из уведомления СФР, %",
                              missing_contributions, 100) if injury_base else ZERO)
    missing.extend(missing_contributions)
    injury = _money(injury_base * injury_rate / 100) if injury_rate is not None else None
    additional_pct = _number(inputs["additional_pct"], "Дополнительный тариф взносов в процентах", default=ZERO, maximum=100)
    additional = _money(insurance_base * additional_pct / 100)
    withholding = _money(_number(inputs["withholding"], "Прочие удержания после НДФЛ", default=ZERO))
    net = gross - tax if tax is not None else None
    deductions = tax + withholding if tax is not None else None
    take_home = gross - deductions if deductions is not None else None
    due = take_home - advance if take_home is not None else None
    cost = gross + insurance + injury + additional if insurance is not None and injury is not None else None
    if due is not None and due < 0:
        warnings.append("Получился отрицательный остаток к выплате. Сверьте аванс и удержания.")
    if withholding and not withholding_basis:
        warnings.append("Укажите основание прочих удержаний для расчётного листка.")
    if hours["absences"] and not extras and not sfr_benefits:
        warnings.append("Проверьте начисления за оплачиваемые дни отсутствия.")
    if payment.month != start.month or payment.year != start.year:
        warnings.append("НДФЛ рассчитан по дате выплаты, взносы — по месяцу начисления.")
    result.update(gross=gross, tax=tax, insurance=insurance, injury=injury, additional=additional, net=net, due=due,
                  deductions=deductions, take_home=take_home,
                  employer_cost=cost, main_base=None if benefit_tax_missing else main_base,
                  regional_base=None if benefit_tax_missing else regional_base, insurance_base=insurance_base,
                  injury_base=injury_base, advance=advance, withholding=withholding, payment_date=payment.isoformat())
    return result
