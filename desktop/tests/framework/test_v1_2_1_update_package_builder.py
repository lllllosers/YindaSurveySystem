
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


# Shadow the filesystem commands in this test host only. The production script
# still performs real copies, hashes, moves and rollback on isolated directories.
FILESYSTEM_FAULTS = r"""
function Copy-Item {
    param($LiteralPath, $Destination, [switch]$Recurse, [switch]$Force)
    Microsoft.PowerShell.Management\Copy-Item @PSBoundParameters
    if ($LiteralPath -like '*\update_payload\_internal' -and
        $env:TEST_FAULT -in @('partial-copy', 'rollback-failure')) {
        if (Test-Path -LiteralPath (Join-Path $Destination 'new.bin')) {
            Write-Host '[fixture] new runtime copied before failure'
        }
        throw '[fixture] interrupted program copy'
    }
    if ($LiteralPath -like '*\update_payload\YindaSurveySystem.exe' -and
        $env:TEST_FAULT -eq 'post-copy-hash') {
        [IO.File]::WriteAllText($Destination, 'corrupt after program copy')
        Write-Host '[fixture] corrupted copied executable'
    }
    if ($LiteralPath -eq (Join-Path $env:TEST_INSTALL 'local_data')) {
        if ($env:TEST_FAULT -eq 'source-set-change') {
            [IO.File]::WriteAllText((Join-Path $LiteralPath 'late.txt'), 'late write')
        }
        elseif ($env:TEST_FAULT -eq 'matching-source-backup-change') {
            $file = Get-ChildItem -LiteralPath $LiteralPath -File | Select-Object -First 1
            [IO.File]::WriteAllText($file.FullName, 'concurrent write')
            [IO.File]::WriteAllText((Join-Path $Destination $file.Name), 'concurrent write')
        }
        elseif ($env:TEST_FAULT -eq 'backup-content-change') {
            $file = Get-ChildItem -LiteralPath $Destination -File | Select-Object -First 1
            [IO.File]::WriteAllText($file.FullName, 'bad backup')
        }
    }
}
function Move-Item {
    param($LiteralPath, $Destination)
    if ($env:TEST_FAULT -eq 'rollback-failure' -and
        $LiteralPath -like '*\program_rollback\YindaSurveySystem.exe') {
        throw '[fixture] blocked restoration of the old executable'
    }
    Microsoft.PowerShell.Management\Move-Item @PSBoundParameters
}
if ($env:TEST_FAULT -eq 'install-after-lock') {
    $updaterLines = [IO.File]::ReadAllLines($env:TEST_UPDATER)
    $afterLock = [Array]::FindIndex($updaterLines, [Predicate[string]]{
        param($line)
        $line.TrimStart().StartsWith('if ((Get-InstallIdentity $TargetDir) -cne $installIdentity)')
    })
    if ($afterLock -lt 0) { throw 'Missing lock recheck in test target' }
    $null = Set-PSBreakpoint -Script $env:TEST_UPDATER -Line ($afterLock + 1) -Action {
        $info = Join-Path $env:TEST_INSTALL 'RELEASE_INFO.txt'
        [IO.File]::AppendAllText($info, "SyntheticIdentityChange=after-lock")
        Write-Host '[fixture] installation identity changed after the lock'
    }
}
& $env:TEST_UPDATER -TargetDir $env:TEST_INSTALL
exit $LASTEXITCODE
"""



@pytest.fixture
def tools(monkeypatch):
    monkeypatch.syspath_prepend(str(DESKTOP))
    import build_update_package
    return build_update_package


def full_package(directory, version):
    from release_artifacts import (
        REQUIRED_PACKAGE_FILES, calculate_sha256, package_zip, write_release_manifest,
    )

    for relative in REQUIRED_PACKAGE_FILES:
        path = directory / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"synthetic-resource")
    exe = directory / "YindaSurveySystem.exe"
    exe.write_bytes(b"new-program")
    (directory / "_internal/new.bin").write_bytes(b"new-runtime")
    (directory / "RELEASE_INFO.txt").write_text(
        f"Version=V{version}\nArtifactKind=verification\nGitCommit={COMMIT}\n"
        f"ExecutableSHA256={calculate_sha256(exe)}\n",
        encoding="utf-8",
    )
    write_release_manifest(directory)
    package_zip(directory, directory.with_suffix(".zip"))
    return directory


