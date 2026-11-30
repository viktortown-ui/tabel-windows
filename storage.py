"""Local SQLite archive for monthly sheets, original workbooks and staff."""

from datetime import date, datetime
from functools import cache
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

from absences import included_days, normalize_period
from production_calendar import production_calendar
import benefit_store
from domain import MONTHS, format_hours, month_days, normalize_day, normalize_rule
from payroll import _duration, _number, calculate_payroll
from schedules import normalize_schedule, plan_schedule, schedule_minutes


APP_ID = 0x5441424C
SCHEMA_VERSION = 6
SHEET_FIELDS = ("organization", "department", "title", "okpo", "document_date", "notes", "prepared_by", "approved_by")
PERSON_FIELDS = ("name", "position", "number", "rate")
RECURRING_PAY = ("pay_mode", "rate", "norm_hours", "norm_from_schedule", "premium_rate", "night_pct",
                 "ot_first", "ot_next", "holiday_factor", "regional_pct", "tax_mode", "tax_pct",
                 "insurance_mode", "insurance_pct", "injury_pct", "additional_pct")

SCHEMA = """
CREATE TABLE sources (
    id INTEGER PRIMARY KEY, filename TEXT NOT NULL, digest TEXT NOT NULL UNIQUE,
    content BLOB NOT NULL, imported_at TEXT NOT NULL, warnings TEXT NOT NULL, supplemental TEXT NOT NULL
);
CREATE TABLE sheets (
    id INTEGER PRIMARY KEY, year INTEGER NOT NULL, month INTEGER NOT NULL,
    organization TEXT NOT NULL, department TEXT NOT NULL, title TEXT NOT NULL,
    okpo TEXT NOT NULL, document_date TEXT NOT NULL, notes TEXT NOT NULL,
    prepared_by TEXT NOT NULL, approved_by TEXT NOT NULL,
    source_id INTEGER REFERENCES sources(id), source_sheet TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX sheet_period ON sheets(year DESC, month DESC, id DESC);
CREATE TABLE people (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, position TEXT NOT NULL,
    number TEXT NOT NULL, rate TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
    identity TEXT NOT NULL, source_period INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX people_identity ON people(identity);
CREATE TABLE sheet_rows (
    id INTEGER PRIMARY KEY, sheet_id INTEGER NOT NULL REFERENCES sheets(id) ON DELETE CASCADE,
    person_id INTEGER NOT NULL REFERENCES people(id), name TEXT NOT NULL, position TEXT NOT NULL,
    number TEXT NOT NULL, rate TEXT NOT NULL, source_row TEXT NOT NULL DEFAULT ''
);
CREATE INDEX row_sheet ON sheet_rows(sheet_id, id);
CREATE TABLE days (
    row_id INTEGER NOT NULL REFERENCES sheet_rows(id) ON DELETE CASCADE,
    day INTEGER NOT NULL CHECK(day BETWEEN 1 AND 31),
    regular INTEGER NOT NULL, night INTEGER NOT NULL, overtime INTEGER NOT NULL, holiday INTEGER NOT NULL,
    holiday_included INTEGER NOT NULL, code TEXT NOT NULL, note TEXT NOT NULL,
    PRIMARY KEY (row_id, day)
);
CREATE TABLE preferences (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

MIGRATION_2 = """
CREATE TABLE sheet_groups (
    id INTEGER PRIMARY KEY, sheet_id INTEGER NOT NULL REFERENCES sheets(id) ON DELETE CASCADE,
    name TEXT NOT NULL, name_key TEXT NOT NULL, color TEXT NOT NULL,
    UNIQUE(sheet_id, name_key)
);
ALTER TABLE sheet_rows ADD COLUMN group_id INTEGER REFERENCES sheet_groups(id) ON DELETE SET NULL;
ALTER TABLE sheets ADD COLUMN rules TEXT NOT NULL DEFAULT '[]';
CREATE TABLE calendar_days (
    day TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('holiday','working'))
);
CREATE TABLE payroll_inputs (
    row_id INTEGER PRIMARY KEY REFERENCES sheet_rows(id) ON DELETE CASCADE,
    payload TEXT NOT NULL
);
"""

MIGRATION_3 = """
CREATE TABLE schedule_profiles (
    row_id INTEGER PRIMARY KEY REFERENCES sheet_rows(id) ON DELETE CASCADE,
    payload TEXT NOT NULL
);
CREATE TABLE rollover_links (
    sheet_id INTEGER PRIMARY KEY REFERENCES sheets(id) ON DELETE CASCADE,
    source_sheet_id INTEGER NOT NULL REFERENCES sheets(id) ON DELETE CASCADE
);
CREATE TABLE absence_periods (
    id INTEGER PRIMARY KEY,
    person_id INTEGER NOT NULL REFERENCES people(id),
    organization TEXT NOT NULL, department TEXT NOT NULL,
    code TEXT NOT NULL CHECK(code IN ('ОТ','Б')),
    start_on TEXT NOT NULL, end_on TEXT NOT NULL, note TEXT NOT NULL
);
CREATE INDEX absence_scope ON absence_periods(person_id,organization,department,start_on,end_on);
CREATE TABLE absence_marks (
    absence_id INTEGER NOT NULL REFERENCES absence_periods(id) ON DELETE CASCADE,
    row_id INTEGER NOT NULL REFERENCES sheet_rows(id) ON DELETE CASCADE,
    day INTEGER NOT NULL,
    previous TEXT NOT NULL, applied TEXT NOT NULL,
    PRIMARY KEY(row_id,day)
);
"""

MIGRATION_4 = """
CREATE TABLE benefit_history (
    person_id INTEGER NOT NULL REFERENCES people(id),
    organization TEXT NOT NULL, year INTEGER NOT NULL, month INTEGER NOT NULL CHECK(month BETWEEN 0 AND 12),
    amount TEXT NOT NULL, excluded_days INTEGER NOT NULL,
    PRIMARY KEY(person_id, organization, year, month)
);
CREATE TABLE absence_payroll (
    absence_id INTEGER PRIMARY KEY REFERENCES absence_periods(id) ON DELETE CASCADE,
    sheet_id INTEGER REFERENCES sheets(id) ON DELETE SET NULL,
    payload TEXT NOT NULL
);
CREATE INDEX absence_payroll_sheet ON absence_payroll(sheet_id);
"""

MIGRATION_5 = """
ALTER TABLE benefit_history ADD COLUMN origin TEXT NOT NULL DEFAULT '';
CREATE TABLE benefit_sick_months (
    person_id INTEGER NOT NULL REFERENCES people(id),
    organization TEXT NOT NULL, year INTEGER NOT NULL, month INTEGER NOT NULL CHECK(month BETWEEN 1 AND 12),
    amount TEXT NOT NULL,
    PRIMARY KEY(person_id, organization, year, month)
);
"""

MIGRATION_6 = """
CREATE TABLE payroll_versions (
    id INTEGER PRIMARY KEY,
    sheet_id INTEGER REFERENCES sheets(id) ON DELETE SET NULL,
    capture_key TEXT NOT NULL,
    snapshot TEXT NOT NULL,
    snapshot_sha256 TEXT NOT NULL,
    package BLOB NOT NULL,
    bundle_sha256 TEXT NOT NULL
);
CREATE UNIQUE INDEX payroll_versions_capture ON payroll_versions(sheet_id,capture_key);
CREATE TRIGGER payroll_versions_keep_documents
BEFORE UPDATE ON payroll_versions
WHEN NEW.id IS NOT OLD.id OR NEW.capture_key IS NOT OLD.capture_key
    OR NEW.snapshot IS NOT OLD.snapshot OR NEW.snapshot_sha256 IS NOT OLD.snapshot_sha256
    OR NEW.package IS NOT OLD.package OR NEW.bundle_sha256 IS NOT OLD.bundle_sha256
    OR (NEW.sheet_id IS NOT OLD.sheet_id AND NEW.sheet_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'archived payroll version is immutable');
END;
CREATE TRIGGER payroll_versions_keep_record
BEFORE DELETE ON payroll_versions
BEGIN
    SELECT RAISE(ABORT, 'archived payroll version is immutable');
