"""Resume uninstall and archive work even after the original data root moves."""
from datetime import datetime
import json
import os
from pathlib import Path
import re
import time
from uuid import UUID

from deployment.backup_files import make_private, safe_path
from deployment.config import atomic_write, durable_move, safe_error
from deployment.startup_state import archive_path


def read_archive(home):
    path = archive_path(home)
    if safe_path(path, missing=True) is None:
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        data = Path(record["source"])
        target = Path(record["target"]) if record["target"] else None
        inside = data.is_relative_to(home)
        if (record["format"] != 1 or UUID(record["installation_id"]).hex != record["installation_id"]
                or not data.is_absolute() or ".." in data.parts
                or home.is_relative_to(data) or record["phase"] not in
                {"removing", "firewall", "residual", "moving", "archived", "retained"}
                or (inside != bool(target)) or (target and (target.parent != home.parent or not re.fullmatch(
                    re.escape(home.name) + r"-data-\d{8}-\d{6}-\d{6}(?:-\d+)?", target.name)))):
            raise ValueError
        return record
    except (KeyError, ValueError, TypeError, AttributeError):
        raise RuntimeError("卸载归档记录的路径、阶段或安装身份异常，请保留记录和数据并核对。") from None


def write_archive(home, record, phase, *, initial=False):
    path = archive_path(home)
    if initial:
        path.parent.parent.mkdir(exist_ok=True)
    safe_path(path.parent.parent)
    if os.name == "nt":
        from deployment.service import protect_config_acl
        protect_config_acl(path.parent.parent, directory=True)
    if safe_path(path.parent, missing=True) is None and initial:
        make_private(path.parent, service_read=True)
    elif os.name == "nt":
        protect_config_acl(path.parent, directory=True)
    atomic_write(path, json.dumps(record | {"phase": phase}, ensure_ascii=False), replace_existing=not initial, durable=True)
    record["phase"] = phase


def result_for(record, diagnostics=""):
    from deployment.service import UninstallResult
    phase = record["phase"]
    source, target = record["source"], record["target"]
    if phase == "archived":
        return UninstallResult(f"服务已移除，数据已归档。\n{target}\n退出控制台后可删除程序目录。", archived=True)
    if phase == "retained":
        return UninstallResult(f"服务已移除，外部数据保留原处。\n{source}\n退出控制台后可删除程序目录。", retained=True)
    message = {
        "removing": "尚未确认 Windows 服务移除。",
        "firewall": "专属防火墙规则清理未确认。",
        "residual": "未确认本安装后台进程已经退出。",
        "moving": f"移动至 {target} 尚未确认。请检查目录权限和文件占用。",
    }[phase]
    if phase != "removing":
        message = "服务已移除，归档待处理。\n" + message
    error = diagnostics.splitlines()[0] if diagnostics else ""
    return UninstallResult(f"{message}\n原数据位置 {source}\n{error}\n请在“安装与设置”接续处理。",
                           archive_pending=True, diagnostics=diagnostics)


def finish_moved(home, record):
    source, target = Path(record["source"]), Path(record["target"])
    if safe_path(source, missing=True) is not None:
        return False
    safe_path(target / "config" / "archive-owner.json")
    identity = json.loads((target / "config" / "archive-owner.json").read_text(encoding="utf-8"))
    if identity != {"installation_id": record["installation_id"], "source": str(source), "target": str(target)}:
        raise RuntimeError("归档目标与本次安装及原数据路径不匹配。")
    write_archive(home, record, "archived")
    return True


def uninstall(manager):
    from deployment.service import SERVICE_ID
    config = manager.config
    home, source = config.install_root, config.data_root
    record = read_archive(home)
    if record:
        if record["installation_id"] != config.require_installation_id() or record["source"] != str(source):
            raise RuntimeError("待处理归档与当前安装或数据根不匹配。")
        if record["phase"] in {"archived", "retained"}:
            return result_for(record)
    else:
        status = manager.status()
        if status["state"] != "absent" and not status["owned"]:
            raise RuntimeError("同名服务属于其他安装目录，无法卸载。")
        safe_path(source)
        target = None
        if source.is_relative_to(home):
            base = home.with_name(home.name + "-data-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
            target = available_target(base)
        record = {"format": 1, "source": str(source), "target": str(target) if target else None,
                  "installation_id": config.require_installation_id()}
        write_archive(home, record, "removing", initial=True)
    try:
        status = manager.status()
        if record["phase"] == "removing":
            if status["state"] != "absent":
                if not status["owned"]:
                    raise RuntimeError("同名服务属于其他安装，拒绝删除。")
                manager.control("stop")
                status = manager.status()
                if not status["owned"] or status["state"] != "stopped":
                    raise RuntimeError("卸载前未确认本服务已停止。")
                manager.checked(["sc.exe", "delete", SERVICE_ID], "SCM 删除服务注册失败。")
                for _ in range(20):
                    if manager.status()["state"] == "absent":
                        break
                    time.sleep(0.5)
                else:
                    raise RuntimeError("SCM 尚未移除服务注册。请关闭 Windows 服务管理器后重试。")
            write_archive(home, record, "firewall")
        elif status["state"] != "absent":
            raise RuntimeError("发现新的同名服务，须核对归属后再接续。")
        if record["phase"] == "firewall":
            if config.network_mode:
                from deployment.windows_network import Firewall
                Firewall(config, manager.server).write(None)
            write_archive(home, record, "residual")
        if record["phase"] == "residual":
            manager.recover_residual()
            if record["target"] is None:
                write_archive(home, record, "retained")
            else:
                write_archive(home, record, "moving")
        elif record["phase"] == "moving":
            manager.recover_residual()
        if record["phase"] == "moving":
            if not finish_moved(home, record):
                target = available_target(Path(record["target"]))
                if str(target) != record["target"]:
                    record["target"] = str(target)
                    write_archive(home, record, "moving")
                ownership = {key: record[key] for key in ("installation_id", "source", "target")}
                marker = source / "config" / "archive-owner.json"
                if safe_path(marker, missing=True) is not None:
                    previous = json.loads(marker.read_text(encoding="utf-8"))
                    if any(previous.get(key) != ownership[key] for key in ("installation_id", "source")):
                        raise RuntimeError("现有数据目录归档标识与本安装不匹配。")
                atomic_write(marker, json.dumps(ownership, ensure_ascii=False), durable=True)
                durable_move(source, target)
                finish_moved(home, record)
    except Exception as exc:
        if isinstance(exc, OSError) and getattr(exc, "winerror", None):
            reason = f"Windows 错误 {exc.winerror}。"
        else:
            reason = safe_error(exc)
        if record["phase"] == "moving":
            reason += "\n" + manager._archive_diagnostics(source, home.parent)
        return result_for(record, reason)
    return result_for(record)


def available_target(base):
    safe_path(base.parent)
    match = re.fullmatch(r"(.+-data-\d{8}-\d{6}-\d{6})(?:-(\d+))?", base.name)
    if not match:
        raise RuntimeError("无法识别本次归档目标的名称。")
    target = base
    number = int(match[2] or 0) + 1
    while os.path.lexists(target):
        safe_path(target)
        target = base.with_name(f"{match[1]}-{number}")
        number += 1
    return target
