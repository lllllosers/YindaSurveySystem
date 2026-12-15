# 产品与公共核心边界

`desktop → shared ← web`。禁止产品互相导入，禁止 shared 导入 Desktop/Web、Qt、FastAPI、SQLAlchemy 或数据库 adapter。

shared/forms/engineering 保存 14 张正式表的身份、字段、分区、位置、评价顺序和原表 Excel mapping。Desktop 的 forms/engineering 是 extension：添加 list_definition、summary_export_definition、固定列宽、按钮和查询绑定。Web 直接读 shared registry。

shared/evaluation 保存 14 套原样评价标准；shared/export 使用 openpyxl，从显式 record、record_data、evaluation_map 和 ownership/canal_lineage 输入渲染。SQLite 读取在 Desktop adapter 中，PostgreSQL/snapshot 读取在 Web adapter 中。

shared/protocol 维护 .ydtask/.ydresult 协议。shared/master_data 的 loader 只读取 JSON。Desktop 常量、稳定 UID、5 处、20 所、68 渠和 63 个分管范围由现有等价测试保护。待确认的骨干渠分段以获批业务资料为准。

测试属于 desktop/tests、shared/tests、web/backend/tests。shared-only checkout 另含 templates，Desktop sparse 包含 desktop/shared/templates/docs/desktop/docs/architecture，Web sparse 包含 web/shared/templates/docs/web/docs/architecture。各产品使用自己配置的 Python 依赖环境；源码中不借用另一产品。

Web 正式部署由 WinSW 托管独立后台程序，统一控制台通过 `ServiceManager` 核对服务进程与 HTTP 安装实例身份。PostgreSQL 17 独立运行。布局及操作见 [Web 部署说明](../web/SERVER_CONSOLE_V1.md)。

双端任务与成果的业务约束见[存量接续与协同](17_桌面端存量数据接续与双端协同方案.md)。开发命令见[根 README](../../README.md)，构建输入及生成物管理见[构建输入与产物管理](BUILD_INPUTS.md)。

## Web 公共基础能力规划

公共基础管理涵盖行政组织、人员名册、账号与基础权限、业务组织目录、渠系、管理范围、业务编码及标准。由 admin 统一管理，可按需授权维护并长期复用。行政组织与调查业务组织各自维护稳定身份，通过明确的对应关系连接。项目组织及业务授权建立在公共基础资料之上，公共资料调整不得改写已经形成的历史业务事实。

工程调查与未来扩展业务复用公共基础能力。待办、消息、文件、操作日志和备份恢复作为公共支撑。完整公共基础层重构纳入后续产品规划。B06-C 当前阶段为甲方部署及实际业务试用。
