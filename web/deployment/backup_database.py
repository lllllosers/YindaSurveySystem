"""PostgreSQL backup and same-installation transactional recovery."""
from datetime import datetime
import hashlib
from itertools import groupby
import json
import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

from alembic.script import ScriptDirectory
from sqlalchemy import text

from deployment.backup_files import (FORMAT, backup_path, copy_storage, create_target, file_info, inventory,
                                     safe_path, storage_relative, verify)
from deployment.config import atomic_write
from deployment.database import check_adoption, connect_engine, inspect_database, migration_config
from deployment.postgres import client_executable, dump_executable
from deployment.service import run


def tools(config):
    dump = dump_executable(config.pg_bin)
    return dump, client_executable("pg_restore", str(dump.parent))


def invoke(config, executable, args, *, connected=False):
    environment = {key: value for key, value in os.environ.items() if not key.upper().startswith("PG")}
    environment.update(PGPASSWORD=config.db_password, PGCONNECT_TIMEOUT="5",
                       PGOPTIONS="-c lock_timeout=10000", LC_ALL="C")
    connection = (["--host", config.db_host, "--port", str(config.db_port), "--username", config.db_user,
                   "--dbname", config.db_name, "--no-password"] if connected else [])
    result = run([executable, *connection, *args], env=environment, timeout=3600, encoding="utf-8")
    if result.returncode:
        raise RuntimeError(f"{Path(executable).stem} 执行失败（退出码 {result.returncode}）。请核对工具、数据库权限与连接。")
    return result.stdout


