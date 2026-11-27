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

完整包和升级包入口为 `desktop/build_release.py` 与 `desktop/build_update_package.py`。现有脚本绑定 V1.2.2 发布身份和 V1.2.1 → V1.2.2 升级路径，完整包脚本要求 `release/v1.2.2` 及已提交的源码。安装和升级使用已发布的原始资产。

稳定线优先处理生产缺陷、历史数据兼容及经确认的桌面业务需求。下一项获准后开展的工作是整理构建入口，保留已验证的安全更新和备份保护。构建环境、正式产物及证据按[产物管理](../docs/architecture/BUILD_INPUTS.md)保留。
