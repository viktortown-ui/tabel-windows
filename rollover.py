"""Build a proposed rota for a later month from confirmed or repeated shifts."""

from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta

from domain import month_days, normalize_day
from schedules import normalize_schedule, plan_schedule


OFF = (0, 0)
OFF_CODES = frozenset(("В", "ОВ"))
WORK_CODES = frozenset(("", "Я", "Н"))
EMPTY_CODES = frozenset(("", "0", "-"))
MIN_WORKED = 6
INFERRED_WEEKLY = "rollover-weekly-"


@dataclass(frozen=True)
class Pattern:
    steps: tuple
    support: int
    exceptions: int


def _kind(calendar, day):
    value = (calendar or {}).get(day)
    return value.get("kind") if isinstance(value, dict) else value


def _base_shift(entry):
    code = entry.get("code", "").strip().upper()
    base = (entry.get("regular", 0), entry.get("night", 0))
    if code in WORK_CODES and 0 < sum(base) <= 1440 and min(base) >= 0:
        return base
    if code in OFF_CODES and not (any(base) or entry.get("holiday") or entry.get("overtime")):
        return OFF
    return None


def _empty_entry(entry):
    return (not any(entry.get(field) for field in ("regular", "night", "holiday", "overtime", "note"))
            and entry.get("code", "").strip().upper() in EMPTY_CODES)


def _evidence(source, row):
    limit = month_days(source["year"], source["month"])
    days = row.get("days", {})
    calendar = source.get("holidays", {})
    regular = {}
    explicit_off = set()
    blanks = set()
    for day in range(1, limit + 1):
        # Marked calendar exceptions can change a normal schedule for that one date.
        if _kind(calendar, day) in ("holiday", "working"):
            continue
        entry = days.get(day, {})
        value = _base_shift(entry)
        if value == OFF:
            explicit_off.add(day)
        elif value is not None:
            regular[day] = value
        elif _empty_entry(entry):
            blanks.add(day)
    return regular, explicit_off, blanks


def _distributions(length, regular, off):
    distributions = [Counter() for _ in range(length)]
    for day, value in regular.items():
        distributions[(day - 1) % length][value] += 1
    for day in off:
        distributions[(day - 1) % length][OFF] += 1
    return distributions


def _candidate(length, regular, explicit_off, blanks):
    first, last = min(regular), max(regular)
    interior_blanks = {day for day in blanks if first < day < last}
    distributions = _distributions(length, regular, explicit_off | interior_blanks)

    rhythm = []
    for counts in distributions:
        worked = sum(count for value, count in counts.items() if value != OFF)
        free = counts[OFF]
        if max(worked, free) < 2 or worked == free:
            return None, "rhythm"
        rhythm.append(worked > free)
    if all(rhythm) or not any(rhythm):
        return None, "rhythm"
    if any(not rhythm[(day - 1) % length] for day in regular):
        return None, "rhythm"
    if any(rhythm[(day - 1) % length] for day in explicit_off):
        return None, "rhythm"

    unexplained = sum(rhythm[(day - 1) % length] for day in interior_blanks)
    tolerance = int(len(regular) >= 8)
    if unexplained > tolerance:
        return None, "rhythm"
    if any(day > last and rhythm[(day - 1) % length] for day in blanks):
        return None, "tail"

    steps, support, duration_exceptions = [], 0, 0
    for on_duty, counts in zip(rhythm, distributions, strict=True):
        if not on_duty:
            steps.append(OFF)
            continue
        variants = [(value, count) for value, count in counts.most_common() if value != OFF]
        pair, n = variants[0]
        if n < 2 or any(count >= n for _, count in variants[1:]):
            return None, "duration"
        if any(tuple(map(bool, value)) != tuple(map(bool, pair)) for value, _ in variants[1:]):
            return None, "duration"
        support += n
        duration_exceptions += sum(count for _, count in variants[1:])
        steps.append(pair)
    exceptions = duration_exceptions + unexplained
    if exceptions > tolerance:
        return None, "duration"
    return Pattern(tuple(steps), support, exceptions), None


