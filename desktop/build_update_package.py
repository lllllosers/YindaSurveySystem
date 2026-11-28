
"""Build a full-payload Desktop update for one approved source and target pair."""

from __future__ import annotations

import argparse
from hashlib import sha256
import zipfile
from pathlib import Path
import shutil

from release_artifacts import (
    MANIFEST, PROGRAM_FILES, REQUIRED_PACKAGE_FILES, checked_path, checked_version, create_output,
    package_zip, read_original_manifest, verify_release_tree,
)


ROOT = Path(__file__).resolve().parent

BAT_UPDATER = r"""@echo off
setlocal EnableExtensions
echo Starting YindaSurveySystem V@SOURCE_VERSION@ to V@TARGET_VERSION@ update (@PACKAGE_KIND@).
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0update.ps1"
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo [FAILED] Program update was not completed.
) else (
    echo [SUCCESS] Program files updated. Review the version-specific startup and data checks.
)
pause
exit /b %EXIT_CODE%
"""


def build_update_package(source_release, *, from_version, to_version, output_dir):
    from_version = checked_version(from_version)
    to_version = checked_version(to_version)
    if tuple(map(int, from_version.split("."))) >= tuple(map(int, to_version.split("."))):
        raise ValueError("The approved target must be newer than the source version.")
    source_release = checked_path(source_release)
    original_manifest = read_original_manifest(source_release)
    identity = verify_release_tree(source_release, original_manifest=original_manifest)
    if identity["version"] != to_version:
        raise RuntimeError(f"Target V{to_version} does not match full package V{identity['version']}.")
    output_dir = checked_path(output_dir)
    if output_dir.is_relative_to(source_release):
        raise RuntimeError("Update output must be outside the full package.")
    output = create_output(output_dir)
    kind = identity["kind"]
    pair = f"V{from_version}_to_V{to_version}"
    suffix = "" if kind == "release" else f"_{kind}"
    name = f"YindaSurveySystem_{pair}_Update{suffix}"
    update_dir = output / name
    update_dir.mkdir()
    payload_dir = update_dir / "update_payload"
    shutil.copytree(source_release, payload_dir)
    if verify_release_tree(payload_dir, original_manifest=original_manifest) != identity:
        raise RuntimeError("Full package identity changed while copying the update payload.")

    template = (ROOT / "update_program.ps1").read_text(encoding="utf-8")
    replacements = {
        "@SOURCE_VERSION@": from_version,
        "@TARGET_VERSION@": to_version,
        "@PACKAGE_KIND@": kind,
        "@TARGET_COMMIT@": identity["commit"],
        "@TARGET_EXE_SHA256@": identity["exe_sha256"],
        "@MANIFEST_NAME@": MANIFEST,
        "@MANIFEST_SHA256@": sha256(original_manifest).hexdigest(),
        "@REQUIRED_FILES@": ", ".join(f"'{name}'" for name in sorted(REQUIRED_PACKAGE_FILES)),
        "@PROGRAM_ENTRIES@": ", ".join(f"'{name}'" for name in sorted(PROGRAM_FILES)),
    }
    bat = BAT_UPDATER
    for token, value in replacements.items():
        template = template.replace(token, value)
        bat = bat.replace(token, value)
    (update_dir / "update.ps1").write_text(template, encoding="utf-8-sig", newline="\r\n")
    (update_dir / f"升级到V{to_version}.bat").write_text(bat, encoding="ascii", newline="\r\n")
    (update_dir / "UPDATE_INFO.txt").write_text(
        f"PackageType=SafeFullPayloadUpdater\nArtifactKind={kind}\n"
        f"FromVersion=V{from_version}\nToVersion=V{to_version}\nGitCommit={identity['commit']}\n"
        f"ExecutableSHA256={identity['exe_sha256']}\nPreserve=local_data\n"
        f"PayloadHashManifest=update_payload/{MANIFEST}\n",
        encoding="utf-8",
    )
    purpose = {
        "verification": "工程验证产物，仅用于隔离安装目录。",
        "candidate": "候选产物，现场使用前须完成验收和负责人放行。",
        "release": "交付包，执行前核对正式发布记录及适用路径。",
    }[kind]
    (update_dir / "升级说明.txt").write_text(
        f"引大调查系统 V{from_version} → V{to_version} 说明\n\n"
        f"{purpose}\n\n"
        f"本包只接受 V{from_version}。退出软件、核对 ZIP 的 SHA-256，另存现有 local_data，"
        f"在安装目录外独立解压并运行“升级到V{to_version}.bat”。\n"
        f"替换前会把 local_data 复制并校验到 upgrade_backups\\{pair}_<时间和标识>\\local_data。"
        "升级期间请勿启动 Desktop。升级锁仅协调升级器，不能阻止旧版程序启动。\n"
        "程序替换失败时尝试恢复旧程序文件。升级器不删除或覆盖原 local_data 和历史备份。\n"
        "首次启动按目标版本交付说明执行并验证数据库、调查记录和影像。"
        "程序文件回滚不恢复已迁移的数据库。若需人工恢复，先另存当前数据，"
        "再按版本说明使用已核验的旧程序和升级前备份，避免覆盖新录入数据。\n",
        encoding="utf-8-sig",
    )
    zip_path = output / f"{name}.zip"
    checksum = package_zip(update_dir, zip_path)
    print(f"[OK] {pair} ({kind}), {identity['commit']}\nZIP: {zip_path}")
    return {"update_dir": update_dir, "zip_path": zip_path, "checksum_path": checksum}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-release", type=Path, required=True, help="Extracted full package with the original ZIP and SHA-256 sidecar beside it.")
    parser.add_argument("--from-version", required=True)
    parser.add_argument("--to-version", required=True)
    parser.add_argument("--output-dir", type=Path, required=True, help="New output directory.")
    args = parser.parse_args()
    try:
        build_update_package(**vars(args))
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile) as error:
        parser.exit(1, f"[ERROR] {error}\n")


if __name__ == "__main__":
    main()
