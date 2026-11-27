
"""Keep the historical 1.2.1 -> 1.2.2 pair and exercise a second pair."""

import os
from pathlib import Path
import shutil
import subprocess
import zipfile

import pytest


DESKTOP = Path(__file__).resolve().parents[2]
WINDOWS = pytest.mark.skipif(
    os.name != "nt" or not shutil.which("powershell.exe"), reason="Windows updater",
)
COMMIT = "a" * 40


@pytest.fixture
def tools(monkeypatch):
    monkeypatch.syspath_prepend(str(DESKTOP))
    import build_update_package
    return build_update_package


def full_package(tools, directory, version):
    (directory / "_internal").mkdir(parents=True)
    (directory / "templates/excel").mkdir(parents=True)
    exe = directory / "YindaSurveySystem.exe"
    exe.write_bytes(b"new-program")
    (directory / "_internal/sqlite3.dll").write_bytes(b"synthetic-sqlite")
    (directory / "_internal/new.bin").write_bytes(b"new-runtime")
    (directory / "templates/excel/template.xlsx").write_bytes(b"template")
    (directory / "README.md").write_text("verification", encoding="utf-8")
    (directory / "RELEASE_INFO.txt").write_text(
        f"Version=V{version}\nArtifactKind=verification\nGitCommit={COMMIT}\n"
        f"ExecutableSHA256={tools.calculate_sha256(exe)}\n",
        encoding="utf-8",
    )
    return directory


def package(tools, root, source="1.2.1", target="1.2.2"):
    full = full_package(tools, root / "full", target)
    return tools.build_update_package(
        full, from_version=source, to_version=target, output_dir=root / "output",
    )


def installation(root, version="1.2.1"):
    install = root / "现有安装"
    (install / "_internal").mkdir(parents=True)
    (install / "local_data").mkdir()
    (install / "upgrade_backups/历史备份").mkdir(parents=True)
    (install / "YindaSurveySystem.exe").write_bytes(b"old-program")
    (install / "_internal/old.bin").write_bytes(b"old-runtime")
    (install / "local_data/保留.txt").write_bytes(b"preserve-test-data")
    (install / "upgrade_backups/历史备份/保留.txt").write_bytes(b"old-backup")
    (install / "其他用户文件.txt").write_bytes(b"other-user-data")
    (install / "RELEASE_INFO.txt").write_text(f"Version=V{version}\n", encoding="utf-8")
    return install