def _minimal_steps(steps):
    for period in range(2, len(steps)):
        if len(steps) % period == 0 and steps == steps[:period] * (len(steps) // period):
            return steps[:period]
    return steps


def _keep_best(candidates, fit):
    key = _minimal_steps(fit.steps)
    candidates[key] = max(candidates.get(key, fit), fit, key=lambda item: (item.support, -item.exceptions))


def _pick_unambiguous(candidates):
    ordered = sorted(candidates.items(), key=lambda item: (item[1].support, -item[1].exceptions), reverse=True)
    if len(ordered) > 1:
        best, alternate = ordered[0][1], ordered[1][1]
        if best.support - alternate.support <= 1 and best.exceptions >= alternate.exceptions:
            return None
    return ordered[0] if ordered else None


def _suggestion(regular, explicit_off, blanks, limit):
    # A suggestion still needs at least two identical observations for every step.
    if len(regular) < 9:
        return None
    first, last = min(regular), max(regular)
    off = explicit_off | {day for day in blanks if first < day < last}
    candidates = {}
    for length in range(max(2, limit - last + 1), limit // 2 + 1):
        distributions = _distributions(length, regular, off)
        winners = [counts.most_common(2) for counts in distributions]
        if any(not pair or pair[0][1] < 2 or len(pair) > 1 and pair[0][1] == pair[1][1] for pair in winners):
            continue
        steps = tuple(pair[0][0] for pair in winners)
        if OFF not in steps or all(step == OFF for step in steps):
            continue
        support = sum(steps[(day - 1) % length] == value for day, value in regular.items())
        learned = sum(pair[0][1] for pair in winners)
        available = len(regular) + len(off)
        if 10 * support >= 7 * len(regular) and 4 * learned >= 3 * available:
            _keep_best(candidates, Pattern(steps, support, available - learned))
    return _pick_unambiguous(candidates)


def _infer(source, row):
    regular, explicit_off, blanks = _evidence(source, row)
    if len(regular) < MIN_WORKED:
        return None, "unresolved", f"Отметок с обычными или ночными часами — {len(regular)}. Для повторения недостаточно данных."
    limit = month_days(source["year"], source["month"])
    candidates, failures = {}, set()
    for length in range(2, limit // 2 + 1):
        fit, failure = _candidate(length, regular, explicit_off, blanks)
        if failure:
            failures.add(failure)
            continue
        _keep_best(candidates, fit)
    if not candidates:
        proposed = _suggestion(regular, explicit_off, blanks, limit)
        if proposed:
            steps, fit = proposed
            note = (f"С предполагаемым графиком совпадает {fit.support} из {len(regular)} смен. "
                    "Сверьте фазу и часы перед применением.")
            return _profile(source, row, steps), "review", note
        if "duration" in failures:
            return None, "unresolved", "Состав или длительность повторяющихся смен расходятся. Укажите график вручную."
        if "tail" in failures:
            return None, "unresolved", "В конце месяца отсутствуют отметки на предполагаемые рабочие дни. Фаза требует проверки."
        return None, "unresolved", "Часы и выходные не образуют устойчивого повторения. Укажите график вручную."
    chosen = _pick_unambiguous(candidates)
    if not chosen:
        return None, "unresolved", "Подходит несколько вариантов длины или фазы. Укажите график вручную."
    steps, best = chosen
    note = f"Подтверждено совпадающими отметками смен — {best.support}."
    if best.exceptions:
        note += f" Разовых отклонений — {best.exceptions}."
    return _profile(source, row, steps), "ready", note


def _step(pair):
    if pair == OFF:
        return {"code": "В"}
    return {key: value for key, value in zip(("regular", "night"), pair, strict=True) if value}


def _cycle_label(steps):
    states = tuple(pair != OFF for pair in steps)
    transitions = sum(state != states[index - 1] for index, state in enumerate(states))
    if transitions == 2:
        work = sum(states)
        return f"{work}/{len(states) - work}"
    return f"Цикл {len(states)} дн."


def _profile(source, row, steps):
    start = date(source["year"], source["month"], 1)
    suffix = f"{row['id']}-{start:%Y%m}"
    if len(steps) == 7:
        by_weekday = [steps[(weekday - start.weekday()) % 7] for weekday in range(7)]
        profile = {"id": INFERRED_WEEKLY + suffix, "kind": "weekly", "anchor": "",
                   "name": "По дням недели", "steps": list(map(_step, by_weekday))}
        if _office_pattern(profile):
            profile["name"] = "5/2"
    else:
        offset = next(index for index, pair in enumerate(steps) if pair != OFF and steps[index - 1] == OFF)
        profile = {"id": "rollover-cycle-" + suffix, "kind": "cycle",
                   "anchor": (start + timedelta(days=offset)).isoformat(), "name": _cycle_label(steps),
                   "steps": list(map(_step, steps[offset:] + steps[:offset]))}
    return normalize_schedule(profile)


def _office_pattern(profile):
    days = profile["steps"]
    return (all(step.get("regular") and not step.get("night") for step in days[:5])
            and len({step.get("regular") for step in days[:5]}) == 1
            and all(step.get("code") == "В" for step in days[5:]))


def _build_days(row, profile, year, month, calendar):
    limit = month_days(year, month)
    target = {"year": year, "month": month, "rows": [{"id": row["id"], "name": row["name"], "days": {}}]}
    result = plan_schedule(target, profile, [row["id"]], 1, limit, holidays=calendar)
    return result["changes"].get(row["id"], {})


def build_rollover(source, year, month, *, row_ids=None, known=None, calendar=None):
    """Prepare proposed daily entries without writing or changing the source sheet."""
    try:
        year, month = int(year), int(month)
        target = date(year, month, 1)
    except (ValueError, TypeError, OverflowError):
        raise ValueError("Укажите корректный месяц для нового графика.") from None
    if target <= date(source["year"], source["month"], 1):
        raise ValueError("Для продолжения графика выберите месяц после исходного табеля.")
    selection = set(row_ids) if row_ids is not None else None
    known = known or {}
    calendar = {day: entry if isinstance(entry, dict) else {"kind": entry}
                for day, entry in (calendar or {}).items()}
    rows, changes, profiles = [], {}, {}
    suggested_changes, suggested_profiles = {}, {}
    for row in source["rows"]:
        row_id = row["id"]
        if selection is not None and row_id not in selection:
            continue
        profile, days, status = None, {}, "unresolved"
        try:
            if row_id in known:
                profile = normalize_schedule(known[row_id])
                status = "ready"
                reason = "Использован подтверждённый график сотрудника."
            else:
                profile, status, reason = _infer(source, row)
            if profile:
                days = _build_days(row, profile, year, month, calendar)
        except ValueError as error:
            profile, status = None, "unresolved"
            reason = str(error)
        label = profile["name"] if profile else "Не определён"
        result = {"row_id": row_id, "employee": row, "status": status,
                  "label": label, "reason": reason, "days": days}
        if profile:
            result["profile"] = profile
            if status == "review":
                suggested_profiles[row_id] = profile
                suggested_changes[row_id] = days
            else:
                profiles[row_id] = profile
                changes[row_id] = days
        rows.append(result)
    return {"rows": rows, "changes": changes, "profiles": profiles,
            "suggested_changes": suggested_changes, "suggested_profiles": suggested_profiles}
