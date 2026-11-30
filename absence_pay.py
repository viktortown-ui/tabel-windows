"""Gross annual leave and ordinary employee sickness by confirmed earnings bases."""

from calendar import monthrange
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re

from absences import included_days, normalize_period


D = Decimal
CENT = D("0.01")
MONTH_DAYS = D("29.3")
# Annual earnings caps for sickness insurance (see the SFR 2024–2026 tables).
INSURANCE_CAPS = {2022: 1_032_000, 2023: 1_917_000, 2024: 2_225_000, 2025: 2_759_000, 2026: 2_979_000}
FEDERAL_MINIMUM_WAGE = {2024: 19_242, 2025: 22_440, 2026: 27_093}
PENDING_MINIMUM_WAGE_YEAR = 2027
SOURCES = (
    ("Правительство · средний заработок и отпускные с сентября 2025 года",
     "https://publication.pravo.gov.ru/document/0001202504250031"),
    ("Роструд · средний заработок и отпускные по прежним правилам",
     "https://git27.rostrud.gov.ru/upload/iblock/908/prikaz-rostruda-ot-11_11_2022-n-253-ob-utverzhdenii-rukovods.pdf"),
    ("СФР · пособие по временной нетрудоспособности",
     "https://sfr.gov.ru/grazhdanam/socialnoe_strahovanie/posobie_po_vremennoi_netrudosposobnosti/"),
    ("СФР · первые три дня, страховой стаж и расчёт из МРОТ",
     "https://sfr.gov.ru/employers/lk_insurer/baza_znanij/eln_vyplaty_oss_1/"),
    ("СФР · выплаты на 2026 год",
     "https://sfr.gov.ru/files/id/press_center/pr/booklet/2026/Vyiplatyi_po_obyazatelnomu_sotsialnomu_strahovaniyu_2026.pdf"),
    ("ФНС · предельные базы взносов, в том числе за 2025 и 2026 годы",
     "https://www.nalog.gov.ru/rn77/taxation/insprem/"),
    ("ФНС · отдельная база НДФЛ для районной и северной части отпускных и больничных с 2026 года",
     "https://www.nalog.gov.ru/rn10/news/activities_fts/16633669/"),
)


def _date(value):
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        raise ValueError("Укажите дату начала отпуска или больничного.") from None


def basis_months(start):
    when = _date(start)
    current = when.year * 12 + when.month - 1
    return tuple((index // 12, index % 12 + 1) for index in range(current - 12, current))


def basis_years(start):
    year = _date(start).year
    return year - 2, year - 1


def _money(value):
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _number(value, field, maximum=1_000_000_000):
    raw = "".join(str(value).split()).replace(",", ".")
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]{1,4})?", raw):
        raise ValueError(f"{field}. Введите неотрицательное число.")
    try:
        result = D(raw)
    except InvalidOperation:
        raise ValueError(f"{field}. Проверьте число.") from None
    if result > maximum:
        raise ValueError(f"{field}. Допустимое значение до {maximum}.")
    return result


def _integer(value, field, maximum):
    result = _number(value, field, maximum)
    if result != result.to_integral_value():
        raise ValueError(f"{field}. Введите целое число.")
    return int(result)


def _minimum_wage(year, confirmed_minimum_2027):
    if year in FEDERAL_MINIMUM_WAGE:
        return D(FEDERAL_MINIMUM_WAGE[year])
    if year == PENDING_MINIMUM_WAGE_YEAR:
        if confirmed_minimum_2027:
            minimum = _integer(confirmed_minimum_2027, "Подтверждённый федеральный МРОТ на 2027 год", 1_000_000)
            if minimum <= 0:
                raise ValueError("Федеральный МРОТ должен быть больше нуля.")
            return D(minimum)
        raise ValueError("Для 2027 года в программе пока нет подтверждённого федерального МРОТ. "
                         "Введите МРОТ по опубликованному закону или укажите готовую сумму начисления.")
    raise ValueError(f"Для {year} года в программе пока нет подтверждённого федерального МРОТ. Укажите сумму вручную.")


