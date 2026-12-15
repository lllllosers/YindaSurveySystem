"""Reproducible onedir delivery; each run owns a fresh build/output directory."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from zipfile import ZIP_DEFLATED, ZipFile

from branding import PRODUCT_NAME, PRODUCT_EXE, WEB_VERSION
from deployment.upgrade_package import REVISION, SHA, WIN_SW_SHA, inspect_zip

WEB = Path(__file__).resolve().parent
ROOT = WEB.parent
WINSW_SHA256 = WIN_SW_SHA


def clean_build_environment(*, collect_python_dlls: bool = False) -> dict[str, str]:
    """Keep unrelated Qt/ICU DLLs on the developer's PATH out of the bundle."""
    env = os.environ.copy()
    windows = Path(env.get("SystemRoot", r"C:\Windows"))
    base = Path(sys.base_prefix)
    search_dirs = [Path(sys.executable).parent, base]
    if collect_python_dlls:
        search_dirs.append(base / "Library" / "bin")
    search_dirs.extend((windows / "System32", windows, windows / "System32" / "Wbem"))
    env["PATH"] = os.pathsep.join(str(path) for path in search_dirs if path.is_dir())
    for name in ("PYTHONPATH", "QT_PLUGIN_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH"):
        env.pop(name, None)
    return env


