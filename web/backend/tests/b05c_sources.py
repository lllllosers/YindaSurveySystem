"""Synthetic Desktop V1.2.2-shaped source tables for tests and the local demo."""

from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from struct import pack
from uuid import uuid4
from zipfile import ZipFile
from zlib import compress, crc32

from tests.task_fixtures import write_desktop_task_history
from shared.forms.engineering.registry import get_engineering_form_definition


def demo_png():
    def chunk(kind, data):
        return pack(">I", len(data)) + kind + data + pack(">I", crc32(kind + data))

    width, height = 32, 24
    scanlines = (bytes([0]) + bytes([22, 104, 140]) * width) * height
    return (bytes.fromhex("89504e470d0a1a0a") + chunk(b"IHDR", pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", compress(scanlines)) + chunk(b"IEND", b""))


def build_sources(folder: Path, master=None):
    folder.mkdir(parents=True, exist_ok=True)
    source = folder / "desktop-demo.db"
    media_zip = folder / "desktop-media.zip"
    if source.exists() or media_zip.exists():
        raise FileExistsError("Demo source already exists")
    ids = write_desktop_task_history(source)
    definition = get_engineering_form_definition("form_2_1")
    if master:
        scope = master.management_scopes[0]
        office = next(item for item in master.offices if item.master_key == scope.organization_master_key)
        department = next(item for item in master.departments if item.master_key == office.parent_master_key)
        canal = next(item for item in master.canals if item.master_key == scope.canal_master_key)
        ids.update(office_uid=office.stable_uid, department_uid=department.stable_uid, canal_uid=canal.stable_uid,
                   scope_uid=scope.stable_uid)
    ids.update(draft_uid=uuid4().hex, formal_uid=uuid4().hex, draft_asset=uuid4().hex, formal_asset=uuid4().hex, media_uid=uuid4().hex)
    blob = demo_png()
    relative = f"media/survey/{ids['media_uid']}.png"
    with ZipFile(media_zip, "x") as archive:
        archive.writestr(f"local_data/{relative}", blob)
    with sqlite3.connect(source) as db:
        db.executescript("""
          CREATE TABLE projects(id INTEGER PRIMARY KEY, project_uid TEXT, name TEXT, short_name TEXT);
          CREATE TABLE survey_batches(id INTEGER PRIMARY KEY, survey_batch_uid TEXT, project_id INTEGER, batch_name TEXT, batch_code TEXT);
          CREATE TABLE form_definitions(id INTEGER PRIMARY KEY, form_code TEXT, form_number TEXT, form_name TEXT, asset_type TEXT);
          CREATE TABLE form_versions(id INTEGER PRIMARY KEY, form_definition_id INTEGER, version_code TEXT, version_name TEXT, effective_date TEXT);
          CREATE TABLE engineering_assets(id INTEGER PRIMARY KEY, engineering_asset_uid TEXT, project_id INTEGER, organization_unit_id INTEGER,
              canal_unit_id INTEGER, asset_name TEXT, asset_type TEXT, business_code TEXT, revision_no INTEGER, first_survey_batch_id INTEGER);
          CREATE TABLE survey_records(id INTEGER PRIMARY KEY, survey_record_uid TEXT, source_task_uid TEXT, source_management_scope_uid TEXT,
              project_id INTEGER, survey_batch_id INTEGER, organization_unit_id INTEGER, canal_unit_id INTEGER, engineering_asset_id INTEGER,
              form_version_id INTEGER, record_type TEXT, record_status TEXT, business_code TEXT, revision_no INTEGER, record_data_json TEXT,
              survey_date TEXT, overall_grade TEXT, survey_comment TEXT, surveyor_signatures TEXT);
          CREATE TABLE inspection_results(id INTEGER PRIMARY KEY, survey_record_id INTEGER, item_code TEXT, category TEXT,
              item_name TEXT, grade TEXT, description TEXT, remark TEXT);
          CREATE TABLE survey_media(id INTEGER PRIMARY KEY, survey_record_id INTEGER, media_uid TEXT, original_filename TEXT,
              stored_relative_path TEXT, file_size INTEGER, file_sha256 TEXT, media_kind TEXT, media_role TEXT, part_name TEXT, notes TEXT);
          CREATE TABLE survey_result_imports(id INTEGER PRIMARY KEY, package_uid TEXT, result_uid TEXT, package_sha256 TEXT, imported_at TEXT);
          CREATE TABLE survey_result_import_record_changes(id INTEGER PRIMARY KEY, survey_record_uid TEXT, result_import_id INTEGER,
              change_type TEXT, incoming_revision_no INTEGER);
          INSERT INTO form_versions VALUES (1, 1, '1', '正式附表2.1', '2026-01-01');
        """)
        db.execute("INSERT INTO form_definitions VALUES (1, ?, ?, ?, ?)",
                   (definition.form_code, definition.form_number, definition.form_name, definition.asset_type))
        db.execute("UPDATE organization_units SET organization_unit_uid=? WHERE id=1", (ids["department_uid"],))
        db.execute("UPDATE organization_units SET organization_unit_uid=? WHERE id=2", (ids["office_uid"],))
        db.execute("UPDATE canal_units SET canal_unit_uid=? WHERE id=2", (ids["canal_uid"],))
        db.execute("UPDATE survey_task_issues SET department_uid=?, organization_unit_uid=?, project_name_snapshot=?",
                   (ids["department_uid"], ids["office_uid"], "B05-C · Desktop V1.2.2 接续样例"))
        db.execute("UPDATE survey_task_issue_scopes SET management_scope_uid=?, canal_unit_uid=?, organization_unit_uid=?",
                   (ids["scope_uid"], ids["canal_uid"], ids["office_uid"]))
        db.execute("INSERT INTO projects VALUES (1, ?, ?, ?)", (ids["project_uid"], "B05-C · Desktop V1.2.2 接续样例", "接续演示"))
        db.execute("INSERT INTO survey_batches VALUES (1, ?, 1, ?, 'HISTORY-2026')", (ids["batch_uid"], "历史批次"))
        for n, label, state in ((1, "draft", "draft"), (2, "formal", "completed")):
            title = "Desktop · 在办调查" if n == 1 else "Desktop · 历史已完成渠段"
            db.execute("INSERT INTO engineering_assets VALUES (?, ?, 1, 2, 2, ?, ?, ?, 1, 1)",
                       (n, ids[f"{label}_asset"], title, definition.asset_type, f"DT-{n:03}"))
            form_data = {
                field.key: (field.choices[0] if field.choices else "2026-09" if field.input_type == "month"
                            else 1 if field.input_type in {"decimal", "signed_decimal", "integer"} else "模拟资料")
                for field in definition.fields if field.required
            }
            form_data.update({definition.asset_name_field: title, "start_stake": "0+000", "end_stake": "1+000"})
            db.execute("INSERT INTO survey_records VALUES (?, ?, ?, ?, 1,1,2,2,?,1,'engineering',?,?,2,?, '2026-09-01','A',?,?)",
                       (n, ids[f"{label}_uid"], ids["task_uid"], ids["scope_uid"], n, state, f"DT-{n:03}",
                        json.dumps(form_data, ensure_ascii=False),
                        "原现场调查结论", "Desktop 模拟调查员"))
            db.executemany("INSERT INTO inspection_results VALUES (NULL, ?, ?, ?, ?, 'A', '原调查评价', '')",
                           [(n, item["item_code"], item["category"], item["item_name"]) for item in definition.evaluation_items])
        db.execute("INSERT INTO survey_media VALUES (1, 2, ?, ?, ?, ?, ?, 'photo', 'overview', NULL, NULL)",
                   (ids["media_uid"], "现场影像.png", relative, len(blob), sha256(blob).hexdigest()))
        db.execute("INSERT INTO survey_result_imports VALUES (1, ?, ?, ?, '2026-09-02 15:00:00')",
                   (ids["package_uid"], uuid4().hex, sha256(b"synthetic receipt").hexdigest()))
        db.execute("INSERT INTO survey_result_import_record_changes VALUES (1, ?, 1, 'new', 2)", (ids["formal_uid"],))
    return source, media_zip, ids, blob
