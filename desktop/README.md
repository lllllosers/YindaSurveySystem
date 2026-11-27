# 引大入秦工程现状调查采集系统

用于引大入秦灌区工程现状调查的本地化录入、任务分发、成果回收、查询、台账管理与 Excel 成果导出。

## 当前版本

**V1.2.2 正式版**

V1.2.2 已稳定投产，后续维护在 `maintenance/desktop-v1.2` 进行。正式源码以 Tag `v1.2.2` 为准，完整包、V1.2.1 → V1.2.2 安全更新包和校验清单见 [GitHub Release](https://github.com/lllllosers/YindaSurveySystem/releases/tag/v1.2.2)。本版为附表2.1～2.14列表布局补丁，无新数据库迁移。业务定义、UID/revision、任务 V3 及成果 2.2 兼容合同继续适用。

V1.2.1 修复生产反馈：桩号三位小数与数值排序、下级成果只读、按接收批次查看新增/更新、权威影像集合增量同步，以及小屏幕和高 DPI 窗口适配。已有 V1.2.0 数据库首次升级前自动创建 `pre_v1_2_1_upgrade` 备份，仅新增成果接收明细辅助表与索引，不批量改写历史业务数据、UID 或 revision，无需人工迁移或重新导入。原 V1.2.0 升级备份机制保留。

V1.2.0 是 V1.1.1 的数据兼容升级版本。附表2.1～2.14统一采用“起始桩号 + 终止桩号”工程位置语义；11张原单桩号附表保留历史 V1 数据兼容，新调查使用 V2。既有 V1.1.1 数据首次升级前自动创建 `pre_v1_2_0_upgrade` SQLite 安全备份，历史 completed 状态、业务编号、revision 和来源版本保持不变。

`.ydtask` 继续使用 V3，`.ydresult` 继续使用 2.2；三级任务与成果架构不因本次桩号统一而改变。

V1.1.1 在 V1.1.0 正式三级任务架构基础上修复处级父任务接收后的任务分发和调查录入问题，并完成全页面用户可见文案收口。

V1.1.0 在 V1.0.2 编号与增量成果汇总基础上，正式加入原生“中心 → 基层处 → 水管所 → 基层处 → 中心”三级任务与成果流转。

V1.1.0 已完成：

- `.ydtask` 引入 `task_uid / parent_task_uid / root_task_uid / task_depth` 任务谱系；
- 中心可直接向基层处下发父任务，父任务冻结该处所辖已选水管所分管范围集合；
- 基层处只能从父任务冻结范围派生所级子任务，服务层强制执行 `child scopes ⊆ parent frozen scopes`；
- 水管所继续使用独立 `local_data` 接收自己的子任务并录入调查数据；
- 所级成果回处后，调查记录继续保留真实 `source_task_uid + source_management_scope_uid`；
- 处级汇总成果使用 `submission_task_uid` 对父任务提交，不改写记录真实来源；
- 中心仅需验证自己实际下发过的处级父任务，不再要求中心伪造或持有所级子任务 issued history；
- 处级汇总自动按当前父任务冻结范围选择合法 completed 记录，并校验子任务、管理单位、分管范围与渠系一致性；
- 任务分发与成果提交 UI 已接入三级工作流，同时保留原中心直接向水管所下发的既有流程；
- 四套独立 `local_data` 的中心—处—两所—处—中心自动化往返及人工生产验收均通过。

截至 2026-09-20，Stage 4.1～4.5C、全量自动化回归及三级任务/成果人工生产验收全部通过。

## 正式业务范围

当前正式软件业务范围为：

- 附表2.1～2.14工程现状调查；
- 项目与调查批次管理；
- 组织机构、物理渠系与分管范围维护；
- 工程调查录入、草稿、完成、修改与删除；
- 工程台账与历次调查；
- 数据查询与 Excel 汇总；
- 单记录正式原表导出；
- 调查任务分发与任务接收；
- 调查成果提交与成果接收；
- SQLite 自动备份与恢复。

附表1.1～1.15“灌区综合与水土资源调查”在 V1.2.0 中继续保留可见预留入口和 `series_1 / comprehensive` 底层扩展能力，但当前不启用软件化录入，继续采用现行业务中的内业查档、统计整理和 Excel 汇总流程。

## 任务与成果工作流

```text
中心
  ↓ 处级父任务 T1（.ydtask）
基层处
  ├─ 所A子任务 T2
  └─ 所B子任务 T3
        ↓
水管所独立调查
        ↓
所级 .ydresult
        ↓
基层处预检 / 导入 / 汇总
        ↓ submission_task_uid = T1
处级 .ydresult
        ↓
中心预检 / 事务化导入
        ↓
工程台账 / 数据查询 / 首页统计统一汇总
```

任务和成果跨数据库传递使用稳定 UID。调查记录继续保存：

```text
source_task_uid
+
source_management_scope_uid
```

表示真实调查来源；分级成果包使用：

```text
submission_task_uid
```

表示本次向上级提交所依据的任务。上级端按自己实际下发的不可变 issued-task / issued-scope 冻结快照验收，不伪造下级任务历史，也不使用当前主数据反向改写历史任务事实。

## 核心数据模型

```text
Project
└── SurveyBatch
    ├── EngineeringAsset
    │   └── SurveyRecord
    │       ├── InspectionResult
    │       └── SurveyMedia
    └── Survey task / result exchange

OrganizationUnit
└── CanalManagementScope
    └── CanalUnit
```

其中：

- `CanalUnit` 只表示物理渠道；
- `CanalManagementScope` 表示管理责任和分管范围；
- 同一物理渠道允许存在多个独立分管范围；
- 历史任务范围以任务分发时冻结快照为准。

## Engineering Form Framework

附表2.1～2.14统一使用声明式工程调查框架：

```text
EngineeringFormDefinition
├── core identity / fields / position / evaluation
├── ListDefinition
├── SummaryExportDefinition
└── OriginalFormExportDefinition
        │
        ↓
EngineeringFormRegistry
        ├── GenericEngineeringSurveyPage
        ├── GenericEngineeringListPage
        ├── engineering_summary_export
        └── engineering_original_form_export
```

`EngineeringFormRegistry` 是生产代码中附表2工程调查表身份的统一注册入口。

## 首页统计口径

首页“已录记录完成率”定义为：

```text
录入完成记录数 ÷ 已录记录数
```

当前数据库没有权威的“某单位应调查工程总量”计划基准，因此该指标只描述**已经录入的数据中有多少完成录入**，不等于辖区最终工作量完成率。

任务分发历史中的“已有成果返回”也只表示该任务已有调查记录回到总库，不等于任务整体已经全部完成。

## V1.2.0 升级交付

V1.2.0 正式构建同时提供：

```text
YindaSurveySystem_V1.2.0_Windows_x64.zip
YindaSurveySystem_V1.1.1_to_V1.2.0_Update.zip
```

已有 V1.1.1 正式系统优先使用第二个升级包。升级包携带完整 V1.2.0 程序 payload，但通过专用升级器保留 `local_data`，并在程序文件替换前再复制一份完整 `local_data` 到 `upgrade_backups`。首次启动 V1.2.0 后，应用自身继续执行数据库级 `pre_v1_2_0_upgrade` 备份。

这种方式属于安全覆盖升级包，不依赖人工逐文件覆盖，也不采用易产生新旧 PyInstaller 文件混用的源码级差分补丁。

## 数据安全

系统采用 SQLite 本地数据库。正式成果导入前会自动创建数据库备份，并通过事务执行成果导入。

正式发布包不得携带开发数据库或 `local_data` 目录。跨电脑交换使用 `.ydtask` 与 `.ydresult` 文件。

## 开发与测试

开发环境：

```text
Python
PySide6
SQLite
openpyxl
```

以下命令从 monorepo 仓库根目录执行。创建或恢复 Desktop 开发环境：

```bat
desktop\setup_dev_env.bat
```

脚本使用当前终端的 Python；环境不存在时创建 `desktop/.venv`，安装 `requirements-dev.txt`，从 tracked 的 `desktop/dev/sitecustomize.py` 安装 Windows ICU 启动钩子并验证 Qt 导入。该钩子提前加载系统 ICU，避免 Miniconda ICU 与 Qt 的符号冲突；不复制 DLL、不修改系统 PATH。已有 venv 不会被删除重建。

运行完整测试：

```bat
desktop\run_tests.bat
```

开发环境启动：

```bat
desktop\.venv\Scripts\python.exe desktop\src\main.py
```

也可从仓库根运行 `desktop\启动引大调查系统.bat`。Shared 回归使用 Desktop venv 执行 `run_tests.py shared`。

## 构建与交付

完整包和升级包入口分别为 `desktop/build_release.py` 和 `desktop/build_update_package.py`。现有脚本绑定 V1.2.2 发布及 V1.2.1 → V1.2.2 升级路径，完整包脚本要求 `release/v1.2.2` 和干净源码。使用正式 Release 的原始资产执行该版安装或升级。后续正式版本按获批的发布任务确定构建基线和允许的升级来源。

## 文档

- `../docs/desktop/05_当前开发状态与路线图.md`：当前稳定状态和后续维护边界；
- `../docs/desktop/06_甲方反馈整改清单.md`：V1.0 反馈整改收口；
- `../docs/desktop/07_术语与界面文案规范.md`：正式界面术语规范；
- `../docs/desktop/08_V1生产验收矩阵.md`：V1.0 多单位生产验收；
- `../docs/desktop/09_V1.0.0发布说明.md`：正式版本范围、验收状态与已知边界。
- `../docs/desktop/10_V1.0.1发布说明.md`：签字字段补丁、成果包兼容和升级说明。
- `../docs/desktop/11_V1.0.2发布说明.md`：编号重排、增量成果合并、正式锁号及当前任务流转边界。
- `../docs/desktop/12_V1.1.0发布说明.md`：原生三级任务链、处级汇总和分级成果提交。
- `../docs/desktop/13_V1.1.1发布说明.md`：处级任务 UI 修复及全页面用户化文案收口。
- `../docs/desktop/14_V1.2.0发布说明.md`：起止桩号统一、历史数据兼容、自动升级备份和升级说明。
- `../docs/desktop/15_V1.2.0生产升级验收记录.md`：V1.1.1 → V1.2.0 真实旧版本数据库升级模拟与生产发布前验收记录。

## 开发者

**Steven_Chen**