def validate_package_files(files):
    for name in files:
        parts = set(Path(name.lower()).parts)
        if (parts & {".env", ".venv", ".runtime", ".git", "node_modules", "storage", "backups", "runtime.env",
                     "deployment.json", "deployment-state.json", "database-creation.json"}
                or any(part.startswith(".env.") or part.endswith(".dump") for part in parts)):
            raise RuntimeError(f"交付包包含运行数据或本机配置：{name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--winsw", type=Path, required=True, help="Official WinSW v2.12.0 x64 executable")
    parser.add_argument("--trial", action="store_true", help="Build a Windows x64 trial package")
    parser.add_argument("--smoke-only", action="store_true", help="Freeze and verify executables without writing a release ZIP")
    parser.add_argument("--rc", type=int, help="Candidate number for the current software version")
    parser.add_argument("--fresh-base", action="store_true", help="Build an installation baseline without incoming upgrade sources")
    parser.add_argument("--upgrade-generation", type=int, required=True)
    parser.add_argument("--upgrade-source", action="append", default=[], metavar="SHA=ALEMBIC")
    args = parser.parse_args()
    if sys.platform != "win32" or sys.maxsize <= 2**32:
        raise SystemExit("请在 Windows x64 构建。")
    with args.winsw.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != WINSW_SHA256:
            raise SystemExit("WinSW 构建输入校验失败。")
    license_file = args.winsw.parent / "LICENSE.txt"
    if not license_file.is_file():
        raise SystemExit("WinSW 构建输入目录缺少官方 LICENSE.txt。")
    if not (WEB / "frontend" / "dist" / "index.html").is_file():
        raise SystemExit("请先执行 npm ci && npm run build。")
    if args.rc is not None and args.rc < 1:
        parser.error("--rc must be a positive integer")
    built_at = datetime.now().astimezone()
    stamp = built_at.strftime("%Y%m%d-%H%M%S-%f")
    version_tag = f"v{WEB_VERSION}" + (f"-rc.{args.rc}" if args.rc is not None else "")
    stage = WEB / "build" / "formal-v1" / stamp
    output = WEB / "release" / "web-center-windows" / f"{version_tag}_{built_at:%Y%m%d}"
    if not args.smoke_only and output.exists():
        raise SystemExit(f"交付目录已存在：{output}。请保留已有产物，候选构建可使用新的 --rc 编号。")
    package = stage / "YindaWebCenter"
    package.mkdir(parents=True, exist_ok=False)
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    build = {"version": f"Web Center {version_tag}", "source_commit": commit, "built_at": built_at.isoformat()}
    gui_assets = stage / "gui-assets"
    shutil.copytree(WEB / "assets", gui_assets)
    (gui_assets / "build-info.json").write_text(json.dumps(build, ensure_ascii=False), encoding="utf-8")
    migration_assets = stage / "migration-assets"
    shutil.copytree(WEB / "backend" / "alembic", migration_assets, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    env = clean_build_environment()
    env["PYTHONPATH"] = os.pathsep.join(map(str, (WEB / "backend", WEB, ROOT)))
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.update(DB_PASSWORD="build-smoke-only-secret", APP_ENV="test", YINDA_CONFIG_FILE=str(stage / "nonexistent.env"))
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    sys.dont_write_bytecode = True
    migrations = Config()
    migrations.set_main_option("script_location", str(migration_assets))
    script = ScriptDirectory.from_config(migrations)
    target_revision = script.get_current_head()
    sources = {}
    if args.fresh_base and args.upgrade_source:
        raise SystemExit("全新安装基线不能同时指定来向升级来源。")
    for value in args.upgrade_source:
        source, _, revision = value.partition("=")
        if not SHA.fullmatch(source) or not REVISION.fullmatch(revision) or source == commit:
            raise SystemExit("升级来源必须提供不同构建的完整 SHA 和 Alembic 版本。")
        sources[source] = revision
    if args.upgrade_generation < 1 or (not sources and not args.fresh_base):
        raise SystemExit("须指定有效的升级代次及受支持来源。")
    for revision in sources.values():
        list(script.iterate_revisions(target_revision, revision))
    common = [sys.executable, "-m", "PyInstaller", "--onedir", "--noconfirm", "--noupx",
              "--paths", str(WEB), "--paths", str(WEB / "backend"), "--paths", str(ROOT),
              "--workpath", str(stage / "work"), "--specpath", str(stage), "--distpath", str(stage / "dist"),
              "--copy-metadata", "psutil"]
    server = common + ["--name", "YindaWebServer", "--console", "--exclude-module", "PySide6",
        "--icon", str(WEB / "assets/YindaWebCenter.ico"),
        "--exclude-module", "alembic.testing", "--exclude-module", "shared.tests", "--exclude-module", "pytest",
        "--collect-submodules", "app", "--collect-submodules", "shared", "--collect-submodules", "uvicorn",
        "--collect-submodules", "alembic",
        "--hidden-import", "sqlalchemy.dialects.postgresql.psycopg", "--collect-all", "psycopg_binary"]
    # Alembic paths match BACKEND_DIR in the frozen app module (_internal).
    form_contract = ROOT / "shared" / "forms" / "engineering_form_contract.json"
    form_contract_sha256 = hashlib.sha256(form_contract.read_bytes()).hexdigest()
    server += [
        "--add-data", f"{migration_assets}{os.pathsep}alembic",
        "--add-data", f"{gui_assets / 'build-info.json'}{os.pathsep}assets",
        "--add-data", f"{WEB / 'backend' / 'alembic.ini'}{os.pathsep}.",
        "--add-data", f"{WEB / 'frontend' / 'dist'}{os.pathsep}frontend",
        "--add-data", f"{ROOT / 'shared' / 'master_data' / 'official_master_contract.json'}{os.pathsep}shared/master_data",
        "--add-data", f"{form_contract}{os.pathsep}shared/forms",
        "--add-data", f"{ROOT / 'templates' / 'excel'}{os.pathsep}templates/excel", str(WEB / "server_entry.py")]
    freeze_env = clean_build_environment(collect_python_dlls=True) | {
        key: env[key] for key in ("PYTHONPATH", "PYTHONDONTWRITEBYTECODE", "DB_PASSWORD", "APP_ENV", "YINDA_CONFIG_FILE")
    }
    subprocess.run(server, cwd=WEB, env=freeze_env, check=True)
    console_name = PRODUCT_EXE.removesuffix(".exe")
    console = common + ["--name", console_name, "--windowed", "--exclude-module", "app",
                       "--icon", str(WEB / "assets/YindaWebCenter.ico"),
                       "--add-data", f"{gui_assets}{os.pathsep}assets",
                       str(WEB / "launcher.py")]
    subprocess.run(console, cwd=WEB, env=freeze_env, check=True)
    service = package / "service"
    service.mkdir()
    shutil.copytree(stage / "dist" / "YindaWebServer", service / "YindaWebServer")
    console_dist = stage / "dist" / console_name
    shutil.copy2(console_dist / PRODUCT_EXE, package / PRODUCT_EXE)
    shutil.copytree(console_dist / "_internal", package / "_internal")
    shutil.copy2(args.winsw, service / "YindaWebService.exe")
    shutil.copy2(license_file, service / "WinSW-LICENSE.txt")
    shutil.copy2(ROOT / "docs" / "web" / "SERVER_CONSOLE_V1.md", package / "部署说明.md")
    for name in ("SERVER_CONSOLE_V1_WINDOWS_ACCEPTANCE.md", "SERVER_CONSOLE_V1_WINDOWS_ACCEPTANCE_RECORD.md", "SERVER_CONSOLE_UNIFICATION.md"):
        shutil.copy2(ROOT / "docs" / "web" / name, package / name)
    manifest = {**build, "product_name": PRODUCT_NAME + " Web Center", "layout": 2,
                "gui_entry": "launcher.py", "gui_executable": PRODUCT_EXE, "operations_entry": "server_console_core.py", "winsw": "2.12.0", "winsw_sha256": WINSW_SHA256,
                "upgrade": {"protocol": 1, "platform": "windows-x64", "generation": args.upgrade_generation,
                            "alembic": target_revision, "sources": sources},
                "files": {}}
    if args.trial:
        manifest["channel"] = "trial"
    for path in sorted(package.rglob("*")):
        if path.is_file():
            with path.open("rb") as stream:
                manifest["files"][path.relative_to(package).as_posix()] = hashlib.file_digest(stream, "sha256").hexdigest()
    validate_package_files(manifest["files"])
    (package / "build-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    subprocess.run([str(service / "YindaWebServer" / "YindaWebServer.exe"), "--smoke-test",
                    "--expected-form-contract-sha256", form_contract_sha256], env=env, check=True, timeout=60)
    subprocess.run([str(package / PRODUCT_EXE), "--smoke-test", "--smoke-worker-exe",
                    str(service / "YindaWebServer" / "YindaWebServer.exe")], env=env, check=True, timeout=65)
    subprocess.run([str(service / "YindaWebServer" / "YindaWebServer.exe"), "--upgrade-smoke-test"],
                   env=env, check=True, timeout=60)
    if args.smoke_only:
        print(f"冻结验证目录：{package}")
        return
    archive = stage / f"YindaWebCenter-{version_tag}-windows-x64.zip"
    with ZipFile(archive, "x", ZIP_DEFLATED) as zipped:
        for path in package.rglob("*"):
            if path.is_file():
                zipped.write(path, Path(package.name) / path.relative_to(package))
    with archive.open("rb") as binary:
        digest = hashlib.file_digest(binary, "sha256").hexdigest()
    inspect_zip(archive, digest)
    notes = (ROOT / "docs/web/USER_TRIAL_GUIDE.md").read_text(encoding="utf-8")
    output.mkdir(parents=True, exist_ok=False)
    shutil.move(archive, output / archive.name)
    (output / (archive.name + ".sha256")).write_text(f"{digest}  {archive.name}\n", encoding="ascii")
    technical = f"构建源码 `{commit}`，构建时间 `{build['built_at']}`。"
    (output / "RELEASE-NOTES.md").write_text(f"# {build['version']}\n\n{notes}\n{technical}\n", encoding="utf-8")
    print(f"交付包：{output / archive.name}")


if __name__ == "__main__":
    main()
