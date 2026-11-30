"""Match and apply a reviewed Excel import of confirmed benefit earnings."""

from collections import Counter, defaultdict
from dataclasses import replace as with_fields
from decimal import Decimal
from hashlib import sha256
import json
from os.path import normcase
from pathlib import Path
import re
from uuid import uuid4

from domain import month_days


def _identity(value):
    return " ".join(str(value or "").casefold().replace("ё", "е").split())


def _name(value):
    return re.sub(r"\s*\.\s*", ".", _identity(value))


def _initials(name):
    surname, separator, rest = name.partition(" ")
    if not separator:
        return None, False
    parts = rest.replace(".", " ").split()
    if not 1 <= len(parts) <= 2 or not all(part.isalpha() for part in parts):
        return None, False
    return (surname, "".join(part[0] for part in parts)), all(len(part) == 1 for part in parts)


def _number_key(value):
    return "".join(_identity(value).split())


def _numeric_key(value):
    return value.lstrip("0") or "0"


def _profile_key(store, sheet_id):
    sheet = store.db.execute("SELECT organization FROM sheets WHERE id=?", (sheet_id,)).fetchone()
    if sheet is None:
        raise ValueError("Откройте табель работодателя, для которого настраиваете импорт.")
    return "benefit_history_profiles:" + sha256(_identity(sheet["organization"]).encode()).hexdigest()


def list_profiles(store, sheet_id):
    key = _profile_key(store, sheet_id)
    try:
        profiles = json.loads(store.get_preference(key, "[]"))
        if not isinstance(profiles, list) or any(
            not isinstance(item, dict) or not isinstance(item.get("mapping"), dict)
            or not isinstance(item.get("name"), str) or not isinstance(item.get("id"), str) for item in profiles
        ):
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError("Проверьте сохранённые схемы импорта у этого работодателя.") from None
    return profiles


def profile(store, sheet_id, profile_id):
    if found := next((item for item in list_profiles(store, sheet_id) if item["id"] == profile_id), None):
        return found
    raise ValueError("Схема импорта отсутствует или была удалена. Выберите схему заново.")


def _write_profiles(store, sheet_id, profiles):
    store.db.execute("INSERT OR REPLACE INTO preferences(key,value) VALUES(?,?)", (
        _profile_key(store, sheet_id), json.dumps(profiles, ensure_ascii=False, separators=(",", ":")),
    ))


def save_profile(store, sheet_id, name, mapping, profile_id):
    from benefit_history_import import normalize_benefit_mapping

    name = " ".join(str(name or "").split())
    if not name or len(name) > 80:
        raise ValueError("Введите название схемы длиной от 1 до 80 знаков.")
    mapping = normalize_benefit_mapping(mapping, persistent=True)
    profiles = list_profiles(store, sheet_id)
    if profile_id is not None and all(item["id"] != profile_id for item in profiles):
        raise ValueError("Эта схема больше не доступна.")
    if any(_identity(item["name"]) == _identity(name) and item["id"] != profile_id for item in profiles):
        raise ValueError("Схема с таким названием уже есть. Выберите её для обновления или укажите новое название.")
    record = {"id": profile_id or uuid4().hex, "name": name, "mapping": mapping}
    _write_profiles(store, sheet_id, [record, *(item for item in profiles if item["id"] != record["id"])])
    return record


def delete_profile(store, sheet_id, profile_id):
    profiles = list_profiles(store, sheet_id)
    remaining = [item for item in profiles if item["id"] != profile_id]
    if len(remaining) == len(profiles):
        raise ValueError("Эта схема больше не доступна.")
    _write_profiles(store, sheet_id, remaining)


def import_context(store, sheet_id, mapping, profile_id):
    if profile_id is not None:
        if mapping is not None:
            raise ValueError("Выберите сохранённую схему или настройте столбцы вручную.")
        selected = profile(store, sheet_id, profile_id)
        return {"profile_id": profile_id, "profile_name": selected["name"], "mapping": selected["mapping"]}
    if mapping is not None:
        from benefit_history_import import normalize_benefit_mapping

        mapping = normalize_benefit_mapping(mapping)
    return {"profile_id": None, "profile_name": "", "mapping": mapping}


