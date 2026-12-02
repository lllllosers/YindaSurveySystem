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
from deployment.upgrade_diagnostics import failure_info, write_failure
from deployment.startup_state import (UPGRADE_TERMINAL, check_other_maintenance, install_phase,
                                      journal_path, read_state, upgrade_path)
from deployment.upgrade_package import BACKEND, LEGACY, MANIFEST, PRODUCT_EXE, assert_upgrade, inspect_zip, program_identity, verify_worker
from deployment.windows_lock import exclusive_maintenance


def spawn_worker(command, cwd):
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    return subprocess.Popen(command, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, **options)


def stable(config):
    check_other_maintenance(config)
    if read_state(config, journal_path(config)) is not None or install_phase(config) in {"preparing", "verifying"}:
        raise RuntimeError("请先处理网络设置或服务安装的接续事项。")


def preview(home, path, sha=None):
    safe_path(home / "config/deployment.json")
    config = DeploymentConfig.load(home)
    for path_to_check in (config.config_file, config.state_file, config.storage_dir, config.data_root / "backups"):
        safe_path(path_to_check)
    stable(config)
    source = program_identity(home, legacy=True)
    target, manifest_digest, size, sha = inspect_zip(path, sha)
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
    manager.check_directory_parents()
    scm = safety_config(manager)
    state = owned_state(manager)
    manager.protect_program_root()
    manager.protect_data_root()
    manager.protect_config()
    record = actual | {"installation_id": config.require_installation_id(), "token": uuid4().hex,
                       "phase": "prepared", "scm": scm, "network": network_snapshot(config),
                       "was_running": state == "running", "handoff_protocol": 2, "detail": "升级包已核验，等待控制台交接"}
    work = paths(config, record)
    make_private(work)
    try:
        target = work / "target"
        make_private(target)
        _, digest, _, _ = inspect_zip(path, record["zip_sha256"], destination=target)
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


def is_legacy_incident(record):
    return (record.get("handoff_protocol") is None and record.get("phase") == "quiescing"
            and record.get("source", {}).get("source_commit") == LEGACY
            and record.get("target", {}).get("source_commit") == "83c7278eea335e8b3cdd5e4f4b89f13d0a57dc8a")


@exclusive_maintenance
def close_legacy_incident(home):
    """Close only the known development incident before any program/data changes."""
    from deployment.upgrade_scm import check_wrapper, safety_config
    from deployment.startup_state import data_path

    safe_path(home / "config/deployment.json")
    config = DeploymentConfig.load(home)
    state_path = upgrade_path(config)
    safe_path(config.config_file)
    safe_path(state_path)
    raw = state_path.read_bytes()
    record = status(config)
    if not is_legacy_incident(record) or any(key in record for key in ("original_ready", "runtime_hashes", "safety", "database")):
        raise RuntimeError("无法证明旧升级尚未变更程序或数据。请导出诊断并保留升级记录。")
    check_other_maintenance(config, allow_upgrade=True)
    if any(safe_path(path, missing=True) is not None for path in (data_path(config), journal_path(config))) or install_phase(config) in {"preparing", "verifying"}:
        raise RuntimeError("存在其他维护记录，旧升级仍待处理。")
    work = paths(config, record)
    scratch = config.install_root / f".upgrade-{record['token']}"
    safe_path(work)
    if safe_path(scratch, missing=True) is not None and any(scratch.iterdir()):
        raise RuntimeError("发现旧程序快照或替换痕迹，旧升级仍待处理。")
    known = {"worker", "target", "worker-manifest.json", "handoff.json", "legacy-incident-original.json"}
    if any(item.name not in known for item in work.iterdir()):
        raise RuntimeError("发现无法归类的旧暂存证据，旧升级仍待处理。")
    acknowledgement = work / "handoff.json"
    if safe_path(acknowledgement).st_size > 16384 or json.loads(acknowledgement.read_text("utf-8")).get("token") != record["token"]:
        raise RuntimeError("旧升级交接证据不一致。")
    for candidate in (work / "target", work / "worker"):
        safe_path(candidate)
        inventory(candidate)
    backups = config.data_root / "backups"
    storage = config.storage_dir
    cutoff = acknowledgement.stat().st_mtime
    safe_path(backups)
    safe_path(storage)
    if any(safe_path(item).st_mtime >= cutoff for item in backups.iterdir()):
        raise RuntimeError("发现本次操作期间生成或变动的备份，旧升级仍待处理。")
    manager = ServiceManager(config)
    check_wrapper(manager)
    if (program_identity(home, legacy=True) != record["source"] or network_snapshot(config) != record["network"]
            or safety_config(manager) != record["scm"] or (owned_state(manager) == "running") != record["was_running"]):
        raise RuntimeError("原程序、网络或后台设置与升级前不一致，旧升级仍待处理。")
    evidence = work / "legacy-incident-original.json"
    if safe_path(evidence, missing=True) is None:
        atomic_write(evidence, raw, replace_existing=False, durable=True)
    elif evidence.read_bytes() != raw:
        raise RuntimeError("旧升级记录与已保留的证据不一致。")
    from datetime import datetime
    completed = record | {"phase": "rolled_back", "service_pending": False, "retain_evidence": True,
                          "detail": "已核对原程序和后台，旧升级在变更前安全结束。",
                          "updated_at": datetime.now().astimezone().isoformat()}
    atomic_write(state_path, json.dumps(completed, ensure_ascii=False), durable=True)
    try:
        atomic_write(work / "result.json", json.dumps(completed, ensure_ascii=False), durable=True)
    except OSError as error:
        write_failure(work, "history", failure_info(error, "rolled_back", "保存升级历史"))
    return completed["detail"]


