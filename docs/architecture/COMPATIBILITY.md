# 兼容性合同

| 合同 | 当前值 |
| --- | --- |
| Desktop | 正式生产维护，当前版本与发布资产见 [Desktop README](../../desktop/README.md) |
| Web | v0.9.2 已通过模拟数据试用验收，正式生产另行放行。见 [Web 维护入口](https://github.com/lllllosers/YindaSurveySystem/blob/maintenance/web-v0.9/web/README.md) |
| .ydtask | 当前 3.0；兼容 2.0 |
| .ydresult | 当前 2.2；兼容 2.0、2.1 |
| master contract schema | 1.0 |
| master data | 2026-09-official-v1 |
| management scopes | 2026-09-official-canal-management-scope-v1 |
| form contract schema | 1.0 |
| form contract | 2026-09-v1.2.0；14表 version_code V2 |

历史 Phase 2 拆分了源码及测试归属。现行维护须保护数据库迁移、稳定 UID、协议键与版本、正式字段及模板坐标的历史兼容。

冻结 Desktop EXE 名为 `YindaSurveySystem.exe`，数据库在 exe 旁 `local_data/yinda_survey.db`，已安装原表模板在 exe 旁 `templates/excel/`。正式 ZIP 和允许的升级来源以对应 Release 为准。保留历史升级的 payload 校验、数据备份与保留 `local_data` 合同。

源码开发环境的默认数据位置为 desktop/local_data；测试使用临时库。源码模板使用唯一 root templates/excel，不复制到产品源码目录。

Web 源码位于 `web/`。当前 Windows 部署路线见 [Web 维护入口](https://github.com/lllllosers/YindaSurveySystem/blob/maintenance/web-v0.9/web/README.md)。旧便携目录和启动方式属于历史部署资料。Desktop 历史任务、成果、影像及记录来源的接续能力按[存量数据接续方案](17_桌面端存量数据接续与双端协同方案.md)保护。

Tag `pre-monorepo-20261001` 是目录调整前的历史工程快照。当前分支策略与集成条件见 [AGENTS.md](../../AGENTS.md)。
