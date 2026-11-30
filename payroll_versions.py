"""Freeze a reviewed payroll registry and its printable documents in the local archive."""

from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from exchange import _safe_write
from payroll_excel import export_payroll_xlsx
from payroll_print import _slip_values, export_pay_slip
from payroll_registry import MONEY_FIELDS, build_payroll_registry


WORKBOOK = "Ведомость.xlsx"
MANIFEST = "Манифест.json"
FORMAT = "tabel.payroll-version/1"
STATUSES = ("added", "removed", "unavailable", "duplicate", "changed", "unchanged")
SHEET_FIELDS = ("id", "year", "month", "title", "organization", "department", "okpo",
                "document_date", "notes", "prepared_by", "approved_by", "source_sheet", "holidays")
EMPLOYEE_FIELDS = ("id", "person_id", "name", "number", "position", "rate", "group_id",
                   "group_name", "days")
FIELD_LABELS = dict(gross="Начислено", tax="НДФЛ", withholding="Прочие удержания",
                    deductions="Удержано всего", take_home="На руки", advance="Уже выплачено",
                    due="Осталось выплатить")


def _decimal(value):
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(type(value).__name__)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      default=_decimal, allow_nan=False)


def _digest(content):
    if isinstance(content, str):
        content = content.encode("utf-8")
    return sha256(content).hexdigest()


def _trim(value, label, limit):
    value = " ".join(str(value or "").split())
    if len(value) > limit:
        raise ValueError(f"{label} должно помещаться в {limit} знаков.")
    return value


def _sheet(store, sheet_id):
    sheet = store.get_sheet(sheet_id)
    if sheet is None:
        raise ValueError("Откройте табель, для которого надо сохранить версию.")
    return sheet


def _group_name(sheet, scope, group_id):
    if scope != "group":
        return ""
    return next(group["name"] for group in sheet["groups"] if group["id"] == group_id)


def _capture(store, sheet, scope, group_id):
    if scope != "group":
        group_id = None
    inputs = {}

    def load_inputs(row_id):
        inputs[row_id] = store.calculation_inputs(row_id)
        return inputs[row_id]

    registry = build_payroll_registry(sheet, load_inputs, scope, group_id)
    employees, problems, warnings = [], [], []
    if not registry["rows"]:
        problems.append("В выбранной области нет сотрудников.")
    people = Counter(entry["employee"]["person_id"] for entry in registry["rows"])
    width = max(3, len(str(len(registry["rows"]))))
    for index, entry in enumerate(registry["rows"], start=1):
        row, result = entry["employee"], entry["result"]
        name = row["name"]
        if people[row["person_id"]] > 1:
            problems.append(f"{name} · Сотрудник встречается в нескольких строках выбранной области.")
        if entry["status"] != "ready":
            reasons = entry["issues"] or ["Заполните данные для расчёта."]
            problems.extend(f"{name} · {reason}" for reason in reasons)
        else:
            try:
                _slip_values(result)
            except ValueError as error:
                problems.append(f"{name} · {error}")
            warnings.extend(f"{name} · {reason}" for reason in entry["issues"])
        employee = {key: row[key] for key in EMPLOYEE_FIELDS}
        employee["row_id"] = employee.pop("id")
        employee.update(result=result, inputs=inputs.get(row["id"]), document=f"Листки/{index:0{width}}.pdf")
        employees.append(employee)
    basis = {
        "sheet": {key: sheet[key] for key in SHEET_FIELDS},
        "scope": scope,
        "group_id": group_id,
        "group_name": _group_name(sheet, scope, group_id),
        "scope_label": registry["scope"],
        "totals": registry["totals"],
        "employees": employees,
    }
    return basis, registry, list(dict.fromkeys(problems)), list(dict.fromkeys(warnings))


def _details(basis, problems, warnings):
    sheet = basis["sheet"]
    return {
        **{key: sheet[key] for key in ("year", "month", "title", "organization", "department")},
        "original_sheet_id": sheet["id"],
        **{key: basis[key] for key in ("scope", "group_id", "scope_label")},
        "employee_count": len(basis["employees"]),
        "payable": str(value) if (value := basis["totals"]["payable"]) is not None else None,
        "fingerprint": _digest(_json(basis)),
        "problems": problems,
        "warnings": warnings,
    }


def preview(store, sheet_id, *, scope="all", group_id=None):
    with store.db:
        store.db.execute("BEGIN")
        basis, _, problems, warnings = _capture(store, _sheet(store, sheet_id), scope, group_id)
    return _details(basis, problems, warnings)


