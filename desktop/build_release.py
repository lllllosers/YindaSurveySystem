
"""Build a Desktop full package from an explicitly selected Git commit."""

from __future__ import annotations

import argparse
from datetime import datetime
from importlib.metadata import version
import os
from pathlib import Path
import platform
import re
import runpy
import shutil
import sqlite3
import struct
import subprocess
import sys

from release_artifacts import (
    ARTIFACT_KINDS, COMMIT_RE, EXE, INFO, TEMPLATE_NAMES, calculate_sha256, checked_path,
    checked_version, create_output, package_zip, scan_tree, verify_release_tree, write_release_manifest,
)


ROOT = Path(__file__).resolve().parent
REPO_ROOT = ROOT.parent
SPEC_PATH = ROOT / "YindaSurveySystem.spec"
TEMPLATES = REPO_ROOT / "templates" / "excel"
VENV_PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"


def load_version_info():
    source = runpy.run_path(str(ROOT / "src/version.py"))
    app_version = checked_version(source["APP_VERSION"])
    app_name = source["APP_NAME"]
    stage = source["APP_STAGE"]
    if source["APP_VERSION_LABEL"] != f"V{app_version}":
        raise RuntimeError("Version label does not match src/version.py.")
    if any(not value.strip() or "\n" in value or "\r" in value for value in (app_name, stage)):
        raise RuntimeError("Invalid application name or stage in src/version.py.")
    return {"version": app_version, "app_name": app_name, "stage": stage}


def git(*args):
    return subprocess.check_output(
        ["git", *args], cwd=REPO_ROOT, encoding="utf-8", stderr=subprocess.PIPE, timeout=30,
        env=dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never"),
    ).rstrip("\r\n")


def check_git_state(expected_commit, kind):
    if not COMMIT_RE.fullmatch(expected_commit):
        raise ValueError("--expected-commit requires the complete lowercase Git SHA.")
    if Path(git("rev-parse", "--show-toplevel")).resolve() != REPO_ROOT:
        raise RuntimeError("The builder must run from its own repository.")
    commit = git("rev-parse", "HEAD")
    if commit != expected_commit:
        raise RuntimeError(f"HEAD {commit} does not match approved commit {expected_commit}.")
    status_args = ("--no-optional-locks", "status", "--porcelain=v1", "--untracked-files=all")
    status = git(*status_args)
    ignored_settings = kind == "verification" and " M .vscode/settings.json" in status.splitlines()
    if ignored_settings:
        status = git(*status_args, "--", ".", ":(exclude,top).vscode/settings.json")
    if status:
        raise RuntimeError(f"{kind} build requires clean build inputs:\n{status}")
    return {
        "commit": commit,
        "branch": git("rev-parse", "--abbrev-ref", "HEAD"),
        "ignored_settings": ignored_settings,
    }


def check_build_environment():
    if (
        os.name != "nt" or struct.calcsize("P") != 8
        or platform.machine().lower() not in {"amd64", "x86_64"}
        or sys.version_info[:2] != (3, 12)
        or Path(sys.executable).resolve() != VENV_PYTHON.resolve()
    ):
        raise RuntimeError("Use Desktop's Windows x64 Python 3.12 virtual environment.")
    required = (
        SPEC_PATH, ROOT / "assets/app_icon.ico", ROOT / "src/main.py",
        REPO_ROOT / "shared/forms/engineering/registry.py",
        REPO_ROOT / "shared/export/original_form_renderer.py",
        REPO_ROOT / "run_tests.py",
    )
    if missing := [str(path) for path in required if not path.is_file()]:
        raise RuntimeError(f"Missing build inputs: {missing}")
    templates = scan_tree(TEMPLATES)
    if not TEMPLATE_NAMES <= templates.keys():
        raise RuntimeError("The 14 original Excel templates are required.")
    sqlite3.connect(":memory:").close()
    installed = version("pyinstaller")
    requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
    if not any(line.lower() == f"pyinstaller=={installed}".lower() for line in requirements):
        raise RuntimeError("PyInstaller must match the version pinned in desktop/requirements.txt.")
    return installed, templates


