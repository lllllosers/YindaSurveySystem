# 引大调查系统 / YindaSurveySystem

本仓库维护两个产品。`desktop/` 与 `web/` 共用 `shared/` 的交换协议、表定义、评价及原表渲染规则，正式 Excel 模板位于 `templates/excel/`。

## 当前状态与维护入口

| 产品或维护线 | 当前状态与入口 |
| --- | --- |
| Desktop · [`maintenance/desktop-v1.2`](https://github.com/lllllosers/YindaSurveySystem/tree/maintenance/desktop-v1.2) | V1.2.2 正式版，已稳定投产。维护线承接该版正式源码，原始完整包、更新包和校验值见 [`v1.2.2` Release](https://github.com/lllllosers/YindaSurveySystem/releases/tag/v1.2.2)。见 [Desktop 开发与维护](desktop/README.md)及[状态与路线图](docs/desktop/05_当前开发状态与路线图.md)。 |
| Web Center · [`develop/web`](https://github.com/lllllosers/YindaSurveySystem/tree/develop/web) | Vue、FastAPI 与 PostgreSQL 中心端，当前在独立开发测试线，尚未获正式生产发布许可。见 [Web 开发、构建及运维入口](web/README.md)，以及 [Web 后续工作](web/README.md#后续工作)。 |
| [`main`](https://github.com/lllllosers/YindaSurveySystem/tree/main) | 已认可的集成主干，维护项目治理及获认可的 Shared 合同。Web 正式可用并获准前留在开发线。 |

项目采用 ProjectStandards v1.0.0，默认 L2。治理、授权和分支同步见 [AGENTS.md](AGENTS.md)，依赖方向见[产品边界](docs/architecture/BOUNDARIES.md)，历史数据与双端接口约束见[兼容性合同](docs/architecture/COMPATIBILITY.md)。

## 开发与验证

两份 Windows 稀疏检出分别用于 Desktop 与 Web，使用各自的 Python 环境。Desktop 通过 `desktop\启动引大调查系统.bat` 启动，Web 在 `develop/web` 用 `web\run_dev.bat --check-only` 预检，再运行 `web\run_dev.bat`。在仓库根用对应解释器执行 `run_tests.py desktop`、`run_tests.py shared` 或 `run_tests.py web`。Web 后端测试须使用独立测试 PostgreSQL。环境、构建和运维命令以对应的产品 README 为准。

当前工作已进入项目治理与规范接入。后续保持 Desktop 稳定维护，按批准范围整理 Web 部署及构建入口，完成独立 PG17、Windows 后台服务和唯一控制台的备份恢复、升级和实机验收。产品源码的最新开发状态请以对应的长期分支为准。稀疏检出中如缺少另一产品的文档，可通过上表分支入口查看。