END;
"""

MIGRATIONS = (MIGRATION_2, MIGRATION_3, MIGRATION_4, MIGRATION_5, MIGRATION_6)


def _archive_objects(db):
    return {tuple(row) for row in db.execute(
        "SELECT type,name,tbl_name FROM sqlite_schema WHERE name NOT LIKE 'sqlite!_%' ESCAPE '!'"
    )}


def _archive_columns(db, name):
    return [tuple(row) for row in db.execute("SELECT * FROM pragma_table_info(?)", (name,))]


@cache
def _archive_layout(version):
    memory = sqlite3.connect(":memory:")
    try:
        memory.executescript(SCHEMA + "".join(MIGRATIONS[:version - 1]))
        objects = _archive_objects(memory)
        columns = {name: _archive_columns(memory, name) for kind, name, _ in objects if kind == "table"}
        return objects, columns
    finally:
        memory.close()


def _strings(data, fields):
    return {key: str(data.get(key) if data.get(key) is not None else "").strip() for key in fields}


def _identity(name):
    return " ".join(name.casefold().replace("ё", "е").split())


def _scope(sheet):
    return _identity(sheet["organization"]), _identity(sheet["department"])


def same_rollover_unit(left, right):
    return _scope(left) == _scope(right) and (
        not left["okpo"] or not right["okpo"] or left["okpo"] == right["okpo"]
    )


def _month_index(sheet):
    return sheet["year"] * 12 + sheet["month"] - 1


def _work_conditions(assignments, row_ids):
    if not isinstance(assignments, dict) or not assignments.keys() <= row_ids:
        raise ValueError("В условиях есть сотрудник вне выбранного состава.")
    result = {}
    for row_id, assignment in assignments.items():
        if not isinstance(assignment, dict) or assignment.keys() - {"position", "profile", "pay"}:
            raise ValueError("Проверьте должность, график и оплату в групповом назначении.")
        clean = {}
        if "position" in assignment:
            position = " ".join(str(assignment["position"] or "").split())
            if not position:
                raise ValueError("Укажите название должности.")
            clean["position"] = position
        if "profile" in assignment:
            profile = assignment["profile"]
            if not isinstance(profile, dict):
                raise ValueError("Выберите шаблон графика.")
            profile = normalize_schedule(profile)
            if profile["kind"] == "cycle" and not profile["anchor"]:
                raise ValueError("Укажите дату первого дня цикла.")
            clean["profile"] = profile
        if "pay" in assignment:
            pay = assignment["pay"]
            if not isinstance(pay, dict) or pay.keys() - set(RECURRING_PAY):
                raise ValueError("Группой можно назначить постоянные параметры оплаты.")
            if "pay_mode" in pay and pay["pay_mode"] not in ("hourly", "salary"):
                raise ValueError("Выберите почасовую оплату или оклад.")
            if "rate" in pay and _number(pay["rate"], "Ставка или оклад") is None:
                raise ValueError("Введите сумму ставки или оклада.")
            if "norm_from_schedule" in pay and type(pay["norm_from_schedule"]) is not bool:
                raise ValueError("Проверьте способ расчёта месячной нормы.")
            if "norm_hours" in pay and _duration(pay["norm_hours"], "Месячная норма") == 0:
                raise ValueError("Месячная норма должна быть больше нуля.")
            if pay:
                clean["pay"] = pay
        if clean:
            result[row_id] = clean
    return result


def _person_data(data):
    result = _strings(data, PERSON_FIELDS)
    result["name"] = " ".join(result["name"].split())
    if not result["name"]:
        raise ValueError("Укажите ФИО сотрудника.")
    return result


def _sheet_data(data):
    try:
        year, month = int(data["year"]), int(data["month"])
        date(year, month, 1)
    except (ValueError, TypeError, KeyError, OverflowError):
        raise ValueError("Укажите корректный месяц и год.") from None
    if not 1900 <= year <= 2200:
        raise ValueError("Год должен быть в диапазоне 1900–2200.")
    result = _strings(data, SHEET_FIELDS)
    result.update(year=year, month=month)
    if not result["title"]:
        result["title"] = f"{MONTHS[month].capitalize()} {year}"
    if result["document_date"]:
        try:
            result["document_date"] = date.fromisoformat(result["document_date"]).isoformat()
        except ValueError:
            raise ValueError("Введите дату составления в формате ГГГГ-ММ-ДД.") from None
    return result


def _group_data(name, color):
    clean = " ".join(str(name or "").split())
    color = str(color or "#DCEBFF").upper()
    if not 1 <= len(clean) <= 60:
        raise ValueError("Укажите название группы длиной до 60 символов.")
    if not re.fullmatch(r"#[A-F0-9]{6}", color):
        raise ValueError("Выберите цвет группы в формате #RRGGBB.")
    return clean, _identity(clean), color


def _calendar_data(when, name, kind):
    try:
        day = date.fromisoformat(str(when)).isoformat()
    except ValueError:
        raise ValueError("Укажите календарную дату.") from None
    clean = " ".join(str(name or "").split())
    if len(clean) > 100:
        raise ValueError("Название даты должно помещаться в 100 символов.")
    if kind not in ("holiday", "working"):
        raise ValueError("Выберите праздник или рабочий день.")
    return day, clean, kind


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        new = not self.path.exists() or self.path.stat().st_size == 0
        self.db = sqlite3.connect(self.path, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        try:
            if new:
                self.db.executescript(f"BEGIN IMMEDIATE;\n{SCHEMA}{''.join(MIGRATIONS)}"
                                      f"\nPRAGMA application_id={APP_ID};"
                                      f"PRAGMA user_version={SCHEMA_VERSION};\nCOMMIT;")
            self._upgrade(self.db)
        except BaseException:
            self.db.close()
            raise

    @staticmethod
    def _validate(db, deep=False, allow_old=False):
        if db.execute("PRAGMA application_id").fetchone()[0] != APP_ID:
            raise ValueError("Этот файл не является базой приложения «Табель».")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version != SCHEMA_VERSION and not (allow_old and 1 <= version < SCHEMA_VERSION):
            raise ValueError("Для этой версии базы нужно обновить приложение «Табель».")
        if deep:
            objects, columns = _archive_layout(version)
            if (_archive_objects(db) != objects
                    or any(_archive_columns(db, name) != required for name, required in columns.items())):
                raise ValueError("Резервная копия неполная или структура базы «Табель» изменена.")
            if (db.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
                    or db.execute("PRAGMA foreign_key_check").fetchone()):
                raise ValueError("В резервной копии обнаружены ошибки.")
        return version

    @classmethod
    def _upgrade(cls, db):
        version = cls._validate(db, allow_old=True)
        if version < SCHEMA_VERSION:
            cls._validate(db, deep=True, allow_old=True)
            statements = "".join(MIGRATIONS[version - 1:])
            db.executescript(f"BEGIN IMMEDIATE;\n{statements}\nPRAGMA user_version={SCHEMA_VERSION};\nCOMMIT;")

    def close(self):
        self.db.close()

    def list_sheets(self):
        return [dict(row) for row in self.db.execute(
            "SELECT s.*, (SELECT COUNT(*) FROM sheet_rows r WHERE r.sheet_id=s.id) AS row_count "
            "FROM sheets s ORDER BY year DESC, month DESC, department COLLATE NOCASE, id DESC"
        )]

    def preview_payroll_version(self, sheet_id, *, scope="all", group_id=None):
        from payroll_versions import preview

        return preview(self, sheet_id, scope=scope, group_id=group_id)

    def create_payroll_version(self, sheet_id, *, scope="all", group_id=None, issued_on=None, note="", label="",
                               expected_fingerprint=None):
        from payroll_versions import create

        return create(self, sheet_id, scope=scope, group_id=group_id, issued_on=issued_on, note=note, label=label,
                      expected_fingerprint=expected_fingerprint)

    def list_payroll_versions(self, sheet_id=None):
        from payroll_versions import list_versions

        return list_versions(self, sheet_id)

    def get_payroll_version(self, version_id):
        from payroll_versions import get_version

        return get_version(self, version_id)

    def payroll_version_document(self, version_id, name):
        from payroll_versions import document_bytes

        return document_bytes(self, version_id, name)

    def export_payroll_version(self, version_id, destination):
        from payroll_versions import export_version

        return export_version(self, version_id, destination)

    def compare_payroll_version(self, version_id):
        from payroll_versions import compare_version

        return compare_version(self, version_id)

    def get_sheet(self, sheet_id):
        record = self.db.execute("SELECT * FROM sheets WHERE id=?", (sheet_id,)).fetchone()
        if record is None:
            return None
        groups = [dict(item) for item in self.db.execute(
            "SELECT id,name,color FROM sheet_groups WHERE sheet_id=? ORDER BY id", (sheet_id,)
        )]
        by_id = {group["id"]: group for group in groups}
        rows = {item["id"]: dict(item, days={}) for item in self.db.execute(
            "SELECT * FROM sheet_rows WHERE sheet_id=? ORDER BY id", (sheet_id,)
        )}
        for row in rows.values():
            group = by_id.get(row["group_id"], {})
            row.update(group_name=group.get("name", ""), group_color=group.get("color", ""))
        for entry in self.db.execute(
            "SELECT d.* FROM days d JOIN sheet_rows r ON r.id=d.row_id WHERE r.sheet_id=? ORDER BY d.day", (sheet_id,)
        ):
            day = dict(entry)
            row = rows[day.pop("row_id")]
            index = day.pop("day")
            day["holiday_included"] = bool(day["holiday_included"])
            row["days"][index] = day
        year, month = record["year"], record["month"]
        overrides = self.calendar_for(year, month, include_federal=False)
        return dict(record, rows=list(rows.values()), groups=groups, holidays=production_calendar(year, month, overrides),
                    calendar_overrides=overrides, rules=json.loads(record["rules"]))

    def calendar_for(self, year, month, include_federal=True):
        month_days(year, month)
        period = f"{year:04d}-{month:02d}-"
        stored = {int(day[-2:]): dict(name=name, kind=kind) for day, name, kind in self.db.execute(
            "SELECT day,name,kind FROM calendar_days WHERE day BETWEEN ? AND ? ORDER BY day", (period+"01", period+"31")
        )}
        return production_calendar(year, month, stored) if include_federal else stored

    def _insert_sheet(self, clean, source_id=None, source_sheet=""):
        return self.db.execute(
            "INSERT INTO sheets(year,month,organization,department,title,okpo,document_date,notes,prepared_by,approved_by,source_id,source_sheet) "
            "VALUES (:year,:month,:organization,:department,:title,:okpo,:document_date,:notes,:prepared_by,:approved_by,:source_id,:source_sheet)",
            dict(clean, source_id=source_id, source_sheet=source_sheet),
        ).lastrowid

    def create_sheet(self, data, copy_people_from=None, copy_row_ids=None):
        with self.db:
            clean = _sheet_data(data)
            sheet_id = self._insert_sheet(clean)
            if copy_people_from:
                original = self.get_sheet(copy_people_from)
                if original is None:
                    raise ValueError("Табель, из которого переносится состав, отсутствует в архиве.")
                pairing = self._copy_roster(self._roster_selection(original, copy_row_ids), original, sheet_id)
                self._copy_work_conditions(original["id"], self.get_sheet(sheet_id), pairing)
                self._apply_registered_absences(self.get_sheet(sheet_id))
        return sheet_id

    @staticmethod
    def _roster_selection(source, row_ids):
        if row_ids is None:
            return source["rows"]
        selection = set(row_ids)
        rows = [row for row in source["rows"] if row["id"] in selection]
        if len(rows) != len(selection):
            raise ValueError("В исходном табеле отсутствует одна из выбранных строк.")
        return rows

    def _copy_roster(self, rows, source, sheet_id, target=None):
        groups = {_identity(item["name"]): item["id"] for item in target["groups"]} if target else {}
        source_groups = {}
        for item in source["groups"]:
            group = _group_data(item["name"], item["color"])
            if group[1] not in groups:
                groups[group[1]] = self._insert_group(sheet_id, *group)
            source_groups[item["id"]] = groups[group[1]]
        if target is None:
            self.db.execute("UPDATE sheets SET rules=? WHERE id=?",
                            (json.dumps(source["rules"], ensure_ascii=False), sheet_id))
        existing = {}
        if target:
            for row in target["rows"]:
                existing.setdefault(row["person_id"], []).append(row["id"])
        pairing = {}
        for row in rows:
            person = row["person_id"]
            found = existing.get(person, [])
            if len(found) > 1:
                raise ValueError(f"В следующем табеле несколько строк сотрудника «{row['name']}». Уточните состав.")
            pairing[row["id"]] = found.pop() if found else self._insert_row(
                sheet_id, person, _person_data(row), group_id=source_groups.get(row["group_id"]))
        return pairing

    def rollover_source(self, sheet_id):
        linked = self.db.execute(
            "SELECT l.source_sheet_id, a.year AS source_year, a.month AS source_month, "
            "a.organization AS source_organization, a.department AS source_department, a.okpo AS source_okpo, "
            "b.year,b.month,b.organization,b.department,b.okpo FROM rollover_links l "
            "JOIN sheets a ON a.id=l.source_sheet_id JOIN sheets b ON b.id=l.sheet_id WHERE l.sheet_id=?",
            (sheet_id,),
        ).fetchone()
        if linked:
            source = {key: linked[f"source_{key}"] for key in ("year", "month", "organization", "department", "okpo")}
            if _month_index(linked) - _month_index(source) == 1 and same_rollover_unit(source, linked):
                return linked["source_sheet_id"]
        return None

    def schedule_profiles(self, sheet_id):
        return {row_id: json.loads(payload) for row_id, payload in self.db.execute(
            "SELECT p.row_id,p.payload FROM schedule_profiles p JOIN sheet_rows r ON r.id=p.row_id WHERE r.sheet_id=?",
            (sheet_id,))}

    def _write_profile(self, row_id, profile, preserve_existing=False):
        if profile is None:
            self.db.execute("DELETE FROM schedule_profiles WHERE row_id=?", (row_id,))
            return
        clause = "DO NOTHING" if preserve_existing else "DO UPDATE SET payload=excluded.payload"
        self.db.execute(f"INSERT INTO schedule_profiles(row_id,payload) VALUES(?,?) ON CONFLICT(row_id) {clause}",
                        (row_id, json.dumps(normalize_schedule(profile), ensure_ascii=False)))

    def _with_schedule_norm(self, pay, sheet, profile, calendar=None):
        if pay.get("pay_mode") == "salary" and pay.get("norm_from_schedule"):
            if calendar is None:
                calendar = self.calendar_for(sheet["year"], sheet["month"])
            minutes = schedule_minutes(sheet["year"], sheet["month"], profile, calendar) if profile else 0
            return dict(pay, norm_hours=format_hours(minutes) if minutes else "")
        return pay

    def _condition_payroll(self, row_id, assignment, sheet, profile, calendar=None):
        if "pay" not in assignment and "profile" not in assignment:
            return None
        previous = self.load_payroll(row_id)
        settings = assignment.get("pay", {})
        pay = self._with_schedule_norm(previous | settings, sheet, profile, calendar)
        if pay.get("pay_mode") == "salary" and settings.get("norm_from_schedule") and not pay.get("norm_hours"):
            raise ValueError("Для оклада выберите график с рабочими часами или укажите норму вручную.")
        return pay if pay != previous else None

    def _write_work_condition(self, row_id, assignment):
        if "profile" in assignment:
            self._write_profile(row_id, assignment["profile"])
        if "position" in assignment:
            self.db.execute("UPDATE sheet_rows SET position=? WHERE id=?", (assignment["position"], row_id))

    def _month_conditions_plan(self, sheet_id, conditions):
        sheet = self.get_sheet(sheet_id)
        if sheet is None:
            raise ValueError("Откройте табель, в котором нужно назначить условия.")
        rows = {row["id"]: row for row in sheet["rows"]}
        assignments = _work_conditions(conditions, rows.keys())
        if not assignments:
            raise ValueError("Выберите сотрудников и укажите условия назначения.")
        year, month = sheet["year"], sheet["month"]
        last_day = month_days(year, month)
        calendar = self.calendar_for(year, month)
        profiles = self.schedule_profiles(sheet_id)
        marks = self._period_marks(_scope(sheet), year, month)
        linked = {}
        for row_id, day in self.db.execute(
            "SELECT a.row_id,a.day FROM absence_marks a JOIN sheet_rows r ON r.id=a.row_id WHERE r.sheet_id=?",
            (sheet_id,),
        ):
            linked.setdefault(row_id, set()).add(day)
        report = {"employees": len(assignments), "added": 0, "protected": 0, "absences": 0, "rows": []}
        updates = []
        for row_id, assignment in assignments.items():
            row = rows[row_id]
            occupied = set(row["days"]) | linked.get(row_id, set())
            profile = assignment.get("profile")
            planned, absences = {}, {}
            if profile:
                planned = plan_schedule(dict(sheet, rows=[row]), profile, [row_id], 1, last_day,
                                        protected={row_id: occupied}, holidays=calendar)["changes"].get(row_id, {})
                absences = {day: mark for day, mark in marks.get(row["person_id"], {}).items() if day not in occupied}
            pay = self._condition_payroll(row_id, assignment, sheet, profile or profiles.get(row_id), calendar)
            changes = {"added": len(planned.keys() | absences.keys()), "protected": len(occupied),
                       "absences": len(absences)}
            report["rows"].append(dict(changes, row_id=row_id, name=row["name"]))
            for key, value in changes.items():
                report[key] += value
            updates.append((row_id, assignment, planned, absences, pay))
        return report, updates

    def preview_month_conditions(self, sheet_id, conditions):
        return self._month_conditions_plan(sheet_id, conditions)[0]

    def apply_month_conditions(self, sheet_id, conditions):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            report, updates = self._month_conditions_plan(sheet_id, conditions)
            for row_id, assignment, planned, absences, pay in updates:
                self._write_work_condition(row_id, assignment)
                for day, entry in planned.items():
                    if day not in absences:
                        self._write_day(row_id, day, entry)
                for day, (absence_id, mark) in absences.items():
                    self._mark_absence(absence_id, row_id, day, planned.get(day, {}), mark)
                if pay is not None:
                    self._write_payroll(row_id, pay)
            self.db.execute("UPDATE sheets SET updated_at=CURRENT_TIMESTAMP WHERE id=?", (sheet_id,))
        return report

    def _copy_work_conditions(self, source_id, target, pairing):
        source_profiles = self.schedule_profiles(source_id)
        for old_id, new_id in pairing.items():
            profile = source_profiles.get(old_id)
            if profile:
                self._write_profile(new_id, profile, preserve_existing=True)
        target_profiles = self.schedule_profiles(target["id"])
        for old_id, new_id in pairing.items():
            if self.load_payroll(new_id):
                continue
            old_pay = self.load_payroll(old_id)
            pay = {key: old_pay[key] for key in RECURRING_PAY if key in old_pay}
            if str(pay.get("rate") or "").strip():
                self._write_payroll(new_id, self._with_schedule_norm(pay, target, target_profiles.get(new_id)))

    def rollover_sheet(self, data, source_id, changes, *, copy_row_ids=None, existing_id=None, profiles=None,
                       conditions=None):
        clean = _sheet_data(data)
        profiles = profiles or {}
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            source = self.get_sheet(source_id)
            if source is None:
                raise ValueError("Предыдущий табель отсутствует в архиве.")
            following = source["year"] + (source["month"] == 12), source["month"] % 12 + 1
            if (clean["year"], clean["month"]) != following:
                raise ValueError("Для продолжения графика выберите календарный месяц сразу после исходного.")
            target = self.get_sheet(existing_id) if existing_id is not None else None
            if ((existing_id is not None and target is None) or not same_rollover_unit(source, target or clean)
                    or (target and (target["year"], target["month"]) != following)):
                raise ValueError("Выберите табель за следующий месяц для той же организации и подразделения.")
            linked_source = self.rollover_source(existing_id) if target else None
            if linked_source is not None and linked_source != source_id:
                raise ValueError("Этот табель уже связан с другим исходным табелем. Выберите его или создайте новый.")
            rows = self._roster_selection(source, copy_row_ids)
            ids = {row["id"] for row in rows}
            if not set(changes) <= ids or not set(profiles) <= ids:
                raise ValueError("График содержит сотрудника вне выбранного состава.")
            assignments = _work_conditions({} if conditions is None else conditions, ids)
            limit = month_days(*following)
            sheet_id = existing_id if target is not None else self._insert_sheet(clean)
            destination = self._copy_roster(rows, source, sheet_id, target)
            occupied = {row["id"]: set(row["days"]) for row in target["rows"]} if target else {}
            generated = {}
            for old_id, entries in changes.items():
                row_id = destination[old_id]
                for day, entry in entries.items():
                    if type(day) is not int or not 1 <= day <= limit:
                        raise ValueError("В графике есть отметка за пределами следующего месяца.")
                    if day in occupied.get(row_id, ()):
                        continue
                    value = normalize_day(entry)
                    if any(value.values()):
                        self._write_day(row_id, day, value)
                        generated.setdefault(row_id, set()).add(day)
                if row_id in generated and old_id in profiles and "profile" not in assignments.get(old_id, {}):
                    self._write_profile(row_id, profiles[old_id], preserve_existing=True)
            for old_id, assignment in assignments.items():
                self._write_work_condition(destination[old_id], assignment)
            if generated:
                caption = "График продолжен из предыдущего табеля. Перед расчётом оплаты сверьте фактические отметки."
                notes = target["notes"] if target else clean["notes"]
                if caption not in notes:
                    self.db.execute("UPDATE sheets SET notes=? WHERE id=?", ("\n".join(filter(None, (notes, caption))), sheet_id))
            self.db.execute("INSERT OR REPLACE INTO rollover_links(sheet_id,source_sheet_id) VALUES(?,?)", (sheet_id, source_id))
            new_sheet = self.get_sheet(sheet_id)
            self._copy_work_conditions(source_id, new_sheet, destination)
            if assignments:
                target_profiles = self.schedule_profiles(sheet_id)
                for old_id, assignment in assignments.items():
                    row_id = destination[old_id]
                    pay = self._condition_payroll(row_id, assignment, new_sheet, target_profiles.get(row_id))
                    if pay is not None:
                        self._write_payroll(row_id, pay)
            self._apply_registered_absences(new_sheet, replaceable=generated,
                                            active_rows=set(destination.values()))
            self.db.execute("UPDATE sheets SET updated_at=CURRENT_TIMESTAMP WHERE id=?", (sheet_id,))
        return sheet_id

    def update_sheet(self, sheet_id, data):
        previous = self.db.execute("SELECT * FROM sheets WHERE id=?", (sheet_id,)).fetchone()
        if previous is None:
            raise ValueError("Табель уже отсутствует в архиве.")
        clean = _sheet_data(dict(previous) | data)
        period_changed = (clean["year"], clean["month"]) != (previous["year"], previous["month"])
        if (period_changed or _scope(clean) != _scope(previous)) and self.db.execute(
            "SELECT 1 FROM absence_marks a JOIN sheet_rows r ON r.id=a.row_id WHERE r.sheet_id=? LIMIT 1", (sheet_id,),
        ).fetchone():
            raise ValueError("Табель связан с периодом отсутствия. Для другого месяца или подразделения создайте новый табель.")
        if period_changed:
            limit = month_days(clean["year"], clean["month"])
            if self.db.execute(
                "SELECT 1 FROM days d JOIN sheet_rows r ON r.id=d.row_id WHERE r.sheet_id=? AND d.day>? LIMIT 1",
                (sheet_id, limit),
            ).fetchone():
                raise ValueError("В новом месяце меньше дней. Сначала перенесите или очистите отметки за лишние даты.")
            if self.db.execute("SELECT 1 FROM payroll_inputs p JOIN sheet_rows r ON r.id=p.row_id WHERE r.sheet_id=?", (sheet_id,)).fetchone():
                raise ValueError("Для этого периода уже сохранены параметры зарплаты. Создайте новый табель с переносом состава.")
        with self.db:
            self.db.execute(
                "UPDATE sheets SET year=:year,month=:month,organization=:organization,department=:department,title=:title,"
                "okpo=:okpo,document_date=:document_date,notes=:notes,prepared_by=:prepared_by,approved_by=:approved_by,"
                "updated_at=CURRENT_TIMESTAMP WHERE id=:id", dict(clean, id=sheet_id),
            )
            links = self.db.execute("SELECT sheet_id FROM rollover_links WHERE sheet_id=? OR source_sheet_id=?",
                                    (sheet_id, sheet_id)).fetchall()
            self.db.executemany("DELETE FROM rollover_links WHERE sheet_id=?",
                                [(target,) for target, in links if self.rollover_source(target) is None])

    def delete_sheet(self, sheet_id):
        self.backup(self.path.with_name("before-delete.sqlite3"))
        with self.db:
            self.db.execute("DELETE FROM sheets WHERE id=?", (sheet_id,))

    def _insert_group(self, sheet_id, name, name_key, color):
        return self.db.execute("INSERT INTO sheet_groups(sheet_id,name,name_key,color) VALUES(?,?,?,?)",
                               (sheet_id, name, name_key, color)).lastrowid

    def save_group(self, sheet_id, name, color="#DCEBFF", group_id=None):
        name, name_key, color = _group_data(name, color)
        with self.db:
            previous = self.db.execute("SELECT id FROM sheet_groups WHERE sheet_id=? AND name_key=?", (sheet_id, name_key)).fetchone()
            if previous and previous[0] != group_id:
                raise ValueError("Группа с таким названием уже есть в этом месяце.")
            if group_id is None:
                return self._insert_group(sheet_id, name, name_key, color)
            result = self.db.execute("UPDATE sheet_groups SET name=?,name_key=?,color=? WHERE id=? AND sheet_id=?",
                                     (name, name_key, color, group_id, sheet_id))
            if not result.rowcount:
                raise ValueError("Группа отсутствует в этом табеле.")
        return group_id

    def delete_group(self, sheet_id, group_id):
        with self.db:
            self.db.execute("DELETE FROM sheet_groups WHERE id=? AND sheet_id=?", (group_id, sheet_id))

    def assign_group(self, sheet_id, row_ids, group_id):
        with self.db:
            if group_id is not None and not self.db.execute("SELECT 1 FROM sheet_groups WHERE id=? AND sheet_id=?",
                                                            (group_id, sheet_id)).fetchone():
                raise ValueError("Группа отсутствует в этом табеле.")
            for row_id in set(row_ids):
                result = self.db.execute("UPDATE sheet_rows SET group_id=? WHERE id=? AND sheet_id=?", (group_id, row_id, sheet_id))
                if not result.rowcount:
                    raise ValueError("Одна из строк отсутствует в этом табеле.")

    def set_calendar_day(self, when, name, kind="holiday"):
        day, name, kind = _calendar_data(when, name, kind)
        period = date.fromisoformat(day)
        with self.db:
            if name:
                self.db.execute("INSERT OR REPLACE INTO calendar_days(day,name,kind) VALUES(?,?,?)", (day, name, kind))
            else:
                self.db.execute("DELETE FROM calendar_days WHERE day=?", (day,))
            self._refresh_calendar_norms(period.year, period.month)

    def _refresh_calendar_norms(self, year, month):
        period = {"year": year, "month": month}
        calendar = self.calendar_for(year, month)
        changed = set()
        payroll_rows = self.db.execute(
            "SELECT r.id, r.sheet_id, p.payload, g.payload FROM sheets s JOIN sheet_rows r ON r.sheet_id=s.id "
            "JOIN payroll_inputs p ON p.row_id=r.id JOIN schedule_profiles g ON g.row_id=r.id "
            "WHERE s.year=? AND s.month=?", (year, month),
        ).fetchall()
        for row_id, sheet_id, pay_payload, profile_payload in payroll_rows:
            pay = json.loads(pay_payload)
            if pay.get("pay_mode") != "salary" or not pay.get("norm_from_schedule"):
                continue
            refreshed = self._with_schedule_norm(pay, period, json.loads(profile_payload), calendar)
            if refreshed != pay:
                self._write_payroll(row_id, refreshed)
                changed.add(sheet_id)
        self.db.executemany("UPDATE sheets SET updated_at=CURRENT_TIMESTAMP WHERE id=?",
                            [(sheet_id,) for sheet_id in changed])

    def list_absences(self, sheet_id, row_id=None):
        sheet = self.get_sheet(sheet_id)
        if sheet is None:
            raise ValueError("Откройте табель с сотрудниками.")
        person = self._absence_person(sheet, row_id) if row_id is not None else None
        names = {row["person_id"]: row["name"] for row in sheet["rows"]}
        entries = []
        for record in self.db.execute(
            "SELECT a.*,p.name FROM absence_periods a JOIN people p ON p.id=a.person_id "
            "WHERE a.organization=? AND a.department=? ORDER BY a.start_on DESC,a.id DESC", _scope(sheet),
        ):
            if person is None or record["person_id"] == person:
                entries.append(dict(record, name=names.get(record["person_id"], record["name"])))
        return entries

    @staticmethod
    def _absence_person(sheet, row_id):
        person = next((row["person_id"] for row in sheet["rows"] if row["id"] == row_id), None)
        if person is None:
            raise ValueError("Выберите сотрудника из открытого табеля.")
        return person

    def _absence_record(self, sheet, absence_id, person=None):
        record = self.db.execute("SELECT * FROM absence_periods WHERE id=? AND organization=? AND department=?",
                                 (absence_id, *_scope(sheet))).fetchone()
        if record is None or (person is not None and person != record["person_id"]):
            raise ValueError("Период отсутствия не найден для выбранного сотрудника.")
        return record

    def _absence_days(self, period):
        holidays = set()
        if period["code"] == "ОТ":
            holidays = {date.fromisoformat(value) for value, in self.db.execute(
                "SELECT day FROM calendar_days WHERE kind='holiday' AND day BETWEEN ? AND ?",
                (period["start_on"], period["end_on"]),
            )}
        return included_days(period, holidays)

    def _absence_plan(self, sheet_id, row_id, data, absence_id):
        sheet = self.get_sheet(sheet_id)
        if sheet is None:
            raise ValueError("Откройте табель с сотрудниками.")
        person = self._absence_person(sheet, row_id)
        scope = _scope(sheet)
        period = normalize_period(data)
        if absence_id is not None:
            self._absence_record(sheet, absence_id, person)
        if self.db.execute(
            "SELECT 1 FROM absence_periods WHERE person_id=? AND organization=? AND department=? "
            "AND id<>? AND start_on<=? AND end_on>=? LIMIT 1",
            (person, *scope, absence_id or 0, period["end_on"], period["start_on"]),
        ).fetchone():
            raise ValueError("На эти даты уже есть отпуск или больничный. Сначала уточните существующий период.")
        counted = self._absence_days(period)
        total_calendar = (date.fromisoformat(period["end_on"]) - date.fromisoformat(period["start_on"])).days + 1
        by_month = {}
        for when in counted:
            by_month.setdefault((when.year, when.month), []).append(when.day)
        old = {(record["row_id"], record["day"]): record for record in self.db.execute(
            "SELECT * FROM absence_marks WHERE absence_id=?", (absence_id,)
        )} if absence_id is not None else {}
        covered, placements, sheets = set(), [], []
        mark = normalize_day({"code": period["code"], "note": period["note"]})
        candidates = self.db.execute(
            "SELECT DISTINCT s.id,s.year,s.month,s.organization,s.department,s.title FROM sheets s "
            "JOIN sheet_rows r ON r.sheet_id=s.id WHERE r.person_id=? "
            "AND (s.year*100+s.month) BETWEEN ? AND ? ORDER BY s.year,s.month,s.id",
            (person, int(period["start_on"][:7].replace("-", "")), int(period["end_on"][:7].replace("-", ""))),
        )
        for candidate in candidates:
            year, month = candidate["year"], candidate["month"]
            days = by_month.get((year, month), [])
            if not days or _scope(candidate) != scope:
                continue
            count = replacements = 0
            for row in self.get_sheet(candidate["id"])["rows"]:
                if row["person_id"] != person:
                    continue
                for day in days:
                    current = row["days"].get(day, {})
                    key = row["id"], day
                    previous = old.get(key)
                    restored = json.loads(previous["previous"]) if previous and current == json.loads(previous["applied"]) else current
                    replacements += int(bool(current) and current != mark)
                    placements.append((*key, restored, mark))
                    count += 1
                    covered.add((year, month, day))
            if count:
                sheets.append({"id": candidate["id"], "year": year, "month": month, "title": candidate["title"],
                               "count": count, "replacements": replacements})
        report = {"days": len(counted), "excluded": total_calendar - len(counted), "existing_days": len(covered),
                  "pending_days": len(counted) - len(covered), "replacements": sum(item["replacements"] for item in sheets),
                  "sheets": sheets}
        return report, person, scope, period, placements

    def preview_absence(self, sheet_id, row_id, data, absence_id=None):
        return self._absence_plan(sheet_id, row_id, data, absence_id)[0]

    def _read_day(self, row_id, day):
        existing = self.db.execute("SELECT * FROM days WHERE row_id=? AND day=?", (row_id, day)).fetchone()
        return normalize_day(dict(existing)) if existing else {}

    def _mark_absence(self, absence_id, row_id, day, previous, mark):
        self._write_day(row_id, day, mark)
        self.db.execute("INSERT INTO absence_marks(absence_id,row_id,day,previous,applied) VALUES(?,?,?,?,?)",
                        (absence_id, row_id, day, json.dumps(previous, ensure_ascii=False), json.dumps(mark, ensure_ascii=False)))

    def _restore_absence(self, absence_id):
        marks = self.db.execute("SELECT row_id,day,previous,applied FROM absence_marks WHERE absence_id=?",
                                (absence_id,)).fetchall()
        for row_id, day, previous, applied in marks:
            if self._read_day(row_id, day) == json.loads(applied):
                self._write_day(row_id, day, normalize_day(json.loads(previous)))
        self.db.execute("DELETE FROM absence_marks WHERE absence_id=?", (absence_id,))

    def save_absence(self, sheet_id, row_id, data, absence_id=None, *, overwrite=False):
        with self.db:
            report, person, scope, period, placements = self._absence_plan(sheet_id, row_id, data, absence_id)
            if report["replacements"] and not overwrite:
                raise ValueError("Подтвердите замену ранее заполненных отметок в предпросмотре.")
            values = tuple(period[key] for key in ("code", "start_on", "end_on", "note"))
            if absence_id is None:
                absence_id = self.db.execute(
                    "INSERT INTO absence_periods(person_id,organization,department,code,start_on,end_on,note) VALUES(?,?,?,?,?,?,?)",
                    (person, *scope, *values),
                ).lastrowid
            else:
                self._restore_absence(absence_id)
                self.db.execute("UPDATE absence_periods SET code=?,start_on=?,end_on=?,note=? WHERE id=?",
                                (*values, absence_id))
            for item in placements:
                self._mark_absence(absence_id, *item)
        return absence_id

    def delete_absence(self, sheet_id, absence_id):
        sheet = self.get_sheet(sheet_id)
        if sheet is None:
            raise ValueError("Откройте табель с сотрудниками.")
        with self.db:
            self._absence_record(sheet, absence_id)
            self._restore_absence(absence_id)
            self.db.execute("DELETE FROM absence_periods WHERE id=?", (absence_id,))

    def _payable_absence(self, sheet_id, absence_id):
        sheet = self.get_sheet(sheet_id)
        if sheet is None:
            raise ValueError("Откройте табель с сотрудником.")
        return dict(self._absence_record(sheet, absence_id))

    def get_absence_pay_settings(self, sheet_id, absence_id):
        return benefit_store.settings_for(self, self._payable_absence(sheet_id, absence_id))

    def preview_absence_pay(self, sheet_id, absence_id, settings=None):
        return benefit_store.preview(self, self._payable_absence(sheet_id, absence_id), settings)

    def save_absence_pay(self, sheet_id, absence_id, settings):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            return benefit_store.save_case(self, self._payable_absence(sheet_id, absence_id), settings)

    def save_benefit_basis(self, sheet_id, absence_id, year, month, amount, excluded_days=0):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            return benefit_store.save_basis(self, self._payable_absence(sheet_id, absence_id),
                                            year, month, amount, excluded_days)

    def confirm_benefit_basis(self, sheet_id, absence_id):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            return benefit_store.confirm_basis(self, self._payable_absence(sheet_id, absence_id))

    def list_benefit_history_profiles(self, sheet_id):
        from benefit_history_storage import list_profiles

        return list_profiles(self, sheet_id)

    def save_benefit_history_profile(self, sheet_id, name, mapping, profile_id=None):
        from benefit_history_storage import save_profile

        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            return save_profile(self, sheet_id, name, mapping, profile_id)

    def delete_benefit_history_profile(self, sheet_id, profile_id):
        from benefit_history_storage import delete_profile

        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            delete_profile(self, sheet_id, profile_id)

    def preview_benefit_history_import(self, path, *, sheet_id, replace=False, mapping=None, profile_id=None,
                                       expected_digest=None):
        from benefit_history_import import parse_benefit_history
        from benefit_history_storage import attach_context, import_context, make_plan

        context = import_context(self, sheet_id, mapping, profile_id)
        selected = context["mapping"]
        parsed = parse_benefit_history(path, mapping=selected) if selected is not None else parse_benefit_history(path)
        if expected_digest is not None and parsed.digest != expected_digest:
            raise ValueError("Файл изменился после открытия. Откройте эту книгу заново.")
        report = make_plan(self, parsed, sheet_id, replace)[0]
        return attach_context(report, context)

    def apply_benefit_history_import(self, path, preview):
        from benefit_history_import import parse_benefit_history

        context = self._reviewed_benefit_import_context(preview)
        selected = context["mapping"]
        parsed = parse_benefit_history(path, mapping=selected) if selected is not None else parse_benefit_history(path)
        return self._commit_benefit_history_import(parsed, preview, context)

    def preview_benefit_history_batch(self, paths, *, sheet_id, replace=False, profile_id=None,
                                      expected_digests=None):
        from benefit_history_storage import attach_batch, attach_context, import_context, make_plan, read_batch

        if not profile_id:
            raise ValueError("Выберите одну сохранённую схему для всех файлов.")
        context = import_context(self, sheet_id, None, profile_id)
        parsed, files = read_batch(paths, context["mapping"], expected_digests)
        report = make_plan(self, parsed, sheet_id, replace)[0]
        return attach_batch(attach_context(report, context), files)

    def apply_benefit_history_batch(self, paths, preview):
        from benefit_history_storage import attach_batch, read_batch

        if not preview.get("profile_id"):
            raise ValueError("Выберите одну сохранённую схему для всех файлов.")
        context = self._reviewed_benefit_import_context(preview)
        parsed, files = read_batch(paths, context["mapping"])
        return attach_batch(self._commit_benefit_history_import(parsed, preview, context), files)

    def _reviewed_benefit_import_context(self, preview):
        from benefit_history_storage import import_context

        profile_id = preview.get("profile_id")
        mapping = None if profile_id is not None else preview.get("mapping")
        context = import_context(self, preview["sheet_id"], mapping, profile_id)
        if context["mapping"] != preview.get("mapping") or context["profile_name"] != preview.get("profile_name", ""):
            raise ValueError("Схема импорта изменилась. Откройте предпросмотр заново.")
        return context

    def _commit_benefit_history_import(self, parsed, preview, context):
        from benefit_history_storage import attach_context, make_plan, write_plan

        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self._reviewed_benefit_import_context(preview) != context:
                raise ValueError("Схема импорта изменилась. Откройте предпросмотр заново.")
            current, operations = make_plan(self, parsed, preview["sheet_id"], preview["replace"])
            attach_context(current, context)
            if current["token"] != preview["token"]:
                raise ValueError("Файл или данные в базе изменились. Откройте предпросмотр заново.")
            write_plan(self, operations)
        return current

    def calculation_inputs(self, row_id, inputs=None):
        from payroll_history import calculation_inputs

        saved = self.load_payroll(row_id) if inputs is None else inputs
        historical = calculation_inputs(self, row_id, saved, _identity)
        return benefit_store.calculation_inputs(self, row_id, historical)

    def _period_marks(self, scope, year, month):
        start, end = date(year, month, 1).isoformat(), date(year, month, month_days(year, month)).isoformat()
        by_person = {}
        for period in self.db.execute(
            "SELECT * FROM absence_periods WHERE organization=? AND department=? "
            "AND start_on<=? AND end_on>=? ORDER BY id", (*scope, end, start),
        ):
            mark = normalize_day({"code": period["code"], "note": period["note"]})
            for when in self._absence_days(period):
                if (when.year, when.month) == (year, month):
                    by_person.setdefault(period["person_id"], {})[when.day] = (period["id"], mark)
        return by_person

    def scheduled_absences(self, sheet_id, year, month):
        sheet = self.db.execute("SELECT organization,department FROM sheets WHERE id=?", (sheet_id,)).fetchone()
        if sheet is None:
            raise ValueError("Откройте исходный табель.")
        return {person: {day: mark for day, (_, mark) in slots.items()}
                for person, slots in self._period_marks(_scope(sheet), year, month).items()}

    def _apply_registered_absences(self, sheet, replaceable=None, active_rows=None):
        """Newly generated schedules can be covered by saved periods, existing facts are kept."""
        replaceable = replaceable or {}
        marks = self._period_marks(_scope(sheet), sheet["year"], sheet["month"])
        for row in sheet["rows"]:
            row_id = row["id"]
            if active_rows is not None and row_id not in active_rows:
                continue
            for day, (absence_id, mark) in marks.get(row["person_id"], {}).items():
                previous = row["days"].get(day, {})
                if previous and day not in replaceable.get(row_id, ()):
                    continue
                if self.db.execute("SELECT 1 FROM absence_marks WHERE row_id=? AND day=?", (row_id, day)).fetchone():
                    continue
                self._mark_absence(absence_id, row_id, day, previous, mark)

    def save_rules(self, sheet_id, rules):
        normalized = [normalize_rule(rule) for rule in rules]
        with self.db:
            result = self.db.execute("UPDATE sheets SET rules=? WHERE id=?", (json.dumps(normalized, ensure_ascii=False), sheet_id))
            if not result.rowcount:
                raise ValueError("Табель отсутствует в архиве.")

    def load_payroll(self, row_id):
        result = self.db.execute(
            "SELECT p.payload, g.payload, s.year, s.month FROM payroll_inputs p "
            "JOIN sheet_rows r ON r.id=p.row_id JOIN sheets s ON s.id=r.sheet_id "
            "LEFT JOIN schedule_profiles g ON g.row_id=r.id WHERE p.row_id=?", (row_id,),
        ).fetchone()
        if result is None:
            return {}
        payroll, profile, year, month = result
        pay = json.loads(payroll)
        if profile is not None and pay.get("pay_mode") == "salary" and pay.get("norm_from_schedule"):
            pay = self._with_schedule_norm(pay, {"year": year, "month": month}, json.loads(profile))
        return pay

    def save_payroll(self, row_id, inputs):
        with self.db:
            self._write_payroll(row_id, inputs)

    def _write_payroll(self, row_id, inputs):
        payload = json.dumps(inputs, ensure_ascii=False, allow_nan=False)
        self.db.execute("INSERT OR REPLACE INTO payroll_inputs(row_id,payload) VALUES(?,?)", (row_id, payload))

    def remove_payroll(self, row_id):
        with self.db:
            self.db.execute("DELETE FROM payroll_inputs WHERE row_id=?", (row_id,))

    def list_people(self):
        people = [dict(row) for row in self.db.execute("SELECT id,name,position,number,rate,active FROM people")]
        return sorted(people, key=lambda person: (not person["active"], person["name"].casefold(), person["number"]))

    def save_person(self, data, person_id=None):
        clean = _person_data(data)
        clean.update(identity=_identity(clean["name"]), active=int(bool(data.get("active", True))), id=person_id)
        with self.db:
            if person_id is None:
                return self.db.execute(
                    "INSERT INTO people(name,position,number,rate,identity,active,source_period) "
                    "VALUES(:name,:position,:number,:rate,:identity,:active,999999)", clean,
                ).lastrowid
            self.db.execute(
                "UPDATE people SET name=:name,position=:position,number=:number,rate=:rate,identity=:identity,"
                "active=:active,source_period=999999 WHERE id=:id", clean,
            )
        return person_id

    def _import_person(self, clean, period):
        identity_key = _identity(clean["name"])
        candidates = self.db.execute("SELECT * FROM people WHERE identity=?", (identity_key,)).fetchall()
        number = clean["number"]
        matches = [person for person in candidates if number and person["number"] == number]
        if not matches and len(candidates) == 1 and (not number or not candidates[0]["number"]):
            matches = candidates
        if not matches and not number:
            matches = [person for person in candidates if not person["number"]]
        if matches:
            person = matches[0]
            if period >= person["source_period"]:
                update = {key: clean[key] or person[key] for key in PERSON_FIELDS}
                self.db.execute(
                    "UPDATE people SET name=:name,position=:position,number=:number,rate=:rate,source_period=:period WHERE id=:id",
                    dict(update, period=period, id=person["id"]),
                )
            return person["id"]
        return self.db.execute(
            "INSERT INTO people(name,position,number,rate,identity,source_period) VALUES(:name,:position,:number,:rate,:identity,:period)",
            dict(clean, identity=identity_key, period=period),
        ).lastrowid

    def _insert_row(self, sheet_id, person_id, clean, source_row="", group_id=None):
        return self.db.execute(
            "INSERT INTO sheet_rows(sheet_id,person_id,name,position,number,rate,source_row,group_id) "
            "VALUES(:sheet_id,:person_id,:name,:position,:number,:rate,:source_row,:group_id)",
            dict(clean, sheet_id=sheet_id, person_id=person_id, source_row=str(source_row), group_id=group_id),
        ).lastrowid

    def add_person(self, sheet_id, person_id):
        with self.db:
            if self.db.execute("SELECT 1 FROM sheet_rows WHERE sheet_id=? AND person_id=?", (sheet_id, person_id)).fetchone():
                raise ValueError("Этот сотрудник уже есть в табеле.")
            person = self.db.execute("SELECT * FROM people WHERE id=?", (person_id,)).fetchone()
            if person is None:
                raise ValueError("Сотрудник отсутствует в справочнике.")
            row_id = self._insert_row(sheet_id, person_id, _person_data(dict(person)))
            self._apply_registered_absences(self.get_sheet(sheet_id), active_rows={row_id})
            return row_id

    def onboard_employee(self, sheet_id, person, *, profile=None, start_day=1, pay_inputs=None):
        with self.db:
            sheet = self.get_sheet(sheet_id)
            if sheet is None:
                raise ValueError("Откройте табель, в который нужно добавить сотрудника.")
            clean = _person_data(person)
            group_id = person.get("group_id")
            if group_id is not None and group_id not in {group["id"] for group in sheet["groups"]}:
                raise ValueError("Выберите группу из текущего табеля.")
            identity = _identity(clean["name"])
            if self.db.execute("SELECT 1 FROM people WHERE identity=? AND number=?", (identity, clean["number"])).fetchone():
                raise ValueError("Такой сотрудник уже есть в справочнике. Выберите его в списке.")
            person_id = self.db.execute("INSERT INTO people(name,position,number,rate,identity,source_period) "
                                        "VALUES(:name,:position,:number,:rate,:identity,999999)",
                                        dict(clean, identity=identity)).lastrowid
            row_id = self._insert_row(sheet_id, person_id, clean, group_id=group_id)
            year, month = sheet["year"], sheet["month"]
            limit = month_days(year, month)
            if type(start_day) is not int or not 1 <= start_day <= limit:
                raise ValueError(f"Укажите число от 1 до {limit}.")
            entries = {}
            if profile:
                new_row = dict(clean, id=row_id, days={})
                result = plan_schedule(dict(sheet, rows=[new_row]), profile, [row_id], start_day, limit,
                                       holidays=self.calendar_for(year, month))
                entries = result["changes"].get(row_id, {})
                for day, mark in entries.items():
                    self._write_day(row_id, day, mark)
                self._write_profile(row_id, profile)
            if pay_inputs and str(pay_inputs.get("rate") or "").strip():
                pay = self._with_schedule_norm(pay_inputs, sheet, profile)
                if pay.get("norm_from_schedule") and not pay.get("norm_hours"):
                    raise ValueError("Для расчёта нормы выберите график с рабочими часами или задайте норму вручную.")
                calculate_payroll(sheet, dict(clean, days=entries), pay)
                self._write_payroll(row_id, pay)
            self._apply_registered_absences(self.get_sheet(sheet_id), replaceable={row_id: set(entries)}, active_rows={row_id})
        return row_id

    def update_row(self, row_id, data):
        with self.db:
            previous = self.db.execute("SELECT * FROM sheet_rows WHERE id=?", (row_id,)).fetchone()
            if previous is None:
                raise ValueError("Строка сотрудника отсутствует в табеле.")
            group_id = data.get("group_id", previous["group_id"])
            if group_id is not None and not self.db.execute("SELECT 1 FROM sheet_groups WHERE id=? AND sheet_id=?",
                                                           (group_id, previous["sheet_id"])).fetchone():
                raise ValueError("Группа отсутствует в этом табеле.")
            self.db.execute(
                "UPDATE sheet_rows SET name=:name,position=:position,number=:number,rate=:rate,group_id=:group_id WHERE id=:id",
                dict(_person_data(dict(previous) | data), id=row_id, group_id=group_id),
            )

    def remove_row(self, row_id):
        self.backup(self.path.with_name("before-delete.sqlite3"))
        with self.db:
            self.db.execute("DELETE FROM sheet_rows WHERE id=?", (row_id,))

    def _write_day(self, row_id, day, clean):
        if not any(clean.values()):
            self.db.execute("DELETE FROM days WHERE row_id=? AND day=?", (row_id, day))
            return
        self.db.execute(
            "INSERT INTO days(row_id,day,regular,night,overtime,holiday,holiday_included,code,note) "
            "VALUES(:row_id,:day,:regular,:night,:overtime,:holiday,:holiday_included,:code,:note) "
            "ON CONFLICT(row_id,day) DO UPDATE SET regular=excluded.regular,night=excluded.night,overtime=excluded.overtime,"
            "holiday=excluded.holiday,holiday_included=excluded.holiday_included,code=excluded.code,note=excluded.note",
            dict(clean, row_id=row_id, day=day),
        )

    def set_day(self, row_id, day, data):
        self.set_days(row_id, {day: data})

    def set_days(self, row_id, entries):
        self.set_many_days({row_id: entries})

    def set_many_days(self, changes, *, profiles=None):
        updated = set()
        with self.db:
            for row_id, entries in changes.items():
                period = self.db.execute(
                    "SELECT s.id,s.year,s.month FROM sheets s JOIN sheet_rows r ON r.sheet_id=s.id WHERE r.id=?", (row_id,)
                ).fetchone()
                if period is None:
                    raise ValueError("Строка сотрудника отсутствует в табеле.")
                limit = month_days(period["year"], period["month"])
                for day, data in entries.items():
                    index = int(day)
                    if not 1 <= index <= limit:
                        raise ValueError(f"В этом месяце {limit} дней.")
                    self._write_day(row_id, index, normalize_day(data))
                updated.add(period["id"])
            for row_id, profile in (profiles or {}).items():
                self._write_profile(row_id, profile)
                pay = self.load_payroll(row_id)
                if pay.get("pay_mode") == "salary" and pay.get("norm_from_schedule"):
                    period = self.db.execute("SELECT s.id,s.year,s.month FROM sheets s JOIN sheet_rows r ON r.sheet_id=s.id "
                                             "WHERE r.id=?", (row_id,)).fetchone()
                    self._write_payroll(row_id, self._with_schedule_norm(pay, period, profile))
                    updated.add(period["id"])
            self.db.executemany("UPDATE sheets SET updated_at=CURRENT_TIMESTAMP WHERE id=?", [(i,) for i in updated])

    def import_xlsx(self, path):
        from importer import read_workbook

        path = Path(path)
        raw = path.read_bytes()
        digest = sha256(raw).hexdigest()
        if self.db.execute("SELECT 1 FROM sources WHERE digest=?", (digest,)).fetchone():
            return {"added": [], "warnings": [], "duplicate": True}
        return self.import_parsed(path, read_workbook(raw, path.name), expected_digest=digest)

    def import_parsed(self, path, parsed, *, expected_digest=None):
        path = Path(path)
        raw = path.read_bytes()
        digest = sha256(raw).hexdigest()
        if expected_digest is not None and digest != expected_digest:
            raise ValueError("Файл изменился после начала чтения. Повторите импорт.")
        if self.db.execute("SELECT 1 FROM sources WHERE digest=?", (digest,)).fetchone():
            return {"added": [], "warnings": [], "duplicate": True}
        warnings = list(parsed.get("warnings", []))
        supplemental = parsed.get("supplemental", [])
        if not parsed["sheets"] and not supplemental:
            details = "\n".join(warnings[:5])
            raise ValueError(f"В книге не найдены табели поддерживаемого формата.\n{details}".strip())
        added = []
        calendar_periods = set()
        with self.db:
            source_id = self.db.execute(
                "INSERT INTO sources(filename,digest,content,imported_at,warnings,supplemental) VALUES(?,?,?,?,?,?)",
                (path.name, digest, raw, datetime.now().isoformat(timespec="seconds"),
                 json.dumps(warnings, ensure_ascii=False), json.dumps(supplemental, ensure_ascii=False)),
            ).lastrowid
            for sheet in parsed["sheets"]:
                clean = _sheet_data(sheet)
                sheet_id = self._insert_sheet(clean, source_id, sheet.get("source_sheet") or sheet["title"])
                added.append(sheet_id)
                period = clean["year"] * 100 + clean["month"]
                limit = month_days(clean["year"], clean["month"])
                groups = {}
                for item in sheet.get("groups", []):
                    group = _group_data(item["name"], item.get("color"))
                    if group[1] in groups:
                        raise ValueError(f"Повтор названия группы в табеле «{clean['title']}».")
                    groups[group[1]] = self._insert_group(sheet_id, *group)
                if sheet.get("rules"):
                    rules = [normalize_rule(rule) for rule in sheet["rules"]]
                    self.db.execute("UPDATE sheets SET rules=? WHERE id=?", (json.dumps(rules, ensure_ascii=False), sheet_id))
                for index, mark in sheet.get("holidays", {}).items():
                    when = date(clean["year"], clean["month"], int(index))
                    day, name, kind = _calendar_data(when, mark["name"], mark["kind"])
                    if not name:
                        raise ValueError("Укажите название импортируемой даты.")
                    previous = self.db.execute("SELECT name,kind FROM calendar_days WHERE day=?", (day,)).fetchone()
                    if previous and tuple(previous) != (name, kind):
                        warning = f"{when:%d.%m.%Y}: в календаре уже есть «{previous['name']}». Запись «{name}» доступна в исходном файле."
                        if warning not in warnings:
                            warnings.append(warning)
                    elif not previous:
                        self.db.execute("INSERT INTO calendar_days(day,name,kind) VALUES(?,?,?)", (day, name, kind))
                        calendar_periods.add((when.year, when.month))
                for row in sheet["rows"]:
                    person = _person_data(row)
                    person_id = self._import_person(person, period)
                    group_id = None
                    if row.get("group_name"):
                        group = _group_data(row["group_name"], row.get("group_color"))
                        if group[1] not in groups:
                            groups[group[1]] = self._insert_group(sheet_id, *group)
                        group_id = groups[group[1]]
                    row_id = self._insert_row(sheet_id, person_id, person, row.get("source_row", ""), group_id)
                    for day, data in row["days"].items():
                        if not 1 <= int(day) <= limit:
                            raise ValueError(f"В листе «{clean['title']}» обнаружена дата за пределами месяца.")
                        self._write_day(row_id, int(day), normalize_day(data))
            for year, month in calendar_periods:
                self._refresh_calendar_norms(year, month)
            self.db.execute("UPDATE sources SET warnings=? WHERE id=?", (json.dumps(warnings, ensure_ascii=False), source_id))
        return {"added": added, "warnings": warnings, "duplicate": False, "source_id": source_id}

    def list_sources(self):
        result = []
        for row in self.db.execute("SELECT id,filename,imported_at,warnings,supplemental FROM sources ORDER BY id DESC"):
            source = dict(row)
            for key in ("warnings", "supplemental"):
                source[key] = json.loads(source[key])
            result.append(source)
        return result

    def save_source(self, source_id, path):
        row = self.db.execute("SELECT content FROM sources WHERE id=?", (source_id,)).fetchone()
        if row is None:
            raise ValueError("Исходная книга отсутствует в архиве.")
        path = Path(path)
        if path.resolve() == self.path.resolve():
            raise ValueError("Выберите отдельный файл для копии Excel.")
        path.write_bytes(row["content"])

    def backup(self, path):
        path = Path(path)
        if path.resolve() == self.path.resolve():
            raise ValueError("Выберите отдельный файл для резервной копии.")
        self._snapshot(self.db, path)

    @classmethod
    def copy_archive(cls, source, destination):
        """Validate and snapshot an archive without opening it for writes."""
        source, destination = Path(source).resolve(), Path(destination)
        if destination.exists():
            return
        db = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=10)
        try:
            db.execute("BEGIN")
            cls._validate(db, deep=True, allow_old=True)
            cls._snapshot(db, destination, allow_old=True)
        finally:
            db.close()

    @classmethod
    def _snapshot(cls, db, path, *, allow_old=False):
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, name = tempfile.mkstemp(prefix=".tabel-", suffix=".sqlite3", dir=path.parent)
        os.close(handle)
        temp = Path(name)
        try:
            target = sqlite3.connect(temp)
            try:
                db.backup(target)
                cls._validate(target, deep=True, allow_old=allow_old)
            finally:
                target.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)

    def restore(self, path):
        path = Path(path).resolve()
        if path == self.path.resolve():
            raise ValueError("Выберите файл резервной копии.")
        original = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        try:
            original.execute("BEGIN")
            version = self._validate(original, deep=True, allow_old=True)
            if version < SCHEMA_VERSION or path == self.path.with_name("before-restore.sqlite3").resolve():
                copy = sqlite3.connect(":memory:")
                try:
                    original.backup(copy)
                    self._upgrade(copy)
                    self._validate(copy, deep=True)
                except BaseException:
                    copy.close()
                    raise
                else:
                    original.close()
                    original = copy
            self.backup(self.path.with_name("before-restore.sqlite3"))
            original.backup(self.db)
            self.db.execute("PRAGMA foreign_keys=ON")
        finally:
            original.close()

    def get_preference(self, key, default=None):
        record = self.db.execute("SELECT value FROM preferences WHERE key=?", (key,)).fetchone()
        return record[0] if record else default

    def set_preference(self, key, value):
        self.set_preferences({key: value})

    def set_preferences(self, preferences):
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO preferences(key,value) VALUES(?,?)",
                                [(key, str(value)) for key, value in preferences.items()])

    def last_sheet_id(self):
        value = self.get_preference("last_sheet_id")
        return int(value) if value else None

    def remember_sheet(self, sheet_id):
        self.set_preference("last_sheet_id", sheet_id or "")
