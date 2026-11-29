"""Locate the installed PostgreSQL client without requiring a developer PATH."""
import os
from pathlib import Path
import shutil
import re
import subprocess


def installed_bin() -> str:
    if os.name == "nt":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\PostgreSQL\Installations") as root:
                for index in range(winreg.QueryInfoKey(root)[0]):
                    with winreg.OpenKey(root, winreg.EnumKey(root, index)) as key:
                        base = Path(winreg.QueryValueEx(key, "Base Directory")[0]) / "bin"
                        version = str(winreg.QueryValueEx(key, "Version")[0])
                        if version.startswith("17") and (base / "pg_dump.exe").is_file():
                            return str(base)
        except OSError:
            pass
    found = shutil.which("pg_dump")
    return str(Path(found).parent) if found else ""


def dump_executable(configured: str = "") -> Path:
    return client_executable("pg_dump", configured)


def client_executable(name: str, configured: str = "") -> Path:
    folder = configured or installed_bin()
    result = Path(folder) / (name + ".exe" if os.name == "nt" else name)
    if not folder or not result.is_file():
        raise RuntimeError(f"未找到 {name}，请选择 PostgreSQL 17 的 bin 文件夹。")
    from deployment.service import run
    version = run([result, "--version"], timeout=10)
    if version.returncode or not re.search(r"\b17\.", version.stdout):
        raise RuntimeError(f"{name} 需使用 PostgreSQL 17 版本，请重新选择工具文件夹。")
    return result.resolve()


def installation_status(configured: str = "", service_name: str = "") -> dict:
    """Tool/service inspection only; never authenticates against a business DB."""
    from deployment.service import run
    try:
        binary = dump_executable(configured)
    except Exception:
        return {"installed": False, "detail": "需要先安装 PostgreSQL 17，或在高级设置中选择其工具目录。", "pg_bin": configured}
    name = service_name or "postgresql-x64-17"
    try:
        result = run(["sc.exe", "query", name], timeout=5) if os.name == "nt" else None
    except (OSError, subprocess.TimeoutExpired):
        result = None
    registered = bool(result and result.returncode == 0)
    running = registered and "RUNNING" in result.stdout
    return {"installed": True, "pg_bin": str(binary.parent), "service_name": name if registered else "",
            "running": running, "detail": "已检测到 PostgreSQL 17，系统服务运行中。" if running else "已找到 PostgreSQL 17 工具。数据库连接将在部署时核实。"}