def database_identity(config, connection, snapshot):
    identity = connection.execute(text("""
        SELECT d.oid, pg_get_userbyid(datdba), current_user, pg_database_size(d.oid),
               pg_encoding_to_char(encoding), datcollate, datctype, rolsuper
        FROM pg_database d JOIN pg_roles ON rolname=current_user WHERE datname=current_database()
    """)).one()
    oid, owner, role, size, encoding, collation, ctype, superuser = identity
    if owner != role or role != config.db_user or superuser:
        raise RuntimeError("完整备份与恢复需要专用数据库的普通所有者账号。")
    unexpected = connection.scalar(text("""
        SELECT EXISTS (SELECT FROM pg_namespace WHERE nspname NOT IN ('public','information_schema')
                       AND nspname !~ '^pg_')
            OR EXISTS (SELECT FROM pg_extension WHERE extname <> 'plpgsql')
            OR EXISTS (SELECT FROM pg_event_trigger)
            OR EXISTS (SELECT FROM pg_publication)
            OR EXISTS (SELECT FROM pg_stat_subscription)
            OR EXISTS (SELECT FROM pg_largeobject_metadata)
            OR EXISTS (SELECT FROM pg_foreign_server)
            OR EXISTS (SELECT FROM pg_proc p JOIN pg_namespace n ON p.pronamespace=n.oid
                       WHERE n.nspname='public' AND pg_get_userbyid(p.proowner) <> current_user)
            OR EXISTS (SELECT FROM pg_class c JOIN pg_namespace n ON c.relnamespace=n.oid
                       WHERE n.nspname='public' AND
                       (c.relkind NOT IN ('r','S','i') OR pg_get_userbyid(c.relowner) <> current_user))
    """))
    if unexpected:
        raise RuntimeError("专用数据库存在额外模式、发布、扩展或非本账号对象，请由维护人员核对。")
    return ({"host": config.db_host, "port": config.db_port, "name": config.db_name, "oid": oid,
             "owner": owner, "encoding": encoding, "collation": collation, "ctype": ctype,
             "major": snapshot["version"] // 10000}, size)


def inspect_live(config, connection, *, missing_storage=False, offline=False, expected_revision=None):
    snapshot = inspect_database(connection)
    check_adoption(config, "continue", snapshot, allow_missing_storage=missing_storage)
    if (snapshot["revision"] != (expected_revision or ScriptDirectory.from_config(migration_config()).get_current_head())
            or json.loads(config.state_file.read_text(encoding="utf-8")).get("phase") != "ready"):
        raise RuntimeError("当前数据库结构或安装阶段不支持本次完整备份或恢复。")
    if offline and connection.scalar(text("""
        SELECT EXISTS (SELECT FROM pg_stat_activity
            WHERE datname=current_database() AND pid<>pg_backend_pid() AND backend_type='client backend')
    """)):
        raise RuntimeError("专用库仍有其他连接，请关闭写入程序及维护连接后重试。")
    identity, size = database_identity(config, connection, snapshot)
    return snapshot, identity, size


def business_snapshot(connection, tables, files, storage):
    quote = connection.dialect.identifier_preparer.quote_identifier
    counts = {name: connection.scalar(text(f"SELECT count(*) FROM public.{quote(name)}"))
              for name in sorted(tables) if name != "auth_sessions"}
    historical_media = """
        UNION SELECT item->>'media_uid', item->>'current_submission_uid', item->>'package_path',
                     (item->>'file_size')::bigint, item->>'file_sha256', NULL::text
        FROM public.formal_versions, json_array_elements(snapshot_json->'media') AS item
    """ if "formal_versions" in tables else ""
    media_references = f"""
        SELECT media_uid::text, current_submission_uid::text, package_path::text, file_size, file_sha256::text,
               NULL::text AS storage_path
        FROM public.central_survey_media
        UNION SELECT item->>'media_uid', item->>'current_submission_uid', item->>'package_path',
                     (item->>'file_size')::bigint, item->>'file_sha256', item->>'storage_relative_path'
        FROM public.online_survey_entries, json_array_elements(media_json) AS item
        {historical_media}
    """
    references = connection.execute(text(f"""
        SELECT stored_relative_path, file_sha256 FROM public.survey_tasks
        UNION SELECT stored_relative_path, file_sha256 FROM public.result_submissions
        UNION SELECT coalesce(CASE WHEN package_path LIKE 'online:%' THEN substring(package_path FROM 8) END,
                              storage_path), file_sha256
              FROM ({media_references}) AS media
              WHERE package_path LIKE 'online:%' OR package_path IS NULL OR storage_path IS NOT NULL
    """))
    seen = set()
    for name, digest in references:
        if not storage_relative(name) or name not in files or files[name]["sha256"] != digest:
            raise RuntimeError("数据库中的任务包、成果包或独立影像与 storage 不一致，请核对文件及存储检查记录。")
        seen.add(name)
    if "formal_versions" in tables:
        reports = connection.execute(text("""
            SELECT project_uid, item FROM public.projects, json_array_elements(reports_json) AS item
            UNION ALL
            SELECT project_uid, item FROM public.projects, json_array_elements(archive_json->'reports') AS item
        """))
        for project_uid, item in reports:
            name = f"storage/project_reports/{project_uid}/{item['uid']}{Path(item['filename']).suffix.lower()}"
            if (not storage_relative(name) or name not in files or files[name]["sha256"] != item["sha256"]
                    or files[name]["size"] != item["size"]):
                raise RuntimeError("项目报告或结项归档引用与存储文件不一致。")
            seen.add(name)
    packaged = connection.execute(text(f"""
        SELECT DISTINCT r.stored_relative_path, m.package_path, m.file_size, m.file_sha256, m.media_uid
        FROM ({media_references}) m
        LEFT JOIN public.result_submissions r ON r.submission_uid=m.current_submission_uid
        WHERE m.package_path NOT LIKE 'online:%' AND m.storage_path IS NULL
        ORDER BY r.stored_relative_path
    """))
    media_count = 0
    for name, items in groupby(packaged, key=lambda item: item[0]):
        if name not in seen:
            raise RuntimeError("正式影像的成果包引用缺失。")
        archive_path = storage.parent / name
        safe_path(archive_path)
        try:
            with ZipFile(archive_path) as archive:
                for _, member, expected_size, digest, _ in items:
                    with archive.open(member) as stream:
                        if (archive.getinfo(member).file_size != expected_size
                                or hashlib.file_digest(stream, "sha256").hexdigest() != digest):
                            raise RuntimeError("成果包中的影像与数据库记录不一致。")
                    media_count += 1
        except (BadZipFile, KeyError) as exc:
            raise RuntimeError("成果包中的影像条目丢失或无法读取。") from exc
    return {"table_counts": counts, "referenced_files": len(seen), "packaged_media": media_count}


def schema_digest(config, restore, archive):
    schema = invoke(config, restore, ["--schema-only", "--no-owner", "--file", "-", str(archive)])
    schema = re.sub(r"(?m)^\\(?:un)?restrict [A-Za-z0-9]+\n", "", schema)
    schema = schema.partition("\n--\n-- PostgreSQL database dump complete\n--")[0]
    # PG17 may deparse a restored CHECK literal array with each varchar-to-text
    # cast on the element instead of one binary-compatible cast on the array.
    literal = r"'(?:[^']|'')*'::character varying"
    array = re.compile(r"\(\(ARRAY\[(" + literal + r"(?:, " + literal + r")*)\]\)::text\[\]\)")
    schema = "\n".join(array.sub(lambda match: "(ARRAY[" + ", ".join(
        f"({item.group()})::text" for item in re.finditer(literal, match[1])) + "])", line)
        if " CHECK (" in line else line for line in schema.splitlines())
    # Object OIDs change after a clean restore. Compare the definitions by TOC
    # identity so the order of equivalent independent objects does not matter.
    sections = re.split(r"(?m)^--\n-- Name: ([^\n]+)\n--\n", schema)
    preamble = "\n".join(line for line in sections[0].splitlines() if line.strip() and not line.startswith("--"))
    definitions = sorted((name, sql.strip()) for name, sql in zip(sections[1::2], sections[2::2]))
    return hashlib.sha256(json.dumps([preamble, definitions], ensure_ascii=False).encode("utf-8")).hexdigest()


def build_identity(config):
    path = config.install_root / "build-manifest.json"
    if path.is_file():
        safe_path(path)
        build = json.loads(path.read_text(encoding="utf-8"))
        return {key: build[key] for key in ("version", "source_commit")}
    from branding import product_version
    return {"version": product_version(), "source_commit": None}


def backup_preflight(config, *, restore=False):
    tools(config)
    for path in (config.config_file, config.state_file, config.data_root / "backups"):
        safe_path(path)
    engine = connect_engine(config)
    try:
        with engine.connect() as connection:
            _, _, size = inspect_live(config, connection, missing_storage=restore)
        return size
    finally:
        engine.dispose()


def require_space(path, size):
    if shutil.disk_usage(path).free < size + 64 * 1024**2:
        raise RuntimeError("可用空间不足，请检查备份盘、数据盘和 PostgreSQL 数据盘。")


def create_full_backup(config, *, purpose="manual", expected_revision=None):
    dump, restore = tools(config)
    for path in (config.config_file, config.state_file, config.data_root / "backups"):
        safe_path(path)
    _, sizes = inventory(config.storage_dir)
    engine = connect_engine(config)
    try:
        with engine.connect() as connection:
            snapshot, identity, size = inspect_live(config, connection, offline=True, expected_revision=expected_revision)
        require_space(config.data_root / "backups", size + sum(sizes.values()))
        target = create_target(config)
        created_at = datetime.now().astimezone().isoformat()
        archive = target / "database.dump"
        invoke(config, dump, ["--format=custom", "--file", str(archive)], connected=True)
        with archive.open("r+b") as stream:
            os.fsync(stream.fileno())
        folders, files = copy_storage(config.storage_dir, target / "storage")
        files["database.dump"] = file_info(archive)
        schema = schema_digest(config, restore, archive)
        with engine.connect() as connection:
            final, final_identity, _ = inspect_live(config, connection, offline=True, expected_revision=expected_revision)
            if final != snapshot or final_identity != identity:
                raise RuntimeError("备份期间数据库身份或结构发生变化。")
            business = business_snapshot(connection, snapshot["tables"], files, target / "storage")
        manifest = {"format": FORMAT, "complete": True, "created_at": created_at,
                    "completed_at": datetime.now().astimezone().isoformat(),
                    "database": config.db_name, "database_identity": identity, "alembic": snapshot["revision"],
                    "installation_id": config.require_installation_id(), "build": build_identity(config),
                    "purpose": purpose, "files": files, "directories": folders, "schema_sha256": schema,
                    "business": business}
        atomic_write(target / "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2), durable=True)
        return target
    finally:
        engine.dispose()


def compatible(config, manifest, snapshot, identity):
    if manifest.get("installation_id") != config.require_installation_id():
        raise RuntimeError("备份属于其他安装，无法在此恢复。")
    if manifest.get("database_identity") != identity or manifest.get("database") != config.db_name:
        raise RuntimeError("备份数据库身份与当前专用库不匹配。")
    if manifest.get("alembic") != snapshot["revision"]:
        raise RuntimeError("备份数据库结构版本与当前版本不兼容。")


def database_operation(config, name, digest, action):
    folder = backup_path(config, name)
    manifest, actual_digest = verify(folder)
    if actual_digest != digest:
        raise RuntimeError("选定备份在确认后发生变化，请重新选择并核验。")
    dump, restore = tools(config)
    engine = connect_engine(config)
    try:
        with engine.connect() as connection:
            snapshot, identity, size = inspect_live(config, connection, missing_storage=True, offline=action != "check")
        compatible(config, manifest, snapshot, identity)
        archive = folder / "database.dump"
        with TemporaryDirectory(dir=config.config_file.parent, prefix=".db-schema-") as scratch:
            current = Path(scratch) / "schema.dump"
            invoke(config, dump, ["--schema-only", "--format=custom", "--file", str(current)], connected=True)
            if (schema_digest(config, restore, current) != manifest.get("schema_sha256")
                    or schema_digest(config, restore, archive) != manifest.get("schema_sha256")):
                raise RuntimeError("当前库与备份的对象定义有差异，无法安全地在原库恢复。")
        if action == "check":
            return size
        if action == "restore":
            invoke(config, restore, ["--clean", "--if-exists", "--single-transaction", "--no-owner",
                                    str(archive)], connected=True)
        with engine.begin() as connection:
            final, final_identity, _ = inspect_live(config, connection, missing_storage=True, offline=True)
            compatible(config, manifest, final, final_identity)
            storage = config.storage_dir if action == "validate" else folder / "storage"
            if business_snapshot(connection, final["tables"], manifest["files"], storage) != manifest.get("business"):
                raise RuntimeError("恢复后的业务记录数量或文件引用不匹配。")
            # Cookies from a prior point in time must not revive a revoked login.
            connection.execute(text("DELETE FROM public.auth_sessions"))
        return size
    finally:
        engine.dispose()
