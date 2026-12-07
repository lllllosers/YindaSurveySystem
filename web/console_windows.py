"""Native console ownership, activation and elevation on Windows."""
import ctypes
from ctypes import wintypes
from hashlib import sha256
import os
import subprocess
import sys
import time

from deployment.config import DeploymentConfig
from deployment.windows_lock import acquire_mutex, api, close_handle, release_mutex, security_attributes, wait


def request_elevation(home, *, first_upgrade=False):
    elevate = api("shell32", "ShellExecuteW", ctypes.c_void_p, wintypes.HWND, wintypes.LPCWSTR,
                  wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int)
    parameters = subprocess.list2cmdline(["--home", str(home)] + (["--first-upgrade"] if first_upgrade else []))
    outcome = elevate(None, "runas", sys.executable, parameters, None, 1)
    return bool(outcome and outcome > 32)


class ConsoleAlreadyOpen(RuntimeError):
    pass


class ConsoleInstance:
    def __init__(self, *, source=False):
        self.source = source
        self.prefix = "YindaWebCenter-console-source" if source else "YindaWebCenter-console"
        self.handles = {}

    def claim(self, home):
        keys = ["path-" + sha256(os.path.normcase(str(home.resolve())).encode()).hexdigest()]
        try:
            keys.append("id-" + DeploymentConfig.load(home).require_installation_id())
        except (OSError, ValueError, KeyError, TypeError):
            pass  # A missing or unreadable configuration still reserves its canonical program path.
        added = []
        try:
            for key in keys:
                name = f"{self.prefix}-{key}"
                if name in self.handles:
                    continue
                mutex = acquire_mutex("Global\\" + name, source=self.source)
                if not mutex:
                    raise ConsoleAlreadyOpen("" if self.activate(name) else
                                             "此安装的控制台已在运行，但无法在当前 Windows 会话激活。请返回原会话。")
                try:
                    event = self.create_event(name)
                except OSError:
                    release_mutex(mutex)
                    raise
                self.handles[name] = mutex, event
                added.append(name)
            return added
        except Exception:
            self.release(added)
            raise

    def create_event(self, name):
        create = api("kernel32", "CreateEventW", wintypes.HANDLE, ctypes.c_void_p, wintypes.BOOL,
                     wintypes.BOOL, wintypes.LPCWSTR)
        with security_attributes("D:(A;;GA;;;SY)(A;;GA;;;BA)(A;;GA;;;OW)(A;;0x0002;;;AU)") as attributes:
            event = create(attributes, False, False, "Local\\" + name)
            error = ctypes.get_last_error()
        if not event:
            raise ctypes.WinError(error)
        return event

    @staticmethod
    def activate(name):
        open_event = api("kernel32", "OpenEventW", wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
        signal = api("kernel32", "SetEvent", wintypes.BOOL, wintypes.HANDLE)
        for _ in range(5):
            event = open_event(0x0002, False, "Local\\" + name)
            if event:
                try:
                    return bool(signal(event))  # The only message means show the window.
                finally:
                    close_handle(event)
            time.sleep(0.05)
        return False

    def activation_requested(self):
        return any(wait(event) == 0 for _, event in self.handles.values())

    def release(self, names):
        for name in reversed(list(names)):
            mutex, event = self.handles.pop(name)
            close_handle(event)
            release_mutex(mutex)
