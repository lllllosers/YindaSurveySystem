# 引大调查系统 / YindaSurveySystem

本仓库维护两个独立产品。Desktop 是使用 PySide6 与 SQLite 的离线调查端，Web Center 是使用 Vue、FastAPI 与 PostgreSQL 的中心端。两端共用 `shared/` 的交换协议、表定义、评价及原表渲染规则，正式 Excel 模板位于 `templates/excel/`。两个产品分别管理软件版本、构建与发布。

## 当前状态与维护入口

| 产品或维护线 | 当前状态与入口 |
| --- | --- |
| Desktop · [`maintenance/desktop-v1.2`](https://github.com/lllllosers/YindaSurveySystem/tree/maintenance/desktop-v1.2) | V1.2.2 已稳定投产。原始完整包、更新包和校验值见 [`v1.2.2` Release](https://github.com/lllllosers/YindaSurveySystem/releases/tag/v1.2.2)。开发与维护见 [Desktop README](desktop/README.md)，历版发布见[版本记录](desktop/CHANGELOG.md)。 |
| Web Center · [`maintenance/web-v0.9`](https://github.com/lllllosers/YindaSurveySystem/tree/maintenance/web-v0.9) | v0.9.2 已通过本机及甲方模拟数据试用验收，05-A 已收口。正式生产另行验收。见 [Web README](web/README.md)、[试用指南](docs/web/USER_TRIAL_GUIDE.md)及[验收记录](docs/web/SERVER_CONSOLE_V1_ACCEPTANCE.md#05-a3-v092-试用验收及阶段收口)。 |
| Web 核心业务 · [`feat/web-core-business`](https://github.com/lllllosers/YindaSurveySystem/tree/feat/web-core-business) | B06-B1—B7 已接受，v0.10.0-rc.3 已获准甲方业务试用。B06-C 进入甲方部署及实际业务试用，正式生产另行验收。见[放行记录](docs/web/SERVER_CONSOLE_V1_ACCEPTANCE.md#b06-b-正式收口及-rc3-业务试用放行)。 |
| [`main`](https://github.com/lllllosers/YindaSurveySystem/tree/main) | 双端统一集成基线。Desktop 与 Web 的交付版本及放行状态分别以各自的原始 Tag 和验收记录为准。 |

项目采用 ProjectStandards v1.0.0，默认 L2。治理、授权和分支同步见 [AGENTS.md](AGENTS.md)，依赖方向见[产品边界](docs/architecture/BOUNDARIES.md)，历史数据与双端接口约束见[兼容性合同](docs/architecture/COMPATIBILITY.md)。

## 开发与验证

两个 Windows 稀疏检出分别用于 Desktop 与 Web，使用各自的 Python 环境。Desktop 通过 `desktop\启动引大调查系统.bat` 启动。Web 从仓库根运行 `web\run_dev.bat --check-only` 预检，再运行 `web\run_dev.bat`。在仓库根用对应解释器执行 `run_tests.py desktop`、`run_tests.py shared` 或 `run_tests.py web`。Web 后端测试使用独立测试 PostgreSQL。环境、构建和运维命令以对应的产品 README 为准。

Web 核心业务的本机历史接续、成果修订和结项体验见 [Web README](web/README.md#b05-c-历史接续与项目归档体验)。构建输入、交付物、测试环境和临时文件的保留口径见[构建输入与产物管理](docs/architecture/BUILD_INPUTS.md)。

长期演进方向见 [Web 公共基础能力规划](docs/architecture/BOUNDARIES.md#web-公共基础能力规划)。完整公共基础层重构留待后续产品规划。
