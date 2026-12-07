"""Local full-backup layout and integrity checks shared by both executables."""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
from uuid import uuid4

from deployment.config import atomic_write


FORMAT = 1
BACKUP_NAME = re.compile(r"\d{8}-\d{6}-\d{6}(?:-[0-9a-f]{8})?")
DIGEST = re.compile(r"[0-9a-f]{64}")
PENDING = "完整性待核验"
VERIFIED = "完整性核验通过"
DAMAGED = "备份损坏或缺失"
INCOMPLETE = "未完成备份"
LEGACY = "历史格式备份"


class UnsafeMaintenancePath(RuntimeError):
    """A path is outside the expected filesystem types or boundaries."""


def safe_path(path: Path, *, missing=False):
    if not path.is_absolute() or ".." in path.parts:
        raise UnsafeMaintenancePath("维护路径必须为绝对路径，不允许越过目录边界。")
    for item in (*reversed(path.parents), path):
        try:
            info = item.lstat()
        except FileNotFoundError:
            if missing:
                return None
            raise
        if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400
                or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode))
                or (item != path and not stat.S_ISDIR(info.st_mode))
                or (stat.S_ISREG(info.st_mode) and info.st_nlink != 1)):
            raise UnsafeMaintenancePath(f"维护路径包含链接、重解析点或异常文件：{item}")
    return info


def inventory(root):
    if not stat.S_ISDIR(safe_path(root).st_mode):
        raise UnsafeMaintenancePath(f"业务目录的类型异常：{root}")
    folders, files = [], {}
    def visit(directory):
        for item in sorted(directory.iterdir()):
            info = safe_path(item)
            relative = "storage/" + item.relative_to(root).as_posix()
            if stat.S_ISDIR(info.st_mode):
                folders.append(relative)
                visit(item)
            else:
                files[relative] = info.st_size
    visit(root)
    return folders, files


def file_info(path):
    info = safe_path(path)
    if not stat.S_ISREG(info.st_mode):
        raise RuntimeError(f"需要普通文件：{path}")
    with path.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    if path.lstat() != info:
        # Opening the file may update its access time.
        after = path.lstat()
        if (after.st_size, after.st_mtime_ns, after.st_ino) != (info.st_size, info.st_mtime_ns, info.st_ino):
            raise RuntimeError(f"核验期间文件已变化：{path}")
    return {"size": info.st_size, "sha256": digest}


def make_private(path, *, operator_read=False, service_read=False):
    path.mkdir()
    if os.name == "nt":
        from deployment.service import current_user_sid, protect_config_acl
        protect_config_acl(path, directory=True, service_access="FRFX" if service_read else None,
                           reader_sid=current_user_sid() if operator_read else None)


def backup_path(config, name):
    if not isinstance(name, str) or not BACKUP_NAME.fullmatch(name):
        raise ValueError("备份标识无效；请选择当前备份目录中的正式备份。")
    return config.data_root / "backups" / name


def copy_storage(source, target):
    folders, sizes = inventory(source)
    target.mkdir()
    for relative in folders:
        (target.parent / relative).mkdir()
    files = {}
    for relative in sizes:
        src = source.parent / relative
        dst = target.parent / relative
        source_info = file_info(src)
        shutil.copyfile(src, dst)
        with dst.open("r+b") as stream:
            os.fsync(stream.fileno())
        files[relative] = file_info(dst)
        if files[relative] != source_info:
            raise RuntimeError(f"复制核验失败：{relative}")
    if inventory(source) != (folders, sizes):
        raise RuntimeError("复制期间业务目录发生变化。")
    return folders, files


def create_target(config):
    root = config.data_root / "backups"
    safe_path(root)
    target = root / (datetime.now().strftime("%Y%m%d-%H%M%S-%f") + "-" + uuid4().hex[:8])
    make_private(target, operator_read=True)
    atomic_write(target / "manifest.json", json.dumps(
        {"format": FORMAT, "complete": False, "created_at": datetime.now().astimezone().isoformat(),
         "database": config.db_name, "installation_id": config.require_installation_id()}, ensure_ascii=False))
    return target


def read_manifest(folder):
    path = folder / "manifest.json"
    safe_path(path)
    raw = path.read_bytes()
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("备份清单格式错误。")
    return data, hashlib.sha256(raw).hexdigest()


def storage_relative(value):
    return (isinstance(value, str) and value.startswith("storage/")
            and all(part and part not in {".", ".."} and part == part.rstrip(" .")
                    and not any(c in part for c in '\\:*?"<>|\x00\r\n')
                    and not Path(part).is_reserved() for part in value.split("/")))


