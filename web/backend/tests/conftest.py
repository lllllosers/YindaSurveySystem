"""Isolate ACL handling where real database tests simulate an elevated console."""
import ctypes
import os
from pathlib import Path

import pytest


@pytest.fixture
def isolated_maintenance_acl(monkeypatch):
    if os.name != "nt" or ctypes.windll.shell32.IsUserAnAdmin():
        return lambda command: command

    from deployment import data_maintenance, service

    def skip_acl(*args, **kwargs):
        pass

    monkeypatch.setattr(service, "protect_config_acl", skip_acl)
    monkeypatch.setattr(data_maintenance, "protect_config_acl", skip_acl)
    web = str(Path(__file__).resolve().parents[2])
    launch = (
        "import ctypes, runpy, sys; "
        f"sys.path.insert(0, {web!r}); "
        "from deployment import service; "
        "service.protect_config_acl = lambda *args, **kwargs: None; "
        "ctypes.windll.shell32.IsUserAnAdmin = lambda: True; "
        "sys.argv.pop(0); runpy.run_path(sys.argv[0], run_name='__main__')"
    )

    def command_without_acl(command):
        return [command[0], "-c", launch, *command[1:]]

    original = service.ServiceManager.server_command
    monkeypatch.setattr(service.ServiceManager, "server_command",
                        lambda self, *args: command_without_acl(original(self, *args)))
    return command_without_acl
