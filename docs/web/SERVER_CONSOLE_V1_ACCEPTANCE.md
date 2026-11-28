# Web Windows 候选包验收记录

## 03-C2 网络管理与控制台验证

03-C1 软件整改已通过 GitHub 定向源码审查。DEP-002 原 `FileNotFoundError` 根因仍待现场定位，真实 Windows 服务综合复验仍待执行。

- Windows 原生网络命令在开发机读取到活动物理网卡、DHCP、网段及 Public 配置文件。使用合成安装 UUID 的防火墙只读检查返回无专属规则。防火墙写入、权限失败、规则更新及恢复用隔离替身验证。
- 独立 PostgreSQL 17 上，`server_entry.py` 实际初始化并运行。仅本机模式只监听环回，受控局域网配置同时监听环回与选定网卡，使用单主机来源范围隔离。合法本机、办公室及带外端口的 WAN Host 返回 200，未登记 Host 返回 400。真实 Chrome 经只允许合成 WAN 地址的环回转发进入工作台，验证会话正常、缺少 CSRF 的项目写入返回 403、带有效令牌的写入返回 201。
- Web 后端全量 180 项通过，含旧试用配置读写、多网卡、DHCP 变化、来源及端口校验、回滚、重新恢复及跨进程维护锁。Windows 原生 Qt 验证三种模式入口、普通及跨办公室编辑、四页安装向导和最小窗口滚动。截图使用合成的安装和服务状态，浏览器截图来自实际隔离会话。证据位于 `.test-runtime/03-c2-validation/evidence/`。

本次没有构建新完整 ZIP。开发机无管理员令牌，实际防火墙修改、LocalService/WinSW 的真实配置切换与恢复，以及甲方实体路由器和其他办公室客户端尚待隔离实机验证。[Windows 实机验收步骤](SERVER_CONSOLE_V1_WINDOWS_ACCEPTANCE.md)

## 03-C1 首轮实机问题及开发候选验证

首轮现场使用源码 `13f4a83de5aa29a0099733bd418b97276180f2a2` 的原试用包。独立 Windows 11 x64、PostgreSQL 17、WinSW LocalService 已实际注册运行，网页和其他办公室电脑的局域网访问正常。安装向导完成前六步后停在 85%。浏览器的两个健康接口返回 `status=ok` 且安装 UUID 一致。现场健康日志各报告 82 次 `FileNotFoundError`，均未取得 HTTP 状态码，另外两次未确认监听进程归属。现场也确认重复打开 EXE 出现两个窗口。原试用服务器及其程序、配置和数据由负责人原样保留。

开发机从原 ZIP 解压后运行原 GUI 烟测，退出码为 0。原 GUI 的本机就绪路径要求先确认真实 SCM 归属，开发机缺少对应注册。另从原 EXE 的 PYZ 提取原探测和原 `urllib.request`，在开发解释器中向环回测试 HTTP 服务请求，两路均返回 200。这个实验未复现现场错误，故障文件、异常调用位置和触发环境仍未确定。候选 GUI 使用直接标准库 HTTP 调用，分阶段记录本机两路探测，仅输出路由、状态码、错误类别、模块文件名与行号、系统错误码。SCM、进程树和 UUID 综合判定继续独立保留。

开发验证候选构建对应 `d8abf45081f2ca1607f1b606db6ce72a3f9b0114`，位于 `web/release/web-center-windows/20261128-211542-599674/YindaWebCenter-Windows-x64-trial-d8abf450.zip`，87,085,924 字节，SHA-256 `be5d7d789dc6390d706a9c2a499287c14b45bd5111a50a25d809351bf4c27e6e`。两个 EXE 烟测及 962 项清单校验通过。全量 Web 回归 160 项通过，原生 Windows Qt 窗口专项另跑 6 项通过。首轮候选冻结烟测出现 `_ctypes` 加载失败，改用独立 CPython 构建后通过。

