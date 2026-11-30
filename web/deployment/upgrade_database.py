"""Dedicated-database migration and rollback, separate from ordinary restore."""
from hashlib import sha256
import json
from tempfile import TemporaryDirectory
from pathlib import Path

from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import text

from deployment.backup_database import (business_snapshot, database_identity, inspect_live, invoke, schema_digest, tools)
from deployment.backup_files import backup_path, check_storage, read_manifest, verify
from deployment.database import connect_engine, inspect_database, migration_config
from deployment.postgres import client_executable


def migration_path(source, target):
    cfg = migration_config()
    script = ScriptDirectory.from_config(cfg)
    if script.get_current_head() != target or script.get_revision(source) is None:
        raise RuntimeError("升级包实际迁移历史与交付清单不符。")
    try:
        list(script.iterate_revisions(target, source))
    except Exception:
        raise RuntimeError("目标数据库版本没有受支持的正向迁移路径。") from None
    return cfg


def catalog(connection):
    # The schema replacement strategy is reserved for a dedicated, standard
    # public namespace. These objects must never be dropped by a cascade.
    if connection.scalar(text("""
        SELECT NOT EXISTS (
            SELECT FROM pg_namespace WHERE nspname='public'
              AND nspowner='pg_database_owner'::regrole
              AND nspacl::text='{pg_database_owner=UC/pg_database_owner,=U/pg_database_owner}'
        ) OR EXISTS (
            SELECT FROM pg_cast c JOIN pg_type t ON t.oid IN (c.castsource,c.casttarget)
              WHERE t.typnamespace='public'::regnamespace
        ) OR EXISTS (
            SELECT FROM pg_depend d JOIN pg_namespace n ON n.oid=d.refobjid
              WHERE d.refclassid='pg_namespace'::regclass AND n.nspname='public'
                AND d.classid NOT IN ('pg_class'::regclass,'pg_type'::regclass,'pg_proc'::regclass,
                                      'pg_constraint'::regclass)
        ) OR EXISTS (
            SELECT FROM pg_type t WHERE t.typnamespace='public'::regnamespace
              AND t.typrelid=0 AND t.typelem=0
        ) OR EXISTS (
            SELECT FROM pg_rewrite r JOIN pg_class c ON c.oid=r.ev_class
              WHERE c.relnamespace='public'::regnamespace
        ) OR EXISTS (
            SELECT FROM pg_inherits i JOIN pg_class c ON c.oid IN (i.inhrelid, i.inhparent)
              WHERE c.relnamespace='public'::regnamespace
        ) OR EXISTS (
            SELECT FROM pg_statistic_ext s WHERE s.stxnamespace='public'::regnamespace
        ) OR EXISTS (
            SELECT FROM pg_seclabel
        ) OR EXISTS (SELECT FROM pg_default_acl)
    """)):
        raise RuntimeError("专用库 public 模式权限或对象范围异常，禁止结构回退。")
    rows = connection.execute(text("""
        SELECT kind, name, value FROM (
          SELECT 'schema' kind, n.nspname name, obj_description(n.oid, 'pg_namespace') value
            FROM pg_namespace n WHERE n.nspname='public'
          UNION ALL
          SELECT 'relation', c.relname,
                 concat_ws(':', c.relkind, c.relpersistence, c.relacl::text, c.reloptions::text,
                           c.relrowsecurity, c.relforcerowsecurity) value
            FROM pg_class c WHERE c.relnamespace='public'::regnamespace
          UNION ALL
          SELECT 'column', c.relname || '.' || a.attname,
                 concat_ws(':', a.attnum, format_type(a.atttypid,a.atttypmod), a.attnotnull,
                           a.attidentity, a.attgenerated, a.attacl::text, a.attcompression, a.attstorage,
                           pg_get_expr(d.adbin,d.adrelid))
            FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
            LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
            WHERE c.relnamespace='public'::regnamespace AND a.attnum>0 AND NOT a.attisdropped
          UNION ALL
          SELECT 'constraint', conrelid::regclass::text || '.' || conname, pg_get_constraintdef(oid)
            FROM pg_constraint WHERE connamespace='public'::regnamespace
          UNION ALL
          SELECT 'index', c.relname, pg_get_indexdef(c.oid)
            FROM pg_class c WHERE c.relnamespace='public'::regnamespace AND c.relkind='i'
          UNION ALL
          SELECT 'routine', p.oid::regprocedure::text, pg_get_functiondef(p.oid)
            FROM pg_proc p WHERE p.pronamespace='public'::regnamespace
          UNION ALL
          SELECT 'trigger', tgrelid::regclass::text || '.' || tgname, pg_get_triggerdef(oid)
            FROM pg_trigger WHERE NOT tgisinternal AND tgrelid IN (
                SELECT oid FROM pg_class WHERE relnamespace='public'::regnamespace)
          UNION ALL
          SELECT 'sequence', c.relname, concat_ws(':', s.seqtypid, s.seqstart, s.seqincrement,
                                                   s.seqmax, s.seqmin, s.seqcache, s.seqcycle)
            FROM pg_sequence s JOIN pg_class c ON c.oid=s.seqrelid WHERE c.relnamespace='public'::regnamespace
          UNION ALL
          SELECT 'policy', polrelid::regclass::text || '.' || polname,
                 concat_ws(':', polcmd, polpermissive, polroles::text,
                           pg_get_expr(polqual,polrelid),pg_get_expr(polwithcheck,polrelid))
            FROM pg_policy WHERE polrelid IN (SELECT oid FROM pg_class WHERE relnamespace='public'::regnamespace)
        ) AS objects ORDER BY kind,name,value
    """))
    return sha256(json.dumps([tuple(row) for row in rows], ensure_ascii=False).encode()).hexdigest()


