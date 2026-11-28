# 引大入秦工程现状调查采集系统

Desktop 是 PySide6 + SQLite 离线调查端。V1.2.2 已稳定投产，后续修复进入 `maintenance/desktop-v1.2`。当前业务范围和数据规则见[需求与范围](../docs/desktop/01_需求与范围.md)，历史变更及发布基线见[版本记录](CHANGELOG.md)。

## 安装、升级与数据保护

从 [V1.2.2 正式 Release](https://github.com/lllllosers/YindaSurveySystem/releases/tag/v1.2.2) 获取原始完整包、更新包和 SHA-256 清单。全新安装应完整解压。现有 V1.2.1 使用对应更新包，先退出程序并备份 `local_data`。来源版本、更新校验及回退步骤见[正式补丁发布说明](../docs/desktop/18_V1.2.2发布说明.md)。

SQLite、业务附件和升级备份应随在用安装目录保护。与其他电脑交换调查任务和成果时使用任务包和成果包，协议版本见[兼容性合同](../docs/architecture/COMPATIBILITY.md)。与 Web 的存量接续见[双端协同方案](../docs/architecture/17_桌面端存量数据接续与双端协同方案.md)。

## 开发和验证

以下命令在仓库根运行。使用 Windows x64 Python 3.12 和独立项目环境，`setup_dev_env.bat` 会准备 `desktop/.venv` 并配置 Qt 的 Windows ICU 启动钩子。

```bat
desktop\setup_dev_env.bat
desktop\启动引大调查系统.bat
desktop\run_tests.bat
desktop\.venv\Scripts\python.exe run_tests.py shared
```

在隔离环境执行启动、导入或升级验证，避免指向正式安装的 `local_data`。数据结构、表单与界面维护分别参见[数据模型](../docs/desktop/02_数据模型.md)、[附表 2.1/2.2 字典](../docs/desktop/04_附表2.1与2.2数据字典.md)及[术语与界面文案](../docs/desktop/07_术语与界面文案规范.md)。

## 构建与维护

构建体系整理已完成，R05–R08 已通过独立复审。在真实 Windows 隔离环境完成了完整包构建与启动，以及 V1.2.1 → V1.2.2 验证升级。本次未执行正式发布模式或真实生产升级。Desktop 后续按实际生产缺陷和兼容需求维护。 [独立复审基线](https://github.com/lllllosers/YindaSurveySystem/commit/e382cffba2cc1bce719cf54774073f8c286ed705)

使用桌面端 Windows x64 Python 3.12 虚拟环境。从仓库根执行以下示例，验证目录每次取新路径：

```powershell
$commit = git rev-parse HEAD
desktop\build_release.bat --expected-commit $commit --check
desktop\build_release.bat --expected-commit $commit --kind verification --output-dir desktop/build/full-check
# 左右版本是此处明确批准的历史验证路径。完整包目录以构建输出为准。
desktop\build_update_package.bat --from-version 1.2.1 --to-version 1.2.2 --source-release desktop/build/full-check/YindaSurveySystem_V1.2.2_Windows_x64_verification --output-dir desktop/build/update-check
```

`src/version.py` 定义目标程序版本。完整包校验指定的完整 Git 提交、工作区、依赖和模板，写入构建类别、完整提交和 EXE SHA-256。默认执行 Desktop 和 Shared 回归。验证和候选构建可用 `--reuse-tests` 复用同提交的完整回归证据。仅验证构建允许排除未暂存的编辑器设置，候选和交付构建要求干净工作区。

`verification` 用于隔离验证，`candidate` 用于验收，`release` 只用于已获授权的新版本打包。后者要求 `--authorize-release`、干净源码、当次完整回归及 `--release-notes` 指定的已提交 Markdown 交付说明。说明须标明版本、适用升级路径、兼容性与验收依据。正式打包会核对本地和 origin 的 `vX.Y.Z`、`desktop-vX.Y.Z`。任一同版正式 Tag 已存在，或 origin 不能确认时停止。授权参数记录操作者选择，发布仍需独立审查和负责人放行。各类构建输出均使用新目录，正式旧版本从 GitHub Release 获取。

升级包使用完整包原 ZIP 中的 `FULL_MANIFEST.sha256` 校验解压目录的全部文件，再绑定单一来源/目标版本。构建升级包时，将原始完整 ZIP 和 `.sha256.txt` 保留在解压目录旁。两份文件须来自同一次可信构建。执行升级前退出所有 Desktop 进程，在安装目录外解压并核对升级 ZIP 的 SHA-256。升级器复核目标安装身份，并对照备份前的快照验证 `local_data` 源目录及备份的完整文件集合和内容，再替换程序。升级期间不得启动 Desktop。升级锁只协调升级器，旧版应用仍可启动，停写检查和前后快照不能排除所有瞬时并发。程序回滚与已迁移 SQLite 的恢复分别验证，后者按目标版本说明执行。构建环境、正式产物及证据按[产物管理](../docs/architecture/BUILD_INPUTS.md)保留。
