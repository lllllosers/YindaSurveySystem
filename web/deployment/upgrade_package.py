"""Validate an approved Windows x64 delivery before extracting anything executable."""
from hashlib import sha256
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
from zipfile import ZipFile

from branding import PRODUCT_EXE, PRODUCT_NAME
from deployment.backup_files import DIGEST, file_info, safe_path


LEGACY = "13f4a83de5aa29a0099733bd418b97276180f2a2"
LEGACY_MANIFEST = "24711c9a093db3b40ee7bfc2f1a5a384e435e0465cb92454f7ec162d4b916e66"
LEGACY_REVISION = "20261024_0214"
MANIFEST = "build-manifest.json"
BUILD_INFO = "_internal/assets/build-info.json"
WIN_SW_SHA = "05b82d46ad331cc16bdc00de5c6332c1ef818df8ceefcd49c726553209b3a0da"
SHA = re.compile(r"[0-9a-f]{40}")
REVISION = re.compile(r"[a-zA-Z0-9_]{1,32}")
DOCUMENTS = ("部署说明.md", "SERVER_CONSOLE_V1_WINDOWS_ACCEPTANCE.md",
             "SERVER_CONSOLE_V1_WINDOWS_ACCEPTANCE_RECORD.md", "SERVER_CONSOLE_UNIFICATION.md")
WRAPPER = "service/YindaWebService.exe"
BACKEND = "service/YindaWebServer"
COMPONENTS = (PRODUCT_EXE, "_internal", WRAPPER, "service/WinSW-LICENSE.txt", BACKEND, *DOCUMENTS, MANIFEST)
REQUIRED = {PRODUCT_EXE, WRAPPER, "service/WinSW-LICENSE.txt", BACKEND + "/YindaWebServer.exe",
            BACKEND + "/_internal/alembic.ini", BUILD_INFO, *DOCUMENTS}
EXECUTABLES = {PRODUCT_EXE, WRAPPER, BACKEND + "/YindaWebServer.exe"}
MAX_PACKAGE = 4 * 1024**3
MAX_MANIFEST = 16 * 1024**2
ALEMBIC_ROOT = BACKEND + "/_internal/alembic"
LEGACY_CACHE = re.compile(r"(__pycache__|versions/__pycache__)/([a-zA-Z0-9_]+)\.cpython-312(?:\.opt-[12])?\.pyc")


def path_parts(name):
    parts = name.split("/")
    if any(not part or part in {".", ".."} or part != part.rstrip(" .") or
           PureWindowsPath(part).is_reserved() or re.search(r'[\\:*?"<>|\x00-\x1f]', part) for part in parts):
        raise ValueError("升级包包含非法 Windows 路径。")
    return parts


def payload_name(name):
    parts = path_parts(name)
    if name in COMPONENTS and name not in {MANIFEST, BACKEND, "_internal"}:
        return
    if not (name.startswith("_internal/") or name.startswith(BACKEND + "/_internal/") or
            name == BACKEND + "/YindaWebServer.exe"):
        raise ValueError(f"升级包包含未获准替换的文件：{name}")
    for part in map(str.casefold, parts):
        if (part in {"storage", "backups", "logs", "node_modules", ".git", ".venv", "runtime.env",
                    "deployment.json", "deployment-state.json", "database-creation.json", "__pycache__"}
                or part.startswith(".env") or part.endswith((".db", ".sqlite", ".sqlite3", ".dump", ".key", ".pfx",
                                                                ".bat", ".cmd", ".ps1", ".vbs", ".lnk", ".reg", ".msi"))):
            raise ValueError(f"升级包包含运行数据、凭据或开发文件：{name}")
    if name.casefold().endswith(".pem") and not name.endswith("/certifi/cacert.pem"):
        raise ValueError(f"升级包含不允许的证书或凭据文件：{name}")