def validate_manifest(manifest):
    files = manifest.get("files")
    folders = manifest.get("directories")
    build = manifest.get("build")
    if (manifest.get("format") != FORMAT or manifest.get("complete") is not True
            or not all(isinstance(manifest.get(key), str) and manifest[key]
                       for key in ("created_at", "database", "alembic", "installation_id"))
            or not isinstance(build, dict) or not isinstance(build.get("version"), str)
            or not isinstance(manifest.get("database_identity"), dict)
            or not isinstance(files, dict) or "database.dump" not in files or not isinstance(folders, list)
            or any(not storage_relative(value) for value in folders)
            or any(value != "database.dump" and not storage_relative(value) for value in files)
            or len({value.casefold() for value in [*folders, *files]}) != len(folders) + len(files)
            or any(not isinstance(item, dict) or type(item.get("size")) is not int or item["size"] < 0
                   or not DIGEST.fullmatch(str(item.get("sha256", ""))) for item in files.values())
            or not files["database.dump"]["size"]):
        raise ValueError("备份清单缺失、格式不兼容或包含异常路径。")
    return files, folders


def check_storage(root, manifest, *, copied=None):
    files, folders = validate_manifest(manifest)
    expected = {name: info for name, info in files.items() if name != "database.dump"}
    actual_folders, sizes = inventory(root)
    if set(folders) != set(actual_folders) or sizes != {name: info["size"] for name, info in expected.items()}:
        raise RuntimeError("业务目录与备份文件清单不一致。")
    if copied is None:
        copied = {name: file_info(root.parent / name) for name in sizes}
    if copied != expected:
        raise RuntimeError("业务文件 SHA-256 核验失败。")


def verify(folder):
    manifest, digest = read_manifest(folder)
    if manifest.get("format") is None:
        raise RuntimeError("历史备份缺少原始校验清单。请保留原件，由维护人员在独立环境核对。")
    files, _ = validate_manifest(manifest)
    if file_info(folder / "database.dump") != files["database.dump"]:
        raise RuntimeError("数据库备份文件大小或 SHA-256 核验失败。")
    check_storage(folder / "storage", manifest)
    return manifest, digest


def verify_selected(config, name):
    folder = backup_path(config, name)
    try:
        manifest, digest = verify(folder)
    except (OSError, RuntimeError, ValueError) as exc:
        try:
            manifest, digest = read_manifest(folder)
            if manifest.get("format") == FORMAT and manifest.get("complete") is True:
                store_verification(folder, digest, False)
        except (OSError, RuntimeError, ValueError):
            pass
        if isinstance(exc, OSError):
            raise RuntimeError("备份文件或清单缺失，或无法读取。请检查备份目录和权限。") from None
        raise
    store_verification(folder, digest, True)
    return manifest, digest


def store_verification(folder, digest, ok):
    atomic_write(folder / "verification.json", json.dumps(
        {"manifest_sha256": digest, "ok": ok, "checked_at": datetime.now().astimezone().isoformat()}))


def history(config):
    root = config.data_root / "backups"
    if safe_path(root, missing=True) is None:
        return []
    rows = []
    for folder in sorted(root.iterdir(), reverse=True):
        if not folder.is_dir() and not BACKUP_NAME.fullmatch(folder.name):
            continue
        row = {"name": folder.name, "path": str(folder), "integrity": INCOMPLETE, "recoverable": False}
        try:
            safe_path(folder)
            if safe_path(folder / "manifest.json", missing=True) is None:
                # A previously completed backup with its manifest removed is damaged.
                if (folder / "database.dump").is_file() or not BACKUP_NAME.fullmatch(folder.name):
                    row["integrity"] = DAMAGED
            else:
                data, digest = read_manifest(folder)
                row.update({key: data[key] for key in ("created_at", "database", "alembic")
                            if isinstance(data.get(key), str)})
                if isinstance(data.get("build"), dict) and isinstance(data["build"].get("version"), str):
                    row["build"] = data["build"]
                if data.get("complete") is not False:
                    safe_path(folder / "database.dump")
                    if data.get("format") is None:
                        row["integrity"] = LEGACY
                    else:
                        files, _ = validate_manifest(data)
                        dump = safe_path(folder / "database.dump")
                        if (not stat.S_ISDIR(safe_path(folder / "storage").st_mode)
                                or dump.st_size != files["database.dump"]["size"]):
                            raise ValueError("备份文件缺失或大小变化。")
                        row.update(size=sum(item["size"] for item in files.values()), file_count=len(files) - 1, digest=digest,
                                   integrity=PENDING)
                        if safe_path(folder / "verification.json", missing=True) is not None:
                            checked = json.loads((folder / "verification.json").read_text(encoding="utf-8"))
                            if checked.get("manifest_sha256") == digest:
                                row["integrity"] = VERIFIED if checked.get("ok") is True else DAMAGED
                                row["checked_at"] = checked.get("checked_at")
                        row["recoverable"] = (row["integrity"] != DAMAGED and data.get("database") == config.db_name
                                              and data.get("installation_id") == config.installation_id)
        except (OSError, ValueError, RuntimeError, AttributeError):
            row["integrity"] = DAMAGED
        rows.append(row)
    return rows
