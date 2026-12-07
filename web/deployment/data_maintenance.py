"""Coordinate service, database and storage recovery from the unified console."""
import json
import os
import shutil
from pathlib import Path
from uuid import UUID, uuid4

from deployment.backup_files import (UnsafeMaintenancePath, backup_path, check_storage, copy_storage, inventory,
                                     make_private, safe_path, verify_selected)
from deployment.config import atomic_write, durable_move, safe_error
from deployment.network_change import owned_state
from deployment.service import current_user_sid, protect_config_acl
from deployment.startup_state import data_path, one_start_permit, read_state


def notify(progress, message):
    if progress:
        progress(message)


def save(config, record, *, initial=False):
    atomic_write(data_path(config), json.dumps(record, ensure_ascii=False), replace_existing=not initial, durable=True)


def stop_writes(manager):
    if owned_state(manager, recovering=True) != "stopped":
        manager.control("stop")
    if owned_state(manager) != "stopped":
        raise RuntimeError("未确认本安装后台已停止。")
    manager.recover_residual()


def finish(manager, record, phase, progress):
    config = manager.config
    record = {key: value for key, value in record.items() if key != "nonce"} | {"phase": phase}
    save(config, record)
    if record["was_running"]:
        notify(progress, "正在受控启动后台并检查 Web 和 PostgreSQL 就绪")
        try:
            state = owned_state(manager, recovering=True)
            if state in {"starting", "stopping"}:
                stop_writes(manager)
                state = "stopped"
            if state == "running" and not manager.check_readiness()["ready"]:
                stop_writes(manager)
                state = "stopped"
            if state == "stopped":
                with one_start_permit(config, data_path(config), record, "data"):
                    manager.control("start")
        except Exception as exc:
            try:
                stop_writes(manager)
            except Exception:
                pass
            raise RuntimeError(f"Web 未恢复就绪。{safe_error(exc)}\n请在“数据与备份”重试接续。") from None
        message = "后台已通过 Web 和 PostgreSQL 综合就绪检查。"
    else:
        stop_writes(manager)
        message = "后台保持原停止状态。"
    data_path(config).unlink()
    return message


def transaction_root(config, record):
    token = record.get("token")
    if UUID(token).hex != token:
        raise ValueError("数据恢复记录中的暂存目录标识异常。")
    return config.data_root / (".restore-" + token)


def cleanup(config, record):
    if record["operation"] != "restore":
        return ""
    root = transaction_root(config, record)
    original = record.get("original_storage", {})
    if original.get("condition") in {"damaged", "unsafe"}:
        return f"\n原暂存目录已保留在 {original['path']}。{original['detail']}"
    try:
        if safe_path(root, missing=True) is not None:
            inventory(root)
            shutil.rmtree(root)
    except (OSError, ValueError, RuntimeError):
        return f"\n暂存目录待人工核对，安全备份已保留。暂存位置 {root}"
    return ""


def prepare(manager, operation, selected):
    config = manager.config
    running = owned_state(manager) == "running"
    if os.name == "nt":
        manager.protect_data_root()
    manager.protect_config()
    record = {"installation_id": config.require_installation_id(), "operation": operation, "phase": "preparing",
              "was_running": running, "token": uuid4().hex, "selected": selected}
    save(config, record, initial=True)
    return record


def full_backup(manager, progress=None):
    config = manager.config
    notify(progress, "正在检查 PostgreSQL 工具、数据库身份和业务目录")
    size = int(manager.server_action("--data-preflight"))
    _, files = inventory(config.storage_dir)
    check_space(config, size + sum(files.values()))
    record = prepare(manager, "backup", None)
    message, failure = "", None
    try:
        notify(progress, "正在停止后台并确认写入已结束")
        stop_writes(manager)
        notify(progress, "正在导出 PostgreSQL、复制并核验全部业务文件")
        name = Path(manager.server_action("--data-backup")).name
        message = f"备份完成：{backup_path(config, name)}"
    except Exception as exc:
        failure = exc
    try:
        final = finish(manager, record, "backup_ready", progress)
    except Exception as exc:
        raise RuntimeError((message or ("备份未完成。" + safe_error(failure))) + "\n" + safe_error(exc)) from None
    if failure:
        raise failure
    return message + "\n" + final