def read_manifest(raw, *, legacy=False):
    def unique_pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("升级清单包含重复字段。")
            result[key] = value
        return result

    manifest = json.loads(raw, object_pairs_hook=unique_pairs)
    if (not isinstance(manifest, dict) or manifest.get("product_name") != PRODUCT_NAME + " Web Center"
            or manifest.get("gui_executable") != PRODUCT_EXE or manifest.get("layout") != 2
            or manifest.get("winsw_sha256") != WIN_SW_SHA
            or not SHA.fullmatch(str(manifest.get("source_commit", ""))) or not isinstance(manifest.get("version"), str)):
        raise ValueError("交付清单的产品、构建身份或布局不兼容。")
    if legacy and manifest["source_commit"] == LEGACY:
        if sha256(raw).hexdigest() != LEGACY_MANIFEST:
            raise ValueError("已安装旧版清单与获准的试用原件不一致。")
        manifest["upgrade"] = {"protocol": 0, "alembic": LEGACY_REVISION}
    else:
        upgrade = manifest.get("upgrade")
        if (not isinstance(upgrade, dict) or upgrade.get("protocol") != 1
                or upgrade.get("platform") != "windows-x64"
                or not REVISION.fullmatch(str(upgrade.get("alembic", "")))
                or not isinstance(upgrade.get("sources"), dict)
                or type(upgrade.get("generation")) is not int or upgrade["generation"] < 1
                or any(not SHA.fullmatch(sha) or not REVISION.fullmatch(str(rev))
                       for sha, rev in upgrade["sources"].items())):
            raise ValueError("升级包缺少受支持的 Windows x64 升级合同。")
    files = manifest.get("files")
    if not isinstance(files, dict) or not REQUIRED <= files.keys() or files.get(WRAPPER) != WIN_SW_SHA:
        raise ValueError("交付清单缺少必需程序和资源。")
    if len({name.casefold() for name in files}) != len(files):
        raise ValueError("交付清单包含大小写冲突。")
    for name, digest in files.items():
        payload_name(name)
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            raise ValueError("交付清单包含无效 SHA-256。")
    return manifest


def require_space(path, size):
    if shutil.disk_usage(path).free < size + 128 * 1024**2:
        raise RuntimeError("升级所需可用空间不足。请为解包、程序快照与安全备份预留空间。")


def zip_contents(archive):
    entries, seen, folders = {}, set(), set()
    for item in archive.infolist():
        parts = path_parts(item.filename.removesuffix("/"))
        if parts[0] != "YindaWebCenter":
            raise ValueError("升级包根目录必须为 YindaWebCenter。")
        relative = "/".join(parts[1:])
        if (item.orig_filename != item.filename or relative.casefold() in seen
                or item.flag_bits & 1 or item.external_attr & 0x400
                or stat.S_IFMT(item.external_attr >> 16) not in {0, stat.S_IFREG, stat.S_IFDIR}
                or (stat.S_IFMT(item.external_attr >> 16) == stat.S_IFDIR and not item.is_dir())):
            raise ValueError("升级包含重复、加密、链接或异常条目。")
        seen.add(relative.casefold())
        if item.is_dir():
            folders.add(relative)
        else:
            if relative != MANIFEST:
                payload_name(relative)
            entries[relative] = item
    parents = {"/".join(name.split("/")[:index]) for name in entries for index in range(len(name.split("/")))}
    if folders - parents or set(entries) & parents:
        raise ValueError("升级包包含额外目录或文件、目录冲突。")
    # Check collisions even when the ZIP omits the directory entries.
    if len({name.casefold() for name in set(entries) | parents}) != len(set(entries) | parents):
        raise ValueError("升级包包含大小写冲突。")
    if len(entries) > 25000 or sum(item.file_size for item in entries.values()) > MAX_PACKAGE:
        raise ValueError("升级包解压规模超出 Windows 交付包限制。")
    if MANIFEST not in entries or entries[MANIFEST].file_size > MAX_MANIFEST:
        raise ValueError("升级包缺少有效交付清单。")
    return entries


def inspect_zip(path, expected_sha=None, *, destination=None):
    if expected_sha is not None and (not isinstance(expected_sha, str) or not DIGEST.fullmatch(expected_sha)):
        raise ValueError("升级包核验值格式错误。")
    if safe_path(path).st_size > MAX_PACKAGE:
        raise ValueError("升级 ZIP 超过支持的大小。")
    with path.open("rb") as stream:
        archive_sha = sha256_stream(stream)
        if expected_sha is not None and archive_sha != expected_sha:
            raise ValueError("升级包已变化，请重新选择并核验。")
        stream.seek(0)
        with ZipFile(stream) as archive:
            entries = zip_contents(archive)
            raw = archive.read(entries[MANIFEST])
            manifest = read_manifest(raw)
            if entries.keys() != manifest["files"].keys() | {MANIFEST}:
                raise ValueError("升级包实际文件与交付清单不符。")
            if entries[BUILD_INFO].file_size > 65536:
                raise ValueError("程序版本资源文件过大。")
            check_build_info(archive.read(entries[BUILD_INFO]), manifest)
            size = sum(item.file_size for item in entries.values())
            if destination:
                safe_path(destination)
                require_space(destination, size)
            for name, expected in manifest["files"].items():
                if name in EXECUTABLES:
                    with archive.open(entries[name]) as source:
                        check_x64(source)
                output_path = destination / name if destination else None
                with archive.open(entries[name]) as source:
                    if output_path:
                        output_path.parent.mkdir(parents=True, exist_ok=True)
                        with output_path.open("xb") as target:
                            digest = sha256_stream(source, target)
                            target.flush()
                            os.fsync(target.fileno())
                    else:
                        digest = sha256_stream(source)
                    if digest != expected:
                        raise ValueError(f"升级包文件 SHA-256 不符：{name}")
            if destination:
                (destination / MANIFEST).write_bytes(raw)
    return manifest, sha256(raw).hexdigest(), size, archive_sha


