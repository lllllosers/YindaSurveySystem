"""The existing deployment pipeline with observable, non-silent stage results."""
from datetime import datetime
import ctypes
import hashlib
import json
import os
from pathlib import Path
import shutil

from branding import PRODUCT_EXE
from deployment.config import atomic_write, safe_error, validate_admin
from deployment.service import LEGACY_TASK_NOTICE, ServiceError, ServiceManager

STEPS = (("environment", "检查安装环境"), ("postgres", "检查 PostgreSQL"),
         ("database", "准备专用数据库与运行账号"), ("initialize", "初始化 Web Center"),
         ("install", "安装 Windows 后台服务"), ("start", "启动 Web Center"), ("verify", "检查访问是否正常"))
REMEDIES = {
    "environment": "请确认目录可写，使用完整部署包，并右键主程序选择“以管理员身份运行”。",
    "postgres": "请确认已安装并启动 PostgreSQL 17，核对安装时的管理密码；自定义端口请到高级设置核对。",
    "database": "已有同名对象不会覆盖。请接续本系统已有安装，或由维护人员核对后在高级设置指定新的专用名称。",
    "initialize": "请保留数据和初始化阶段，修正配置后选择接续重试；不要清空数据库。",
    "install": "请使用 Windows 管理员权限，检查服务注册和目录权限；旧任务须先确认停止、必要时导出后人工移除。",
    "start": "请查看服务日志，检查数据库服务、端口占用和数据目录权限。",
    "verify": "请检查本机访问地址和服务日志。本机通过不代表其他办公室电脑可达。",
}


class DeploymentError(RuntimeError):
    def __init__(self, step, reason, log_path):
        self.step, self.reason, self.log_path = step, reason, str(log_path)
        super().__init__(f"{dict(STEPS)[step]}失败：{reason}\n{REMEDIES[step]}\n安装日志：{log_path}")


def verify_access(manager, emit):
    emit("verify", "running", "正在检查本机 Web 和数据库。")
    log_path = manager.log_dir / "startup-probes.log"
    ready = manager.wait_ready()
    message = "Web Center 已成功启动。" if ready else "Windows 服务正在运行，网页或数据库就绪尚未确认。可重新检查。"
    emit("verify", "complete" if ready else "pending", message)
    return {"ok": ready, "local_url": manager.config.local_url, "message": message, "log_path": str(log_path)}


def recheck(config, progress=None):
    manager = ServiceManager(config)
    log_path = manager.log_dir / "install.log"
    state_path = config.data_root / "config/install-status.json"
    history = json.loads(state_path.read_text(encoding="utf-8"))["events"] if state_path.is_file() else []
    completed = {event["step"] for event in history if event["state"] == "complete"}
    for step, _ in STEPS[:-2]:
        if step in completed and progress:
            progress(step, "complete", "")

    def emit(step, state, detail):
        event = {"step": step, "state": state, "detail": detail, "time": datetime.now().astimezone().isoformat()}
        history.append(event)
        try:
            with log_path.open("a", encoding="utf-8") as output:
                output.write(json.dumps(event, ensure_ascii=False) + "\n")
            atomic_write(state_path, json.dumps({"events": history}, ensure_ascii=False, indent=2))
        except OSError:
            if progress:
                progress(step, "notice", "安装日志未能写入，请核对数据目录权限。")
        if progress:
            progress(step, state, detail)

    try:
        state = manager.status()
        if not state["owned"] or state["state"] != "running":
            raise ServiceError("本安装的 Windows 服务当前未运行。请先启动服务。", status=state, log_dir=manager.log_dir)
        if "start" not in completed:
            emit("start", "complete", "Windows 服务已运行。")
        elif progress:
            progress("start", "complete", "")
        return verify_access(manager, emit)
    except Exception as exc:
        reason = safe_error(exc)
        emit("verify", "failed", reason)
        raise DeploymentError("verify", reason, log_path) from None


def install_payload(source: Path, destination: Path) -> None:
    source, destination = source.resolve(), destination.resolve()
    if source == destination:
        return
    if any(destination.is_relative_to(source / name) for name in ("_internal", "service")):
        raise ValueError("程序安装目录不能位于内部运行文件夹中。")
    if not (source / PRODUCT_EXE).is_file() or not (source / "_internal").is_dir() or not (source / "service").is_dir():
        raise RuntimeError("请选择完整 Web Center 部署包，不要只复制主程序。")
    files = [source / PRODUCT_EXE]
    for name in ("_internal", "service"):
        files.extend(p for p in (source / name).rglob("*") if p.is_file() and p.suffix.lower() not in {".xml", ".log"})
    files.extend(p for p in source.iterdir() if p.is_file() and p.suffix in {".md", ".json"})
    for path in files:
        target = destination / path.relative_to(source)
        if target.exists():
            with path.open("rb") as original, target.open("rb") as installed:
                if hashlib.file_digest(original, "sha256").digest() != hashlib.file_digest(installed, "sha256").digest():
                    raise RuntimeError("目标包含不同版本的程序；本安装向导不会覆盖，请选择新的程序目录。")
    for path in files:
        target = destination / path.relative_to(source)
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)