BUSINESS_UIDS = {
    "users": "user_uid", "projects": "project_uid", "survey_batches": "survey_batch_uid",
    "survey_tasks": "task_uid", "result_submissions": "submission_uid",
    "central_survey_media": "media_uid", "online_survey_entries": "entry_uid",
    "central_engineering_assets": "engineering_asset_uid", "central_survey_records": "survey_record_uid",
    "central_inspection_results": "survey_record_uid, item_code",
    "master_departments": "stable_uid", "master_offices": "stable_uid", "master_canals": "stable_uid",
    "master_management_scopes": "stable_uid", "registration_invites": "invite_uid", "audit_events": "audit_uid",
}

# Current-schema values and relationships that must survive a software-only upgrade.
# Include formal payloads and evaluations along with their persisted identities.
BUSINESS_FIELDS = {
    "users": "id, username, display_name, password_hash, role, is_active, is_approved, office_scope_uid",
    "registration_invites": "code_hash, label, role, office_scope_uid, max_uses, used_count, expires_at, revoked_at",
    "projects": "id, name, short_name, status",
    "survey_batches": "id, project_id, batch_name, batch_code, start_date, end_date, status",
    "survey_tasks": "package_uid, project_id, survey_batch_id, task_name, status, download_count, target_unit_type, "
                    "department_uid, organization_unit_uid, parent_task_uid, root_task_uid, task_depth, "
                    "selected_scope_uids, stored_relative_path, file_sha256, file_size",
    "result_submissions": "package_uid, result_uid, project_uid, survey_batch_uid, result_name, source_task_uids, "
                          "submission_task_uid, status, storage_status, uploader_user_uid, reviewed_by_user_uid, "
                          "stored_relative_path, file_sha256, file_size",
    "online_survey_entries": "task_uid, project_uid, survey_batch_uid, management_scope_uid, organization_unit_uid, "
                             "canal_unit_uid, form_code, asset_name, status, revision_no, created_by_user_uid, "
                             "reviewed_by_user_uid, form_data_json, evaluations_json, conclusion_json, media_json",
    "central_engineering_assets": "project_uid, asset_name, asset_type, organization_unit_uid, canal_unit_uid, "
                                  "business_code, revision_no, content_sha256, payload_json, current_submission_uid",
    "central_survey_records": "engineering_asset_uid, project_uid, survey_batch_uid, form_code, organization_unit_uid, "
                              "canal_unit_uid, source_task_uid, source_management_scope_uid, record_status, "
                              "revision_no, content_sha256, payload_json, current_submission_uid",
    "central_inspection_results": "current_submission_uid, payload_json",
    "central_survey_media": "survey_record_uid, current_submission_uid, package_path, file_sha256, file_size",
    "master_departments": "master_key, name, business_code, status, sort_order",
    "master_offices": "master_key, name, business_code, parent_department_uid, status, sort_order",
    "master_canals": "master_key, name, canal_level, parent_canal_uid, status, sort_order",
    "master_management_scopes": "master_key, canal_uid, organization_unit_uid, range_mode, start_stake_text, "
                                "start_stake_value, end_stake_text, end_stake_value, status, sort_order",
    "master_data_state": "revision_no, base_version, source_description",
}


