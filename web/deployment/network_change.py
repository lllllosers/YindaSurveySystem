"""Apply and recover network-only changes under the console maintenance lock."""
from dataclasses import replace
import json

from deployment.config import DeploymentConfig, atomic_write, safe_error
from deployment.network import NETWORK_FIELDS, network_snapshot, validate_active
from deployment.service import ServiceManager
from deployment.startup_state import journal_path, network_start_permit, read_state
from deployment.windows_network import Firewall, network_adapters, rule_spec, same_rule


def save_network(config):
    current, values = DeploymentConfig.read_runtime(config.config_file, config.install_root)
    if (current.installation_id, current.data_root, current.db_name, current.db_user) != (
            config.installation_id, config.data_root, config.db_name, config.db_user):
        raise RuntimeError("安装或数据库身份发生变化，拒绝写入网络配置。")
    config.validate()
    values.update({key.upper(): str(getattr(config, key)) for key in NETWORK_FIELDS})
    atomic_write(config.config_file, "".join(f"{key}={json.dumps(value, ensure_ascii=False)}\n" for key, value in values.items()))


def owned_state(manager, *, recovering=False):
    status = manager.status()
    allowed = {"running", "stopped", "starting", "stopping"} if recovering else {"running", "stopped"}
    if (not status.get("owned") or status.get("state") not in allowed
            or status.get("account", "").casefold() not in {r"nt authority\localservice", "localservice"}):
        raise RuntimeError("须先确认本安装的 LocalService 服务归属和稳定状态。")
    return status["state"]


def start_verified(manager, record, phase):
    with network_start_permit(manager.config, record, phase):
        manager.control("start")
        if owned_state(manager) != "running":
            raise RuntimeError("服务未恢复运行。")


def restore_network(config):
    path = journal_path(config)
    record = read_state(config, path)
    if (not record or not isinstance(record.get("before"), dict) or set(record["before"]) != set(NETWORK_FIELDS)
            or type(record.get("was_running")) is not bool or type(record.get("rule_touched")) is not bool
            or "rule_before" not in record):
        raise RuntimeError("网络恢复记录与当前安装不匹配，请保留记录并核对配置。")
    prior = replace(config, **record["before"])
    prior.validate()
    manager = ServiceManager(config)
    state = owned_state(manager, recovering=True)
    firewall = Firewall(config, manager.server) if record["rule_touched"] else None
    restore_config = network_snapshot(config) != record["before"]
    record = {key: value for key, value in record.items() if key not in {"nonce", "staged"}}
    record["phase"] = "restoring"
    atomic_write(path, json.dumps(record, ensure_ascii=False))
    if state != "stopped":
        manager.control("stop")
        if owned_state(manager) != "stopped":
            raise RuntimeError("未确认后台已停止，原配置尚未恢复。")
    else:
        manager.recover_residual()
    if restore_config:
        manager.protect_config()
        save_network(prior)
    if firewall:
        actual = firewall.read()
        if not same_rule(actual, record["rule_before"]):
            actual = firewall.write(record["rule_before"])
        if record["rule_before"] and record["rule_before"].get("active") and not actual.get("active"):
            raise RuntimeError("原防火墙规则已恢复，但 Windows 未确认重新生效。")
    if record["was_running"]:
        start_verified(ServiceManager(prior), record, "verifying_restore")
    elif owned_state(ServiceManager(prior)) != "stopped":
        raise RuntimeError("未确认服务恢复到原停止状态。")
    path.unlink()
    return "已恢复原网络配置、防火墙规则和服务状态。"


def apply_network(config, values, expected, *, repair=False):
    path = journal_path(config)
    if path.exists():
        raise RuntimeError("上次网络变更尚待恢复，请先选择“恢复上次网络设置”。")
    before = network_snapshot(config)
    if expected != before:
        raise RuntimeError("网络配置已经变化，请刷新后确认新配置。")
    if set(values) != set(NETWORK_FIELDS):
        raise ValueError("仅允许应用完整的网络配置。")
    proposed = replace(config, **values)
    proposed.validate()
    if proposed.network_mode == "lan":
        adapters = network_adapters()
        validate_active(proposed, adapters)
    else:
        adapters = []
    specification = rule_spec(proposed, adapters)
    old = ServiceManager(config)
    planned = ServiceManager(proposed)
    state = owned_state(old)
    if (before != values and (state == "stopped" or proposed.web_port != config.web_port)):
        planned.check_port()
    # Legacy installs without an approved product rule do not change Windows firewall rules.
    firewall = Firewall(config, old.server) if repair or config.network_firewall or proposed.network_firewall else None
    rule_before = firewall.read() if firewall else None
    rule_changed = firewall and not same_rule(rule_before, specification)
    if before == values and not rule_changed:
        if firewall and specification and not rule_before.get("active"):
            raise RuntimeError("本安装规则存在，但 Windows 未确认规则生效，请核对当前配置文件和组策略。")
        return "网络配置与专属防火墙规则无需变更。"
    old.protect_config()
    record = {"installation_id": config.require_installation_id(), "phase": "applying", "before": before, "was_running": state == "running",
              "rule_touched": False, "rule_before": rule_before}
    atomic_write(path, json.dumps(record, ensure_ascii=False), replace_existing=False)
    try:
        config.config_file.with_name("network-verification.json").unlink(missing_ok=True)
        if state == "running":
            old.control("stop")
            if owned_state(old) != "stopped":
                raise RuntimeError("未确认后台停止，拒绝更改网络。")
        else:
            old.recover_residual()
        planned.check_port()
        if before != values:
            save_network(proposed)
        if rule_changed:
            record["rule_touched"] = True
            atomic_write(path, json.dumps(record, ensure_ascii=False))
            actual = firewall.write(specification)
            if specification and not actual.get("active"):
                raise RuntimeError("Windows 未确认专属规则生效，已停止应用。")
        if state == "running":
            start_verified(planned, record, "verifying_apply")
        path.unlink()
    except Exception as exc:
        reason = safe_error(exc)
        try:
            current = DeploymentConfig.load(config.install_root)
            restore_network(current)
        except Exception as recovery:
            raise RuntimeError(f"网络应用失败。{reason}\n恢复未完成。{safe_error(recovery)}\n"
                               "请检查当前状态并使用“恢复上次网络设置”。") from None
        raise RuntimeError(f"网络应用失败，已恢复原配置和服务状态。{reason}") from None
    return "网络设置已应用，后台已通过就绪检查。" if state == "running" else "网络设置已应用，后台保持停止。"