def check_space(config, required):
    if shutil.disk_usage(config.data_root).free < required + 64 * 1024**2:
        raise RuntimeError("数据盘空间不足。请预留完整安全备份、恢复暂存文件及数据库恢复空间。")


def stage_storage(source, slot, manifest):
    safe_path(slot.parent)
    make_private(slot)
    target = slot / "storage"
    _, copied = copy_storage(source, target)
    check_storage(target, manifest, copied=copied)
    return target


def move_storage(source, destination):
    safe_path(source)
    safe_path(destination.parent)
    if safe_path(destination, missing=True) is not None:
        raise RuntimeError(f"存储切换目标已存在：{destination}")
    durable_move(source, destination)


def activate_storage(source, destination):
    safe_path(source)
    if os.name == "nt":
        protect_config_acl(source, directory=True, service_access="0x1301bf", reader_sid=current_user_sid())
    move_storage(source, destination)


def safety_failure(exc):
    reason = str(exc) if isinstance(exc, UnsafeMaintenancePath) else safe_error(exc)
    return RuntimeError(f"无法制作并核验当前数据的完整安全备份。{reason}\n"
                        "恢复在替换数据前停止。请保留现有数据及备份，由维护人员离线诊断。")


def restore(manager, name, expected_digest, progress=None):
    config = manager.config
    notify(progress, "正在重新核验选定备份及数据库兼容性")
    manifest, digest = verify_selected(config, name)
    if digest != expected_digest:
        raise RuntimeError("确认后备份清单已变化，请刷新并重新确认恢复点。")
    selected = {"name": name, "digest": digest}
    size = int(manager.server_action("--data-preflight", payload=selected))
    try:
        _, current_files = inventory(config.storage_dir)
    except FileNotFoundError:
        raise safety_failure(RuntimeError(f"当前业务目录缺失：{config.storage_dir}")) from None
    except (OSError, RuntimeError, ValueError) as exc:
        raise safety_failure(exc) from None
    check_space(config, size + sum(current_files.values()) + sum(item["size"] for key, item in manifest["files"].items()
                                                                if key != "database.dump"))
    record = prepare(manager, "restore", selected)
    root = transaction_root(config, record)
    try:
        notify(progress, "正在停止后台并制作恢复前完整安全备份")
        stop_writes(manager)
        try:
            safety_name = Path(manager.server_action("--data-backup")).name
            _, safety_digest = verify_selected(config, safety_name)
        except Exception as exc:
            raise safety_failure(exc) from None
        record["safety"] = {"name": safety_name, "digest": safety_digest}
        save(config, record)
        notify(progress, "正在暂存并核验选定备份的业务文件")
        make_private(root)
        staged = stage_storage(backup_path(config, name) / "storage", root / "new", manifest)
        make_private(root / "old")
        record["phase"] = "changing"
        save(config, record)
        notify(progress, "正在事务恢复 PostgreSQL，随后切换已核验的业务目录")
        manager.server_action("--data-restore")
        move_storage(config.storage_dir, root / "old" / "storage")
        activate_storage(staged, config.storage_dir)
        notify(progress, "正在核验恢复后的数据库引用和实际文件")
        check_storage(config.storage_dir, manifest)
        manager.server_action("--data-validate")
    except Exception as exc:
        reason = safe_error(exc)
        try:
            result = recover(manager, progress=progress)
        except Exception as recovery:
            raise RuntimeError(f"恢复失败。{reason}\n恢复任务待处理。{safe_error(recovery)}\n"
                               "请保留安全备份和业务目录，再选择“接续处理”。") from None
        raise RuntimeError(f"恢复失败。{reason}\n{result}") from None
    safety_location = f"恢复前安全备份 {backup_path(config, safety_name)}"
    try:
        result = finish(manager, record, "target_ready", progress)
    except Exception as exc:
        raise RuntimeError(f"选定备份的数据已恢复并核验。{safe_error(exc)}\n{safety_location}") from None
    return f"已恢复选定备份 {name}。{result}\n{safety_location}" + cleanup(config, record)