def _build_bundle(sheet, registry, employees, header, snapshot_sha256):
    manifest = {"format": FORMAT, "version": header, "snapshot_sha256": snapshot_sha256, "files": []}
    package = BytesIO()

    def save_file(bundle, name, content):
        bundle.writestr(name, content)
        manifest["files"].append({"name": name, "sha256": _digest(content), "size": len(content)})

    with TemporaryDirectory(prefix="Tabel-version-") as temporary, ZipFile(package, "w", ZIP_DEFLATED) as bundle:
        directory = Path(temporary)
        workbook = directory / WORKBOOK
        export_payroll_xlsx(sheet, registry, workbook)
        save_file(bundle, WORKBOOK, workbook.read_bytes())
        for index, (entry, employee) in enumerate(zip(registry["rows"], employees, strict=True)):
            output = directory / f"{index}.pdf"
            export_pay_slip(sheet, entry["employee"], entry["result"], output)
            save_file(bundle, employee["document"], output.read_bytes())
        bundle.writestr(MANIFEST, _json(manifest) + "\n")
    return package.getvalue()


def create(store, sheet_id, *, scope="all", group_id=None, issued_on=None, note="", label="",
           expected_fingerprint=None):
    try:
        issue_date = date.fromisoformat(str(issued_on)).isoformat() if issued_on is not None else date.today().isoformat()
    except ValueError:
        raise ValueError("Введите дату выдачи в формате ГГГГ-ММ-ДД.") from None
    label = _trim(label, "Название версии", 100)
    note = _trim(note, "Примечание", 500)
    with store.db:
        store.db.execute("BEGIN IMMEDIATE")
        sheet = _sheet(store, sheet_id)
        basis, registry, problems, warnings = _capture(store, sheet, scope, group_id)
        details = _details(basis, problems, warnings)
        if expected_fingerprint is not None and details["fingerprint"] != expected_fingerprint:
            raise ValueError("Данные расчёта изменились после проверки. Откройте предпросмотр версии заново.")
        if problems:
            reasons = "\n".join(problems[:8])
            if len(problems) > 8:
                reasons += f"\nОсталось замечаний · {len(problems) - 8}."
            raise ValueError(f"Исправьте расчёты перед сохранением версии.\n{reasons}")
        options = dict(issued_on=issue_date, label=label, note=note)
        capture_key = _digest(_json(dict(options, fingerprint=details["fingerprint"])))
        previous = store.db.execute(
            "SELECT id FROM payroll_versions WHERE sheet_id=? AND capture_key=?", (sheet_id, capture_key),
        ).fetchone()
        if previous is not None:
            return _read_verified(store, previous[0])[0] | {"reused": True}
        version_id = store.db.execute("SELECT coalesce(max(id),0)+1 FROM payroll_versions").fetchone()[0]
        header = {key: value for key, value in details.items() if key not in ("problems", "warnings")}
        header.update(options, id=version_id, created_at=datetime.now().astimezone().isoformat(timespec="seconds"))
        snapshot = _json({"header": header, "basis": basis, "warnings": warnings})
        snapshot_sha256 = _digest(snapshot)
        bundle = _build_bundle(sheet, registry, basis["employees"], header, snapshot_sha256)
        bundle_sha256 = _digest(bundle)
        store.db.execute(
            "INSERT INTO payroll_versions(id,sheet_id,capture_key,snapshot,snapshot_sha256,package,bundle_sha256) "
            "VALUES(?,?,?,?,?,?,?)",
            (version_id, sheet_id, capture_key, snapshot, snapshot_sha256, bundle, bundle_sha256),
        )
    return header | {"sheet_id": sheet_id, "bundle_sha256": bundle_sha256, "reused": False}


def _snapshot(record):
    if _digest(record["snapshot"]) != record["snapshot_sha256"]:
        raise ValueError("Данные сохранённой версии повреждены. Сверьте резервную копию.")
    try:
        snapshot = json.loads(record["snapshot"])
        if snapshot["header"]["id"] != record["id"]:
            raise ValueError
        return snapshot
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError("Не удалось прочитать данные сохранённой версии.") from error


def _metadata(record, snapshot):
    return snapshot["header"] | {"sheet_id": record["sheet_id"], "bundle_sha256": record["bundle_sha256"]}


def list_versions(store, sheet_id=None):
    sql = "SELECT id,sheet_id,snapshot,snapshot_sha256,bundle_sha256 FROM payroll_versions"
    where, parameters = ("", ()) if sheet_id is None else (" WHERE sheet_id=?", (sheet_id,))
    return [_metadata(record, _snapshot(record))
            for record in store.db.execute(sql + where + " ORDER BY id DESC", parameters)]