def history(config):
    rows = []
    current = status(config)
    for folder in config.config_file.parent.glob("upgrade-*"):
        report = folder / "result.json"
        if safe_path(report, missing=True) is not None:
            record = read_state(config, report)
            if record and record.get("phase") in UPGRADE_TERMINAL and record.get("token") != current.get("token"):
                rows.append(record)
    if current.get("phase") in UPGRADE_TERMINAL:
        rows.append(current)
    return sorted(rows, key=lambda row: row["updated_at"], reverse=True)


@exclusive_maintenance
def cleanup_finished(home):
    config = DeploymentConfig.load(home)
    for record in history(config):
        if record.get("service_pending") or record.get("retain_evidence"):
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
    if record.get("handoff_protocol") != 2:
        raise RuntimeError("该事务来自旧版执行程序。请使用新版控制台核对并处理旧升级记录。")
    work = paths(config, record)
    safe_path(work)
    worker = work / "worker/YindaWebServer.exe"
    if getattr(sys, "frozen", False):
        verify_worker(work, record["target"])
        safe_path(worker)
        if program_identity(work / "target") != record["target"]:
            raise RuntimeError("升级进度窗口的暂存程序不完整。")
        command = [str(worker)]
        viewer = [str(work / "target" / PRODUCT_EXE)]
    else:
        command = [sys.executable, str(Path(__file__).resolve().parents[1] / "server_entry.py")]
        viewer = [sys.executable, str(Path(__file__).resolve().parents[1] / "launcher.py")]
    process = psutil.Process()
    message = {"pid": os.getpid(), "created": process.create_time(), "nonce": uuid4().hex,
               "token": record["token"], "rollback": rollback}
    flags = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    child = None
    try:
        child = spawn_worker([*command, "--config", str(config.config_file), "--upgrade-worker"], work)
        child.stdin.write(json.dumps(message).encode())
        child.stdin.close()
        worker_process = psutil.Process(child.pid)
        viewer_data = message | {"worker_pid": child.pid, "worker_created": worker_process.create_time()}
        view = work / f"progress-{message['nonce']}.json"
        atomic_write(view, json.dumps(viewer_data), durable=True)
        window = subprocess.Popen([*viewer, "--home", str(home), "--upgrade-progress", str(view)],
                                  cwd=work, stdin=subprocess.DEVNULL, **flags)
        deadline = time.monotonic() + 45
        acknowledgement = work / "handoff.json"
        visible = view.with_suffix(".visible")
        while time.monotonic() < deadline and child.poll() is None and window.poll() is None:
            if (safe_path(visible, missing=True) is not None and safe_path(acknowledgement, missing=True) is not None
                    and json.loads(acknowledgement.read_text("utf-8")) == message):
                atomic_write(work / "handoff-go.json", json.dumps(message), durable=True)
                return "升级窗口已打开，正在交接控制台。"
            time.sleep(0.15)
        error = RuntimeError("handoff timeout")
        error.returncode = child.poll() if child.poll() is not None else window.poll()
    except (OSError, ValueError, RuntimeError, psutil.Error) as exc:
        error = exc
    write_failure(work, "handoff", failure_info(error, record["phase"], "打开升级窗口并交接"))
    if child is not None and child.poll() is None:
        try:
            child.terminate()
        except OSError:
            pass
    raise RuntimeError("升级程序未能接管。请在“升级与维护”查看状态并导出诊断。")
