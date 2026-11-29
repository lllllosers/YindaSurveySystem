# 引大调查数据采集系统 · Web Center Windows 部署

正式交付为完整 Web Center，包含业务后端、Vue 正式页面、Shared 协议和资料、Alembic、14 类正式 Excel 模板、Windows 服务及统一控制台。正常使用无需 Python、Node、Git 或 pgAdmin。PostgreSQL 17 仍需独立安装。

## 03-B 试用安装

使用 `YindaWebCenter-Windows-x64-trial-<源码短 SHA>.zip` 和随包校验值。试用包须解压到新目录，选择独立程序目录、数据根和专用数据库。04 阶段完成升级维护前，试用更新须先受控备份与独立验证，禁止以新包覆盖在用程序或数据目录。

双击冻结控制台后会请求 Windows 管理员权限，用于首次安装、启停、备份和设置自启。拒绝 UAC 时本次打开结束。后台服务继续使用 LocalService。部署和日常使用按下文操作。[Windows 实机验收步骤](SERVER_CONSOLE_V1_WINDOWS_ACCEPTANCE.md)

## 第一次使用

1. 解压完整 Windows x64 ZIP，将 `YindaWebCenter` 文件夹放在固定位置。不要只复制主 EXE。
2. 从 [PostgreSQL 官方 Windows 安装入口](https://www.postgresql.org/download/windows/) 安装 **17 x64**。记住安装时设置的管理密码；无需用 pgAdmin 手动建库。
3. 双击根目录带引大调查图标的 `引大调查Web中心.exe`，在 Windows UAC 中批准管理员权限。
4. 点击“首次安装 / 运行配置”。确认“程序安装目录”和“数据存储目录”，默认数据文件夹为 `data`。
5. 数据库页会检测 PostgreSQL 17 和系统服务。默认选择“创建本系统专用数据库”，只需临时填写 PostgreSQL 安装时的管理密码。默认专用库 `yinda_web_center`、普通运行账号 `yinda_web_user`，运行密码为每次新安装独立生成的强随机密码，无需记住。
6. 选择仅本机或局域网。仅有一张符合条件的网卡时自动选中，多网卡时确认实际办公室接口。需要跨办公室时填写路由器 WAN IPv4、外部端口和授权上级 CIDR。WAN IPv4 从路由器管理页读取。确认网络范围后可授权创建本安装的 Windows 防火墙规则。
7. 创建系统管理员账号，默认用户名 `admin`，自行设置并确认 8 至 128 位密码。这个账号用于网页登录，与 PostgreSQL 账号不同，没有固定默认密码。
8. 点击“完成配置并启动”，查看七步安装进度。不要关闭正在部署的程序。成功后显示“Web Center 已成功启动”、访问地址及“打开 Web Center”按钮；失败则显示具体阶段、处理建议和安装日志位置。
9. 返回同一个控制台管理启停、重启、环境检查、备份、自启及日志。选择普通退出时后台服务继续运行。

高级设置用于维护人员核对特殊端口、名称、已有空库和接续。已安装程序的监听和 Host 使用“网络访问 → 查看变更并应用”，沿用数据库和安装身份。局域网 DHCP 地址发生变化时，请重新确认网卡及路由器转发，或配置 DHCP 地址保留。其他电脑实际打开工作页面后，可分别保存同网段和跨办公室的人工确认记录。配置变更及网卡信息变化后须重新核对。

## 同网段与跨办公室设置

局域网只监听环回和明确选定的办公室 IPv4。下例使用 Web 内部端口 `8000`、路由器外部端口 `8001`、内部 IP `192.168.1.103`、WAN IPv4 `192.168.140.196` 和授权上级网段 `192.168.140.0/24`，实际值以现场为准。按控制台生成的参数在路由器虚拟服务器中手动设置 TCP。应用会精确放行 WAN Host，不将端口加入 Host 白名单。

防火墙专属规则限定后端程序、接口、Windows 网络配置文件、Web TCP 端口和来源。路由器保留客户端源地址时，核实后选择授权上级网段。路由器转换源地址时，确认服务器所见的转换 IPv4，并在路由器限制实际获准的上级来源。来源未核实时仅使用已选办公室网段，不附加上级范围。只操作安装 UUID 和程序路径共同匹配的规则。保留手动规则，不修改系统防火墙总开关。

应用网络配置会核对服务归属和端口，按原运行状态停服或保持停止，更新受保护的配置及获准规则。原先运行的后台须重新通过综合就绪才算成功。发生异常时恢复旧配置及规则。若恢复未完成，网络页提供“恢复上次网络设置”，并显示当前状态。待恢复记录只保存网络字段及规则状态。

网络变更或恢复未完成时，后台拒绝普通启动，包括 Windows 开机自启及失败后的重新启动。配置与规则核验完成后，控制台才为原先运行的服务发出一次性 Windows 启动许可并检查综合就绪。退出控制台或重启系统后，遗留记录仍需在网络页恢复，后台进程已运行也不能代替维护完成。

首次安装和失败接续执行相同的专属防火墙核验。后台服务在安装验证期间为手动启动，综合就绪通过后才启用并核对延迟自动启动。规则配置失败时请使用“接续已初始化的安装并启动”，保留原配置、数据库及阶段记录。旧配置未授权软件管理防火墙时，接续不会读取或修改防火墙规则。

## 数据保护和失败重试

自动创建只支持本机 PostgreSQL，先检查同名数据库与账号，已有任一对象就停止，不覆盖内容或修改密码。管理密码只通过子进程标准输入临时使用，不进入配置、日志或命令行。运行密码保存到受 ACL 保护的 `data/config/runtime.env`。

创建失败保留对象与创建阶段；本次创建成功的资源只在部署身份和 OID 匹配时允许继续。不要删除数据库、账号或数据来重试，不会静默改用另一个空库。已登记部署可选择“接续本系统已有安装 / 修复配置”；已有管理员不会被重置。失败后保留安装日志及阶段，由维护人员核对后重试。

```text
YindaWebCenter/
  引大调查Web中心.exe                 # 唯一正式 GUI，直接运行
  _internal/                         # 主程序依赖、官方 Logo
  service/YindaWebService.exe         # WinSW
  service/YindaWebServer/             # 独立后端及业务资源
  config/deployment.json             # 无密码的配置定位文件
  data/                              # 新安装默认位置，可另选绝对路径
    storage/                         # 界面称“成果文件”
    backups/
    logs/install.log                 # 安装阶段及错误
    config/runtime.env               # 含运行密码，不得公开
    config/install-status.json
    config/deployment-state.json
    packages/
```

PostgreSQL 自己管理数据库物理目录。Windows 部署使用唯一 flat 布局，数据库的 `storage/...` 相对引用仍按数据根解析。控制台和后台程序使用同一个 `runtime.env`，其中登记 `DATA_LAYOUT=flat`、程序目录、数据根和安装 UUID。接续时核对数据库、数据根、布局及安装 UUID。遇到缺少布局或安装标识的历史配置、嵌套 `data/storage` 或目录不匹配时，保留原配置与数据，交由维护人员核对。

本向导只复制相同版本缺少的程序文件，拒绝覆盖目标的不同版本；不实现在线升级。程序替换只处理 EXE、`_internal`、`service` 等不可变资源，不覆盖根 `config`、数据存储目录或外部数据。旧源码/便携真实数据迁移仍需维护人员先制定离线备份方案，不在本轮范围。

## Windows 后台服务

右上角「－」最小化到任务栏。「×」提供三个选项，默认收起到托盘，也可退出控制台并保留后台，或确认停服后退出。停服会影响其他网页使用者，失败时保留控制台。等当前维护结束后再关闭。双击托盘图标或在同一 Windows 会话再次打开同一安装可恢复原窗口。其他会话应返回原会话管理。

「运行与诊断」分别显示 Windows 服务状态、安装归属、两个健康探测、数据库连接和综合就绪，并可分别读取操作、安装、服务和探测日志。需要定位 DEP-002 时，可对候选 EXE 执行下列只读命令，使用本次新增的 JSON 路径。`--home` 指向已有配置的程序目录。报告不含密码、会话和完整配置，命令不启停服务。

```powershell
$probe = Start-Process -FilePath '.\引大调查Web中心.exe' -ArgumentList '--home "D:\IsolatedTrial\YindaWebCenter" --probe-health "D:\IsolatedTrial\health-probe.json"' -PassThru -Wait
$probe.ExitCode
```

首次安装会在建库前检查端口，启动时再次检查。若端口已被占用，界面显示端口及可识别的进程名和 PID。可在高级设置更换端口。停止和卸载会核对 SCM 状态和本安装后台进程，必要时通过安装专属停止事件请求后台退出。

失败页显示已完成阶段、处理建议及安装日志。「重试配置」返回向导。数据库已初始化时，「安装与设置 → 接续已初始化的安装并启动」复查已有数据库和服务文件后启动。若暂不继续，「卸载后台服务」会先确认服务和后台进程退出，再移除 SCM 注册。程序目录中的数据会整体移到同级归档目录，外部数据目录留在原位置。记下输出路径，退出控制台后手动删除程序目录。数据库、成果和备份可继续核对，归档中的运行配置仍受原权限保护。

安装错误查看数据目录下 `logs/install.log` 与 `config/install-status.json`。服务控制错误可在「运行与诊断 → 操作日志」查看，包含原始命令退出码和可取得的 SCM 状态、Win32 及服务退出码。WinSW 的 wrapper、out、err 日志位于数据目录下的 `logs`。

第六步确认本安装的 Windows 服务开始运行。第七步与日常启动、重启、重新检查和控制台概览共用就绪判定。先确认 SCM 注册、WinSW 进程及其 Web 监听子进程，再检查 `/api/v1/health` 和 `/api/v1/health/database` 返回本安装 UUID，其中数据库端点实际执行查询。探测后复查 SCM、监听 PID 和进程创建时间。UUID 随安装配置持久保存，可跨程序版本使用，仅用于诊断归属。未确认时可选「重新检查」；探测记录见 `data/logs/startup-probes.log`。

安装时为运行管理员控制台的 Windows 用户设置日常读取权限。请在负责日常运维的同一 Windows 账号下以管理员身份运行；如果 UAC 使用了另一账号的凭据，权限授予实际运行控制台的账号。日志、成果及备份可在普通资源管理器中读取和复制，`config/runtime.env` 继续受独立保护。

已登记安装可使用「安装与设置 → 修复当前用户的数据访问权限」。控制台的 `--home` 参数可明确指定符合当前配置合同的程序目录。

稳定服务 ID `YindaWebCenterService`、显示名 `Yinda Web Center`，长期复用且不随应用版本变化。WinSW v2.12.0 x64（MIT）以 `NT AUTHORITY\LocalService` 延迟自动启动，程序目录只读执行，数据目录允许必要读写。停止使用部署专属 Windows 命名事件，优雅退出 Uvicorn。控制台按 SCM 注册路径核对归属，不按端口杀其他程序。

旧 `YindaWebCenter` 计划任务存在时，**包括已禁用任务**，新部署及启动都会拒绝。先确认旧 Web 服务/进程已停止，必要时导出旧任务 XML，再由维护人员核对并人工移除任务注册项。仅禁用不够。本程序不会自动删除历史任务。若存在早期 `YindaWebCenterV1` 草案服务，由管理员用原配置和原 wrapper 核对后处理，不能用新 XML 操作旧项。

默认生产内网 HTTP 保留会话、Argon2、CSRF、权限、精确 Host、安全头。生产 API 文档关闭，只支持同源请求。内网 HTTP 不加密，不得映射到公网。控制台保留已有合法 HTTPS 地址检查。路由器由维护人员手动配置，Windows 规则仅包含经确认的 Web TCP 端口。

立即备份先确认本安装 Web 后台已停写。备份与后台运行共用实例互斥保护，转储数据库及复制成果完成后才登记完整备份。原服务运行时会尝试恢复并检查 Web 与数据库实际就绪，原先已停止则保持停止。旧备份无完成标识时显示待核对。真实 SCM 的停写、失败恢复及就绪仍需现场验证。完整恢复、升级和回退安排在 04 阶段。

## 开发机构建

在 Windows x64 Python 3.12 独立环境安装 `web/console-requirements.txt` 与 `web/backend/requirements-dev.txt`。在 `web/frontend` 执行 `npm ci`、`npm run build`。使用官方 WinSW v2.12.0 x64 和同版本 `LICENSE.txt`；构建脚本核对固定 SHA256。官方原 Logo 保存于 `web/assets`，`prepare_branding.py` 只做符号裁切及多尺寸 ICO 转换，不重新绘制。

```powershell
web/build/console-native-venv/Scripts/python.exe web/prepare_branding.py
web/build/console-native-venv/Scripts/python.exe web/build_formal_windows.py --winsw web/build/winsw-readiness-input/WinSW-x64.exe
```

构建可安装试用包时，在同一命令末尾加 `--trial`。试用包包含源提交、试用标识及文件清单。

每次输出独立 `web/release/web-center-windows/<时间戳>/YindaWebCenter/` 和 `YindaWebCenter-Windows-x64.zip`，不覆盖历史包。唯一构建实现为 `build_formal_windows.py`，唯一 GUI 源码为 `launcher.py`，运维门面为 `server_console_core.py`。`server_setup.py` 是同一 GUI 内的向导，`server_entry.py` 是后台维护程序。manifest 登记入口与文件哈希。后台 EXE 的构建烟测实际读取正式任务附表 JSON，核对 14 类附表身份、合同版本及原始文件 SHA-256。隔离冻结验收还通过 HTTP 下发和下载新任务，重建 Desktop SQLite 历史任务，并使用 Shared 读取器核对两个任务包。

实际结果见 [验收记录](SERVER_CONSOLE_V1_ACCEPTANCE.md)。非开发电脑需要按 [人工步骤](SERVER_CONSOLE_V1_WINDOWS_ACCEPTANCE.md) 完成管理员服务、注销、重启和其他电脑 LAN 验收，并填写 [空白记录模板](SERVER_CONSOLE_V1_WINDOWS_ACCEPTANCE_RECORD.md)。自动测试或独立进程运行不代表真实 Windows Service 已通过。
