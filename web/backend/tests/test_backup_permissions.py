"""Separate the Windows token check from the running-instance protection."""
from contextlib import nullcontext
import ctypes
import io
import os
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import server_entry
from deployment import backup_database, backup_files, windows_lock
from deployment.config import DeploymentConfig

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows maintenance token")


@pytest.fixture(autouse=True)
def preserve_process_environment():
    with patch.dict(os.environ):
        yield


@pytest.mark.parametrize(("action", "payload"), [
    ("backup", None), ("data-backup", None), ("data-restore", None),
    ("data-validate", None), ("data-preflight", '{"name":"selected","digest":"test"}'),
])
def test_ordinary_token_is_rejected_before_side_effects(tmp_path, monkeypatch, capsys, action, payload):
    cfg = DeploymentConfig(tmp_path / "program", tmp_path / "data", db_password="isolated-test-password")
    cfg.save()
    cfg.ensure_directories()
    previous = cfg.config_file.read_bytes()
    monkeypatch.setattr(ctypes.windll.shell32, "IsUserAnAdmin", lambda: False)
    monkeypatch.setattr(sys, "argv", ["server", "--config", str(cfg.config_file), f"--{action}"])
    if payload:
        monkeypatch.setattr(sys, "stdin", io.StringIO(payload))

    def forbid(*args, **kwargs):
        pytest.fail("permission check must precede config, database, tool and ACL access")

    monkeypatch.setattr(DeploymentConfig, "read_runtime", forbid)
    monkeypatch.setattr(backup_database, "connect_engine", forbid)
    monkeypatch.setattr(backup_database, "tools", forbid)
    monkeypatch.setattr(backup_files, "make_private", forbid)
    monkeypatch.setattr(windows_lock, "bind_tool_processes", forbid)
    assert server_entry.main() != 0
    assert "需要 Windows 管理员权限" in capsys.readouterr().out
    assert not list((cfg.data_root / "backups").iterdir())
    assert cfg.config_file.read_bytes() == previous


def test_read_only_backup_preflight_keeps_ordinary_access(tmp_path, monkeypatch, capsys):
    cfg = DeploymentConfig(tmp_path / "program", tmp_path / "data", db_password="isolated-test-password")
    cfg.save()
    cfg.ensure_directories()
    monkeypatch.setattr(ctypes.windll.shell32, "IsUserAnAdmin", lambda: False)
    monkeypatch.setattr(sys, "argv", ["server", "--config", str(cfg.config_file), "--data-preflight"])
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    monkeypatch.setattr(windows_lock, "bind_tool_processes", lambda: None)
    monkeypatch.setattr(backup_database, "backup_preflight", lambda c: 19 if c.installation_id == cfg.installation_id else 0)
    assert server_entry.main() == 0
    assert capsys.readouterr().out.strip() == "19"


def test_simulated_admin_enters_backup_but_respects_real_instance_mutex(tmp_path, monkeypatch, capsys):
    cfg = DeploymentConfig(tmp_path / "program", tmp_path / "data", db_password="isolated-test-password")
    cfg.save()
    cfg.ensure_directories()
    monkeypatch.setattr(ctypes.windll.shell32, "IsUserAnAdmin", lambda: True)
    monkeypatch.setattr(sys, "argv", ["server", "--config", str(cfg.config_file), "--backup"])
    monkeypatch.setattr(windows_lock, "bind_tool_processes", lambda: None)
    monkeypatch.setattr(windows_lock, "maintenance_lock", nullcontext)
    backed_up = []

    def backup(config):
        backed_up.append(config.installation_id)
        return config.data_root / "backups" / "test"

    monkeypatch.setattr(backup_database, "create_full_backup", backup)
    with server_entry.exclusive_instance(cfg):
        assert server_entry.main() != 0
        assert "启动互斥锁已存在" in capsys.readouterr().out
        assert not backed_up
    assert server_entry.main() == 0
    assert backed_up == [cfg.installation_id]
