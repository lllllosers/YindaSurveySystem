"""Protected preparation and acknowledgement between the console and its worker."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from uuid import uuid4

from deployment.backup_files import inventory, make_private, safe_path
from deployment.config import DeploymentConfig, atomic_write
from deployment.network import network_snapshot
from deployment.network_change import owned_state
from deployment.service import ServiceManager
from deployment.startup_state import (UPGRADE_TERMINAL, check_other_maintenance, install_phase,
                                      journal_path, read_state, upgrade_path)
from deployment.upgrade_package import BACKEND, MANIFEST, assert_upgrade, inspect_zip, program_identity, verify_worker
from deployment.windows_lock import exclusive_maintenance


def stable(config):
    check_other_maintenance(config)
    if status(config).get("service_pending"):
        raise RuntimeError("请先接续恢复原服务状态。")
    if read_state(config, journal_path(config)) is not None or install_phase(config) in {"preparing", "verifying"}:
        raise RuntimeError("请先处理网络设置或服务安装的接续事项。")


def preview(home, path, sha):
    safe_path(home / "config/deployment.json")
    config = DeploymentConfig.load(home)
    for path_to_check in (config.config_file, config.state_file, config.storage_dir, config.data_root / "backups"):
        safe_path(path_to_check)
    stable(config)
    source = program_identity(home, legacy=True)
    target, manifest_digest, size = inspect_zip(path, sha)
    target = {key: target[key] for key in ("version", "source_commit", "upgrade")} | {"manifest_sha256": manifest_digest}
    assert_upgrade(source, target)
    return {"source": source, "target": target, "zip_sha256": sha, "unpacked_size": size}


def paths(config, record):
    from uuid import UUID
    token = record["token"]
    if UUID(token).hex != token:
        raise RuntimeError("升级记录中的目录标识无效。")
    return config.config_file.parent / ("upgrade-" + token)


@exclusive_maintenance
def prepare(home, path, selection):
    config = DeploymentConfig.load(home)
    stable(config)
    actual = preview(home, path, selection["zip_sha256"])
    if selection != actual:
        raise RuntimeError("已选择的程序或升级包发生变化，请重新核验。")
    manager = ServiceManager(config)
    from deployment.upgrade_scm import check_wrapper, safety_config
    check_wrapper(manager)
    scm = safety_config(manager)
    state = owned_state(manager)
    manager.protect_data_root()
    manager.protect_config()
    record = actual | {"installation_id": config.require_installation_id(), "token": uuid4().hex,
                       "phase": "prepared", "scm": scm, "network": network_snapshot(config),
                       "was_running": state == "running", "detail": "升级包已核验，等待控制台交接"}
    work = paths(config, record)
    make_private(work)
    try:
        target = work / "target"
        make_private(target)
        _, digest, _ = inspect_zip(path, record["zip_sha256"], destination=target)
        if digest != record["target"]["manifest_sha256"] or program_identity(target) != record["target"]:
            raise RuntimeError("暂存清单或程序内容已变化。")
        shutil.copytree(target / BACKEND, work / "worker")
        atomic_write(work / "worker-manifest.json", (target / MANIFEST).read_bytes(), durable=True)
        verify_worker(work, record["target"])
        atomic_write(upgrade_path(config), json.dumps(record, ensure_ascii=False), durable=True)
    except Exception:
        try:
            inventory(work)
            shutil.rmtree(work)
        except (OSError, RuntimeError):
            pass
        raise
    return record


def status(config):
    record = read_state(config, upgrade_path(config))
    return record if record else {}


def history(config):
    rows = []
    for folder in config.config_file.parent.glob("upgrade-*"):
        report = folder / "result.json"
        if safe_path(report, missing=True) is not None:
            record = read_state(config, report)
            if record and record.get("phase") in UPGRADE_TERMINAL:
                rows.append(record)
    return sorted(rows, key=lambda row: row["updated_at"], reverse=True)


@exclusive_maintenance
def cleanup_finished(home):
    config = DeploymentConfig.load(home)
    for record in history(config):
        if record.get("service_pending"):
            continue
        work = paths(config, record)
        scratch = config.install_root / (".upgrade-" + record["token"])
        temporary = [work / "worker", work / "target"]
        if safe_path(scratch, missing=True) is not None:
            temporary.extend(path for path in scratch.iterdir() if
                             path.name.startswith(("incoming-", "discard-", "release-")) or path.name == "suppressed")
        for path in temporary:
            if safe_path(path, missing=True) is not None:
                inventory(path)
                shutil.rmtree(path)


def handoff(home, *, rollback=False):
    import psutil
    config = DeploymentConfig.load(home)
    record = status(config)
    if not record or (record["phase"] in UPGRADE_TERMINAL and not record.get("service_pending")):
        raise RuntimeError("当前安装没有待接续的升级。")
    work = paths(config, record)
    safe_path(work)
    worker = work / "worker/YindaWebServer.exe"
    if getattr(sys, "frozen", False):
        verify_worker(work, record["target"])
        safe_path(worker)
        command = [str(worker)]
    else:
        command = [sys.executable, str(Path(__file__).resolve().parents[1] / "server_entry.py")]
    process = psutil.Process()
    message = {"pid": os.getpid(), "created": process.create_time(), "nonce": uuid4().hex,
               "token": record["token"], "rollback": rollback}
    options = {"creationflags": subprocess.CREATE_NEW_CONSOLE} if os.name == "nt" else {}
    child = subprocess.Popen([*command, "--config", str(config.config_file), "--upgrade-worker"],
                             cwd=work, stdin=subprocess.PIPE, **options)
    try:
        child.stdin.write(json.dumps(message).encode())
        child.stdin.close()
        deadline = time.monotonic() + 30
        acknowledgement = work / "handoff.json"
        while time.monotonic() < deadline and child.poll() is None:
            if safe_path(acknowledgement, missing=True) is not None and json.loads(acknowledgement.read_text("utf-8")) == message:
                return "独立升级进程已取得维护权限，正在退出控制台。"
            time.sleep(0.15)
    except (OSError, ValueError):
        pass
    raise RuntimeError("独立升级进程未确认接管。安装已记录为待接续，请查阅升级窗口并重试。")