def _vacation_average(start, months):
    expected = basis_months(start)
    missing = [f"{month:02d}.{year}" for year, month in expected if (year, month) not in months]
    if missing:
        raise ValueError(f"Заполните базу для расчёта отпускных за месяцы: {', '.join(missing)}.")
    earnings, eligible = D(0), D(0)
    full_period = True
    for year, month in expected:
        key = f"{month:02d}.{year}"
        entry = months[year, month]
        if not isinstance(entry, dict):
            raise ValueError(f"Введите сумму и исключённые календарные дни за {key}.")
        length = monthrange(year, month)[1]
        excluded = _integer(entry.get("excluded_days"), f"Исключённые календарные дни за {key}", length)
        amount = _number(entry.get("amount"), f"База за {key}")
        if excluded == length and amount:
            raise ValueError(f"{key}: при полном исключении месяца укажите нулевую базу.")
        earnings += amount
        eligible += MONTH_DAYS * (length - excluded) / length
        full_period = full_period and excluded == 0
    if not eligible or not earnings:
        raise ValueError("В обычном расчётном периоде нет учитываемого заработка или дней. Укажите рассчитанные отпускные вручную.")
    return earnings / eligible, full_period


def _sick_averages(start, amounts, service_months, part_time, regional_factor, confirmed_minimum_2027):
    if service_months is None or service_months == "":
        raise ValueError("Укажите страховой стаж на дату начала больничного в полных месяцах.")
    service = _integer(service_months, "Страховой стаж в месяцах", 1200)
    years = basis_years(start)
    if any(year not in INSURANCE_CAPS for year in years):
        raise ValueError(f"Для больничных с началом в {start.year} году в программе нет двух подтверждённых "
                         "лимитов базы. Укажите сумму вручную.")
    missing = [str(year) for year in years if year not in amounts]
    if missing:
        raise ValueError(f"Подтвердите базу для больничного за годы: {', '.join(missing)}. При отсутствии заработка подтвердите ноль.")
    minimum_wage = _minimum_wage(start.year, confirmed_minimum_2027) * regional_factor
    earnings = sum(min(_number(amounts[year], f"Облагаемый взносами заработок за {year}"), D(INSURANCE_CAPS[year]))
                   for year in years)
    # Compare actual average with the minimum for the employee's employment fraction.
    average = max(earnings, minimum_wage * part_time * 24) / 730
    share = D(1) if service >= 96 else D("0.8") if service >= 60 else D("0.6")
    return average, average * share, minimum_wage * part_time, service


def _sick_by_day(days, average_pay, minimum, service, regional_factor, confirmed_minimum_2027):
    for index, day in enumerate(days):
        month_days = monthrange(day.year, day.month)[1]
        amount = max(average_pay, minimum / month_days)
        if service < 6:
            amount = min(amount, _minimum_wage(day.year, confirmed_minimum_2027) * regional_factor / month_days)
        yield day, amount if index < 3 else D(0), amount if index >= 3 else D(0)


def _result(days, average):
    by_month = {}
    for when, employer, fund in days:
        month = by_month.setdefault((when.year, when.month), {"employer": D(0), "fund": D(0), "paid_days": 0})
        month["employer"] += employer
        month["fund"] += fund
        month["paid_days"] += 1
    totals = {key: D(0) for key in ("employer", "fund")}
    for key in totals:
        unrounded = D(0)
        for month in by_month.values():
            unrounded += month[key]
            rounded = _money(unrounded)
            month[key] = rounded - totals[key]
            totals[key] = rounded
    return dict(totals, average=_money(average), total=sum(totals.values()),
                paid_days=sum(item["paid_days"] for item in by_month.values()), by_month=by_month)


def calculate_absence_pay(period, *, vacation_months=None, sick_years=None, service_months=None,
                          part_time="1", regional_factor="1", holidays=(), confirmed_minimum_2027=""):
    """Calculate the standard case from eligible earnings and confirmed time exclusions.

    Vacation uses calendar days. Sickness is an ordinary accrual for an employed worker's own
    disease or non-occupational injury. Eligibility exceptions and earnings adjustments that
    require source documents are dealt with before calling the engine or entered manually.
    """
    period = normalize_period(period)
    start = _date(period["start_on"])
    days = included_days(period, holidays)
    if not days:
        return _result((), D(0))
    part = _number(part_time, "Доля рабочего времени", 1)
    if part <= 0:
        raise ValueError("Доля рабочего времени должна быть больше 0 и не больше 1.")
    if period["code"] == "ОТ":
        average, full_period = _vacation_average(start, vacation_months or {})
        if full_period and part == 1:
            average = max(average, _minimum_wage(start.year, confirmed_minimum_2027) / MONTH_DAYS)
        return _result(((day, average, D(0)) for day in days), average)
    region = _number(regional_factor, "Районный коэффициент", 10)
    if region < 1:
        raise ValueError("Районный коэффициент указывается числом от 1. Например, 1,15.")
    average, average_pay, minimum, service = _sick_averages(
        start, sick_years or {}, service_months, part, region, confirmed_minimum_2027)
    return _result(_sick_by_day(days, average_pay, minimum, service, region, confirmed_minimum_2027), average)
