"""Isolated Windows upgrade coordinator running outside the installed image."""
from datetime import datetime
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import sys
from uuid import UUID, uuid4

from deployment import upgrade_database as database
from deployment.backup_database import create_full_backup
from deployment.backup_files import check_storage, file_info, inventory, make_private, safe_path, verify_selected
from deployment.config import DeploymentConfig, atomic_write, durable_move, safe_error
from deployment.data_maintenance import activate_storage, move_storage, stage_storage
from deployment.network import matching_adapter, network_snapshot, network_values
from deployment.network_change import owned_state, save_network
from deployment.service import ListenerBindError, ServiceManager
from deployment.upgrade_diagnostics import UpgradeStepError, failure_info, step, write_failure
from deployment.upgrade_scm import check_wrapper, confirm_consoles_closed, restore_scm, safety_config, set_start_type, stop_installation
from deployment.startup_state import (UPGRADE_TERMINAL, check_other_maintenance, install_phase, journal_path,
                                      one_start_permit, read_state, upgrade_path)
from deployment.upgrade_package import (ALEMBIC_ROOT, BACKEND, COMPONENTS, PRODUCT_EXE, assert_upgrade,
                                        program_identity, require_space, verify_worker)
from deployment.windows_lock import bind_tool_processes, exclusive_maintenance
from deployment.windows_network import Firewall, network_adapters, rule_spec, same_rule


def now():
    return datetime.now().astimezone().isoformat()


def work_paths(config, record):
    token = record.get("token")
    if UUID(token).hex != token:
        raise RuntimeError("无法识别本次升级的目录标识。")
    return (config.config_file.parent / ("upgrade-" + token), config.install_root / (".upgrade-" + token))


def save(config, record, phase, detail=""):
    record.update(phase=phase, detail=detail, updated_at=now())
    atomic_write(upgrade_path(config), json.dumps(record, ensure_ascii=False), durable=True)
    if phase in UPGRADE_TERMINAL:
        work, _ = work_paths(config, record)
        try:
            atomic_write(work / "result.json", json.dumps(record, ensure_ascii=False), durable=True)
        except OSError as error:
            write_failure(work, "history", failure_info(error, phase, "保存升级历史"))


def file_hash(path):
    return file_info(path)["sha256"]


def runtime_paths(config):
    return {"runtime": config.config_file, "deployment": config.state_file,
            "locator": config.install_root / "config/deployment.json",
            "winsw": config.install_root / "service/YindaWebService.xml"}


def copy_runtime(config, target):
    make_private(target)
    expected = {}
    for name, path in runtime_paths(config).items():
        digest = file_hash(path)
        shutil.copyfile(path, target / name)
        if file_hash(target / name) != digest:
            raise RuntimeError("程序配置快照核验失败。")
        expected[name] = digest
    return expected


def verify_runtime(config, record, work, *, restore=False):
    if network_snapshot(config) != record["network"]:
        raise RuntimeError("网络设置发生变化，请保留现场并核对归属。")
    for name, path in runtime_paths(config).items():
        original = work / "runtime" / name
        if file_hash(original) != record["runtime_hashes"][name]:
            raise RuntimeError("原运行配置保护副本无法通过核验。")
        current = file_hash(path) if safe_path(path, missing=True) is not None else None
        if current != record["runtime_hashes"][name]:
            if not restore:
                raise RuntimeError("升级期间运行配置发生变化。")
            # Same-installation runtime files only, never rewritten from a ZIP.
            atomic_write(path, original.read_bytes(), durable=True)
            if file_hash(path) != record["runtime_hashes"][name]:
                raise RuntimeError("恢复的配置字节与原配置不一致。")


