"""Start gates readable by LocalService without granting it maintenance access."""
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import json
from uuid import UUID, uuid4

from deployment.config import atomic_write, path_present
from deployment.network import network_snapshot
from deployment.windows_lock import api, close_handle, security_attributes, wait


NETWORK_PENDING = "网络变更尚待恢复，请在控制台选择“恢复上次网络设置”。"
INSTALL_PENDING = "Windows 服务安装或防火墙核验尚未完成，请在控制台接续安装。"
DATA_PENDING = "上次数据维护尚未完成，请在控制台的“数据与备份”接续处理。"
ARCHIVE_PENDING = "卸载或归档尚待处理，请在控制台的“设置”接续。"
UPGRADE_PENDING = "本地升级尚未完成，请使用升级与维护的接续入口。"
UPGRADE_SERVICE_PENDING = "原程序和数据已恢复，后台启停状态待处理。请在“升级与维护”接续。"
UPGRADE_TERMINAL = {"committed", "rolled_back"}


def upgrade_path(config):
    return config.config_file.with_name("upgrade-state.json")


def upgrade_pending(config):
    record = read_state(config, upgrade_path(config))
    return bool(record and record.get("phase") not in UPGRADE_TERMINAL)


def upgrade_maintenance_notice(record):
    if record and record.get("phase") not in UPGRADE_TERMINAL:
        return UPGRADE_PENDING
    if record and record.get("phase") == "rolled_back" and record.get("service_pending"):
        return UPGRADE_SERVICE_PENDING
    return ""


def check_upgrade_maintenance(config):
    notice = upgrade_maintenance_notice(read_state(config, upgrade_path(config)))
    if notice:
        raise RuntimeError(notice)


def journal_path(config):
    return config.config_file.with_name("network-change.json")


def read_state(config, path):
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise RuntimeError("无法读取启动保护记录，请核对受保护的运行配置目录。") from None
    if not isinstance(record, dict) or record.get("installation_id") != config.require_installation_id():
        raise RuntimeError("启动保护记录与当前安装身份不匹配，请保留记录并核对配置。")
    return record


def data_path(config):
    return config.config_file.with_name("data-maintenance.json")


def archive_path(home):
    return home / "config" / "archive" / "state.json"


def permit_name(config, nonce, scope="network"):
    return f"Global\\YindaWebCenter-{scope}-start-{config.require_installation_id()}-{UUID(nonce).hex}"


@contextmanager
def one_start_permit(config, path, record, scope):
    nonce = uuid4().hex
    create = api("kernel32", "CreateEventW", wintypes.HANDLE, ctypes.c_void_p, wintypes.BOOL,
                 wintypes.BOOL, wintypes.LPCWSTR)
    # The backend can consume exactly one signal. It cannot signal this event.
    with security_attributes("D:P(A;;GA;;;SY)(A;;GA;;;BA)(A;;GA;;;OW)(A;;0x00100000;;;LS)") as attributes:
        handle = create(attributes, False, True, permit_name(config, nonce, scope))
        error = ctypes.get_last_error()
    if not handle or error == 183:
        if handle:
            close_handle(handle)
        raise RuntimeError("无法创建本次维护操作的启动许可。")
    try:
        atomic_write(path, json.dumps(record | {"nonce": nonce}, ensure_ascii=False))
        yield
    finally:
        close_handle(handle)


def network_start_permit(config, record, phase):
    return one_start_permit(config, journal_path(config),
                            record | {"phase": phase, "staged": network_snapshot(config)}, "network")


def consume_permit(config, record, scope):
    try:
        name = permit_name(config, record["nonce"], scope)
    except (KeyError, ValueError, TypeError, AttributeError):
        return False
    open_event = api("kernel32", "OpenEventW", wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    handle = open_event(0x00100000, False, name)  # SYNCHRONIZE
    if not handle:
        return False
    try:
        return wait(handle) == 0
    finally:
        close_handle(handle)


def consume_network_permit(config, record):
    return (record.get("phase") in {"verifying_apply", "verifying_restore"}
            and record.get("was_running") is True and record.get("staged") == network_snapshot(config)
            and consume_permit(config, record, "network"))


def install_path(config):
    return config.config_file.with_name("service-install.json")


def install_phase(config):
    record = read_state(config, install_path(config))
    if record is not None:
        if record.get("phase") == "verifying" and record.get("network") != network_snapshot(config):
            return "preparing"
        return record.get("phase") if record.get("phase") in {"preparing", "verifying", "complete"} else "preparing"
    if config.network_firewall:
        # 03-C2 could register an automatic service before its firewall step failed.
        try:
            history = json.loads(config.config_file.with_name("install-status.json").read_text(encoding="utf-8"))["events"]
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError):
            return "preparing"
        if not isinstance(history, list) or any(not isinstance(entry, dict) for entry in history):
            return "preparing"
        last = next((entry.get("state") for entry in reversed(history) if entry.get("step") == "install"), None)
        if last in {"failed", "running"}:
            return "preparing"
    return None


def write_install_phase(config, phase):
    record = {"installation_id": config.require_installation_id(), "phase": phase}
    if phase == "verifying":
        record["network"] = network_snapshot(config)
    atomic_write(install_path(config), json.dumps(record, ensure_ascii=False))


def check_backend_start(config):
    if path_present(archive_path(config.install_root)):
        raise RuntimeError(ARCHIVE_PENDING)
    if install_phase(config) == "preparing":
        raise RuntimeError(INSTALL_PENDING)
    record = read_state(config, journal_path(config))
    data = read_state(config, data_path(config))
    if upgrade_pending(config):
        upgrade = read_state(config, upgrade_path(config))
        if record is not None or data is not None or upgrade.get("phase") != "verifying" or not consume_permit(config, upgrade, "upgrade"):
            raise RuntimeError(UPGRADE_PENDING)
        return "upgrade"
    if record is not None and (data is not None or not consume_network_permit(config, record)):
        raise RuntimeError(NETWORK_PENDING)
    if data is None:
        return False
    if (data.get("phase") not in {"backup_ready", "target_ready", "rollback_ready"}
            or data.get("was_running") is not True or not consume_permit(config, data, "data")):
        raise RuntimeError(DATA_PENDING)
    return True


def check_other_maintenance(config, *, allow_data=False, allow_archive=False, allow_upgrade=False):
    if not allow_upgrade:
        check_upgrade_maintenance(config)
    if not allow_archive and path_present(archive_path(config.install_root)):
        raise RuntimeError(ARCHIVE_PENDING)
    if not allow_data and read_state(config, data_path(config)) is not None:
        raise RuntimeError(DATA_PENDING)