隔离 PG17 冻结运行 20 项通过。冻结控制台 EXE 实际请求两个健康接口，两路 200 且 UUID 匹配，SCM 未注册时综合就绪仍为否。独立后端停止后，两路记录 `connect`、空 HTTP 状态码和 `socket.py` 调用位置。运行证据保存在 `.test-runtime/03-c1-validation/evidence/`。窗口专项覆盖最小化、隐藏后由第二进程激活、退出及异常退出后重新取得实例。关闭三种分支、停服失败和维护中关闭使用隔离替身。UAC 接受与拒绝的入口分支通过替身测试。

管理员 UAC 实际同意及拒绝、真实 WinSW/LocalService 综合就绪和安装第七步、真实停服退出与备份后恢复、不同 Windows 会话的重复打开须在隔离实机验证。完整 Web 业务验收暂缓。现场复测使用新的测试安装，保留首轮原包和业务数据。[Windows 实机验收步骤](SERVER_CONSOLE_V1_WINDOWS_ACCEPTANCE.md)

## 03-B 控制台完善与可用部署

2026-11-28 试用 ZIP 的构建源码为 `13f4a83de5aa29a0099733bd418b97276180f2a2`。本地 ZIP 为 `web/release/web-center-windows/20261128-150339-093080/YindaWebCenter-Windows-x64-trial-13f4a83d.zip`，大小 87,669,457 字节，SHA-256 为 `98f25c82658d9639aa7118d8f1a5b46ba01004c58a04e87e076c769bd9e4e31c`。同目录保留 `build-manifest.json` 和 `SHA256SUMS.txt`。

| 检查 | 开发机验证结果 |
| --- | --- |
| 源码及构建 | Web 后端全量 150 项、Shared 56 项、前端 28 项通过。前端正式构建、Windows x64 冻结构建和两 EXE 内置烟测通过。逐项校验 967 个 manifest 文件。 |
| 冻结运行 | 隔离 PostgreSQL 17 上 18 项通过。空库初始化、迁移、健康检查、新任务下发和下载、合成 Desktop 历史 SQLite 重建、Shared 核验两份协议 3.0 任务包及 14 类附表、14 类 Excel 原表导出均有运行记录。验证了配置缺失拒绝运行、重复启动拒绝、独立后端停启及数据保留。后台运行期间拒绝备份，停止后备份包含项目表和两份哈希一致的任务文件。 |
| 原生控制台 | Windows Qt 首页、首次安装向导及已配置安装状态已截图。监听地址选择覆盖仅本机及本机检测到的局域网地址。开发机无管理员权限，状态截图未注册 Web Windows 服务。 |
| 浏览器 | Chrome 登录后打开工作首页和其余九个业务页，核对页面 API 响应。通过界面创建合成项目和调查批次并退出登录。停止冻结后端后本机 HTTP 无法连接，重启后重新登录仍能看到该项目和批次。 |

本机验收证据位于 `.test-runtime/03-b-validation/evidence/`。03-C 由负责人按实机验收步骤安装和试用，核实 SCM 注册、LocalService、停止及重启、备份后恢复服务、关闭控制台后继续运行、注销、开机自启和其他电脑的局域网访问。开发机的独立后端进程及 SCM 测试替身仅用于隔离验证。[Windows 实机验收步骤](SERVER_CONSOLE_V1_WINDOWS_ACCEPTANCE.md)

## 2026-11-28 03-A 正式验收

负责人认可 03-A-R1 的独立源码复审结论 **PASS**。R05、R06、R07 已关闭，本地工程卫生验收通过。五个拒绝访问的历史 pytest 目录保留原位，作为非阻断本地遗留项。