def copy_program(source, target, *, legacy=False, publishable=False):
    make_private(target, service_read=publishable, operator_read=publishable)
    def ignore_cache(directory, names):
        path = Path(directory).relative_to(source).as_posix()
        if legacy and path in {ALEMBIC_ROOT, ALEMBIC_ROOT + "/versions"} and "__pycache__" in names:
            return ["__pycache__"]
        return []

    for name in COMPONENTS:
        path = source / name
        safe_path(path)
        dest = target / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        if path.is_dir():
            inventory(path)
            shutil.copytree(path, dest, ignore=ignore_cache)
        else:
            shutil.copyfile(path, dest)
    return program_identity(target, legacy=legacy)


def switch_program(config, scratch, source, identity, *, legacy=False, hold_backend=False):
    incoming = scratch / ("incoming-" + uuid4().hex)
    if copy_program(source, incoming, legacy=legacy, publishable=True) != identity:
        raise RuntimeError("替换前程序快照未通过复核。")
    discarded = scratch / ("discard-" + uuid4().hex)
    make_private(discarded)
    for name in COMPONENTS:
        current = config.install_root / name
        saved = discarded / name
        if safe_path(current, missing=True) is not None:
            saved.parent.mkdir(parents=True, exist_ok=True)
            durable_move(current, saved)
        if hold_backend and name in {BACKEND, PRODUCT_EXE}:
            continue
        durable_move(incoming / name, current)