def deploy(source, config, mode, username, password, *, database_admin=None, progress=None):
    stage = "environment"
    events = []
    validated = False
    write_state = False
    log_path = config.data_root / "logs/install.log"
    def emit(step, state, detail="", error=None):
        event = {"step": step, "state": state, "detail": detail, "time": datetime.now().astimezone().isoformat()}
        if isinstance(error, ServiceError):
            event.update(returncode=error.returncode, scm={k: v for k, v in (error.status or {}).items() if k != "account"})
        events.append(event)
        if progress:
            progress(step, state, detail)
    def record():
        if not validated:
            return
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            if write_state:
                atomic_write(config.data_root / "config/install-status.json", json.dumps({"events": events}, ensure_ascii=False, indent=2))
            with log_path.open("a", encoding="utf-8") as output:
                for event in events:
                    output.write(json.dumps(event, ensure_ascii=False) + "\n")
        except OSError:
            if progress:
                progress(stage, "notice", "安装日志未能写入，请核对数据目录权限。")
    try:
        emit(stage, "running")
        if config.config_file.with_name("network-change.json").is_file():
            raise RuntimeError("上次网络变更尚未恢复，请先到“网络访问”恢复原设置。")
        existing = config.prepare_save()
        if database_admin is not None and mode != "new":
            raise ValueError("接续已有部署时不能创建新库。")
        validate_admin(username, password)
        if os.name != "nt" or not ctypes.windll.shell32.IsUserAnAdmin():
            validated = True
            raise RuntimeError("安装后台服务需要 Windows 管理员权限；请右键根目录主程序，选择“以管理员身份运行”后重试。")
        manager = ServiceManager(config)
        adapters = []
        if config.network_mode == "lan":
            from deployment.network import validate_active
            from deployment.windows_network import network_adapters
            adapters = network_adapters()
            validate_active(config, adapters)
        state = manager.status()
        if state["state"] not in {"absent", "stopped"}:
            raise RuntimeError("请先停止已有 Web 服务，再调整安装配置。")
        if state["state"] != "absent" and not state["owned"]:
            raise RuntimeError("同名服务属于其他目录，拒绝操作。")
        if manager.legacy_task():
            raise RuntimeError(LEGACY_TASK_NOTICE)
        validated = True
        if existing is not None:
            ServiceManager(existing).recover_residual()
        manager.check_port()
        install_payload(source, config.install_root)
        manager.protect_config()
        config.save()
        write_state = True
        emit(stage, "complete", "程序位置与运行配置已确认。")
        def install_service():
            message = manager.install()
            if config.network_firewall:
                from deployment.windows_network import Firewall, rule_spec, same_rule
                firewall = Firewall(config, manager.server)
                previous = firewall.read()
                specification = rule_spec(config, adapters)
                if not same_rule(previous, specification):
                    try:
                        if not firewall.write(specification).get("active"):
                            raise RuntimeError("Windows 未确认专属防火墙规则生效。")
                    except Exception:
                        firewall.write(previous)
                        raise
                elif not previous.get("active"):
                    raise RuntimeError("专属防火墙规则未生效，请检查本机策略。")
            return message

        operations = (
            ("postgres", lambda: manager.server_action("--postgres-check", payload=database_admin)),
            ("database", lambda: manager.server_action("--provision", payload=database_admin) if database_admin is not None else "使用指定的现有数据库，不创建或重置账号。"),
            ("initialize", lambda: manager.server_action("--initialize", payload={"mode": mode, "username": username, "password": password})),
            ("install", install_service), ("start", lambda: manager.control("start", verify=False)),
        )
        for stage, operation in operations:
            emit(stage, "running")
            detail = operation()
            emit(stage, "complete", detail)
        stage = "verify"
        return verify_access(manager, emit)
    except Exception as exc:
        reason = safe_error(exc)
        emit(stage, "failed", reason, exc)
        raise DeploymentError(stage, reason, log_path) from None
    finally:
        record()
