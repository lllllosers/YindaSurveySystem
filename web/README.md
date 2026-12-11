# Web Center 开发入口

Web Center 使用 Vue、FastAPI 与 PostgreSQL，负责中心任务、在线录入、成果审核与管理。稳定维护使用 [`maintenance/web-v0.9`](https://github.com/lllllosers/YindaSurveySystem/tree/maintenance/web-v0.9)，开发使用对应功能分支。`main` 保存双端统一集成基线。以下命令适用于 Web 开发检出。

## 开发和验证

在仓库根目录准备 `web/backend/.venv`，依赖入口为 `web/backend/requirements-dev.txt`。使用独立开发 PostgreSQL，从 `web/backend/.env.example` 创建本机忽略文件 `web/backend/.env`。在 `web/frontend` 用 `npm ci` 安装前端依赖。

- 从仓库根运行 `web\run_dev.bat --check-only` 预检环境，再运行 `web\run_dev.bat` 启动。也可分别运行 `web\backend\run_backend.bat` 和 `web\frontend\run_frontend.bat`。
- `web\启动Web管理中心.bat` 使用 `web/build/console-native-venv/Scripts/python.exe` 启动源码控制台。可通过 `YINDA_WEB_CONSOLE_PYTHON` 指定现有解释器的绝对路径或相对于 `web/` 的路径。入口会检查 Python 和 PySide6 QtWidgets。`web\重置Web管理员密码.bat` 读取后端本机配置，用于获准的开发库账号维护。执行前核对数据库目标。
- 后端回归从仓库根执行 `run_tests.py web`。全量回归包含 Qt 控制台测试，使用同时安装后端测试和控制台依赖的解释器，例如现有 `web/build/console-native-venv/Scripts/python.exe`。显式配置隔离 PostgreSQL。前端在 `web/frontend` 执行 `npm test` 和 `npm run build`。
- 源码依赖 `shared/` 和 `templates/excel/`。任务和成果仍按双端兼容协议交换，保留 Desktop 历史任务与成果接续。

### B05-A 本机业务体验

功能分支 `feat/web-core-business` 使用迁移 `20261211_0215` 增加项目专班、分级授权和任务办理状态。管理员在「中心权限」授予中心分管领导角色。中心领导建立项目及专班并配置重要权限，处、所负责人在各自项目和单位范围内管理下级人员。通过注册审核的用户可启用为调查业务账号，再分配项目角色。

本机体验使用专用模拟库 `yinda_b05a_demo` 及本地忽略配置 `web/.runtime/b05a.env`。如果开发服务已经运行，可直接打开 [本机 Web 页面](http://127.0.0.1:8848)。需要重新启动时，从 Web 检出根目录运行：

```powershell
$env:YINDA_CONFIG_FILE = (Resolve-Path web/.runtime/b05a.env).Path
web\run_dev.bat
```

配置使用现有隔离 PostgreSQL 实例的本机端口 `55440` 和独立 `DATA_ROOT`。需要重新准备模拟数据时，先升级专用模拟库，再从 `web/backend` 用后端 venv 执行 `python -m app.cli.seed_b05a_demo`。脚本使用环境变量 `YINDA_B05A_DEMO_PASSWORD` 设置新建模拟账号的密码。

| 模拟账户 | 体验操作 |
| --- | --- |
| `b05a_admin` | 管理中心权限和账号 |
| `b05a_center` | 新建项目和默认批次，建立专班并配置重要权限，办理成果接收 |
| `b05a_lead` / `b05a_member` | 管理专班、下发处级任务；组长账号预置待下发草稿 |
| `b05a_dept` | 从「演示 · 待分派处级任务」分派所级子任务，确认所级办结 |
| `b05a_office` / `b05a_surveyor` | 接收所级任务，在线录入或下载 Desktop 任务包，开始办理并申请办结 |
| `b05a_outside` / `b05a_reader` | 检查其他水管所的任务隔离及项目只读权限 |

子任务沿用项目、批次和任务来源身份，并继承父任务冻结的单位、渠道、范围和调查表。任务详情可调整指定办理账号，操作记录保留调整前后的身份。成果可分批提交和入库，任务办结由发出任务的上级确认。既有项目和 Desktop 历史任务继续通过原有入口办理。旧工程按任务冻结范围提供候选 UID 查询 `GET /api/v1/survey-tasks/{task_uid}/engineering-assets`，按工程分派界面留待后续。

### B05-B 录入与审核体验

沿用上方开发配置、本机地址和 B05-A 模拟账号。迁移 `20261212_0216` 为调查记录保存提交快照、分级审核历史和工程身份。模拟项目预置任务「B05-B 演示 · 水管所录入与审核」及草稿、待专班审核、已退回、已入库记录。需要在专用模拟库补充案例时，从 `web/backend` 用后端 venv 执行 `python -m app.cli.seed_b05b_demo`。

1. 用 `b05a_surveyor` 从任务管理点「录入调查」，打开预置模拟渠段草稿，查看现场影像并提交。
2. 用 `b05a_dept` 在「在线记录审核」通过该记录。用 `b05a_lead` 完成末级审核，在「工程台账」打开该工程的正式调查记录。
3. 如需体验退回，从「已退回」的模拟渠段开始，由调查员补充后重新提交。处级和专班复审时可查看上一轮的审核意见。

项目可在处级、专班审核前启用所级内部审核。审核路线按提交时的项目配置冻结，退回后按新一轮提交重新确定。任务范围内可以选择已有工程，也可以登记新工程。已有工程跨调查批次沿用同一 UID，每批次保留独立调查记录。分级项目在任务下发或子任务分派中可以选择已有工程；使用 Web 录入选择其档案，旧版 Desktop 仍按原范围及调查表解释任务包。

在线照片和视频使用流式上传，`MAX_MEDIA_UPLOAD_BYTES` 默认 8 GiB，受数据盘空间和 `MIN_FREE_DISK_BYTES` 约束。Desktop 成果包继续使用独立的包容量配置和协议。末级审核校验影像完整性，入库保留工程档案、记录、分项评价及附件关联。任务通过显式办结流程收口，待补录、待审核或待入库的成果会阻止办结。

## Windows 试用交付和运维

当前试用交付为 [`web-v0.9.2`](https://github.com/lllllosers/YindaSurveySystem/tree/web-v0.9.2)，支持从 v0.9.0 直接升级和全新安装。2026-12-07，本机及甲方升级、甲方本办公室和跨办公室访问均通过模拟数据试用验收，正式生产需另行放行。`web-v0.9.0` 为历史试用版。`web-v0.9.1` 已撤回并停止分发，原包与故障记录归档保留。[试用指南](../docs/web/USER_TRIAL_GUIDE.md) · [交付资产及验收证据](../docs/web/SERVER_CONSOLE_V1_ACCEPTANCE.md#05-a3-v092-试用验收及阶段收口)

唯一正式部署路线是长期运行的 Windows 电脑、独立 PostgreSQL 17、以 LocalService 运行的 WinSW 后台服务和统一图形控制台。使用冻结包根目录的 `引大调查Web中心.exe` 管理。正式持久化目录直接包含 `config/`、`storage/`、`backups/`、`logs/` 和 `packages/`。候选包使用独立 Windows x64 Python 3.12 构建环境、官方 WinSW 2.12.0 x64 及许可证。生成前端 `dist` 后执行唯一构建入口 `web/build_formal_windows.py --winsw <WinSW-x64.exe>`。源码交付、便携构建及旧控制台兼容构建命令已退役。[部署操作说明](../docs/web/SERVER_CONSOLE_V1.md)

统一控制台支持安装、启停、日志诊断、完整备份和核验、同安装同结构恢复、卸载归档接续和本地完整 ZIP 升级。[备份与恢复操作](../docs/web/SERVER_CONSOLE_V1.md#完整备份与数据恢复) · [本地升级与失败接续](../docs/web/SERVER_CONSOLE_V1.md#本地升级与失败接续) · [候选包验收记录](../docs/web/SERVER_CONSOLE_V1_ACCEPTANCE.md) · [Windows 实机验收步骤](../docs/web/SERVER_CONSOLE_V1_WINDOWS_ACCEPTANCE.md) · [Web 业务验收](../docs/web/ACCEPTANCE.md) · [产物管理](../docs/architecture/BUILD_INPUTS.md)

控制台、独立升级执行程序和 Web 主体随版本演进。控制台、前端或后台单独变更，以及多组件一起变更，均通过同一个完整 ZIP 交付和升级。数据库结构相同时直接核验并保留业务数据。未来若有实际的结构或业务转换，随对应版本制定迁移与回退方案，必要时交付过渡版本。

日常升级只需在「升级与维护」选择负责人分发的完整 ZIP，按检查结果确认。独立窗口在控制台更新期间显示进度和结果。「运行与诊断」可直接打开日志目录并导出脱敏诊断。普通用户可以在获准的数据目录读取和复制工作资料。

正式环境检查使用控制台「运行与诊断」。原源码交付的生产预检已由该入口取代。

## 后续工作

03-A 已正式验收。独立复审通过，R05 冻结任务附表合同、R06 正式配置边界、R07 源码控制台入口均已关闭，本地工程卫生验收通过。[03-A 验收记录](../docs/web/SERVER_CONSOLE_V1_ACCEPTANCE.md#2026-11-28-03-a-正式验收)

| 阶段 | 当前安排 |
| --- | --- |
| 03-B | 完善统一控制台，验证隔离运行并构建 Windows x64 试用包。 |
| 03-C1 | DEP-002 和 DEF-002 的软件整改已通过定向源码审查。现场原 `FileNotFoundError` 调用位置及真实服务综合就绪仍待核对。 |
| 03-C2 | R08、R09 软件整改通过定向复审。真实 Windows 防火墙、服务切换和甲方路由器复测留待隔离实机。 |
| 04 | 控制台专项完成。03-C 综合实机通过全新安装、本机及局域网访问、备份恢复、A→B→C 升级与重启自启。DEF-005 已关闭。 |
| 05-A | v0.9.2 试用验收已收口。网络异常人工模拟由负责人豁免，技术证据继续保留。 |
| G04 | 双端集成验证收口。管理员冻结备份与恢复实机验证列入 v0.9.3 待办。[G04 验证记录](../docs/web/SERVER_CONSOLE_V1_ACCEPTANCE.md#g04-双端集成验证收口) |
| 05-1-B05-A | 已获负责人阶段性认可。数据库回退实跑及必要独立复审列入正式集成前待办。 |
| 05-1-B05-B | 在线调查、已有工程复用及分级审核，在本机模拟环境体验。正式成果修订、历史接续及综合统计留待 B05-C。 |
| 05-3 | v0.9.3 拟进行大文件与多媒体成果适配，实施范围待专项确定。[后续候选需求](../docs/web/SERVER_CONSOLE_V1_ACCEPTANCE.md#后续版本候选需求) |
| 06 | 正式生产验收与负责人放行。 |

| 待办 | 后续验证方向 |
| --- | --- |
| R01 · 服务与就绪归属 | 统一就绪判定的基础实现已通过源码审查。03-C 实测 SCM 服务归属与生命周期、WinSW 进程树、LocalService 权限、Web 和数据库健康响应，并验证注销、重启自启和其他电脑访问。 |
| R02 · 备份前后状态 | 备份前确认业务写入已停，恢复服务后验证网页和数据库实际就绪。 |
| R03 · 实机访问权限 | 在目标 Windows 环境核对 LocalService 和日常用户的 ACL，确认运行配置、成果、备份及日志各有正确权限。 |
| R04 · 卸载与归档状态 | 核对卸载、数据归档、失败重试以及控制台重新启动后显示的状态与实际一致。 |

Web 软件版本以 `web/branding.py` 的 `WEB_VERSION` 为准。修复递增修订号，较大功能调整递增次版本。Desktop 和调查数据协议各自独立。构建参数显式声明升级代次和受支持的来源构建，正式投产再确定 v1.0.0。[构建及打包步骤](../docs/web/SERVER_CONSOLE_V1.md#开发机构建)