def _read_verified(store, version_id, document=None):
    record = store.db.execute("SELECT * FROM payroll_versions WHERE id=?", (version_id,)).fetchone()
    if record is None:
        raise ValueError("Сохранённая версия отсутствует в архиве.")
    snapshot = _snapshot(record)
    bundle = record["package"]
    if _digest(bundle) != record["bundle_sha256"]:
        raise ValueError("Комплект документов повреждён. Сверьте резервную копию.")
    try:
        with ZipFile(BytesIO(bundle)) as source:
            manifest = json.loads(source.read(MANIFEST))
            expected = [WORKBOOK, *(employee["document"] for employee in snapshot["basis"]["employees"])]
            if (manifest["format"] != FORMAT or manifest["version"] != snapshot["header"]
                    or manifest["snapshot_sha256"] != record["snapshot_sha256"]
                    or [item["name"] for item in manifest["files"]] != expected
                    or source.namelist() != [*expected, MANIFEST]):
                raise ValueError
            target = None
            for item in manifest["files"]:
                content = source.read(item["name"])
                if len(content) != item["size"] or _digest(content) != item["sha256"]:
                    raise ValueError
                if item["name"] == document:
                    target = content
    except (BadZipFile, KeyError, TypeError, ValueError, IndexError) as error:
        raise ValueError("Состав или контрольные суммы комплекта документов не сходятся.") from error
    if document is not None and target is None:
        raise ValueError("Документ отсутствует в этой сохранённой версии.")
    return _metadata(record, snapshot), snapshot, manifest, bundle if document is None else target


def get_version(store, version_id):
    header, snapshot, manifest, _ = _read_verified(store, version_id)
    return header | {"manifest": manifest, "employees": snapshot["basis"]["employees"], "warnings": snapshot["warnings"]}


def document_bytes(store, version_id, name):
    if not isinstance(name, str) or not name:
        raise ValueError("Выберите документ сохранённой версии.")
    return _read_verified(store, version_id, name)[3]


def export_version(store, version_id, destination):
    bundle = _read_verified(store, version_id)[3]
    path = Path(destination)
    if path.resolve() == store.path.resolve():
        raise ValueError("Выберите отдельный файл для комплекта документов.")
    _safe_write(path, lambda temporary: Path(temporary).write_bytes(bundle))
    return path


def _money(result, key):
    value = result.get(key) if result else None
    return Decimal(value) if value is not None else None


def _identity(value):
    return " ".join(value.casefold().replace("ё", "е").split())


def _comparison_rows(frozen, current):
    before, after = defaultdict(list), defaultdict(list)
    for employee in frozen:
        before[employee["person_id"]].append((employee, employee["result"], True))
    for entry in current:
        row = entry["employee"]
        after[row["person_id"]].append((row, entry["result"], entry["status"] == "ready"))
    for identifier in dict.fromkeys([*before, *after]):
        old, new = before[identifier], after[identifier]
        row = (new or old)[0][0]
        baseline = _money(old[0][1], "due") if len(old) == 1 else None
        actual = _money(new[0][1], "due") if len(new) == 1 and new[0][2] else None
        fields, delta = {}, None
        if len(old) > 1 or len(new) > 1:
            status = "duplicate"
        elif not old:
            status = "added"
        elif not new:
            status = "removed"
        elif actual is None:
            status = "unavailable"
        else:
            for key in MONEY_FIELDS:
                previous, amount = _money(old[0][1], key), _money(new[0][1], key)
                if previous is not None and amount is not None and previous != amount:
                    fields[key] = dict(before=previous, after=amount, delta=amount-previous, label=FIELD_LABELS[key])
            delta = actual - baseline
            status = "changed" if fields else "unchanged"
        yield dict(person_id=identifier, name=row["name"], number=row.get("number", ""), status=status,
                   before=baseline, after=actual, delta=delta, fields=fields)


def compare_version(store, version_id):
    header, snapshot, _, _ = _read_verified(store, version_id)
    basis = snapshot["basis"]
    counts = dict.fromkeys(STATUSES, 0)
    sheet = store.get_sheet(header["sheet_id"]) if header["sheet_id"] is not None else None
    absent = "Исходный табель отсутствует. Сохранённые документы доступны."
    changed_scope = "Период или подразделение табеля изменились. Сохранённые документы доступны."
    if sheet is None or (sheet["year"], sheet["month"], _identity(sheet["organization"]), _identity(sheet["department"])) != (
            header["year"], header["month"], _identity(header["organization"]), _identity(header["department"])):
        return dict(available=False, message=absent if sheet is None else changed_scope, rows=[], counts=counts, delta=None)
    scope, group_id, message = header["scope"], header["group_id"], ""
    if scope == "group" and not any(group["id"] == group_id and group["name"] == basis["group_name"]
                                    for group in sheet["groups"]):
        message = "Состав исходной группы изменился. Сравниваются сотрудники из сохранённой версии."
        frozen_people = {employee["person_id"] for employee in basis["employees"]}
        sheet = sheet | {"rows": [employee for employee in sheet["rows"] if employee["person_id"] in frozen_people]}
        scope, group_id = "all", None
    current = build_payroll_registry(sheet, store.calculation_inputs, scope, group_id)["rows"]
    rows = list(_comparison_rows(basis["employees"], current))
    counts.update(Counter(row["status"] for row in rows))
    deltas = [row["delta"] for row in rows if row["delta"] is not None]
    return dict(available=True, message=message, rows=rows, counts=counts,
                delta=sum(deltas, Decimal(0)) if deltas else None)