def package(tools, root, source="1.2.1", target="1.2.2"):
    full = full_package(root / "full", target)
    return tools.build_update_package(
        full, from_version=source, to_version=target, output_dir=root / "output",
    )


def installation(root, version="1.2.1"):
    install = root / "现有安装"
    (install / "_internal").mkdir(parents=True)
    (install / "local_data/empty").mkdir(parents=True)
    (install / "templates/excel").mkdir(parents=True)
    (install / "templates/excel/template.xlsx").write_bytes(b"old-template")
    (install / "README.md").write_bytes(b"old-guide")
    (install / "upgrade_backups/历史备份").mkdir(parents=True)
    (install / "YindaSurveySystem.exe").write_bytes(b"old-program")
    (install / "_internal/old.bin").write_bytes(b"old-runtime")
    (install / "local_data/保留.txt").write_bytes(b"preserve-test-data")
    (install / "upgrade_backups/历史备份/保留.txt").write_bytes(b"old-backup")
    (install / "其他用户文件.txt").write_bytes(b"other-user-data")
    (install / "RELEASE_INFO.txt").write_text(f"Version=V{version}\n", encoding="utf-8")
    return install


def run_updater(root, package_dir, install, *, lock=None, fault=None):
    assert package_dir.is_relative_to(root) and install.parent == root
    env = os.environ.copy()
    env["PSModulePath"] = str(Path(env["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/Modules")
    env.update(TEST_UPDATER=str(package_dir / "update.ps1"), TEST_INSTALL=str(install))
    command = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass"]
    if fault:
        assert lock is None
        env["TEST_FAULT"] = fault
        command += ["-Command", FILESYSTEM_FAULTS]
    elif not lock:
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
        with (payload / tools.MANIFEST).open("a", encoding="utf-8") as stream:
            stream.write("0" * 64 + "\t../escape\n")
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
    full = full_package(tmp_path / "full", "1.2.2")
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


@pytest.mark.parametrize("resource", [
    "templates/excel/form_2_14_V1.xlsx",
    "_internal/sqlite3.dll",
    "_internal/PySide6/plugins/platforms/qwindows.dll",
    "_internal/assets/app_icon.ico",
])
def test_missing_required_full_resource_blocks_update(tools, tmp_path, resource):
    full = full_package(tmp_path / "full", "1.2.2")
    (full / resource).unlink()
    with pytest.raises(RuntimeError, match="missing required resources"):
        tools.build_update_package(full, from_version="1.2.1", to_version="1.2.2",
                                   output_dir=tmp_path / "out")
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("mutation", [
    "non-exe-damaged", "extra-file", "rehashed-extraction", "original-zip-damaged", "missing-sidecar",
])
def test_only_an_unchanged_extraction_of_original_full_zip_can_build_update(tools, tmp_path, mutation):
    from release_artifacts import calculate_sha256

    full = full_package(tmp_path / "full", "1.2.2")
    path = full / "_internal/new.bin"
    original_zip = full.with_suffix(".zip")
    if mutation == "extra-file":
        (full / "_internal/extra.bin").write_bytes(b"unapproved")
    elif mutation == "original-zip-damaged":
        with original_zip.open("ab") as stream:
            stream.write(b"changed archive")
    elif mutation == "missing-sidecar":
        original_zip.with_name(original_zip.name + ".sha256.txt").unlink()
    else:
        original_hash = calculate_sha256(path)
        path.write_bytes(b"not the original runtime")
        if mutation == "rehashed-extraction":
            manifest = full / tools.MANIFEST
            manifest.write_text(
                manifest.read_text(encoding="utf-8").replace(original_hash, calculate_sha256(path)),
                encoding="utf-8",
            )
    message = {
        "extra-file": "file set differs",
        "non-exe-damaged": "SHA-256 mismatch",
        "rehashed-extraction": "differs from the original full ZIP",
        "original-zip-damaged": "sidecar does not match",
        "missing-sidecar": "Keep the original full ZIP",
    }[mutation]
    with pytest.raises(RuntimeError, match=message):
        tools.build_update_package(full, from_version="1.2.1", to_version="1.2.2",
                                   output_dir=tmp_path / "out")
    assert not (tmp_path / "out").exists()


@WINDOWS
@pytest.mark.parametrize("resource", ["templates/excel/form_2_14_V1.xlsx", "_internal/sqlite3.dll"])
def test_updater_rejects_missing_payload_resource_even_with_edited_manifest(tools, tmp_path, resource):
    directory = package(tools, tmp_path)["update_dir"]
    payload = directory / "update_payload"
    (payload / resource).unlink()
    manifest = payload / tools.MANIFEST
    lines = manifest.read_text(encoding="utf-8").splitlines()
    manifest.write_text("\n".join(line for line in lines if not line.endswith("\t" + resource)) + "\n",
                        encoding="utf-8", newline="\n")
    install = installation(tmp_path)
    run = run_updater(tmp_path, directory, install)
    assert run.returncode != 0
    assert "清单与原始完整包不一致" in run.stdout
    assert len(list((install / "upgrade_backups").iterdir())) == 1


def file_bytes(root, *, exclude_upgrade_backups=False):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*")
            if p.is_file() and not (exclude_upgrade_backups and
                                    p.relative_to(root).parts[0] == "upgrade_backups")}


@WINDOWS
@pytest.mark.parametrize("fault, injected", [
    ("partial-copy", "new runtime copied before failure"),
    ("post-copy-hash", "corrupted copied executable"),
    ("rollback-failure", "new runtime copied before failure"),
])
def test_rollback_after_program_copy_preserves_old_program_or_recovery_files(tools, tmp_path, fault, injected):
    directory = package(tools, tmp_path)["update_dir"]
    install = installation(tmp_path)
    original = file_bytes(install, exclude_upgrade_backups=True)
    run = run_updater(tmp_path, directory, install, fault=fault)
    assert run.returncode != 0, run.stdout + run.stderr
    assert injected in run.stdout, run.stdout + run.stderr
    assert "正在回滚程序文件" in run.stdout
    if fault == "post-copy-hash":
        assert "升级包文件校验失败" in run.stdout
    if fault == "rollback-failure":
        recovery, = list((install / "upgrade_backups").rglob("program_rollback"))
        assert str(recovery) in run.stdout
        assert "程序回滚未完成" in run.stdout
        assert (recovery / "YindaSurveySystem.exe").read_bytes() == original.pop("YindaSurveySystem.exe")
    assert file_bytes(install, exclude_upgrade_backups=True) == original
    assert (install / "upgrade_backups/历史备份/保留.txt").read_bytes() == b"old-backup"
    assert not list((install / "upgrade_backups").rglob("UPDATE_COMPLETED.txt"))


@WINDOWS
@pytest.mark.parametrize("fault, expected", [
    ("source-set-change", "local_data 源目录 文件集合变化"),
    ("matching-source-backup-change", "local_data 备份 内容变化"),
    ("backup-content-change", "local_data 备份 内容变化"),
    ("install-after-lock", "取得升级锁后发现目标安装身份变化"),
])
def test_updater_rejects_changed_installation_or_backup_snapshot(tools, tmp_path, fault, expected):
    directory = package(tools, tmp_path)["update_dir"]
    install = installation(tmp_path)
    run = run_updater(tmp_path, directory, install, fault=fault)
    assert run.returncode != 0, run.stdout + run.stderr
    assert expected in run.stdout, run.stdout + run.stderr
    assert (install / "YindaSurveySystem.exe").read_bytes() == b"old-program"
    assert (install / "_internal/old.bin").read_bytes() == b"old-runtime"
    assert not list((install / "upgrade_backups").rglob("program_rollback"))
    assert not list((install / "upgrade_backups").rglob("UPDATE_COMPLETED.txt"))
    assert (install / "其他用户文件.txt").read_bytes() == b"other-user-data"
    assert (install / "upgrade_backups/历史备份/保留.txt").read_bytes() == b"old-backup"


def test_historical_ui_patch_has_no_new_database_migration():
    bootstrap = (DESKTOP / "src/services/application_bootstrap.py").read_text(encoding="utf-8")
    assert "pre_v1_2_0_upgrade" in bootstrap
    assert "pre_v1_2_1_upgrade" in bootstrap
    assert "pre_v1_2_2_upgrade" not in bootstrap
