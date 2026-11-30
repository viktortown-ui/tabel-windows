from contextlib import closing
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZIP_DEFLATED, ZipFile

from openpyxl import load_workbook

from payroll_versions import MANIFEST, WORKBOOK
from storage import SCHEMA_VERSION, Store


class PayrollVersionTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.store = Store(self.directory / "test.sqlite3")
        self.addCleanup(self.store.close)
        self.sheet = self.store.create_sheet(dict(year=2026, month=1, organization="Учебная компания",
                                                  department="Участок", title="Январский табель"))
        self.group = self.store.save_group(self.sheet, "Первая бригада")
        self.pay = dict(rate="100", tax_mode="flat", tax_pct="0",
                        insurance_mode="flat", insurance_pct="0", injury_pct="0")
        self.alice, self.alice_row = self.employee("Анна Тестовая")
        self.bob, self.bob_row = self.employee("Борис Тестовый", grouped=False)

    def employee(self, name, grouped=True):
        person = self.store.save_person({"name": name})
        row = self.store.add_person(self.sheet, person)
        self.store.set_day(row, 2, {"regular": 480})
        self.store.save_payroll(row, self.pay)
        if grouped:
            self.store.assign_group(self.sheet, [row], self.group)
        return person, row

    def create(self, **options):
        return self.store.create_payroll_version(self.sheet,
            **({"scope": "group", "group_id": self.group, "issued_on": "2026-02-06"} | options))

    def test_group_archive_contains_exact_documents_and_hashes(self):
        preview = self.store.preview_payroll_version(self.sheet, scope="group", group_id=self.group)
        self.assertEqual((preview["problems"], preview["employee_count"], preview["payable"]), ([], 1, "800.00"))
        created = self.create(expected_fingerprint=preview["fingerprint"], label="Первая выдача")
        self.assertFalse(created["reused"])
        detail = self.store.get_payroll_version(created["id"])
        self.assertEqual(detail["employees"][0]["result"]["due"], "800.00")
        self.assertEqual(detail["employees"][0]["inputs"]["rate"], "100")
        self.assertEqual(detail["employees"][0]["days"]["2"]["regular"], 480)
        document = detail["employees"][0]["document"]
        self.assertEqual(document, "Листки/001.pdf")
        destination = self.directory / "group.zip"
        self.assertEqual(self.store.export_payroll_version(created["id"], destination), destination)
        self.assertEqual(sha256(destination.read_bytes()).hexdigest(), created["bundle_sha256"])
        with ZipFile(destination) as package:
            self.assertEqual(package.namelist(), [WORKBOOK, document, MANIFEST])
            manifest = json.loads(package.read(MANIFEST))
            self.assertEqual(manifest, detail["manifest"])
            self.assertEqual(manifest["version"]["issued_on"], "2026-02-06")
            for item in manifest["files"]:
                value = package.read(item["name"])
                self.assertEqual(sha256(value).hexdigest(), item["sha256"])
                self.assertEqual(len(value), item["size"])
                self.assertEqual(value, self.store.payroll_version_document(created["id"], item["name"]))
            self.assertTrue(package.read(document).startswith(b"%PDF-"))
            workbook = load_workbook(BytesIO(package.read(WORKBOOK)), read_only=True, data_only=True)
            try:
                values = [value for row in workbook["Ведомость"].values for value in row if isinstance(value, str)]
                self.assertIn("Анна Тестовая", values)
                self.assertNotIn("Борис Тестовый", values)
            finally:
                workbook.close()

    def test_edits_keep_exact_archive_and_show_changes_by_employee(self):
        first = self.create(label="До правки")
        same = self.create(label="До правки")
        self.assertEqual(first["id"], same["id"])
        self.assertTrue(same["reused"])
        self.assertEqual(len(self.store.list_payroll_versions(self.sheet)), 1)
        before = self.store.export_payroll_version(first["id"], self.directory / "before.zip").read_bytes()
        self.store.set_day(self.alice_row, 2, {"regular": 600})
        self.employee("Виктор Тестовый")
        compared = self.store.compare_payroll_version(first["id"])
        self.assertTrue(compared["available"])
        self.assertEqual((compared["counts"]["changed"], compared["counts"]["added"]), (1, 1))
        self.assertEqual(compared["delta"], Decimal("200"))
        alice = next(row for row in compared["rows"] if row["person_id"] == self.alice)
        self.assertEqual((alice["before"], alice["after"], alice["delta"]),
                         tuple(map(Decimal, ("800", "1000", "200"))))
        self.assertEqual(alice["fields"]["gross"]["delta"], Decimal("200"))
        self.assertEqual(self.store.export_payroll_version(first["id"], self.directory / "again.zip").read_bytes(), before)
        second = self.create(label="После правки")
        self.assertGreater(second["id"], first["id"])
        self.assertNotEqual(first["bundle_sha256"], second["bundle_sha256"])

    def test_deleted_group_or_sheet_leaves_original_exportable(self):
        version = self.create()
        archive = self.store.export_payroll_version(version["id"], self.directory / "original.zip").read_bytes()
        self.store.delete_group(self.sheet, self.group)
        # Reuse the same numeric group ID with a changed meaning.
        replacement = self.store.save_group(self.sheet, "Другая бригада")
        self.assertEqual(replacement, self.group)
        self.store.assign_group(self.sheet, [self.bob_row], replacement)
        result = self.store.compare_payroll_version(version["id"])
        self.assertTrue(result["available"])
        self.assertTrue(result["message"])
        self.assertEqual([row["person_id"] for row in result["rows"]], [self.alice])
        self.store.delete_sheet(self.sheet)
        self.assertEqual(self.store.list_payroll_versions(self.sheet), [])
        detached = self.store.list_payroll_versions()[0]
        self.assertIsNone(detached["sheet_id"])
        self.assertEqual(detached["original_sheet_id"], self.sheet)
        self.assertFalse(self.store.compare_payroll_version(version["id"])["available"])
        self.assertEqual(self.store.export_payroll_version(version["id"], self.directory / "after.zip").read_bytes(), archive)

    def test_stale_or_incomplete_snapshot_fails_before_any_write(self):
        preview = self.store.preview_payroll_version(self.sheet)
        self.store.set_day(self.alice_row, 2, {"regular": 600})
        with self.assertRaisesRegex(ValueError, "изменились"):
            self.store.create_payroll_version(self.sheet, expected_fingerprint=preview["fingerprint"])
        self.store.save_payroll(self.bob_row, self.pay | {"withholding": "50"})
        preview = self.store.preview_payroll_version(self.sheet)
        self.assertTrue(any("основание" in item for item in preview["problems"]))
        with self.assertRaisesRegex(ValueError, "Исправьте"):
            self.store.create_payroll_version(self.sheet, expected_fingerprint=preview["fingerprint"])
        self.assertEqual(self.store.list_payroll_versions(), [])

    def test_immutable_records_and_corrupted_files_reject_export(self):
        version = self.create()
        version_id = version["id"]
        with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"), self.store.db:
            self.store.db.execute("DELETE FROM payroll_versions WHERE id=?", (version_id,))
        with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"), self.store.db:
            self.store.db.execute("UPDATE payroll_versions SET package=? WHERE id=?", (b"corrupted", version_id))

        original = self.store.export_payroll_version(version_id, self.directory / "before.zip").read_bytes()
        tampered = BytesIO()
        with ZipFile(BytesIO(original)) as source, ZipFile(tampered, "w", ZIP_DEFLATED) as edited:
            for name in source.namelist():
                value = source.read(name)
                edited.writestr(name, value + b"!" if name.endswith(".pdf") else value)
        forged = tampered.getvalue()
        with self.store.db:
            self.store.db.execute("DROP TRIGGER payroll_versions_keep_documents")
            self.store.db.execute("UPDATE payroll_versions SET package=?,bundle_sha256=? WHERE id=?",
                                  (forged, sha256(forged).hexdigest(), version_id))
        destination = self.directory / "untouched.zip"
        destination.write_bytes(b"previous file")
        with self.assertRaisesRegex(ValueError, "контрольные суммы"):
            self.store.export_payroll_version(version_id, destination)
        self.assertEqual(destination.read_bytes(), b"previous file")

    def test_open_v5_copy_keeps_sheet_and_pay_data(self):
        old = self.directory / "schema5.sqlite3"
        self.store.backup(old)
        with closing(sqlite3.connect(old)) as database:
            database.executescript("DROP TABLE payroll_versions; PRAGMA user_version=5;")
        previous = old.read_bytes()
        migrated = self.directory / "migrated.sqlite3"
        Store.copy_archive(old, migrated)
        with closing(Store(migrated)) as store:
            self.assertEqual(store.db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            self.assertEqual(store.get_sheet(self.sheet)["rows"][0]["days"][2]["regular"], 480)
            self.assertEqual(store.load_payroll(self.alice_row), self.pay)
            self.assertEqual(store.list_payroll_versions(), [])
        self.assertEqual(old.read_bytes(), previous)


if __name__ == "__main__":
    unittest.main()