def check_x64(source):
    header = source.read(64)
    offset = int.from_bytes(header[60:64], "little")
    if len(header) != 64 or header[:2] != b"MZ" or not 64 <= offset <= 65536:
        raise ValueError("交付程序缺少 Windows PE 文件头。")
    source.seek(offset)
    if source.read(6) != b"PE\0\0\x64\x86":
        raise ValueError("交付程序不属于 Windows x64 架构。")


def check_build_info(raw, manifest):
    info = json.loads(raw)
    if not isinstance(info, dict) or any(info.get(name) != manifest.get(name) for name in ("version", "source_commit", "built_at")):
        raise ValueError("控制台实际构建身份与交付清单不一致。")


def sha256_stream(source, target=None):
    digest = sha256()
    while block := source.read(1024 * 1024):
        digest.update(block)
        if target is not None:
            target.write(block)
    return digest.hexdigest()


def installed_manifest(root, *, legacy=False):
    path = root / MANIFEST
    if safe_path(path).st_size > MAX_MANIFEST:
        raise ValueError("程序交付清单过大。")
    raw = path.read_bytes()
    return read_manifest(raw, legacy=legacy), sha256(raw).hexdigest()


def program_identity(root, *, legacy=False):
    from deployment.backup_files import inventory
    manifest, digest = installed_manifest(root, legacy=legacy)
    for prefix in ("_internal", BACKEND):
        _, files = inventory(root / prefix)
        actual = {prefix + "/" + name.removeprefix("storage/") for name in files}
        expected_files = {name for name in manifest["files"] if name.startswith(prefix + "/")}
        if manifest["upgrade"]["protocol"] == 0:
            # The old Windows executable can write Python's import cache.
            for name in actual - expected_files:
                match = LEGACY_CACHE.fullmatch(name.removeprefix(ALEMBIC_ROOT + "/"))
                if match:
                    source = ALEMBIC_ROOT + "/" + match[1].removesuffix("__pycache__") + match[2] + ".py"
                    if source in expected_files:
                        actual.remove(name)
        if actual != expected_files:
            raise RuntimeError(f"安装资源存在未登记、丢失或异常文件：{prefix}")
    for name, expected in manifest["files"].items():
        if file_info(root / name)["sha256"] != expected:
            raise RuntimeError(f"安装程序文件与原交付清单不符：{name}")
        if name in EXECUTABLES:
            with (root / name).open("rb") as stream:
                check_x64(stream)
    check_build_info((root / BUILD_INFO).read_bytes(), manifest)
    identity = {key: manifest[key] for key in ("version", "source_commit", "upgrade")}
    return identity | {"manifest_sha256": digest}


def verify_worker(work, target):
    from deployment.backup_files import inventory
    descriptor = work / "worker-manifest.json"
    if safe_path(descriptor).st_size > MAX_MANIFEST:
        raise RuntimeError("独立执行程序的目标清单过大。")
    raw = descriptor.read_bytes()
    if sha256(raw).hexdigest() != target["manifest_sha256"]:
        raise RuntimeError("独立执行程序的目标清单已变化。")
    manifest = read_manifest(raw)
    expected = {name.removeprefix(BACKEND + "/"): value
                for name, value in manifest["files"].items() if name.startswith(BACKEND + "/")}
    _, files = inventory(work / "worker")
    if {name.removeprefix("storage/") for name in files} != expected.keys():
        raise RuntimeError("独立执行程序的文件清单不匹配。")
    if any(file_info(work / "worker" / name)["sha256"] != value for name, value in expected.items()):
        raise RuntimeError("独立执行程序文件核验失败。")


def assert_upgrade(source, target):
    if (target["upgrade"]["sources"].get(source["source_commit"]) != source["upgrade"]["alembic"]
            or source["source_commit"] == target["source_commit"]
            or source["upgrade"].get("generation", 0) >= target["upgrade"]["generation"]):
        raise ValueError("此安装构建及数据库结构不在目标允许的升级来源中。")