def business_digest(connection, table, keys, fields=None):
    selected = f"json_build_array({keys}, {fields})::text" if fields else keys
    digest = sha256()
    query = text(f"SELECT {selected} FROM public.{table} ORDER BY {keys}")
    with connection.execute(query, execution_options={"yield_per": 1000}) as rows:
        for row in rows:
            value = row[0] if fields else json.dumps(row[0] if len(row) == 1 else tuple(row), ensure_ascii=False)
            digest.update(value.encode("utf-8") + b"\n")
    return digest.hexdigest()


def business_uids(connection, tables=BUSINESS_UIDS):
    return {table: business_digest(connection, table, BUSINESS_UIDS[table]) for table in tables}


def business_fields(connection):
    return {table: business_digest(connection, table, BUSINESS_UIDS.get(table, "id"), fields)
            for table, fields in BUSINESS_FIELDS.items()}


def exact_safety(config, record, *, verify_files=True):
    folder = backup_path(config, record["safety"]["name"])
    manifest, digest = (verify if verify_files else read_manifest)(folder)
    if (digest != record["safety"]["digest"] or manifest["installation_id"] != config.require_installation_id()
            or manifest["alembic"] != record["source"]["upgrade"]["alembic"]
            or manifest["build"]["source_commit"] != record["source"]["source_commit"]
            or manifest.get("purpose") != "upgrade"):
        raise RuntimeError("升级安全备份与当前事务不匹配。")
    return folder, manifest


def before_upgrade(config, source, *, offline=False, same_structure=False):
    revision = source["upgrade"]["alembic"]
    tools(config)
    client_executable("psql", config.pg_bin)
    engine = connect_engine(config)
    try:
        with engine.connect() as connection:
            _, identity, size = inspect_live(config, connection, offline=offline, expected_revision=revision)
            result = {"identity": identity, "size": size, "catalog": catalog(connection)}
            if offline:
                # Field digests already contain the business key for each selected row.
                keys = BUSINESS_UIDS.keys() - BUSINESS_FIELDS.keys() if same_structure else BUSINESS_UIDS
                result["uids"] = business_uids(connection, keys)
                if same_structure:
                    result["fields"] = business_fields(connection)
            return result
    finally:
        engine.dispose()


def validate_business(connection, config, snapshot, manifest, original, *, exact):
    current = business_snapshot(connection, snapshot["tables"], manifest["files"], config.storage_dir)
    before = manifest["business"]
    if (business_uids(connection, original["uids"]) != original["uids"]
            or current["referenced_files"] != before["referenced_files"]
            or current["packaged_media"] != before["packaged_media"]
            or (exact and current["table_counts"] != before["table_counts"])
            or any(current["table_counts"].get(name) != count for name, count in before["table_counts"].items())
            or (exact and "fields" in original and business_fields(connection) != original["fields"])):
        raise RuntimeError("升级前后的关键业务记录、任务或影像引用不一致。")


def migrate(config, record, save_target_catalog):
    _, manifest = exact_safety(config, record, verify_files=False)
    source = record["source"]["upgrade"]["alembic"]
    target = record["target"]["upgrade"]["alembic"]
    cfg = migration_path(source, target)
    engine = connect_engine(config)
    try:
        with engine.begin() as connection:
            if not connection.scalar(text("SELECT pg_try_advisory_xact_lock(719240137)")):
                raise RuntimeError("另一个数据库部署操作正在运行。")
            _, identity, _ = inspect_live(config, connection, expected_revision=source, offline=True)
            if identity != manifest["database_identity"] or catalog(connection) != record["database"]["catalog"]:
                raise RuntimeError("源数据库身份或对象已变化，拒绝迁移。")
            cfg.attributes["connection"] = connection
            if source != target:
                command.upgrade(cfg, target)
            snapshot = inspect_database(connection)
            actual, _ = database_identity(config, connection, snapshot)
            if actual != identity or snapshot["revision"] != target:
                raise RuntimeError("迁移后的数据库身份和版本核验失败。")
            validate_business(connection, config, snapshot, manifest, record["database"], exact=False)
            # Persist the expected committed object set before PostgreSQL COMMIT.
            save_target_catalog(catalog(connection))
    finally:
        engine.dispose()