def check_formal_release_identity(app_version):
    tags = (f"v{app_version}", f"desktop-v{app_version}")
    if published := git("tag", "--list", *tags):
        raise RuntimeError(f"Formal tag already exists locally: {published}. Use verification output.")
    refs = {f"refs/tags/{tag}" for tag in tags}
    try:
        response = git("ls-remote", "--exit-code", "--refs", "--tags", "origin", *sorted(refs))
    except subprocess.CalledProcessError as error:
        # ls-remote --exit-code uses 2 only when the remote answered with no matching refs.
        if error.returncode == 2 and not error.output and not error.stderr:
            return
        raise RuntimeError("Unable to confirm formal release tags on origin.") from error
    except (OSError, subprocess.TimeoutExpired, UnicodeError) as error:
        raise RuntimeError("Unable to confirm formal release tags on origin.") from error
    published = set()
    for line in response.splitlines():
        oid, separator, ref = line.partition("\t")
        if not separator or not COMMIT_RE.fullmatch(oid) or ref not in refs:
            raise RuntimeError("Unrecognized formal release tag response from origin.")
        published.add(ref)
    if not published:
        raise RuntimeError("Unable to confirm formal release tags on origin.")
    raise RuntimeError(f"Formal tag already exists on origin: {', '.join(sorted(published))}. Use verification output.")


def check_build_authorization(kind, info, authorize_release, release_notes, reuse_tests):
    if kind not in ARTIFACT_KINDS:
        raise ValueError(f"Invalid build kind: {kind}")
    if kind != "release":
        if authorize_release or release_notes:
            raise ValueError("Release authorization and notes apply only to --kind release.")
        return None
    if not authorize_release or not release_notes or reuse_tests or info["stage"] != "正式版":
        raise RuntimeError("Release packaging requires explicit authorization, committed delivery notes, a final stage and fresh tests.")
    check_formal_release_identity(info["version"])
    notes = checked_path(release_notes)
    if (
        not notes.is_relative_to(REPO_ROOT) or notes.suffix.lower() != ".md"
        or not notes.is_file()
    ):
        raise ValueError("Release notes must be a committed Markdown file in this repository.")
    git("cat-file", "-e", f"HEAD:{notes.relative_to(REPO_ROOT).as_posix()}")
    content = notes.read_text(encoding="utf-8-sig")
    if not re.search(rf"\bV{re.escape(info['version'])}(?![\d.])", content):
        raise RuntimeError("Release notes must identify the selected version.")
    return content


def make_release_name(app_version, kind):
    app_version = checked_version(app_version)
    suffix = "" if kind == "release" else f"_{kind}"
    return f"YindaSurveySystem_V{app_version}_Windows_x64{suffix}"


def write_release_info(release_dir, info, source, installer, kind):
    content = (
        f"{info['app_name']}\n"
        f"Version=V{info['version']}\nStage={info['stage']}\nArtifactKind={kind}\n"
        f"Platform=Windows x64\nBuildTime={datetime.now().astimezone().isoformat(timespec='seconds')}\n"
        f"GitBranch={source['branch']}\nGitCommit={source['commit']}\n"
        f"PyInstaller={installer}\nPython={platform.python_version()}\n"
        f"UnstagedEditorSettingsExcluded={'yes' if source['ignored_settings'] else 'no'}\n"
        f"ExecutableSHA256={calculate_sha256(release_dir / EXE)}\n"
    )
    (release_dir / INFO).write_text(content, encoding="utf-8", newline="\n")


