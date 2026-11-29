# 引大调查系统 / YindaSurveySystem

本仓库维护两个产品。`desktop/` 与 `web/` 共用 `shared/` 的交换协议、表定义、评价及原表渲染规则，正式 Excel 模板位于 `templates/excel/`。

## 当前状态与维护入口

| 产品或维护线 | 当前状态与入口 |
| --- | --- |
| Desktop · [`maintenance/desktop-v1.2`](https://github.com/lllllosers/YindaSurveySystem/tree/maintenance/desktop-v1.2) | V1.2.2 正式版，已稳定投产。原始完整包、更新包和校验值见 [`v1.2.2` Release](https://github.com/lllllosers/YindaSurveySystem/releases/tag/v1.2.2)。开发与维护见 [Desktop README](https://github.com/lllllosers/YindaSurveySystem/blob/maintenance/desktop-v1.2/desktop/README.md)，历版发布见[版本记录](https://github.com/lllllosers/YindaSurveySystem/blob/maintenance/desktop-v1.2/desktop/CHANGELOG.md)。 |
| Web Center · [`develop/web`](https://github.com/lllllosers/YindaSurveySystem/tree/develop/web) | Vue、FastAPI 与 PostgreSQL 中心端，当前在独立开发测试线，尚未获正式生产发布许可。见 [Web 开发、构建及运维入口](https://github.com/lllllosers/YindaSurveySystem/blob/develop/web/web/README.md)。 |
| [`main`](https://github.com/lllllosers/YindaSurveySystem/tree/main) | 已认可的集成主干，维护项目治理及获认可的 Shared 合同。Web 正式可用并获准前留在开发线。 |

项目采用 ProjectStandards v1.0.0，默认 L2。治理、授权和分支同步见 [AGENTS.md](AGENTS.md)，依赖方向见[产品边界](docs/architecture/BOUNDARIES.md)，历史数据与双端接口约束见[兼容性合同](docs/architecture/COMPATIBILITY.md)。

## 开发与验证

两份 Windows 稀疏检出分别用于 Desktop 与 Web，使用各自的 Python 环境。Desktop 通过 `desktop\启动引大调查系统.bat` 启动，Web 在 `develop/web` 用 `web\run_dev.bat --check-only` 预检，再运行 `web\run_dev.bat`。在仓库根用对应解释器执行 `run_tests.py desktop`、`run_tests.py shared` 或 `run_tests.py web`。Web 后端测试须使用独立测试 PostgreSQL。环境、构建和运维命令以对应的产品 README 为准。

Desktop 构建体系已完成整理和独立复审，V1.2.2 继续作为当前正式生产版本。Desktop 转入日常生产维护，按实际缺陷和兼容需求安排改动。

Web 的 03-A 已正式验收，R05–R07 已关闭。03-B 试用包已完成首轮独立 Windows 实机部署。03-C2 的 R08、R09 软件整改已通过定向复审。04-A 聚焦完整备份、同安装恢复及卸载归档接续。DEP-002、真实 SCM 与 LocalService、防火墙及跨办公室访问仍待综合实机复测。[Web 后续工作](web/README.md#后续工作)

构建输入、交付物、测试环境和临时文件的保留口径见[构建输入与产物管理](docs/architecture/BUILD_INPUTS.md)。