def attach_context(report, context):
    token_data = json.dumps([report["token"], context], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    report.update(context, token=sha256(token_data.encode()).hexdigest())
    if (context["mapping"] or {}).get("vacation_full_months"):
        report["warnings"].append("Схема использует 0 исключённых дней для отпускных. "
                                  "Сверьте, что загружаются только полностью отработанные месяцы.")
    return report


def read_batch(paths, mapping, expected_digests=None):
    from benefit_history_import import BenefitIssue, BenefitWorkbook, inspect_benefit_history, parse_benefit_history

    if isinstance(paths, (str, bytes, Path)):
        raise ValueError("Выберите файлы для общей загрузки.")
    paths = tuple(paths)
    if not paths:
        raise ValueError("Выберите хотя бы один файл для загрузки.")
    expected = (None,) * len(paths) if expected_digests is None else tuple(expected_digests)
    if len(expected) != len(paths):
        raise ValueError("Список выбранных файлов изменился. Откройте файлы заново.")
    items = {}
    for name, digest in zip(paths, expected, strict=True):
        path = Path(name).resolve()
        key = normcase(str(path))
        previous = items.get(key)
        if previous is None or previous[1] is None:
            items[key] = (path, digest)
        elif digest is not None and digest != previous[1]:
            raise ValueError("Список выбранных файлов изменился. Откройте файлы заново.")

    records, issues, files, manifest = [], [], [], []
    for key in sorted(items):
        path, required_digest = items[key]
        raw = None
        try:
            raw = path.read_bytes()
        except OSError:
            pass
        digest = sha256(raw).hexdigest() if raw is not None else None
        if required_digest is not None and digest != required_digest:
            raise ValueError(f"Файл «{path.name}» изменился после открытия. Откройте файлы заново.")
        file_path = str(path)
        manifest.append((key, digest))
        status, message = "ready", ""
        try:
            if raw is None:
                raise ValueError("Файл недоступен. Проверьте путь и права чтения.")
            source = inspect_benefit_history(path, raw=raw)
            parsed = parse_benefit_history(path, mapping=mapping, source=source)
        except (ValueError, RuntimeError) as error:
            status, message = "error", str(error)
            issues.append(BenefitIssue("", 0, message, file_path))
        else:
            records.extend(with_fields(record, file_path=file_path) for record in parsed.records)
            issues.extend(with_fields(issue, file_path=file_path) for issue in parsed.issues)
            if not parsed.records:
                status = "error"
                message = parsed.issues[0].message if parsed.issues else "В файле нет строк для загрузки."
        files.append({"file": path.name, "path": file_path, "status": status, "message": message})

    manifest_data = json.dumps(manifest, ensure_ascii=False, separators=(",", ":"))
    batch = BenefitWorkbook(Path(files[0]["path"]), sha256(manifest_data.encode()).hexdigest(),
                            tuple(records), tuple(issues))
    return batch, files


def attach_batch(report, files):
    failed = sum(item["status"] == "error" for item in files)
    report.update(file_count=len(files), failed_files=failed, files=files)
    if failed:
        report["warnings"].insert(0, f"Файлов без данных для загрузки: {failed}. Причины указаны в предпросмотре.")
    return report


def _source_fields(item):
    path = item.file_path
    return {"file": Path(path).name if path else "", "file_path": path}


def _roster(store, organization):
    people = {}
    for row in store.db.execute(
        "SELECT r.person_id,r.name,r.number,s.organization FROM sheet_rows r JOIN sheets s ON s.id=r.sheet_id "
        "ORDER BY s.year DESC,s.month DESC,s.id DESC,r.id DESC",
    ):
        if _identity(row["organization"]) != organization:
            continue
        person = people.setdefault(row["person_id"], {"name": row["name"], "names": set(), "numbers": set()})
        if name := _name(row["name"]):
            person["names"].add(name)
        if number := _number_key(row["number"]):
            person["numbers"].add(number)
    names, initials, short_names, numbers, numeric = (defaultdict(set) for _ in range(5))
    for identifier, person in people.items():
        for name in person["names"]:
            names[name].add(identifier)
            key, abbreviated = _initials(name)
            if key:
                initials[key].add(identifier)
                if abbreviated:
                    short_names[key].add(identifier)
        for number in person["numbers"]:
            numbers[number].add(identifier)
            if number.isascii() and number.isdigit():
                numeric[_numeric_key(number)].add(identifier)
    return people, names, initials, short_names, numbers, numeric


def _match(row, roster):
    people, names, initials, short_names, numbers, numeric = roster
    name, number = _name(row.name), _number_key(row.number)
    named = names.get(name, set())
    matched_by_initials = False
    aliases = set()
    if name:
        key, abbreviated = _initials(name)
        aliases = initials.get(key, set())
        if abbreviated:
            named = named | aliases
            matched_by_initials = bool(named)
        elif not named:
            named = short_names.get(key, set())
            matched_by_initials = bool(named)
    if number and row.number_numeric and number.isascii() and number.isdigit():
        numbered = numeric.get(_numeric_key(number), set())
    else:
        numbered = numbers.get(number, set())
    if matched_by_initials and len(aliases) > 1 and len(named & numbered) != 1:
        raise ValueError("У нескольких сотрудников совпадают фамилия и инициалы. Укажите табельный номер.")
    if name and number and numbered:
        candidates = named & numbered
        if not candidates:
            raise ValueError("Табельный номер и ФИО не совпадают со строками архива.")
    elif name:
        candidates = named
        if len(candidates) == 1 and number and people[next(iter(candidates))]["numbers"]:
            raise ValueError("Для этого ФИО в архиве указан другой табельный номер.")
    else:
        candidates = numbered
    if not candidates:
        raise ValueError("Сотрудник не найден в табелях выбранной организации.")
    if len(candidates) > 1:
        raise ValueError("Подходят несколько сотрудников. Уточните ФИО и табельный номер.")
    identifier = next(iter(candidates))
    if matched_by_initials:
        note = "Совпадение по фамилии и инициалам. Сверьте сотрудника."
    elif number and not numbered:
        note = "Сопоставлено по ФИО. У сотрудника в базе нет табельного номера."
    else:
        note = ""
    return identifier, people[identifier]["name"], note


def _entries(record):
    if record.vacation_amount is not None:
        yield "vacation", record.vacation_amount, record.excluded_days
    if record.sick_amount is not None:
        yield "sick_month" if record.month else "sick_year", record.sick_amount, None


def _existing(store, organization):
    result = {("vacation" if month else "sick_year", person, year, month): (amount, days if month else None)
              for person, year, month, amount, days in store.db.execute(
                  "SELECT person_id,year,month,amount,excluded_days FROM benefit_history WHERE organization=?",
                  (organization,))}
    result.update({("sick_month", person, year, month): (amount, None)
                   for person, year, month, amount in store.db.execute(
                       "SELECT person_id,year,month,amount FROM benefit_sick_months WHERE organization=?",
                       (organization,))})
    return result


def make_plan(store, parsed, sheet_id, replace):
    sheet = store.db.execute("SELECT organization FROM sheets WHERE id=?", (sheet_id,)).fetchone()
    if sheet is None:
        raise ValueError("Откройте табель работодателя, для которого нужно загрузить историю.")
    if type(replace) is not bool:
        raise ValueError("Снова откройте предпросмотр для выбора режима замены.")
    organization = _identity(sheet["organization"])
    roster = _roster(store, organization)
    existing = _existing(store, organization)
    by_key = {}
    rows = [dict(sheet=issue.sheet, row=issue.row, person="", period="", type="", amount="",
                 excluded_days=None, status="error", message=issue.message, **_source_fields(issue))
            for issue in parsed.issues]
    warnings = []
    operations = []
    for record in parsed.records:
        period = f"{record.month:02d}.{record.year}" if record.month else str(record.year)
        for kind, amount, excluded in _entries(record):
            row = dict(sheet=record.sheet, row=record.row, person=record.name or record.number,
                       period=period, type=kind, amount=amount, excluded_days=excluded, status="", message="",
                       **_source_fields(record))
            rows.append(row)
            try:
                if record.organization and _identity(record.organization) != organization:
                    raise ValueError("Организация в Excel отличается от организации открытого табеля.")
                if kind == "vacation" and (not record.month or excluded is None or
                        not 0 <= excluded <= month_days(record.year, record.month) or
                        (excluded == month_days(record.year, record.month) and Decimal(amount))):
                    raise ValueError("Проверьте заработок и число исключённых дней за месяц.")
                identifier, person, note = _match(record, roster)
                row.update(person=person, message=note)
                key = (kind, identifier, record.year, record.month)
                by_key.setdefault(key, []).append((row, (Decimal(amount), excluded)))
            except ValueError as error:
                row.update(status="error", message=str(error))

    for key, entries in by_key.items():
        row, value = entries[0]
        if any(other != value for _, other in entries):
            location = "В выбранных файлах" if len({item["file_path"] for item, _ in entries}) > 1 else "В файле"
            for collision, _ in entries:
                collision.update(status="error", message=f"{location} разные значения для одного сотрудника и периода.")
            continue
        for duplicate, _ in entries[1:]:
            message = ("Такая же строка уже есть в другом выбранном файле."
                       if row["file_path"] != duplicate["file_path"] else "Такая же строка уже есть в этом файле.")
            duplicate.update(status="duplicate", message=message)
        old = existing.get(key)
        if old is None:
            row["status"] = "add"
        elif (Decimal(old[0]), old[1]) == value:
            row["status"] = "unchanged"
        else:
            row["status"] = "replace" if replace else "preserved"
            previous = f"В базе {old[0]} ₽"
            if old[1] is not None:
                previous += f", исключено дней {old[1]}"
            action = "будет заменено" if replace else "сохранится"
            row["message"] = " ".join(filter(None, (row["message"], f"{previous} · {action}.")))
        if row["status"] in ("add", "replace"):
            operations.append((*key, organization, str(value[0]), value[1]))

    if any(row["type"] == "sick_month" for row in rows):
        warnings.append("Для больничного используются 12 месячных сумм за год или готовый годовой итог. "
                        "Если в базе есть годовой итог, он имеет приоритет.")
    if any(row["status"] == "error" for row in rows):
        warnings.append("Строки с ошибками будут пропущены.")
    count = Counter(row["status"] for row in rows)
    fingerprint = [parsed.digest, sheet_id, organization, replace, rows, operations]
    token = sha256(json.dumps(fingerprint, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    report = dict(input_rows=len({(row["file_path"], row["sheet"], row["row"]) for row in rows if row["row"]}),
                  ready_count=count["add"] + count["replace"], adds=count["add"], replacements=count["replace"],
                  unchanged=count["unchanged"], conflicts=count["error"],
                  skipped=count["error"] + count["preserved"] + count["duplicate"],
                  rows=rows, warnings=warnings, org=sheet["organization"], token=token,
                  sheet_id=sheet_id, replace=replace)
    return report, operations


def write_plan(store, operations):
    monthly, basis = [], []
    for kind, person, year, month, organization, amount, excluded in operations:
        row = (person, organization, year, month, amount)
        if kind == "sick_month":
            monthly.append(row)
        else:
            basis.append((*row, excluded or 0))
    store.db.executemany(
        "INSERT INTO benefit_history(person_id,organization,year,month,amount,excluded_days,origin) VALUES(?,?,?,?,?,?,'excel') "
        "ON CONFLICT(person_id,organization,year,month) DO UPDATE SET amount=excluded.amount,"
        "excluded_days=excluded.excluded_days,origin=excluded.origin",
        basis,
    )
    store.db.executemany(
        "INSERT INTO benefit_sick_months(person_id,organization,year,month,amount) VALUES(?,?,?,?,?) "
        "ON CONFLICT(person_id,organization,year,month) DO UPDATE SET amount=excluded.amount",
        monthly,
    )
