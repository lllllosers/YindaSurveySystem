"""Structured upgrade evidence. Never serialize exception text or command arguments."""
from contextlib import contextmanager
from datetime import datetime
import json
from pathlib import Path
import subprocess
import traceback


def diagnostic_fields(event):
    """Do not copy arbitrary fields from an older or damaged journal."""
    allowed = ("event", "time", "phase", "operation", "kind", "type", "errno", "winerror", "returncode",
               "address", "port", "bind_reason")
    result = {key: event[key] for key in allowed if key in event and isinstance(event[key], (str, int, type(None)))}
    locations = event.get("location")
    if isinstance(locations, list):
        result["location"] = [{key: frame[key] for key in ("module", "line", "call")
                               if key in frame and isinstance(frame[key], (str, int))}
                              for frame in locations[:6] if isinstance(frame, dict)]
    return result


class UpgradeStepError(RuntimeError):
    def __init__(self, step, error):
        super().__init__(step)
        self.step = step
        self.error = error


@contextmanager
def step(name):
    try:
        yield
    except UpgradeStepError:
        raise
    except Exception as error:
        raise UpgradeStepError(name, error) from error


def failure_info(error, phase, operation):
    if isinstance(error, UpgradeStepError):
        operation, error = error.step, error.error
    frames = traceback.extract_tb(error.__traceback__)[-6:]
    code = getattr(error, "returncode", None)
    kind = ("launch" if isinstance(error, OSError) and any(frame.name in {"_execute_child", "Popen"} for frame in frames)
            else "command" if isinstance(code, int) or isinstance(error, subprocess.TimeoutExpired)
            else "readback" if operation == "核对服务配置" else "operation")
    return {"time": datetime.now().astimezone().isoformat(), "phase": phase, "operation": operation,
            "kind": kind, "type": type(error).__name__, "errno": getattr(error, "errno", None),
            "winerror": getattr(error, "winerror", None), "returncode": code,
            **{key: getattr(error, key) for key in ("address", "port", "bind_reason") if hasattr(error, key)},
            "location": [{"module": Path(frame.filename).name, "line": frame.lineno, "call": frame.name}
                         for frame in frames]}


def write_failure(work, label, evidence):
    from deployment.backup_files import safe_path
    try:
        path = work / "diagnostics.jsonl"
        safe_path(path, missing=True)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"event": label, **evidence}, ensure_ascii=False) + "\n")
    except (OSError, RuntimeError):
        # The authoritative failure record is persisted with the upgrade state.
        pass


def export_report(home, destination):
    """Export only known diagnostic fields. Runtime settings and raw logs stay out."""
    import re
    from deployment.backup_files import safe_path
    from deployment.config import DeploymentConfig
    from deployment.service import ServiceManager
    from deployment.upgrade_handoff import paths, status
    from deployment.upgrade_package import installed_manifest

    config = DeploymentConfig.load(home)
    service = ServiceManager(config).status()
    result = {"generated_at": datetime.now().astimezone().isoformat(),
              "service": {key: service[key] for key in ("owned", "automatic", "delayed", "state", "pid",
                                                        "win32_exit", "service_exit", "query_exit") if key in service}}
    try:
        manifest, _ = installed_manifest(home, legacy=True)
        result["build"] = manifest["source_commit"]
        result["database_revision"] = manifest["upgrade"]["alembic"]
    except (OSError, RuntimeError, ValueError):
        result["build"] = None
    record = status(config)
    if record:
        result["upgrade"] = {key: record[key] for key in ("token", "phase", "updated_at", "service_pending") if key in record}
        for source in ("first_failure", "recovery_failure"):
            if isinstance(record.get(source), dict):
                result["upgrade"][source] = diagnostic_fields(record[source])
        log = paths(config, record) / "diagnostics.jsonl"
        if safe_path(log, missing=True) is not None:
            with log.open("rb") as stream:
                stream.seek(max(0, log.stat().st_size - 65536))
                lines = stream.read().splitlines()
            events = []
            for line in lines:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict) and re.fullmatch(r"upgrade|recovery|history|handoff|entry", str(event.get("event"))):
                    events.append(diagnostic_fields(event))
            result["events"] = events
    if not destination.is_absolute() or destination.is_relative_to(config.data_root) or destination.is_relative_to(config.install_root):
        raise ValueError("请在本系统目录之外选择诊断报告保存位置。")
    safe_path(destination, missing=True)
    with destination.open("x", encoding="utf-8") as output:
        json.dump(result, output, ensure_ascii=False, indent=2)
    return "脱敏诊断已保存，可直接发送此文件。"