def run_updater(root, package_dir, install, *, lock=None):
    assert package_dir.is_relative_to(root) and install.parent == root
    env = os.environ.copy()
    env["PSModulePath"] = str(Path(env["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/Modules")
    env.update(TEST_UPDATER=str(package_dir / "update.ps1"), TEST_INSTALL=str(install))
    command = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass"]
    if not lock:
        command += ["-File", env["TEST_UPDATER"], "-TargetDir", str(install)]
    else:
        path, share = lock
        env.update(TEST_LOCK=str(path), TEST_SHARE=share)
        command += ["-Command", (
            "$h=[IO.File]::Open($env:TEST_LOCK, 'Open', 'Read', $env:TEST_SHARE); "
            "try { & $env:TEST_UPDATER -TargetDir $env:TEST_INSTALL; exit $LASTEXITCODE } "
            "finally { $h.Dispose() }"
        )]
    return subprocess.run(command, env=env, capture_output=True, timeout=60,
                          encoding="utf-8", errors="replace")


@WINDOWS
@pytest.mark.parametrize("source,target", [("1.2.1", "1.2.2"), ("9.11.4", "10.2.0")])
def test_full_replacement_and_version_consistency(tools, tmp_path, source, target):
    result = package(tools, tmp_path, source, target)
    directory = result["update_dir"]
    pair = f"V{source}_to_V{target}"
    assert result["zip_path"].name == f"YindaSurveySystem_{pair}_Update_verification.zip"
    with zipfile.ZipFile(result["zip_path"]) as archive:
        assert archive.testzip() is None
        assert f"升级到V{target}.bat" in archive.namelist()
        info = archive.read("UPDATE_INFO.txt").decode().splitlines()
        assert f"FromVersion=V{source}" in info
        assert f"ToVersion=V{target}" in info
        assert f"GitCommit={COMMIT}" in info
    install = installation(tmp_path, source)
    run = run_updater(tmp_path, directory, install)
    assert run.returncode == 0, run.stdout + run.stderr
    assert (install / "YindaSurveySystem.exe").read_bytes() == b"new-program"
    assert not (install / "_internal/old.bin").exists()
    assert (install / "local_data/保留.txt").read_bytes() == b"preserve-test-data"
    assert (install / "upgrade_backups/历史备份/保留.txt").read_bytes() == b"old-backup"
    assert (install / "其他用户文件.txt").read_bytes() == b"other-user-data"
    [backup] = list((install / "upgrade_backups").glob(f"{pair}_*"))
    assert (backup / "local_data/保留.txt").read_bytes() == b"preserve-test-data"
    assert (backup / "UPDATE_COMPLETED.txt").is_file()


@WINDOWS
@pytest.mark.parametrize("failure", ["wrong-origin", "corrupt", "missing", "extra", "escape", "storage"])
def test_invalid_upgrade_is_rejected_before_backup(tools, tmp_path, failure):
    directory = package(tools, tmp_path)["update_dir"]
    payload = directory / "update_payload"
    install = installation(tmp_path, "1.2.0" if failure == "wrong-origin" else "1.2.1")
    if failure == "corrupt":
        (payload / "YindaSurveySystem.exe").write_bytes(b"tampered")
    elif failure == "missing":
        (payload / "_internal/new.bin").unlink()
    elif failure == "extra":
        (payload / "_internal/rogue.dll").write_bytes(b"not in manifest")
    elif failure == "escape":
        with (directory / tools.MANIFEST).open("a", encoding="utf-8") as stream:
            stream.write("0" * 64 + "\tupdate_payload/../escape\n")
    elif failure == "storage":
        (payload / "local_data").mkdir()
        (payload / "local_data/extra.txt").write_text("foreign", encoding="utf-8")
    run = run_updater(tmp_path, directory, install)
    assert run.returncode != 0, run.stdout + run.stderr
    assert (install / "YindaSurveySystem.exe").read_bytes() == b"old-program"
    assert (install / "local_data/保留.txt").read_bytes() == b"preserve-test-data"
    assert len(list((install / "upgrade_backups").iterdir())) == 1


@WINDOWS
@pytest.mark.parametrize("failure", ["backup", "replacement"])
def test_locked_file_prevents_upgrade_or_restores_old_program(tools, tmp_path, failure):
    directory = package(tools, tmp_path)["update_dir"]
    install = installation(tmp_path)
    lock = ((install / "local_data/保留.txt", "None") if failure == "backup"
            else (install / "YindaSurveySystem.exe", "Read"))
    run = run_updater(tmp_path, directory, install, lock=lock)
    assert run.returncode != 0, run.stdout + run.stderr
    if failure == "replacement":
        assert "program_rollback" in str(list((install / "upgrade_backups").rglob("program_rollback")))
        assert "正在回滚程序文件" in run.stdout
    assert (install / "_internal/old.bin").read_bytes() == b"old-runtime"
    assert (install / "YindaSurveySystem.exe").read_bytes() == b"old-program"
    assert (install / "local_data/保留.txt").read_bytes() == b"preserve-test-data"
    assert not list((install / "upgrade_backups").rglob("UPDATE_COMPLETED.txt"))


@pytest.mark.parametrize("source,target", [("1.2.1; echo bad", "1.2.2"), ("1.2.1", "01.2.2"), ("1.2.2", "1.2.2")])
def test_invalid_versions_rejected_without_creating_output(tools, tmp_path, source, target):
    with pytest.raises(ValueError):
        tools.build_update_package(tmp_path, from_version=source, to_version=target, output_dir=tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_full_package_identity_and_protection(tools, tmp_path):
    full = full_package(tools, tmp_path / "full", "1.2.2")
    output = tmp_path / "output"
    args = dict(from_version="1.2.1", to_version="1.2.2", output_dir=output)
    with pytest.raises(RuntimeError, match="does not match full package"):
        tools.build_update_package(full, **{**args, "to_version": "1.2.3"})
    (full / "local_data").mkdir()
    with pytest.raises(RuntimeError, match="runtime data"):
        tools.build_update_package(full, **args)
    (full / "local_data").rmdir()
    (full / "YindaSurveySystem.exe").write_bytes(b"wrong")
    with pytest.raises(RuntimeError, match="SHA-256"):
        tools.build_update_package(full, **args)
    assert not output.exists()


def test_historical_ui_patch_has_no_new_database_migration():
    bootstrap = (DESKTOP / "src/services/application_bootstrap.py").read_text(encoding="utf-8")
    assert "pre_v1_2_0_upgrade" in bootstrap
    assert "pre_v1_2_1_upgrade" in bootstrap
    assert "pre_v1_2_2_upgrade" not in bootstrap