def suppress_entries(config, scratch):
    """Keep even the pre-upgrade binaries absent while legacy data are protected."""
    from server_entry import exclusive_instance
    slot = scratch / "suppressed"
    make_private(slot)
    with exclusive_instance(config):
        for name in (PRODUCT_EXE, BACKEND + "/YindaWebServer.exe"):
            source = config.install_root / name
            target = slot / name
            safe_path(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            durable_move(source, target)


def release_original(config, record, work, scratch, manager):
    """After the rollback commit point, only publish missing originals and resume SCM."""
    old = scratch / "original"
    for name in (BACKEND, PRODUCT_EXE):
        target = config.install_root / name
        if safe_path(target, missing=True) is None:
            candidate = scratch / ("release-" + uuid4().hex)
            if copy_program(old, candidate, legacy=True, publishable=True) != record["source"]:
                raise RuntimeError("原程序快照已变化。")
            durable_move(candidate / name, target)
    if program_identity(config.install_root, legacy=True) != record["source"]:
        raise RuntimeError("原程序发布结果核验失败。")
    verify_runtime(config, record, work)
    return publish_rollback(config, record, manager)


def publish_rollback(config, record, manager):
    record["service_pending"] = True
    save(config, record, "rolled_back", "原程序和数据已恢复，正在恢复服务状态。")
    return finish_original_service(config, record, manager)


def apply_upgrade_firewall(config, record, manager):
    if not config.network_firewall:
        return
    adapters = network_adapters()
    if not matching_adapter(config, adapters):
        record["network_warning"] = "原局域网地址或网卡已变化，请在网络访问中重新选择并应用。"
        return  # The old scoped rule remains unchanged while local access is restored.
    firewall = Firewall(config, manager.server)
    expected = rule_spec(config, adapters)
    before = firewall.read()
    actual = before
    if not same_rule(before, expected):
        record["firewall_before"] = before
        save(config, record, "verifying", "正在更新本安装的 Windows 防火墙规则")
        actual = firewall.write(expected)
    if not actual or not actual.get("active"):
        raise RuntimeError("Windows 未确认本安装的防火墙规则生效。")


def restore_upgrade_firewall(config, record, manager):
    if "firewall_before" not in record:
        return
    firewall = Firewall(config, manager.server)
    before = record["firewall_before"]
    actual = firewall.read()
    if not same_rule(actual, before):
        actual = firewall.write(before)
    if before and before.get("active") and (not actual or not actual.get("active")):
        record["network_warning"] = "已恢复原防火墙规则，请在网络访问中检查 Windows 是否已启用。"


def recover_original_listener(config, record, manager):
    manager.recover_residual()
    try:
        manager.check_port()
    except ListenerBindError as error:
        if error.address != config.office_ip or error.bind_reason != "address_unavailable":
            raise
        record["recovery_local_only"] = True
        record["recovery_failure"] = failure_info(error, "rolled_back", "检查原后台监听地址")
        work, _ = work_paths(config, record)
        write_failure(work, "recovery", record["recovery_failure"])
        save(config, record, "rolled_back", "原局域网地址已失效，正在恢复本机网页。")
    if record.get("recovery_local_only"):
        local = replace(config, **network_values("local", config.web_port))
        manager.protect_config()
        save_network(local)
        return ServiceManager(local)
    return manager


def finish_original_service(config, record, manager):
    # A reopened rollback may only reconcile SCM. An old service may already
    # have accepted writes since the data rollback committed.
    try:
        state = owned_state(manager, recovering=True)
        running = state == "running"
        if record["was_running"] and not running:
            set_start_type(manager, 3)
            try:
                if state == "stopped" and config.network_mode == "lan":
                    with step("检查原后台监听地址"):
                        manager = recover_original_listener(config, record, manager)
                with step("启动原后台服务"):
                    manager.control("start", verify=False)
            finally:
                restore_scm(manager, record)
        else:
            restore_scm(manager, record)
            if running and not record["was_running"]:
                manager.control("stop")
        if (owned_state(manager, recovering=True) == "running") != record["was_running"]:
            raise RuntimeError("尚未恢复原后台启停状态。")
    except Exception as exc:
        evidence = failure_info(exc, "rolled_back", "恢复原后台服务")
        record["recovery_failure"] = evidence
        work, _ = work_paths(config, record)
        write_failure(work, "recovery", evidence)
        error = exc.error if isinstance(exc, UpgradeStepError) else exc
        save(config, record, "rolled_back", f"原程序和数据已恢复，后台启停状态待接续。{safe_error(error)}")
        return 1
    record["service_pending"] = False
    detail = "已恢复原程序、数据及服务状态。"
    if record.get("recovery_local_only"):
        detail += "原局域网地址已失效，现可从本机打开网页。请在网络访问中重新选择网卡并应用。"
    elif record.get("network_warning"):
        detail += record["network_warning"]
    if record["was_running"]:
        try:
            if not manager.wait_ready():
                detail += "旧后台网页就绪待核对，可查看健康探测日志。"
        except Exception as exc:
            detail += f"旧后台网页就绪待核对。{safe_error(exc)}"
    save(config, record, "rolled_back", detail)
    return 0


def rollback(config, record, work, scratch, manager):
    if record["phase"] in UPGRADE_TERMINAL:
        raise RuntimeError("升级事务已结束，不能回退快照。")
    if record["phase"] == "prepared":
        save(config, record, "rolled_back", "升级准备中止，安装状态未进入变更阶段。")
        return 0
    if record["phase"] == "rollback_release":
        return release_original(config, record, work, scratch, manager)
    save(config, record, "reverting", "正在回退原程序、数据库与业务文件")
    with step("停止后台服务"):
        stop_installation(manager, record)
    with step("确认原程序已退出"):
        confirm_consoles_closed(config, work / "target" / PRODUCT_EXE)
    with step("恢复原防火墙规则"):
        restore_upgrade_firewall(config, record, manager)
    if record.get("safety"):
        folder, manifest = database.exact_safety(config, record)
        verify_runtime(config, record, work, restore=True)
        try:
            check_storage(config.storage_dir, manifest)
        except (OSError, RuntimeError, ValueError):
            safe_path(config.storage_dir, missing=True)
            slot = work / ("rollback-" + uuid4().hex)
            replacement = stage_storage(folder / "storage", slot, manifest)
            if safe_path(config.storage_dir, missing=True) is not None:
                # The data-root and work directory are on the same disk.
                retained = work / ("retained-" + uuid4().hex)
                make_private(retained)
                move_storage(config.storage_dir, retained / "storage")
            activate_storage(replacement, config.storage_dir)
        database.restore_upgrade_database(config, record, work)
        database.verify_original(config, record)
    if not record.get("original_ready"):
        # No suppression or program mutation can precede the verified snapshot.
        if program_identity(config.install_root, legacy=True) != record["source"]:
            raise RuntimeError("原程序身份不符，不能自动接续。")
        return publish_rollback(config, record, manager)
    verify_runtime(config, record, work, restore=True)
    switch_program(config, scratch, scratch / "original", record["source"], legacy=True, hold_backend=True)
    save(config, record, "rollback_release", "原数据已核验，正在重新开放原程序入口")
    return release_original(config, record, work, scratch, manager)


def upgrade(config, record, work, scratch, manager):
    target = work / "target"
    # Repeat validation after the controlling window has quit.
    if program_identity(target) != record["target"] or program_identity(config.install_root, legacy=True) != record["source"]:
        raise RuntimeError("交接后程序发生变化。")
    assert_upgrade(record["source"], record["target"])
    check_wrapper(manager)
    source_revision = record["source"]["upgrade"]["alembic"]
    target_revision = record["target"]["upgrade"]["alembic"]
    same_structure = source_revision == target_revision
    database.migration_path(source_revision, target_revision)
    before = database.before_upgrade(config, record["source"])
    require_space(work, before["size"] + sum(inventory(config.storage_dir)[1].values()))
    require_space(config.install_root, record["unpacked_size"] * 3)
    make_private(scratch)
    if safety_config(manager) != record["scm"] or (owned_state(manager) == "running") != record["was_running"]:
        raise RuntimeError("交接后 SCM 的配置或运行状态发生变化。")
    save(config, record, "quiescing", "正在停服并制作可验证的原程序快照")
    with step("停止后台服务"):
        stop_installation(manager, record)
    with step("制作原程序快照"):
        confirm_consoles_closed(config, work / "target" / PRODUCT_EXE)
        record["runtime_hashes"] = copy_runtime(config, work / "runtime")
        if copy_program(config.install_root, scratch / "original", legacy=True) != record["source"]:
            raise RuntimeError("原程序快照无法通过校验。")
    record["original_ready"] = True
    save(config, record, "quiescing", "正在隔离旧启动入口并制作完整安全备份")
    suppress_entries(config, scratch)
    record["database"] = database.before_upgrade(config, record["source"], offline=True, same_structure=same_structure)
    if record["database"]["identity"] != before["identity"]:
        raise RuntimeError("停服前后数据库身份不一致。")
    backup = create_full_backup(config, purpose="upgrade", expected_revision=record["source"]["upgrade"]["alembic"])
    _, digest = verify_selected(config, backup.name)
    record["safety"] = {"name": backup.name, "digest": digest}
    save(config, record, "replacing", "安全备份核验通过，正在替换指定程序组件")
    confirm_consoles_closed(config, work / "target" / PRODUCT_EXE)
    switch_program(config, scratch, target, record["target"])
    verify_runtime(config, record, work)
    if not same_structure:
        save(config, record, "migrating", "正在核验并执行目标数据库迁移")

        def persist_catalog(value):
            record["target_catalog"] = value
            save(config, record, "migrating", "目标数据库对象已核验，等待提交迁移")

        database.migrate(config, record, persist_catalog)
    save(config, record, "verifying", "正在核验新版程序及综合就绪")
    if program_identity(config.install_root) != record["target"]:
        raise RuntimeError("新版实际文件核验失败。")
    verify_runtime(config, record, work)
    with step("核验本安装的防火墙规则"):
        apply_upgrade_firewall(config, record, manager)
    # Test the frozen server against the registered LocalService service, even
    # when its original state was stopped. Business requests remain blocked.
    set_start_type(manager, 3)
    with one_start_permit(config, upgrade_path(config), record, "upgrade"):
        manager.control("start")
    if not record["was_running"]:
        manager.control("stop")
    restore_scm(manager, record)
    expected_state = "running" if record["was_running"] else "stopped"
    if owned_state(manager) != expected_state or (record["was_running"] and not manager.wait_ready()):
        raise RuntimeError("升级提交前未能确认后台维持原启停状态。")
    database.verify_target(config, record)
    if owned_state(manager) != expected_state:
        raise RuntimeError("完整性核验期间后台启停状态发生变化。")
    warning = record.get("network_warning", "")
    save(config, record, "committed", f"升级成功。{warning}完整安全备份：{backup}")
    return 0


@exclusive_maintenance
def run_worker(config, request):
    from console_windows import ConsoleInstance
    import psutil

    record = read_state(config, upgrade_path(config))
    if (not record or record.get("handoff_protocol") != 2 or record["token"] != request.get("token")
            or (record["phase"] in UPGRADE_TERMINAL and not record.get("service_pending"))):
        raise RuntimeError("没有可执行的对应升级事务。")
    check_other_maintenance(config, allow_upgrade=True)
    if read_state(config, journal_path(config)) is not None or install_phase(config) in {"preparing", "verifying"}:
        raise RuntimeError("请先处理网络或服务安装事务。")
    work, scratch = work_paths(config, record)
    safe_path(work)
    if getattr(sys, "frozen", False):
        expected = work / "worker/YindaWebServer.exe"
        if Path(sys.executable) != expected:
            raise RuntimeError("独立升级进程的路径或文件身份不匹配。")
        verify_worker(work, record["target"])
    parent = psutil.Process(request["pid"])
    if parent.create_time() != request.get("created") or parent.name().casefold() not in {PRODUCT_EXE.casefold(), "python.exe"}:
        raise RuntimeError("控制台交接进程身份不匹配。")
    bind_tool_processes()
    atomic_write(work / "handoff.json", json.dumps(request), durable=True)
    parent.wait(timeout=60)
    go = work / "handoff-go.json"
    if safe_path(go, missing=True) is None or json.loads(go.read_text("utf-8")) != request:
        raise RuntimeError("控制台退出前未确认升级窗口已接管。")
    instance = ConsoleInstance()
    instance.claim(config.install_root)
    manager = ServiceManager(config)
    try:
        current = DeploymentConfig.load(config.install_root)
        if current != config:
            raise RuntimeError("升级交接配置已变化。")
        if record["phase"] == "rolled_back":
            return finish_original_service(config, record, manager)
        if record["phase"] == "prepared" and not request.get("rollback"):
            try:
                return upgrade(config, record, work, scratch, manager)
            except Exception as exc:
                stored = read_state(config, upgrade_path(config))
                if stored and stored.get("phase") in UPGRADE_TERMINAL:
                    return 1
                record = stored or record
                evidence = failure_info(exc, record["phase"], "升级")
                record.setdefault("first_failure", evidence)
                write_failure(work, "upgrade", evidence)
                record["failure"] = f"{evidence['operation']}失败。请查看升级结果和诊断资料。"
                save(config, record, record["phase"], record["failure"])
        return rollback(config, record, work, scratch, manager)
    except Exception as exc:
        stored = read_state(config, upgrade_path(config))
        if stored is not None:
            record = stored
        evidence = failure_info(exc, record["phase"], "接续处理")
        record["recovery_failure"] = evidence
        write_failure(work, "recovery", evidence)
        save(config, record, record["phase"], f"{evidence['operation']}失败。请保留安全备份并打开控制台接续。")
        return 1
    finally:
        instance.release(instance.handles)


def smoke_test():
    from alembic.script import ScriptDirectory
    from deployment.database import migration_config
    assert ScriptDirectory.from_config(migration_config()).get_current_head()
    adapters = network_adapters()
    print(f"Windows upgrade worker smoke test passed (migration resources, {len(adapters)} private IPv4 adapters).")
