# Windows 统一控制台

正式部署方向和实际操作见 [Windows 部署说明](https://github.com/lllllosers/YindaSurveySystem/blob/develop/web/docs/web/SERVER_CONSOLE_V1.md)。

| 职责 | 现行入口 |
| --- | --- |
| 图形界面与安装向导 | `web/launcher.py` 与 `web/server_setup.py`，同一个 Windows 控制台 |
| 运维操作 | `web/server_console_core.py` 的 `ServerManager`，调用 `web/deployment/` |
| 后台进程及维护命令 | `web/server_entry.py`，由 WinSW 托管后台服务，独立 PostgreSQL 17 由其自身服务运行 |
| 完整候选包 | `web/build_formal_windows.py`，根目录交付一个图形入口，后台 EXE 放在 `service/` |

独立 PG17 安装后，控制台负责应用库接入、应用服务、诊断及停写备份。旧便携数据库及计划任务属于历史部署路线。配套的[实机验收步骤](SERVER_CONSOLE_V1_WINDOWS_ACCEPTANCE.md)和[记录模板](SERVER_CONSOLE_V1_WINDOWS_ACCEPTANCE_RECORD.md)随候选包提供。
