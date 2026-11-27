# Web Center 开发入口

Web Center 使用 Vue、FastAPI 与 PostgreSQL，负责中心任务、在线录入、成果审核与管理。开发和测试在 [`develop/web`](https://github.com/lllllosers/YindaSurveySystem/tree/develop/web) 集成，尚未获正式生产发布许可。在该分支执行以下命令。

## 开发和验证

在仓库根目录准备 `web/backend/.venv`，依赖入口为 `web/backend/requirements-dev.txt`。使用独立开发 PostgreSQL，从 `web/backend/.env.example` 创建本机忽略文件 `web/backend/.env`。在 `web/frontend` 用 `npm ci` 安装前端依赖。

- 从仓库根运行 `web\run_dev.bat --check-only` 预检环境，再运行 `web\run_dev.bat` 启动。也可分别运行 `web\backend\run_backend.bat` 和 `web\frontend\run_frontend.bat`。
- 后端回归从仓库根使用 `web/backend/.venv/Scripts/python.exe run_tests.py web`。按测试要求显式配置隔离 PostgreSQL，禁止指向生产库。前端在 `web/frontend` 执行 `npm test` 和 `npm run build`。
- 源码依赖 `shared/` 和 `templates/excel/`。任务和成果仍按双端兼容协议交换，保留 Desktop 历史任务与成果接续。

## Windows 候选包和运维

正式部署方向是长期运行的 Windows 电脑、独立 PostgreSQL 17、WinSW 后台服务和唯一图形控制台。控制台源码入口为 `web/launcher.py`，使用冻结包根目录的 `引大调查Web中心.exe` 执行管理。候选包使用独立 Windows x64 Python 3.12 构建环境、官方 WinSW 2.12.0 x64 及许可证，先生成前端 `dist`，再执行 `web/build_formal_windows.py --winsw <WinSW-x64.exe>`。具体步骤、构建依赖和输入校验见[部署操作说明](https://github.com/lllllosers/YindaSurveySystem/blob/develop/web/docs/web/SERVER_CONSOLE_V1.md)。旧源码和便携部署说明保存在历史资料中。

当前支持安装、启停、立即备份和日志诊断。恢复与本地版本升级仍待落实。业务验收见 [Web 业务验收](https://github.com/lllllosers/YindaSurveySystem/blob/develop/web/docs/web/ACCEPTANCE.md)。构建输入及候选包保留口径见[产物管理](../docs/architecture/BUILD_INPUTS.md)。技术证据见[候选包验收记录](https://github.com/lllllosers/YindaSurveySystem/blob/develop/web/docs/web/SERVER_CONSOLE_V1_ACCEPTANCE.md)，管理员安装、服务账户、注销、重启和外机访问见 [Windows 实机验收步骤](https://github.com/lllllosers/YindaSurveySystem/blob/develop/web/docs/web/SERVER_CONSOLE_V1_WINDOWS_ACCEPTANCE.md)。

## 后续工作

先整理当前部署和候选包入口，统一处理独立源码审查中的运行与数据保护问题，再开展恢复、升级和正式实机验收。本阶段只记录处置方向。

| 待办 | 后续验证方向 |
| --- | --- |
| R01 · 服务与就绪归属 | 统一核对 SCM 注册、监听及 HTTP 健康响应属于同一个安装实例。 |
| R02 · 备份前后状态 | 备份前确认业务写入已停，恢复服务后验证网页和数据库实际就绪。 |
| R03 · 实机访问权限 | 在目标 Windows 环境核对 LocalService 和日常用户的 ACL，确认运行配置、成果、备份及日志各有正确权限。 |
| R04 · 卸载与归档状态 | 核对卸载、数据归档、失败重试以及控制台重新启动后显示的状态与实际一致。 |