已复审并用于构建的源码提交为 `e635babe519979fadae99f5537040cc9c8c8e114`。本地 Windows x64 工程验证包为 `web/release/web-center-windows/20261128-142218-345022/YindaWebCenter-Windows-x64-03A-R1-verification-e635bab.zip`，大小 87,667,184 字节。SHA-256 为 `40babf696b7d984a6359abf4e28aebb43e6b6696216497e2320b1954c0a85091`。同目录留存 `build-manifest.json` 和 `SHA256SUMS.txt`。

| 检查 | 03-A-R1 验证结果 |
| --- | --- |
| 源码回归 | Web 全量 148 项、定向回归 26 项、Shared 56 项、前端 28 项通过。开发预检和前端构建通过。隔离 PostgreSQL 17 从空库迁移至 `20261024_0214`。 |
| 冻结资源 | 两个 EXE 内置烟测通过，逐项校验 967 个 manifest 文件。正式附表合同版本为 `2026-09-v1.2.0`，原始文件 SHA-256 为 `135ba6d386f8d4c5c39d1ad6cc92caa89d6f360cf1d6a4c50c83e50e2c5f008f`。隔离副本缺少合同资源时，后台 EXE 烟测按预期失败。 |
| 冻结运行 | 隔离运行 16 项通过，含新任务下发及下载、Desktop SQLite 历史任务重建及下载、Shared 读取两个 `.ydtask` 并核验协议 3.0 和 14 类附表、14 类 Excel 原表导出。后台 EXE 在缺少正式数据根、flat 布局或安装 UUID 时拒绝运行。 |
| 源码控制台 | Windows 上经实际 BAT 启动退出成功。缺少 Python 解释器或 PySide6 时显示提示并返回失败。 |

本机运行证据保存在 `.test-runtime/03-a-r1-validation/`，包括全量与定向回归日志、构建日志、ZIP 校验记录、`acceptance.json` 和两份合成任务包。

R01 基础实现已通过源码审查，真实 SCM、LocalService、注销、重启自启及其他电脑访问在 04 阶段验收。R02 备份停写和恢复就绪、R03 访问权限、R04 卸载和归档仍属后续运维阶段。Web 生产发布等待负责人另行放行。[Windows 实机验收步骤](SERVER_CONSOLE_V1_WINDOWS_ACCEPTANCE.md)

## 2026-11-20 源码控制台刷新与归档复测

候选包 20261120-202349-561947 的 manifest 对应 b51983b，登记 979 个文件，ZIP SHA-256 为 cdcb12dc88aae0d12d899d5563b52d5f6cd26dad76a7756837d232e479a2576d。回归原始日志为 .test-runtime/nov20-frozen-mcilr9xa/console-nov20-tests.log，冻结窗口事件位于 .test-runtime/nov20-frozen-mcilr9xa/refresh-events.jsonl。

| 检查 | 本机结果 |
|---|---|
| 源码启动 | 用空的临时安装目录直接运行 `web/launcher.py`，原生 Windows Qt 窗口打开并正常退出。 |
| 开发机窗口交互 | 模拟一次慢状态查询，横跨三个 30 ms 的定时周期。操作按钮始终可用，打开管理端的三次点击均到达 URL 捕获器。随后点击启动，界面即时确认排队，再点一次只执行一个模拟启动。归档失败弹窗的「重试归档」按钮也通过原生窗口测试。 |
| 开发机临时目录归档 | SCM 状态和卸载动作使用替身，目录移动使用真实 Windows 文件系统。正常归档成功。故意持有控制台测试进程的日志文件时，Windows 返回错误 5，原目录与文件保留。枚举捕捉到打开的日志，源目录、源目录父级和目标父目录 ACL 查询均成功。关闭句柄后重试成功，未再调用停服或删除注册，成果与备份字节及哈希一致，已有同名归档原样保留。 |
| 回归 | 部署、控制台核心和界面相关 64 项通过。原生 Windows Qt 专项另行验证 2 项通过。第一次普通归档回归曾返回错误 5，随后单项和完整回归均通过，该次瞬时失败的原因未确认。 |
| 测试机验收 | 用实际注册的 Windows 服务完成卸载。确认服务及后台进程已退出，程序内的 `data` 能归档到同级目录并核对成果和备份。实际移动失败时记录弹窗的错误、源目录和目标父目录 ACL、控制台工作目录及打开文件。关闭占用或处理权限后用「重试归档」，核对未再次停服或删除注册。最终退出控制台并验证可删除原程序目录。 |