def build_release(*, expected_commit, output_dir, kind="verification", authorize_release=False,
                  release_notes=None, reuse_tests=False):
    source = check_git_state(expected_commit, kind)
    info = load_version_info()
    notes = check_build_authorization(kind, info, authorize_release, release_notes, reuse_tests)
    installer, templates = check_build_environment()
    output = create_output(output_dir)
    package_name = make_release_name(info["version"], kind)
    temp = output / "test-temp"
    if not reuse_tests:
        temp.mkdir()
        test_environment = dict(os.environ, TEMP=str(temp), TMP=str(temp),
                                PYTHONDONTWRITEBYTECODE="1", QT_QPA_PLATFORM="offscreen")
        for suite in ("desktop", "shared"):
            subprocess.run(
                [sys.executable, str(REPO_ROOT / "run_tests.py"), suite, "-p", "no:cacheprovider",
                 "--basetemp", str(temp / suite)],
                env=test_environment, cwd=REPO_ROOT, check=True,
            )
    environment = os.environ.copy()
    system_root = Path(environment.get("SYSTEMROOT", r"C:\Windows"))
    # Preserve the isolated toolchain PATH used by the legacy Windows builder.
    environment["PATH"] = os.pathsep.join(str(p) for p in (
        system_root / "System32", system_root, Path(sys.executable).parent, Path(sys.base_prefix),
    ))
    for key in ("PYTHONPATH", "PYTHONHOME", "QT_PLUGIN_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH"):
        environment.pop(key, None)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    subprocess.run(
        [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
         "--distpath", str(output / "dist"), "--workpath", str(output / "work"), str(SPEC_PATH)],
        cwd=ROOT, env=environment, check=True,
    )
    check_git_state(expected_commit, kind)
    if kind == "release":
        check_formal_release_identity(info["version"])
    dist = output / "dist" / "YindaSurveySystem"
    scan_tree(dist)
    package = output / package_name
    shutil.copytree(dist, package)
    shutil.copytree(TEMPLATES, package / "templates" / "excel")
    for name, path in templates.items():
        if calculate_sha256(path) != calculate_sha256(package / "templates" / "excel" / name):
            raise RuntimeError(f"Bundled Excel template differs from source: {name}")
    purpose = {
        "verification": "工程验证产物。用于隔离环境，不属于正式交付物。",
        "candidate": "候选产物。等待独立审查、验收及发布放行。",
        "release": "已授权生成的交付包。以负责人放行及正式发布记录为准。",
    }[kind]
    (package / "README.md").write_text(
        f"# {info['app_name']} V{info['version']}\n\n{purpose}\n\n"
        "首次使用请完整解压并运行 YindaSurveySystem.exe。请核对 ZIP 的 SHA-256。\n"
        "现有安装请使用明确支持其来源版本的升级包，保留 local_data 和历史备份。\n"
        + ("\n版本变更、支持的升级路径及验收说明见 RELEASE_NOTES.md。\n" if notes else ""),
        encoding="utf-8",
    )
    if notes:
        (package / "RELEASE_NOTES.md").write_text(notes, encoding="utf-8")
    write_release_info(package, info, source, installer, kind)
    write_release_manifest(package)
    verify_release_tree(package)
    zip_path = output / f"{package_name}.zip"
    package_zip(package, zip_path)
    print(f"[OK] {kind}, V{info['version']}, {source['commit']}")
    print(f"Full package: {package}\nZIP: {zip_path}")
    return package


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("--kind", choices=ARTIFACT_KINDS, default="verification")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--authorize-release", action="store_true")
    parser.add_argument("--release-notes", type=Path)
    parser.add_argument("--reuse-tests", action="store_true",
                        help="Non-release builds only, after testing the same commit separately.")
    parser.add_argument("--check", action="store_true", help="Check inputs without creating output.")
    args = parser.parse_args()
    if not args.check and args.output_dir is None:
        parser.error("--output-dir is required for a build")
    params = vars(args)
    check = params.pop("check")
    try:
        if check:
            source = check_git_state(args.expected_commit, args.kind)
            info = load_version_info()
            check_build_authorization(args.kind, info, args.authorize_release, args.release_notes, args.reuse_tests)
            installer, _ = check_build_environment()
            print(f"[OK] {args.kind}, V{info['version']}, {source['commit']}, PyInstaller {installer}")
        else:
            build_release(**params)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"[ERROR] {error}\n")


if __name__ == "__main__":
    main()