def rollback_storage(config, record, manifest, progress):
    """Select intact original files or rebuild a separate verified rollback copy."""
    root = transaction_root(config, record)
    prior = root / "old" / "storage"
    try:
        if safe_path(prior, missing=True) is None:
            condition, detail = "missing", "原暂存目录缺失。"
        else:
            check_storage(prior, manifest)
            return prior
    except UnsafeMaintenancePath as exc:
        condition, detail = "unsafe", str(exc)
    except (OSError, RuntimeError, ValueError) as exc:
        condition, detail = "damaged", f"原暂存目录无法通过校验。{safe_error(exc)}"

    if record.get("original_storage", {}).get("condition") not in {"damaged", "unsafe"}:
        record["original_storage"] = {"path": str(prior), "condition": condition, "detail": detail}
    save(config, record)
    notify(progress, detail + "正在从完整安全备份重建同盘暂存目录")
    check_space(config, sum(item["size"] for item in manifest["files"].values()))
    if safe_path(root, missing=True) is None:
        make_private(root)
    if condition in {"damaged", "unsafe"}:
        diagnostic = root / "rollback-diagnostic.json"
        safe_path(diagnostic, missing=True)
        atomic_write(diagnostic, json.dumps(record["original_storage"], ensure_ascii=False), durable=True)
    slot = root / ("rollback-" + uuid4().hex)
    source = backup_path(config, record["safety"]["name"]) / "storage"
    return stage_storage(source, slot, manifest)


def recover(manager, *, rollback=False, progress=None):
    config = manager.config
    record = read_state(config, data_path(config))
    if not record or record.get("operation") not in {"backup", "restore"} or type(record.get("was_running")) is not bool:
        raise RuntimeError("未找到可接续的数据维护记录。")
    if os.name == "nt":
        manager.protect_data_root()
        manager.protect_config()
    phase = record.get("phase")
    if phase in {"preparing", "backup_ready"}:
        result = finish(manager, record, "backup_ready", progress)
        return "业务数据未进入替换阶段。" + result + cleanup(config, record)
    if phase == "rollback_ready" or (phase == "target_ready" and not rollback):
        selected = record["safety" if phase == "rollback_ready" else "selected"]
        notify(progress, "正在重新核验已恢复的数据库与业务文件")
        stop_writes(manager)
        manifest, digest = verify_selected(config, selected["name"])
        if digest != selected["digest"]:
            raise RuntimeError("维护记录所引用的备份清单发生变化。")
        check_storage(config.storage_dir, manifest)
        manager.server_action("--data-validate")
        result = finish(manager, record, phase, progress)
        return "已接续完成数据维护。" + result + cleanup(config, record)
    if phase not in {"changing", "target_ready"} or record["operation"] != "restore":
        raise RuntimeError("维护记录阶段无法识别，请保留现有材料并核对。")
    root = transaction_root(config, record)
    selected = record["safety"]
    notify(progress, "正在核验恢复前安全备份，准备恢复原有数据")
    manifest, digest = verify_selected(config, selected["name"])
    if digest != selected["digest"]:
        raise RuntimeError("恢复前安全备份清单发生变化，请由维护人员核对。")
    stop_writes(manager)
    record = {key: value for key, value in record.items() if key != "nonce"} | {"phase": "changing", "rolling_back": True}
    save(config, record)
    replacement = None
    try:
        check_storage(config.storage_dir, manifest)
    except (OSError, RuntimeError, ValueError):
        # The live path itself must be safe to rename. Its contents are kept
        # intact until the replacement and the safety backup are verified.
        try:
            safe_path(config.storage_dir, missing=True)
        except UnsafeMaintenancePath as exc:
            raise RuntimeError(f"当前业务目录路径异常，恢复仍待处理。{exc}") from None
        replacement = rollback_storage(config, record, manifest, progress)
    notify(progress, "正在恢复安全备份中的数据库及原业务目录")
    manager.server_action("--data-restore")
    if replacement is not None:
        if safe_path(config.storage_dir, missing=True) is not None:
            rejected = root / ("rejected-" + uuid4().hex)
            make_private(rejected)
            move_storage(config.storage_dir, rejected / "storage")
        activate_storage(replacement, config.storage_dir)
    check_storage(config.storage_dir, manifest)
    manager.server_action("--data-validate")
    result = finish(manager, record, "rollback_ready", progress)
    return "原数据库与业务文件已从安全备份恢复。" + result + cleanup(config, record)