现场错误 5 仍需结合实际访问令牌和文件占用核对。临时目录只证明该错误可由本进程的开放句柄触发，ACL 查询成功也仅说明 ACL 可读取。[Windows 文件访问权限](https://learn.microsoft.com/en-us/windows/win32/fileio/file-security-and-access-rights)

## 2026-11-17 第六步判定与数据目录日常访问

现场补充记录：12:58:23 WinSW 启动后端 PID 8496。12:59:08 向导报第六步失败时，SCM 仍显示 running，wrapper PID 2900，启动命令和服务退出码均为 0。没有重试，后来本机登录页和健康接口均可访问。旧版 Uvicorn 监听行无时间戳。

基线第六步在配置的本机地址发送 GET。监听地址为 `0.0.0.0:8000` 时，实际 URL 为 `http://127.0.0.1:8000/api/v1/health`，HTTP 超时为 2 秒，要求 HTTP 200 且 JSON `status=ok`，随后还要求进程扫描确认监听归属。约 45 秒内未共同满足即报启动失败，第七步的数据库健康检查尚未执行。现场旧日志没有 HTTP 状态或异常，因此不能判定当时是 HTTP 尚未就绪还是监听进程归属条件未通过。已知信息支持将本次故障归类为旧向导未确认就绪，无法据此判定服务启动失败。

新版第六步确认本安装 SCM 服务进入 running，第七步分别检查 Web 和数据库。SCM 仍在运行且健康检查超时可重新检查，直接沿用已完成阶段。失败和待确认保留进度，详情单次显示。探测日志记录请求开始时间、URL、HTTP 状态或异常类型，Uvicorn 输出含时间戳。

普通 Explorer 弹盾牌符合旧版 data ACL 模型：根目录取消继承，显式授权管理员组、SYSTEM 和 LocalService，未主动授权部署账号 SID。非提升令牌的管理员组仅用于拒绝权限。新版为当前部署账号 SID 授予数据根及日志、成果和备份读取权限，凭据目录及 `runtime.env` 使用独立保护。LocalService 对配置只读，对日志和成果可修改，对备份及包目录只读。修复入口可对原安装运行，无需重新注册或改动数据。该操作使用运行管理员控制台的账号，UAC 若切换账号，授权对象也随之改变。

构建提交 `6b4288ee196d7b14793989bb0e7a007adbf524f9`。ZIP 为 `web/release/web-center-windows/20261117-131427-932075/YindaWebCenter-Windows-x64.zip`，87,620,402 字节。SHA256 `99a58d49075fa4e3570f13e792650692a5c94f99025816133241ae7a667d35a0`。979 个 manifest 文件逐个校验通过。

| 类别 | 结果 |
|---|---|
| 独立运行的冻结程序 | 14 项通过。隔离 PG17 首次创建、迁移、登录、项目持久化、备份、重启、14 类正式原表及冻结 GUI 烟测。记录 `.test-runtime/readiness-frozen-20261117/readiness-frozen.log` |
| 冻结后端延迟就绪与接续 | 测试替身只提供 SCM running 状态。实际冻结进程尚未运行时，13:17:56 的本机 Web 探测返回 `TimeoutError`。重新检查后实际 Web 和数据库接口都返回 HTTP 200，前六步沿用，第七步完成。实际 Uvicorn 有时间戳。记录 `.test-runtime/readiness-frozen-20261117/readiness-probe.log` |
| 冻结后端真实启动失败 | 测试端口被占用时退出码 1，已有监听仍接受新连接。另有模拟 SCM 启动失败验证第六步标记失败，与第七步待确认区分 |
| 运维回归 | 61 项通过，含真实 HTTP 503、重新检查、前六步进度保留、错误只显示一次。普通 Windows 令牌实测保护的测试文件拒绝读取，之后还原测试 ACL 并核对文件内容 |
| 管理员实机待验 | 当前开发机管理员令牌为 0。全新管理员向导自行完成七步并打开网页、常用账号窗口中 `data` 和 `logs` 无盾牌、现有安装修复后原记录和文件可查且真实服务继续运行，均需在隔离现场机确认 |

最短现场复测：

1. 以负责日常运维的同一 Windows 账号，通过管理员入口运行新包根 EXE。用空闲端口和新的 PG17 测试库完成首次部署。在第七步待确认时点「重新检查」，确认无需重新输入数据库管理密码。成功后点击「打开 Web Center」，核对 `startup-probes.log` 的两个 200。
2. 退出管理员控制台，用普通 Explorer 打开 `data`、`logs`，复制测试成果和备份。核对无需点盾牌，普通令牌读取 `config/runtime.env` 仍被拒绝。
3. 对已有测试安装运行新版控制台并用 `--home` 指向原程序目录。执行「修复当前用户的数据访问权限」。完成后重复普通窗口访问，并核对原数据库记录、成果/备份哈希和网页可用性。[启动方式和账号说明](SERVER_CONSOLE_V1.md)

## 2026-11-17 Windows 现场修复复测

构建提交 `91c777d7e59bed32198ffd8a95d99b5ee71a78c5`。完整 ZIP 位于 `web/release/web-center-windows/20261117-123055-314046/YindaWebCenter-Windows-x64.zip`，长度 87,610,079 字节，SHA256 `1bd90862dac4371bb0cefa966a2435fed0c55e6e1faeab6fe38bda6c7b3f57f3`。

用户提供的日志证实同名数据库或账号阻断了第一次安装，第二次止于 PostgreSQL 连接检查。没有第六步日志。当前开发机的 WinSW 服务不存在，管理员令牌为 0，目标的实际 ACL 和进程句柄尚未取得。第六步和重启后删除失败的现场根因均待进一步取证。[脱敏证据与缺项](evidence/server-console-field-776a225f.md)

| 结果 | 验证内容 |
|---|---|
| 已实测，同一版冻结包 | 首次创建独立测试库、迁移、启动独立后端、HTTP 登录、备份和业务文件重启保留。完整冻结脚本 14 项通过，含全部 14 类 Excel 原表实际导出。保留与原 `field-frozen.log` 逐字节一致的 `.test-runtime/readiness-frozen-20261117/readiness-frozen.log`。 |
| 已实测，同一版冻结包 | 系统「－」最小化与恢复；设置中收起到托盘后窗口隐藏且控制台 PID 保留；「×」后控制台 PID 消失，测试 HTTP 继续正常。托盘图标双击恢复待现场确认 |
| 已实测，同一版冻结包 | 临时拒绝测试 GUI 读取 `runtime.env` 后，三张卡片变为「无法检查」，首页提示管理员运行及权限核对。验证后移除了临时测试 ACL |
| 已实测，同一版冻结包 | 冻结后端发现实际端口被占用，退出码 1，原监听者仍接受连接。核对本安装独立后端的进程路径、运行配置和监听归属后，发出停止事件并确认进程退出、端口释放 |
| 自动回归通过 | Windows 部署回归 57 项。含在拷贝、建库和注册前阻断实际占用端口并报告 PID。模拟 SCM 停止和注销，实际移动测试目录并核对归档中的成果与备份。日志 `.test-runtime/field-frozen-20261117/field-unit-04.log` |
| 人工待验 | 管理员向导七步成功、SCM 注册和 LocalService、服务停止和重启、SCM 安装中途失败后接续和卸载、真实卸载后的程序目录移除、Windows 注销存活及重启自启、其他电脑访问 |

最短实机复测：

1. 用有管理员权限的隔离 Windows 11 测试机，准备自动启动的 PostgreSQL 17 测试服务。解压新包到固定目录。先以普通模式检查「－」、托盘收起和恢复、「×」，再以管理员身份打开根 EXE，向导使用新的测试库、测试账号及端口。
2. 让独立测试进程先占用该端口再提交，核对失败阶段、端口/PID、原进程仍响应、尚未建库和注册。释放该测试端口或改用空闲端口，再走完七步。从网页写一条测试记录，上传成果，备份并保存文件哈希。
3. 核对 `sc.exe qc YindaWebCenterService`、`sc.exe queryex YindaWebCenterService` 和 wrapper/后端的实际 LocalService 进程账户。关闭控制台后再访问网页。停止后确认 PID 消失且端口释放，再启动；注销期间从第二台电脑发请求，重启后不开控制台且不手动启动，重新查状态并核对测试数据。
4. 用测试配置制造一次可恢复的中途失败，按屏幕选择重试，核对步骤、退出码和日志。选择卸载，核对 SCM 1060、后台 PID 消失，记录归档位置。退出控制台后移除程序目录，再检查测试库、归档成果和备份。

若原故障再现，留存同一时段的 `install.log`、`install-status.json`、WinSW wrapper/out/err、SCM 系统事件。删除失败另留存目标和父目录的 ACL、属性、精确错误号和持有句柄的进程。取证时移除用户标识、凭据及生产路径。[详细操作步骤](SERVER_CONSOLE_V1_WINDOWS_ACCEPTANCE.md)

以下是先前交付的历史记录。

日期：2026-11-07（Asia/Shanghai）。结论：**实际代码与可运行 Windows EXE 已交付，服务级现场验收尚未完成，不能标记为正式投产通过。**

## 早期候选记录

| 候选阶段 | 可追溯证据 |
| --- | --- |
| 6aa6495 · 完整冻结包 | 20261107-210612-477487，ZIP SHA-256 为 8cc14f0c9596f7543c1794ec31cc4fefb593b63b4d12dfa166ccf49620a21f6b。后端 109 通过、2 项隔离集成另行通过，Shared 56、前端 28 通过。本机、LAN 监听和旧布局冻结验证分别 14、15、15 项通过，覆盖 14 类正式原表、隔离 PG17、备份及重启数据保留。实际非管理员 GUI 在权限关卡停止。见[机器记录](evidence/web-center-product-20261107.json)、[窗口记录](evidence/web-center-product-gui-20261107.txt)及[浏览器截图](evidence/web-center-frozen-browser-20261107.jpg)。 |
| 390e04b · 统一入口交付 | 后端 100 通过、2 跳过，新建库隔离验证单独通过。见[唯一入口与产物说明](evidence/server-console-unified-entry-20261107.json)及[冻结运行证据](evidence/server-console-unified-runtime-20261107.json)。 |
| 1255f2c · 服务标识及旧任务保护 | 核对稳定服务标识、部署专属事件、旧任务冲突保护及拒绝访问。见[收口证据](evidence/server-console-v1-closure-20261107.json)。 |

早期每批的完整过程信息和折返记录见[原验收记录快照](https://github.com/lllllosers/YindaSurveySystem/blob/d6d96cbc9a085fd3f7cae062dee3828e784c1fd1/docs/web/SERVER_CONSOLE_V1_ACCEPTANCE.md)。这些记录是自动化、隔离 PG17、冻结运行或非管理员窗口证据。真实管理员安装、LocalService/ACL、SCM 停复服、注销、开机自启与外机 LAN 仍按[实机步骤](SERVER_CONSOLE_V1_WINDOWS_ACCEPTANCE.md)核验。恢复和本地升级待落实。
