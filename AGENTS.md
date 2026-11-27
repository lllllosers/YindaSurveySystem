# AGENTS.md · YindaSurveySystem

## 规范与边界

本项目采用 **ProjectStandards v1.0.0**，默认 L2。在 Windows 开发机从正式 Tag 读取规范：

```powershell
git --git-dir=E:/gitProject/ProjectStandards/.git show v1.0.0:STANDARDS.md
```

其他环境可使用 [v1.0.0 固定版本](https://github.com/lllllosers/ProjectStandards/blob/v1.0.0/STANDARDS.md)。任务开始前核实仓库、分支、基线、已有修改和适用指令。规范不可读取、版本冲突或关键授权不清时，暂停受影响操作并报告。

涉及生产数据、正式升级、关键业务规则和历史兼容，或可能导致大量数据丢失、关键业务错误、生产中断的任务，按 L3 隔离验证，覆盖关键路径、异常及适用的恢复场景，取得独立审查和负责人放行。

- `desktop/` 为已投产的 PySide6 + SQLite 离线调查端，负责录入、分级任务、成果汇总和导出。
- `web/` 为开发测试中的 Vue、FastAPI 和 PostgreSQL 中心端，负责中心任务、审核和正式成果管理。唯一正式部署路线为独立 PostgreSQL 17、Windows 后台服务和统一控制台。生产发布须由负责人另行放行。
- `shared/` 管理双端交换协议、表定义、评价和原表渲染，`templates/excel/` 保存唯一正式 Excel 模板。两个产品均可依赖 Shared。产品之间禁止互相导入，Shared 禁止依赖产品、界面框架和数据库适配器。

从 [根 README](README.md) 恢复项目状态，通过 [产品边界](docs/architecture/BOUNDARIES.md) 和 [兼容性合同](docs/architecture/COMPATIBILITY.md) 定位正式规则。 实际版本和发布基线按代码、正式 Tag 与 Release 核实。

## 分支、同步与发布

- `main` 是认可的统一集成基线，也是项目治理和已认可 Shared 合同的权威线。
- `maintenance/desktop-v1.2` 是 Desktop 稳定维护线。Desktop 修复集成到维护线，正式 Tag 对应该线上获批的发布源码，适用的稳定变更经验证后再进入 `main`。
- `develop/web` 是 Web 独立开发集成线。Web 功能分支回到该线，正式可用并获准前禁止合入 `main` 或 Desktop 维护线。未来 Web 正式 Tag 对应获批的发布源码，保留可追溯的产物校验和验收记录。
- 以独立、可审查的提交维护治理与 Shared。将 `main` 已认可的共同变更按最小范围同步到两条产品线，记录来源及双端验证结果。Web 专属或尚未达到双端兼容条件的变更先留在开发线。处理同步冲突时保留各产品实际状态。
- 保护正式 Tag、原始 Release 资产和共享历史。禁止强推、覆盖正式 Tag 或以重建产物替代原件。提交说明默认使用简体中文。

## 开发、验证和交付

从仓库根目录按产品检出选择入口。详细环境、命令及验收入口见 [Desktop README](desktop/README.md) 和 [Web README](web/README.md)。

| 用途 | 操作入口 |
| --- | --- |
| Desktop 开发及验证 | `desktop\setup_dev_env.bat`、`desktop\启动引大调查系统.bat`、`desktop\run_tests.bat`。用产品 venv 执行 `run_tests.py desktop` 或 `run_tests.py shared` |
| Desktop 完整包与更新包 | `desktop/build_release.py`、`desktop/build_update_package.py`。发布前核实脚本的目标版本、允许升级来源、分支及干净源码要求 |
| Web 开发及验证 | `web\run_dev.bat --check-only`、`web\run_dev.bat`，使用独立测试库执行 `run_tests.py web`。前端在 `web/frontend` 执行 `npm test`、`npm run build` |
| Web Windows 候选包与运维 | 在 `develop/web` 使用 `web/build_formal_windows.py`，按 Web README 所链接的部署和实机验收文档操作 |

保持 Desktop 已投产数据、三级任务来源、历史协议、稳定 UID/revision、业务编号和正式模板兼容。保留历史升级保护，禁止覆盖用户 `local_data`。Web 继续支持 Desktop 历史任务及成果接续。开发及测试使用隔离环境、合成数据或获准的受控副本。生产数据库、凭据、备份、附件及正式交付资产须受保护，禁止把运行配置、真实数据或密钥提交到 Git。

## 授权与收口

按负责人确认的任务目标实施。分支、提交、推送、合并、删除、依赖安装、构建和外部交付以实际授权为准。重大业务、架构、依赖及兼容策略变化，生产操作和正式发布须明确授权。操作时保护用户未提交修改及稀疏检出中的未检出文件。

收口时验证改动范围和适用质量门，更新现有权威文档与状态入口，妥善处置本次临时文件，保留正式原件和验收证据。如实记录开发、验证、验收及发布状态，完成后等待下一项授权。
