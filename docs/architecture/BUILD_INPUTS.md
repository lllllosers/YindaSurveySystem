# 构建输入与产物管理

## 当前入口与构建输入

- Desktop 的 Windows Python 3.12、PySide6、SQLite 及 PyInstaller 环境按 [Desktop README](../../desktop/README.md) 准备。保留可用的产品 venv、正式图标、Shared 合同及根目录 Excel 模板。 完整包校验提交和构建类别，升级包显式绑定来源及目标，均使用新输出目录。已有正式 Tag 的版本只生成独立验证或候选产物。
- Web 在 Web 检出的独立 Windows x64 Python 3.12 环境构建。按 [Web 维护入口](https://github.com/lllllosers/YindaSurveySystem/blob/maintenance/web-v0.9/web/README.md) 准备依赖、从锁文件生成前端产物、使用正式构建入口。独立 PostgreSQL 17 为部署前提。
- Web 正式构建接收官方 WinSW 2.12.0 x64 和同目录的 `LICENSE.txt`。当前开发检出的已校验输入位于 `web/build/winsw-readiness-input/WinSW-x64.exe` 及旁边的许可证。该路径与活跃构建 venv 需从中间产物清理范围中排除。WinSW SHA-256 为 `05b82d46ad331cc16bdc00de5c6332c1ef818df8ceefcd49c726553209b3a0da`，构建以脚本内校验为准。

## 保留与清理

| 对象 | 保留和处置 |
| --- | --- |
| 正式交付 | 以正式 Tag 和 Release 对应的原始完整包、升级包、校验清单及发布证据为准。历史源码重建包单独标识为隔离验证输入。 |
| Desktop 工程验证 | 按已复审的源码提交保留定向及完整回归日志、Windows 构建日志、隔离升级证据，以及标记为 verification 的完整包、升级包和 SHA-256。工程验证包与历史正式原件分别保管。 |
| 候选包 | 保留当前候选 ZIP、manifest 和必要验收证据。历史候选保留有现场复现、兼容基线或追溯用途的原件。目录副本与已核验的 ZIP 一致且无本地状态时可删除副本。 |
| 临时产物 | 已结束任务的构建 staging、缓存、隔离测试目录和临时日志按实际用途清理。保留实际验收和疑难问题诊断所需证据。 |
| 环境与数据 | 保留有效依赖、外部构建输入、安装目录、运行配置、数据库、影像、成果包及备份。目录名称和忽略规则不足以确认用途。 |

每项任务收口时更新现有权威文档，按实际路径核实用途、引用、数据属性和占用，再处置该任务的临时资源。权限异常、重解析点、未知数据、活动 worktree 和无法核实的备份保留待确认。