def verify_target(config, record):
    # The safety copy was verified before replacement. Check the actual
    # storage once, after all startup probes and before opening business access.
    _, manifest = exact_safety(config, record, verify_files=False)
    check_storage(config.storage_dir, manifest)
    target = record["target"]["upgrade"]["alembic"]
    same_structure = target == manifest["alembic"]
    original = record["database"]
    expected_catalog = original["catalog"] if same_structure else record["target_catalog"]
    engine = connect_engine(config)
    try:
        with engine.connect() as connection:
            snapshot, identity, _ = inspect_live(config, connection, expected_revision=target)
            if identity != manifest["database_identity"] or catalog(connection) != expected_catalog:
                raise RuntimeError("升级提交前数据库身份或对象核验失败。")
            validate_business(connection, config, snapshot, manifest, original, exact=same_structure)
    finally:
        engine.dispose()


def restore_upgrade_database(config, record, scratch):
    if record.get("phase") != "reverting":
        raise RuntimeError("跨结构恢复仅用于待回退的升级事务。")
    folder, manifest = exact_safety(config, record)
    dump, restore = tools(config)
    psql = client_executable("psql", str(dump.parent))
    engine = connect_engine(config)
    try:
        with engine.connect() as connection:
            snapshot = inspect_database(connection)
            _, identity, _ = inspect_live(config, connection, offline=True, expected_revision=snapshot["revision"])
            current = catalog(connection)
            allowed = {record["database"]["catalog"], record.get("target_catalog")}
            if identity != manifest["database_identity"]:
                raise RuntimeError("专用库身份与本次安全备份不匹配。")
            exact_catalog = current in allowed
            if not exact_catalog and snapshot["revision"] != manifest["alembic"]:
                raise RuntimeError("专用库出现未登记的结构或归属，保留安全备份，等待人工核对。")
        archive = folder / "database.dump"
        if schema_digest(config, restore, archive) != manifest["schema_sha256"]:
            raise RuntimeError("安全备份中原对象定义核验失败。")
        with TemporaryDirectory(dir=scratch, prefix="sql-") as directory:
            root = Path(directory)
            if not exact_catalog:
                # An interrupted retry may already have replayed the source
                # schema. PostgreSQL can deparse equivalent CHECK casts differently.
                schema = root / "before-rollback.dump"
                invoke(config, dump, ["--schema-only", "--format=custom", "--file", str(schema)], connected=True)
                if schema_digest(config, restore, schema) != manifest["schema_sha256"]:
                    raise RuntimeError("专用库出现未登记的原版本对象，禁止自动回退。")
            sql = root / "restore.sql"
            invoke(config, restore, ["--no-owner", "--file", str(sql), str(archive)])
            reset = root / "reset.sql"
            reset.write_text(
                "SELECT pg_advisory_xact_lock(719240137);\n"
                "DROP SCHEMA public CASCADE;\n"
                "CREATE SCHEMA public AUTHORIZATION pg_database_owner;\n"
                "GRANT USAGE ON SCHEMA public TO PUBLIC;\n"
                "COMMENT ON SCHEMA public IS 'standard public schema';\n", encoding="utf-8")
            invoke(config, psql, ["--no-psqlrc", "--single-transaction", "--set", "ON_ERROR_STOP=1",
                                  "--file", str(reset), "--file", str(sql),
                                  "--command", "DELETE FROM public.auth_sessions"], connected=True)
            current_schema = root / "schema.dump"
            invoke(config, dump, ["--schema-only", "--format=custom", "--file", str(current_schema)], connected=True)
            if schema_digest(config, restore, current_schema) != manifest["schema_sha256"]:
                raise RuntimeError("回退后的 PostgreSQL 对象定义与原安全备份不一致。")
    finally:
        engine.dispose()


def verify_original(config, record):
    _, manifest = exact_safety(config, record)
    check_storage(config.storage_dir, manifest)
    engine = connect_engine(config)
    try:
        with engine.connect() as connection:
            snapshot, identity, _ = inspect_live(config, connection, expected_revision=manifest["alembic"], offline=True)
            if identity != manifest["database_identity"]:
                raise RuntimeError("回退后的数据库身份异常。")
            validate_business(connection, config, snapshot, manifest, record["database"], exact=True)
    finally:
        engine.dispose()
