"""Single console operations facade; deployment adapters never form a second console."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import shutil
import sys

from deployment.config import DeploymentConfig, atomic_write, safe_error
from deployment.backup_files import PENDING, VERIFIED, history, verify_selected
from deployment.service import ServiceManager, lan_ipv4, probe_health, probe_installation_health, run
from deployment.startup_state import (ARCHIVE_PENDING, DATA_PENDING, INSTALL_PENDING, NETWORK_PENDING,
    check_other_maintenance, check_upgrade_maintenance, data_path, install_phase, journal_path, read_state, write_install_phase)
from deployment.uninstall_archive import finish_moved, read_archive, result_for
from deployment.windows_lock import exclusive_maintenance
from branding import product_version

CONSOLE_VERSION = product_version()


def resolve_home() -> Path:
    return Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent


def tail(path: Path, lines: int = 100) -> str:
    if not path.is_file():
        return "暂无日志。"
    with path.open("rb") as source:
        source.seek(0, 2)
        source.seek(max(0, source.tell() - 65536))
        return "\n".join(source.read().decode("utf-8", errors="replace").splitlines()[-lines:])


class ServerManager:
    def __init__(self, home: Path | None = None):
        self.home = (home or resolve_home()).resolve()

    @property
    def config(self) -> DeploymentConfig | None:
        record = read_archive(self.home)
        if record and (record["phase"] in {"archived", "retained"}
                       or (record["phase"] == "moving" and not Path(record["source"]).exists())):
            return None
        try:
            (self.home / "config/deployment.json").stat()
        except FileNotFoundError:
            return None
        return DeploymentConfig.load(self.home)

    def require_config(self) -> DeploymentConfig:
        config = self.config
        if config is None:
            raise RuntimeError("请先完成首次安装。")
        return config

    def stable_config(self, *, allow_data=False, allow_archive=False) -> DeploymentConfig:
        config = self.require_config()
        check_other_maintenance(config, allow_data=allow_data, allow_archive=allow_archive)
        if read_state(config, journal_path(config)) is not None:
            raise RuntimeError(NETWORK_PENDING)
        return config

    def _log(self, message: str, name: str = "operations") -> None:
        config = self.config
        if config:
            folder = config.data_root / "logs"
            folder.mkdir(parents=True, exist_ok=True)
            with (folder / f"{name}.log").open("a", encoding="utf-8") as output:
                output.write(datetime.now().astimezone().isoformat() + " " + message + "\n")

    @exclusive_maintenance
    def _control(self, action: str) -> str:
        try:
            if action == "stop":
                config = self.require_config()
                check_upgrade_maintenance(config)
            else:
                config = self.stable_config()
            if action != "stop" and install_phase(config) in {"preparing", "verifying"}:
                raise RuntimeError(INSTALL_PENDING)
            message = ServiceManager(config).control(action)
            self._log(message)
            return message
        except Exception as exc:
            try:
                self._log(safe_error(exc))
            except OSError:
                pass
            raise

    def start(self):
        return self._control("start")

    def stop(self):
        return self._control("stop")

    def restart(self):
        return self._control("restart")

    @exclusive_maintenance
    def install(self):
        try:
            return ServiceManager(self.stable_config()).install()
        except Exception as exc:
            try:
                self._log(safe_error(exc))
            except OSError:
                pass
            raise

    @exclusive_maintenance
    def uninstall(self):
        return ServiceManager(self.stable_config(allow_archive=True)).uninstall()

    @exclusive_maintenance
    def retry_archive(self):
        record = read_archive(self.home)
        if not record:
            raise RuntimeError("没有待处理的卸载归档。")
        if record["phase"] in {"archived", "retained"}:
            return result_for(record)
        if record["phase"] == "moving" and self.config is None:
            prior = DeploymentConfig(self.home, Path(record["source"]), installation_id=record["installation_id"])
            manager = ServiceManager(prior)
            if manager.status()["state"] != "absent":
                raise RuntimeError("出现同名服务，请核对实际归属并保留归档目录。")
            manager.recover_residual()
            if finish_moved(self.home, record):
                return result_for(record)
        return ServiceManager(self.stable_config(allow_archive=True)).retry_archive()

    @exclusive_maintenance
    def repair_data_permissions(self):
        manager = ServiceManager(self.stable_config())
        state = manager.status()
        if state["state"] != "absent" and not state["owned"]:
            raise RuntimeError("当前服务属于其他安装目录，请从对应目录运行控制台。")
        return manager.repair_data_permissions()

    @exclusive_maintenance
    def recheck(self, *, progress=None):
        from deployment.installer import recheck
        return recheck(self.stable_config(), progress)

    @exclusive_maintenance
    def retry_startup(self):
        manager = ServiceManager(self.stable_config())
        try:
            status = manager.status()
            if status["state"] == "running" and status["owned"]:
                if install_phase(manager.config) == "preparing":
                    manager.control("stop")
                else:
                    try:
                        manager.verify_install_firewall()
                    except (RuntimeError, OSError, ValueError):
                        write_install_phase(manager.config, "preparing")
                        manager.control("stop")
                    else:
                        message = manager.control("start")
                        manager.finish_install()
                        return message
                status = manager.status()
            if status["state"] != "absent" and (not status["owned"] or status["state"] != "stopped"):
                raise RuntimeError("服务不属于本安装，或尚未停止。请先刷新服务状态。")
            manager.recover_residual()
            manager.check_port()
            manager.install()
            message = manager.control("start")
            manager.finish_install()
            return message
        except Exception as exc:
            try:
                self._log("接续服务启动失败：" + safe_error(exc))
            except OSError:
                pass
            raise

    @exclusive_maintenance
    def install_autostart(self):
        config = self.stable_config()
        if install_phase(config) in {"preparing", "verifying"}:
            raise RuntimeError(INSTALL_PENDING)
        message = ServiceManager(config).install_autostart()
        self._log(message)
        return message

    @exclusive_maintenance
    def preflight(self) -> dict:
        config = self.require_config()
        result = json.loads(ServiceManager(config).server_action("--diagnose"))
        result["checked_at"] = datetime.now().astimezone().isoformat()
        atomic_write(config.data_root / "config/preflight.status.json", json.dumps(result, ensure_ascii=False, indent=2))
        self._log("\n".join(f"{row['level']}: {row['name']} · {row['detail']}" for row in result["checks"]), "preflight")
        return result

    @exclusive_maintenance
    def backup(self, *, progress=None) -> str:
        from deployment.data_maintenance import full_backup
        config = self.stable_config()
        if install_phase(config) in {"preparing", "verifying"}:
            raise RuntimeError(INSTALL_PENDING)
        try:
            result = full_backup(ServiceManager(config), progress)
        except Exception as exc:
            self.log_data_result(safe_error(exc))
            raise
        self.log_data_result(result)
        return result

    def log_data_result(self, message):
        try:
            self._log(message, "backup")
        except (OSError, ValueError, RuntimeError):
            pass

    @exclusive_maintenance
    def verify_backup(self, name, *, progress=None):
        if progress:
            progress("正在读取并计算数据库备份和业务文件的 SHA-256")
        manifest, _ = verify_selected(self.stable_config(), name)
        return f"完整性核验通过。已核对数据库备份与 {len(manifest['files']) - 1} 个业务文件。"

    @exclusive_maintenance
    def restore_data(self, name, digest, *, progress=None):
        from deployment.data_maintenance import restore
        config = self.stable_config()
        if install_phase(config) in {"preparing", "verifying"}:
            raise RuntimeError(INSTALL_PENDING)
        try:
            result = restore(ServiceManager(config), name, digest, progress)
        except Exception as exc:
            self.log_data_result(safe_error(exc))
            raise
        self.log_data_result(result)
        return result

    @exclusive_maintenance
    def recover_data(self, *, rollback=False, progress=None):
        from deployment.data_maintenance import recover
        result = recover(ServiceManager(self.stable_config(allow_data=True)), rollback=rollback, progress=progress)
        self.log_data_result(result)
        return result

    @exclusive_maintenance
    def deploy(self, config, mode, username, password, database_admin=None, *, progress=None):
        from deployment.installer import deploy
        if read_archive(self.home) or read_archive(config.install_root):
            raise RuntimeError(ARCHIVE_PENDING)
        existing = self.config
        if existing:
            check_other_maintenance(existing)
        try:
            message = deploy(self.home, config, mode, username, password, database_admin=database_admin, progress=progress)
        except Exception:
            if (config.install_root / "config/deployment.json").is_file():
                self.home = config.install_root
            raise
        self.home = config.install_root
        self._log(message["message"])
        return message

    def backup_status(self, config, rows=None) -> dict:
        return next((item for item in (history(config) if rows is None else rows) if item["integrity"] in {PENDING, VERIFIED}
                     and item["recoverable"]), {})

    def status(self) -> dict:
        config = self.config
        result = {"config": config, "addresses": lan_ipv4(), "version": CONSOLE_VERSION, "checked_at": datetime.now().strftime("%H:%M:%S")}
        archive = read_archive(self.home)
        result["archive"] = result_for(archive) if archive else None
        if not config:
            return result
        manager = ServiceManager(config)
        readiness = manager.check_readiness()
        rows = history(config)
        result.update(service=readiness["service"], web=readiness["ready"], readiness=readiness["reason"], lan_ready=readiness.get("lan_ready"),
            probes=readiness.get("probes", []),
            backup=self.backup_status(config, rows), backups=rows,
            urls=[] if readiness.get("lan_ready") is False else self.access_urls(config, result["addresses"]))
        result["data_recovery"] = read_state(config, data_path(config))
        result["network_recovery"] = config.config_file.with_name("network-change.json").is_file()
        result["service_install_pending"] = install_phase(config) in {"preparing", "verifying"}
        from deployment import upgrade_handoff
        from deployment.startup_state import UPGRADE_PENDING, upgrade_maintenance_notice
        from deployment.upgrade_package import MANIFEST, installed_manifest
        result["upgrade"] = upgrade_handoff.status(config)
        result["upgrade_history"] = upgrade_handoff.history(config)
        if (self.home / MANIFEST).is_file():
            try:
                result["installed"], _ = installed_manifest(self.home, legacy=True)
            except (OSError, RuntimeError, ValueError):
                result["installed"] = {}
        if result["network_recovery"] or result["service_install_pending"]:
            result.update(web=False, readiness=NETWORK_PENDING if result["network_recovery"] else INSTALL_PENDING)
        if result["archive"] or result["data_recovery"]:
            result.update(web=False, readiness=ARCHIVE_PENDING if result["archive"] else DATA_PENDING)
        upgrade_notice = upgrade_maintenance_notice(result["upgrade"])
        if upgrade_notice == UPGRADE_PENDING:
            result.update(web=False, readiness=UPGRADE_PENDING)
        elif upgrade_notice:
            result["readiness"] = f"{upgrade_notice} {result['readiness']}"
        try:
            result["database"] = json.loads(manager.server_action("--status"))
        except Exception as exc:
            result["database"] = {"connected": False, "detail": safe_error(exc)}
        result["postgres_service"] = "未指定服务名"
        if config.postgres_service_name:
            query = run(["sc.exe", "query", config.postgres_service_name])
            result["postgres_service"] = "运行中" if query.returncode == 0 and "RUNNING" in query.stdout else "未确认运行"
        try:
            result["preflight"] = json.loads((config.data_root / "config/preflight.status.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            result["preflight"] = {}
        result["disk"] = f"{shutil.disk_usage(config.data_root).free / 1024**3:.1f} GB"
        result["public"] = "未配置"
        if config.public_base_url:
            probe = probe_health(config.public_base_url.rstrip("/"), "/api/v1/health", config.require_installation_id())
            result["public"] = "本机检查通过" if probe["ok"] else "未验证通过"
        return result

    @staticmethod
    def access_urls(config, addresses):
        from deployment.network import access_addresses
        return access_addresses(config, addresses).get("office", "").splitlines()

    def logs(self, name: str) -> str:
        root = self.require_config().data_root / "logs"
        if name in {"operations", "preflight", "backup", "install", "startup-probes"}:
            return tail(root / f"{name}.log")
        files = sorted((p for p in root.glob("*.log") if p.stem not in {"operations", "preflight", "backup", "install", "startup-probes"}), key=lambda p: p.stat().st_mtime, reverse=True)[:3]
        return "\n\n".join(p.name + "\n" + tail(p) for p in files) or "暂无服务日志。"

    def network_status(self):
        from deployment.network import access_addresses, matching_adapter, verification_key
        from deployment.service import port_bind_error
        from deployment.windows_network import Firewall, network_adapters, rule_spec, same_rule
        import psutil

        config = self.config
        result = {"adapters": [], "config": config}
        try:
            adapters = result["adapters"] = network_adapters()
        except (OSError, RuntimeError, ValueError) as exc:
            adapters = []
            result["adapter_error"] = safe_error(exc)
        if not config:
            return result
        manager = ServiceManager(config)
        journal = read_state(config, journal_path(config))
        result.update(addresses=access_addresses(config, [adapter.address for adapter in adapters]),
                      stale=config.network_mode == "lan" and not matching_adapter(config, adapters),
                      recovery=journal is not None, recovery_phase=journal.get("phase") if journal else None,
                      install_pending=install_phase(config) in {"preparing", "verifying"})
        try:
            result["sockets"] = sorted({f"{item.laddr.ip}:{item.laddr.port}" for item in psutil.net_connections(kind="tcp4")
                                        if item.status == psutil.CONN_LISTEN and item.laddr.port == config.web_port})
        except (OSError, psutil.Error):
            result["sockets"] = None
        health = manager.check_readiness()
        result["service"] = health["service"]
        result["lan_ready"] = health.get("lan_ready")
        if health.get("lan_ready") is False:
            for key in ("office", "cross"):
                result["addresses"].pop(key, None)
        if health["service"].get("owned") and health["service"].get("state") == "stopped":
            result["binding_errors"] = [str(manager.bind_failure(host, error)) for host in config.listen_addresses
                                        if (error := port_bind_error(host, config.web_port)) is not None]
        result["local_ok"] = all(probe["ok"] for probe in (health["probes"] or probe_installation_health(config)))
        try:
            actual = Firewall(config, manager.server).read()
            expected = rule_spec(config, adapters) if config.network_firewall else None
            result["firewall"] = (("发现未启用配置的本安装专属规则" if actual else "未配置本安装专属规则") if not config.network_firewall else
                                  "专属规则已匹配且在 Windows 活动策略中" if same_rule(actual, expected) and actual.get("active") else
                                  "专属规则缺失、范围不符或 Windows 未确认生效")
            result["rule_present"] = actual is not None
        except (OSError, ValueError, RuntimeError) as exc:
            result["firewall"] = "无法确认专属规则。" + safe_error(exc)
        result["verification"] = {}
        record_path = config.config_file.with_name("network-verification.json")
        try:
            record = json.loads(record_path.read_text(encoding="utf-8"))
            if record.get("key") == verification_key(config, adapters):
                result["verification"] = record.get("checks", {})
        except (OSError, ValueError, AttributeError):
            pass  # An unreadable optional verification record does not establish access.
        return result

    @exclusive_maintenance
    def apply_network(self, values, expected, *, repair=False):
        from deployment.network_change import apply_network
        config = self.stable_config()
        if install_phase(config) in {"preparing", "verifying"}:
            raise RuntimeError(INSTALL_PENDING)
        return apply_network(config, values, expected, repair=repair)

    @exclusive_maintenance
    def recover_network(self):
        from deployment.network_change import restore_network
        config = self.require_config()
        check_other_maintenance(config)
        return restore_network(config)

    @exclusive_maintenance
    def record_network(self, kind, address, expected_key):
        from deployment.network import access_addresses, verification_key
        from deployment.network_change import journal_path
        from deployment.windows_network import network_adapters
        config = self.stable_config()
        if journal_path(config).is_file():
            raise RuntimeError("网络配置尚待恢复，暂不能记录外机可达性。")
        adapters = network_adapters()
        key = verification_key(config, adapters)
        addresses = access_addresses(config, [adapter.address for adapter in adapters])
        if kind not in {"office", "cross"} or addresses.get(kind) != address or "\n" in address or key != expected_key:
            raise ValueError("网络配置或网卡已变化，请刷新后重新在其他电脑验证。")
        path = config.config_file.with_name("network-verification.json")
        record = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        if record.get("key") != key:
            record = {"key": key, "checks": {}}
        record["checks"][kind] = {"address": address, "time": datetime.now().astimezone().isoformat()}
        atomic_write(path, json.dumps(record, ensure_ascii=False))
        return "已保存人工验证记录。"
