# Field Deploy · 现场部署工作台

[![GitHub Actions](https://github.com/ShingLungChu/field-deploy/actions/workflows/build.yml/badge.svg)](https://github.com/ShingLungChu/field-deploy/actions/workflows/build.yml) · [MIT 许可](LICENSE) · [参与开发](CONTRIBUTING.md) · [Agent 协作](AGENTS.md) · [安全说明](SECURITY.md)

Field Deploy 用于在客户现场管理服务器和应用、发布物料、检查启动结果、采集日志。Windows、Linux 和 macOS 都可作为管理端。工作台使用本地资源，无需连接 DevOps 平台、CDN 或在线字体服务。目标机无法通过 SSH 访问时，可以把离线执行包带到 Linux 或 macOS 本机运行。

| 我要做什么 | 从哪里开始 |
|---|---|
| 第一次安装并发布应用 | [启动](#启动) → [推荐现场流程](#推荐现场流程) → [部署语义](#部署语义) |
| 与其他开发者或 Agent 协作 | [分工与评审](CONTRIBUTING.md) → [Agent 任务边界](AGENTS.md) → [流水线与下载](dev_build.md#github-actions) |
| 准备提交 Git 或搭建开发环境 | [提交范围与检查](dev_build.md#git-提交范围) → [开发环境](dev_build.md#搭建开发环境) → [测试与发布](dev_build.md#验证开发环境) |
| 接手工程，了解各个目录和程序 | [项目目录](#项目目录) → [源码维护索引](#源码维护索引) → [构建与验证](#构建与验证) |
| 迁移项目、定位物料或找回备份 | [管理端数据与目标机目录](#管理端数据与目标机目录) |
| 把部署任务带到隔离环境 | [离线执行包与生成脚本](#离线执行包与生成脚本) → [CLI](#cli) |
| 排查启动或部署故障 | [启动监测与日志](#启动监测与日志) → [错误日志与快速定位](#错误日志与快速定位) |

## 项目目录

以下路径相对于源码根目录。Windows 便携包只带运行所需的程序、资源和使用资料。Linux 和 macOS 发行包另带对应平台的离线依赖。运行、测试或构建后才会出现部分目录。

| 目录或文件 | 用途与维护方式 |
|---|---|
| `README.md` | 安装、现场操作和开发维护的总入口。新增目录、脚本或调整命令时，同步更新对应的用途、参数和产物位置。 |
| [dev_build.md](dev_build.md) | Git 提交清单、Windows 和 Linux/macOS 开发环境、离线依赖准备、测试、构建与发布检查。 |
| `CONTRIBUTING.md`、`AGENTS.md` | 人类与 Agent 共同使用的任务分工、开发边界、验证方式和交接要求。 |
| `LICENSE`、`SECURITY.md` | MIT 许可原文、安全问题私密报告方式和现场数据保管范围。第三方依赖遵循各自的许可证。 |
| `.github/` | `CODEOWNERS` 指定默认评审人，`ISSUE_TEMPLATE/` 及 `PULL_REQUEST_TEMPLATE.md` 用于记录任务与交接，`workflows/build.yml` 在 GitHub Actions 上测试、构建、校验并保留产物。 |
| `.editorconfig` | 编辑器共享的 UTF-8、缩进和文件结尾规范。 |
| `field_deploy/` | Python 主程序。页面和 CLI 共用同一套项目、物料、部署、重试及报表逻辑。 |
| `field_deploy/static/` | 工作台页面、脚本与样式。直接由本机服务加载，修改界面从这里开始。 |
| `scripts/` | 安装、启动、准备离线资源、构建和发布脚本。现场运维使用安装和启动脚本，维护人员使用构建和发布脚本。 |
| `tests/` | Python 功能测试、Node.js 界面逻辑测试和浏览器联调。按功能选择测试见[验证入口](#验证入口)。 |
| `docs/` | `v*.md` 记录各版操作与设计，`ui-v*/` 存放相应的界面截图和部分验收结果。 |
| `examples/` | `project.json` 用于理解项目配置，`deploy.json` 演示物料根目录和部署模式，`demo-incremental.zip` 是增量示例。另有服务器服务信息表模板和错误诊断报告示例。 |
| `run.py`、`pyproject.toml` | `run.py` 是 PyInstaller 启动入口。`pyproject.toml` 定义版本、Python 要求、安装后的 `field-deploy` 命令和测试目录。 |
| `requirements.txt`、`requirements.lock`、`requirements-dev.txt` | 依次为运行时直接依赖、锁定版本的运行依赖、开发测试依赖。开发清单引用锁文件并增加 pytest 和 HTTPX。 |
| `data/` | 管理端工作数据，包含项目、加密凭据、物料、任务和日志。升级时优先保留此目录，实际位置由启动方式决定。 |
| `wheelhouse/` | 当前平台的离线 Python 依赖包。源码 ZIP 不含这些文件，现场安装前核对平台、处理器架构和 Python 版本。 |
| `.venv/` | 本机 Python 虚拟环境，安装脚本在这里安装依赖。切换平台后需用对应平台的依赖重建。 |
| `.work/`、`.local/` | 前者存放临时测试数据、离线依赖、截图和验证脚本，`.work/release-wheels/` 是打包输入。后者可存放个人开发偏好。两者仅保存在本机，真实客户数据放在仓库外。 |
| `build/`、`field-deploy.spec` | PyInstaller 的构建中间文件和生成的打包配置。当前构建脚本从 `run.py` 生成配置，持久修改应落在构建脚本中。 |
| `dist/` | 解包后的可运行程序，如 `dist/field-deploy/` 或按版本留存的 `dist/v0.15.0/field-deploy/`。Windows 的 `_internal/` 存放运行库、页面和执行器，需与 EXE 一起保留。 |
| `releases/` | 可交付的 Windows、Linux、macOS 和源码压缩包，以及 `SHA256SUMS-<版本>.txt` 和 `release-manifest-<版本>.json`。 |
| `outputs/` | `ui-preview/` 存放历史界面原型及调整预览用的脚本，`v020-template/` 存放早期模板和检查结果。此处还保留模拟报表。实际工作台界面由 `field_deploy/static/` 提供。 |
| `.gitignore`、`.gitattributes` | 前者排除现场数据、依赖和构建产物，后者固定跨平台脚本换行符及二进制文件处理方式。 |
| `.pytest_cache/`、`__pycache__/` | pytest 缓存、Python 字节码缓存，可由相应工具重新生成。 |

## 版本与功能指南

**v0.15.0** 的“项目版本统计”按业务包编号和版本号分行。每行显示一条最新记录，点击“查看应用分布”可核对该版本的所有应用、机器 IP、JAR 和绝对目录。项目 Excel 与 CLI 也提供对应的版本汇总和文件明细。详见 [业务包版本与应用分布](docs/v0.15.0-业务包版本与应用分布.md)。

在统一备份根目录下按 `机器编号-应用名-YYYYMMDDHHmiss-批次ID或任务ID` 为每个应用单独建目录。工作台和 CLI 都能在部署前预览格式，部署后可用批次 ID 查找相关任务和备份路径。旧备份可在原位置继续用于重试。详见 [备份目录与部署批次](docs/v0.14.0-备份目录与部署批次.md)。

在“任务与日志”中点击“重试”，可复用目标机暂存的原物料，重新备份并替换，或复用已校验的备份重试替换。如果已经完成替换，可仅重启并监测。每次重试生成一条关联原任务的新记录。详见 [按任务重试](docs/v0.13.0-按任务重试.md)。

“项目版本统计”汇总各应用最新的本地业务包清单。可以定位同一业务包的多个版本、相同版本的文件内容差异和未识别的版本，查看每个版本对应的服务器与文件路径，导出项目 Excel。应用详情支持删除单条本地清单记录，保留服务器文件和历史记录。详见 [业务包清单与项目版本统计](docs/v0.12.0-业务包清单与项目版本统计.md)。

应用元数据支持跨页勾选和批量重新探测，可批量设置 bin/boot.conf 与 Nacos 注册检查、批量删除应用配置。单条删除和批量操作使用居中弹窗。详见 [应用元数据批量维护](docs/v0.11.0-应用元数据批量维护.md)。

应用详情提供业务包版本附录，可探测、查询历史和导出 Excel。全量部署默认保留现场业务 JAR 与 bin，非业务 JAR 备份校验后按新版清单更新。可以单独选择替换业务包，或使用新版 bin 并回填 boot.conf 的 9 项现场参数。详见 [业务包版本与全量部署](docs/v0.10.0-业务包版本与全量部署.md)。

服务器维护支持批量测试连接。项目总览的“下载模板”提供初始化下载和当前项目信息下载。应用元数据支持从已登记服务器一键加载应用，也可以删除单条本地配置。详见 [批量连接与应用加载](docs/v0.8.0-批量连接与应用加载.md)。

主菜单顺序为“服务器维护 → 应用元数据 → 项目版本统计 → 物料部署 → 任务与日志 → 数据字典”。左侧“当前项目”可切换项目，侧栏的“项目总览与约定”可新建、导入项目或编辑约定。

应用元数据每页默认 10 条，可选 10、20、50 条。任务和日志每页默认 20 条，可选 20、50、100 条，超过 100 条仍然保留。详见 [筛选分页与历史保留](docs/v0.6.1-筛选分页与历史保留.md)。多主机扫描、公共 JAR 批量更新、Linux/macOS 本机执行及 CLI 操作见 [v0.6 操作指南](docs/v0.6-批量扫描与离线发布.md)。

## 启动

**Windows x64 便携包**解压后双击 `start-workbench.cmd`，也可以在解压目录的 PowerShell 中运行 `.\field-deploy.exe --data-dir ./data serve`。运行环境已打包，无需另装 Python。保持后台终端运行，浏览器只访问 `127.0.0.1`。首次设置至少 12 字符的主口令，之后每次启动需解锁。

**Linux x86_64 离线包**需要 Python 3.11、venv/pip、glibc 2.28 或更高版本。从解压目录运行以下命令。

```bash
bash scripts/install_linux.sh
bash scripts/start_linux.sh
```

**macOS 离线包**按 Apple Silicon 或 Intel 选择对应发行包，准备 Python 3.11、venv/pip 后从解压目录运行以下命令。

```bash
bash scripts/install_posix.sh
.venv/bin/python -m field_deploy --data-dir ./data serve
```

仅使用 CLI 时，安装完成后直接执行 `.venv/bin/python -m field_deploy --help`，可跳过启动工作台的步骤。

### 安装和启动脚本

| 脚本 | 运行位置与作用 |
|---|---|
| `scripts/start-workbench.cmd` | 构建时复制到 Windows 便携包根目录。双击包内的 `start-workbench.cmd`，脚本切到自身所在目录，使用同目录的 `field-deploy.exe` 和 `data/` 启动工作台。 |
| `scripts/install_linux.sh` | 适用于 Linux x64 发行包。检查 Python 3.11 和处理器架构，创建 `.venv/`，从 `wheelhouse/` 离线安装锁定依赖。 |
| `scripts/install_posix.sh` | Linux 和 macOS 共用的安装入口。按系统和架构选择 `wheelhouse/<平台>/`，Linux 兼容平铺的 `wheelhouse/`。可用 `FIELD_DEPLOY_PYTHON` 指定解释器，用 `FIELD_DEPLOY_WHEELHOUSE` 指定依赖目录。 |
| `scripts/start_linux.sh` | 从项目根目录调用 `.venv/bin/python` 启动本机工作台。可追加 `--port 8766` 或 `--no-browser`。 |

### 从源码启动

使用 Python 3.11 或更高版本。下面是 Bash 下运行工作台的最小步骤。开发、调试和运行测试请按[开发环境与构建指南](dev_build.md)创建独立环境和数据目录。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.lock
python -m field_deploy --data-dir ./data serve
```

离线安装时，将上面的安装命令换成 `python -m pip install --no-index --find-links wheelhouse -r requirements.lock`，将 `wheelhouse` 指向实际存有匹配 `.whl` 文件的目录。

## 管理端数据与目标机目录

**升级前先确认实际的数据目录。** 直接运行程序时，显式指定的 `--data-dir` 优先，其次是环境变量 `FIELD_DEPLOY_DATA`。两者都未指定时，打包程序使用可执行文件旁的 `data/`，源码运行使用当前工作目录下的 `data/`。Windows 启动脚本固定指定脚本旁的 `data/`。切换目录会打开另一套项目和任务记录。

迁移前等任务结束，退出使用该目录的工作台和 CLI，复制完整数据目录，用原主口令解锁。若曾指定其他日志保存目录，请另行保留。服务器上的备份和暂存物料仍在原机器上。

| 管理端路径 | 内容与保留原因 |
|---|---|
| `data/field-deploy.sqlite3` | SQLite 保存项目、服务器、应用、数据字典、凭据密文、业务包快照、物料索引、计划、任务和诊断索引。只复制数据库会遗漏物料和日志文件。 |
| `data/artifacts/<物料ID>/` | 已登记的原始物料或目录打成的 ZIP，供生成计划、部署和导出离线包使用。 |
| `data/uploads/`、`data/batch-materials/` | 分别用于接收上传和按批量计划拆分实例物料。程序完成登记后清理临时文件，运行中请勿手工清理。 |
| `data/offline/` | 离线执行目录及同名 ZIP。包内含项目快照、凭据密文和所选物料，按客户项目资料保管。 |
| `data/logs/` | 从应用采集的日志，默认按项目、应用、任务分目录保存。自定义采集输出目录时以任务详情为准。 |
| `data/error-logs/` | 工作台自身的中文诊断报告和 JSON，按日期保存。用任务或报告编号定位，详见[错误日志与快速定位](#错误日志与快速定位)。 |

目标机有三个独立目录，具体位置以“项目总览与约定”和“应用元数据”为准。

| 目标机位置 | 用途与排查入口 |
|---|---|
| 应用根目录，例如 `/data/ptms-service/` | `bin/restart.sh` 是应用提供的重启脚本，`bin/boot.conf` 保存启动参数，`config/` 放现场配置，`logs/` 放应用日志。JAR 可能位于 `target/lib/` 等子目录，实际替换位置以探测计划为准。 |
| 任务临时根目录 `staging_root`，默认 `/tmp/field-deploy/` | 执行任务使用 `<项目ID>/<应用ID>/<任务ID>/`。其中可能包含 `worker.py`、暂存物料、解压目录 `payload/`、映射后的 `payload-resolved/`、`journal.json`、`restart-output.log` 或采集用的 `collected.log`。从备份或替换阶段重试依赖原始暂存物料，清理前先确认是否还需重试。 |
| 统一备份根目录 `backup_root`，默认 `/data/field-deploy-backups/` | 每个实例独立保留替换前的文件和校验清单。通过“任务与日志 → 查看详情 → 备份位置”查实际目录，命名规则见[部署语义](#部署语义)。 |

应用互斥锁在应用根目录的**父目录**。例如应用为 `/data/ptms-service`，锁文件为 `/data/.ptms-service.field-deploy.lock`。遇到遗留锁，先核对锁中的任务编号、PID 和时间，并检查目标机上的任务进程与阶段记录。

## 推荐现场流程

1. 创建项目或导入服务器服务信息表，先核对解析预览中的服务器、应用数量和警告，再确认入库。
2. 补齐每台服务器的 IP、SSH 端口、用户名、密码。指纹可选填；“测试连接”验证登录和 SFTP，首次成功自动填入指纹，保存后后续连接严格比对。
3. 先在“数据字典”初始化或维护模块，再通过联动下拉框选择模块名称与标识。补齐应用部署根目录、端口及 Nacos；日志默认生成“部署目录/logs/模块标识.log”，支持自定义和复制多个日志配置。必要时填写 `-l y`、JAVA_HOME 和可选的 JAR 替换子目录。单文件目标名只用于直接上传的一个 JAR，可留空。
4. 服务器预先准备应用目录、`bin/restart.sh`、`config/`。执行账号需有应用、备份和临时目录读写权限，以及应用进程和监听端口的查看权限。远端独立执行器需要 Python 3.8+、bash、ps，Linux 端口检查使用 ss 或 netstat，macOS 使用 lsof。程序不安装远端软件、不提升权限。
5. 拖放或选择物料与 target 目录，指定各服务器扫描范围，点击“生成执行计划”统一处理；核对应用实例、模块、旧文件、实际替换路径和保护目录，再确认部署。批量模式为增量；单应用模式保留全量与人工映射。
6. 在任务详情查看各阶段及时间。需要日志时进入应用列表点击“采集日志”，然后打开日志窗口或下载。

原始客户表保持不变。提供的旧表含合并单元格、多行模块和多端口；导入器只展开真实合并范围，以“主机 + 安装目录”合并部署单元，保留模块列表。脱敏 IP、无法明确拆分的账号密码和缺失安装目录会给出提示。表中环境说明、备注与单元格内容不会作为程序指令执行。

标准模板包含“项目 / 服务器 / 应用 / 应用字典 / 填写说明”五页。旧版四页模板仍可导入，自动生成字典。可在工作台下载，或使用 `template` 命令生成。导出永远不包含密码或 Nacos Token。编辑同一服务器时密码留空会保留已有密码；可用 CLI `password` 交互更新。导出的空密码表不是凭据备份，完整备份应复制数据目录并另行妥善保管主口令。

## 离线执行包与生成脚本

`releases/` 中的程序发行包用于安装工具。现场交付的任务包从当前项目导出，位于 `data/offline/`。需要在多台机器上执行同一批任务时，将同一个 ZIP 分别带到各台机器，解压后选用本机对应的脚本。

| 现场需求 | 导出入口 | 生成的任务包与执行方式 |
|---|---|---|
| 已登记应用，指定部署、重启、监测或日志采集 | “Linux / macOS 离线包”或 `offline-export` | `offline-<编号>/` 内的脚本调用 `offline-run`，按指定服务器执行预设命令。 |
| 上传多个模块或公共 JAR，到现场再匹配实例 | “物料部署”中的批量离线导出或 `batch-export` | `batch-offline-<编号>/` 内的脚本调用 `batch-run`。在目标环境重新扫描目录，再按实际匹配结果确认部署。 |

| 包内文件 | 何时使用、会做什么 |
|---|---|
| `README.txt`、`commands.json` | 先阅读说明并核对项目、服务器、物料、命令或扫描范围。需要改动时回到管理端重新导出。 |
| `run-<服务器标识>-local.sh` | 在目标 Linux 或 macOS 本机执行。按本机文件系统上的配置路径操作，无需 SSH，执行前务必核对所在机器。 |
| `run-<服务器标识>-ssh.sh` | 在可连通目标机的跳板机执行。经 SSH 访问对应服务器，使用已登记的凭据并比对主机指纹。 |
| `cli.sh` | 两类脚本共用的入口。先校验文件，再选择可用的 Python 环境，必要时调用 `runtime/scripts/install_posix.sh` 离线安装依赖。也可用 `bash cli.sh jobs` 或 `bash cli.sh errors` 查看包内记录。 |
| `verify.py`、`checksums.json` | 每次启动时按清单校验脚本、物料和运行资源的 SHA-256。任务数据库会随执行更新，命令执行前另行核对项目快照。 |
| `runtime/`、`data/` | 前者包含程序、安装脚本和离线依赖。后者保存项目快照、所选物料及本次执行记录。各机器的执行记录保存在各自的包内。 |

例如服务器标识为 `app-01`，在该目标机解压后的任务包根目录运行 `bash run-app-01-local.sh`。输入原主口令，核对计划后按提示确认。部署或重启会直接影响目标应用。任一步失败即停止后续任务，保留当前包的 `data/` 供排查。同一命令集在同一份执行记录中有重复执行保护。升级工具后请重新导出，以便现场使用新版执行器。

## 部署语义

| 步骤 | 增量部署 | 全量部署 |
|---|---|---|
| 物料识别 | 优先使用 deploy.json；无声明保守建议增量 | 必须人工明确选择全量 |
| 备份范围 | 所有 JAR 为探测确定的旧文件；非 JAR 资源按计划中的相对路径 | 备份所有被覆盖或移出的旧文件，包含需要更新的 bin 文件 |
| 清理范围 | 通过备份校验的待替换文件和匹配旧 JAR | 保留业务包时，旧非业务 JAR 全部移出。替换业务包时重建非保护目录 |
| 文件迁移 | 按批次计划迁移 JAR 及资源；默认确定新增或替换路径 | 按完整物料安装新版依赖。保留业务包时跳过新包里的所有业务 JAR |
| 保护范围 | 保护 bin、config，默认另保护 logs | 保留 config，默认保留 logs。bin 可选保留，或同名覆盖并回填启动配置 |

JAR 作为完整文件部署。所有层级的增量 JAR 通过同一规划模块识别：先核对内部模块及 classifier，再用相对路径、同目录线索、完整文件名、同版本和唯一模块候选自动定位。已识别项直接展示结果，只有仍有歧义的项才要求人工输入。新增依赖根据明确的包内路径、配置的子目录或同批匹配结果自动定位；不能确定时选择新增位置。同版本保留现有名；升级保留可信命名和 classifier，任意改名的 Maven 包按内部信息推导目标名。执行前重新核对计划及旧文件 SHA-256。

支持 `.jar`、`.zip`、`.tar.gz`、`.tgz`、`.tar` 和直接上传本地目录。目录先统一登记为保留所选目录名的物料，例如 `target/lib/...`；JAR 与资源共同参与一个部署批次。`bin/` 和 `config/` 不参与整目录清理。全量选择更新 bin 时才会单独校验和回填 `bin/boot.conf`。单个 JAR 不允许全量部署，全量需提供完整应用物料。

示例物料根目录 `deploy.json`：

```json
{"mode":"full","application":"account-service","root":"release"}
```

物料同时包含 `release/lib/...`、`release/static/...` 等文件。`deploy.json` 只作为部署元数据，不进入应用目录。它不执行脚本。程序限制单包 2 GiB、解压 10 GiB、100,000 个条目，拒绝路径穿越、链接、特殊文件、加密 ZIP、重复文件和文件/目录冲突。

备份使用服务器标识和应用模块名称，时间取目标机开始备份时的本地时间。单应用使用任务 ID，批量部署中的每个实例使用同一个批次 ID。若目录重名，后一个实例改用自己的任务 ID，清单仍保留批次 ID。以下为全量任务的目录示例。

```text
<backup_root>/
  APP01-支付结算-20261214173005-8c425210f50f46e68f49d2d34191d32b/
    manifest.json
    business-versions.json  # 全量发布时额外记录部署前业务版本
    files/                  # 保留应用内原相对路径与文件权限
      target/lib/treasury-common-config-2.0.4.jar
```

备份先在任务临时目录生成，再移动到统一备份目录（同盘 rename，跨盘复制并移除源），校验清单与每个文件的 SHA-256，并验证临时备份目录已消失。通过后才允许清理、替换。替换失败时自动恢复本次文件备份并验证；启动监测失败时保留部署现场与备份，不自动再次重启或切换版本。目录所有权由部署账号决定；不备份空目录、ACL、扩展属性或数据库状态。

运行中的应用仍可能读到替换过程，因此应在维护窗口使用。此版本不是滚动发布或原子发布系统；不会先停止应用，也不自动执行数据库迁移。现场有多实例无损发布要求时需增加流量切换、停服和发布目录切换策略。

## 启动监测与日志

- 默认用 `bash -lc` 加载登录环境，再进入 `bin` 执行 `bash ./restart.sh`，仅允许空参数或 `-l y`。JAVA_HOME 可选填，显式填写时检查指定 JDK 的执行权限和 `java -version`；留空时使用登录环境及脚本自身设置。记录实际用户与可定位的 Java 路径。检测到 Java 权限错误即报告，不再等待进程超时。
- 每 3 秒运行 `ps` 匹配进程。使用 `ss -lntp` 或 `netstat -lntp` 检查精确监听端口，并要求端口属于匹配的进程，避免 grep 自匹配和端口子串误判。多个监听端口需全部通过；无端口配置时仅检查进程。
- 重启前记录日志 inode、偏移和边界内容，只对之后新增内容检查“启动成功”或 `start {applicationName} success`（占位符使用模块标识）。支持配置编码及多条文本关键字，并处理常见日志截断/轮转。独立 `monitor` 命令从调用时刻开始观察新日志，不把历史日志作为本次启动证据。
- Nacos 使用 1.x/2.x 命名服务兼容接口 `<base>/v1/ns/instance/list`，如基础地址 `http://nacos:8848/nacos`。核对服务名、group、namespace、cluster、IP/端口、healthy/enabled；不是仅检查 Nacos 本身可用。请求由目标服务器发出，需目标能够访问 Nacos。支持加密存储 Access Token；令牌失效需更新。纯 Nacos 3.x 新鉴权/API 需适配，尚未做现场联调。
- 每个监测阶段默认 180 秒超时。超时直接显示阶段、原因和 UTC 采集日期时间，本地报告不含冗长堆栈；工作台按本机时区显示。随后尝试采集应用日志，采集失败不会覆盖原始失败原因。Nacos 未启用时明确标注“跳过”。
- 日志大小 **≤ 5 MiB** 原样下载；**> 5 MiB** 采集开头与结尾各 20,000 行，以标记分隔。两段可能重叠，按用户指定范围分别保留。日志正在写入时采集不是原子快照。下载后进行 SHA-256 校验，保存到 `data/logs/<项目>/<应用>/<任务>/<原文件名>`。可临时更改服务器采集目录及本地保存根目录，日志名保持不变，不改写元数据。日志本身不加密，可能含业务敏感数据，应按项目要求保管。

## CLI

在 Windows 便携包目录的 PowerShell 中，将 `python -m field_deploy` 替换为 `.\field-deploy.exe`。全局参数 `--data-dir` 放在子命令之前。主口令默认交互输入，自动化可通过受控环境变量 `FIELD_DEPLOY_PASSPHRASE` 提供。使用 `python -m field_deploy <子命令> --help` 查看参数。

| 目的 | 子命令与影响范围 |
|---|---|
| 打开工作台、管理项目 | `serve` 启动本机服务，`init` 初始化或解锁凭据库，`projects` 列出项目，`configure` 从 JSON 保存项目，`password` 更新服务器密码。 |
| 交换信息表 | `template` 生成模板，`import` 默认预览，追加 `--apply` 后写入，覆盖已有项目还要加 `--replace`。`export` 导出不含密码的信息表。 |
| 核对服务器 | `host-key` 仅读取指纹。`test-connection` 首次登录与 SFTP 测试通过后保存指纹。批量 `check-servers` 仅在指定 `--save-first` 时保存首次指纹。 |
| 维护应用 | `load-apps` 默认只探测，`--apply` 新增配置，`--sync-boot` 同步已登记应用的现场参数。`app-batch` 批量重新探测、设置或删除配置。`remove-app` 删除单条本地配置，服务器文件保留。 |
| 核对业务包 | `business-versions` 查询单应用快照，`--scan` 重新探测，`--remove-path` 按指定快照修订本地记录。`project-versions` 汇总项目，可用 `--output` 导出 Excel。 |
| 发布单应用 | `upload` 登记本地物料，`plan` 生成计划，`deploy --yes` 执行备份和替换。默认随后重启，追加 `--no-restart` 可跳过。 |
| 批量发布 | `batch-plan` 扫描并生成增量计划，`batch-deploy` 按选中的实例执行。默认不重启，需重启时在生成计划时指定 `--restart`。 |
| 携带任务到现场 | `offline-export`、`batch-export` 生成离线包。`offline-run`、`batch-run` 在现场执行包内命令，详见[生成脚本](#离线执行包与生成脚本)。 |
| 重启与排查 | `restart` 重启并监测，`monitor` 单独监测，`logs` 采集应用日志。`jobs` 查询任务，`errors` 查询工具诊断。 |
| 处理遗留任务 | `retry` 从允许的阶段重试。`acknowledge` 仅在人工核实远端已停止后将本地遗留任务标记为中断，不移除目标机上的锁。 |

下列命令按用途独立选用。请先将示例项目、应用、机器及尖括号占位符换成实际值，再执行对应命令。`--yes` 表示已核对目标及操作范围。

```bash
python -m field_deploy --data-dir ./data init
python -m field_deploy template ./服务器服务信息表.xlsx
python -m field_deploy --data-dir ./data import ./原始信息表.xlsx --project customer-a --name 客户项目
# 上一步仅预览；核对后实际写入，覆盖已有项目需加 --replace。
python -m field_deploy --data-dir ./data import ./原始信息表.xlsx --project customer-a --name 客户项目 --apply
python -m field_deploy --data-dir ./data projects
python -m field_deploy --data-dir ./data configure ./project.json
python -m field_deploy --data-dir ./data password customer-a app-01
python -m field_deploy --data-dir ./data test-connection customer-a app-01
# host-key 仍可用于只读取指纹，不保存。
python -m field_deploy --data-dir ./data business-versions customer-a account-service --scan --output ./versions.xlsx
python -m field_deploy --data-dir ./data upload ./release.tar.gz
# 也支持直接上传目录，保留 target/... 相对路径。
python -m field_deploy --data-dir ./data upload ./target
# 包含 JAR 的增量计划会连接目标探测。Linux 或 macOS 本机执行时，在 plan 和 deploy 中都指定 --execution local。
python -m field_deploy --data-dir ./data plan customer-a account-service <artifact_id> --mode incremental
# 只有未识别项才需 --jar-map ./old.json（旧文件）或 --jar-targets ./new.json（新增路径）。
# 包含 JAR 的增量部署及全量部署均需传入探测确认后的 plan_id。
python -m field_deploy --data-dir ./data deploy customer-a account-service <artifact_id> --mode incremental --plan-id <plan_id> --yes
# 仅在需要单独重启时使用下一条命令。
python -m field_deploy --data-dir ./data restart customer-a account-service --yes
python -m field_deploy --data-dir ./data monitor customer-a account-service
python -m field_deploy --data-dir ./data logs customer-a account-service
# 只更改本次采集和保存目录，文件名从应用元数据中读取。
python -m field_deploy --data-dir ./data logs customer-a account-service --source-dir /data/other-logs --output-dir /data/collected-logs
python -m field_deploy --data-dir ./data jobs <job_id>
python -m field_deploy --data-dir ./data errors
python -m field_deploy --data-dir ./data errors <error_id>
python -m field_deploy --data-dir ./data export customer-a ./服务器服务信息表.xlsx
```

`upload` 返回 JSON 的 `id` 字段就是后续命令的 `<artifact_id>`。`plan` 可能连接目标机探测路径并保存清单，`deploy` 确认后才备份和替换应用文件。执行类命令持续输出 JSONL 阶段事件及最终 JSON，失败退出码为 1。成功日志任务的 `result.local_path` 为本地文件链接目标。工作台的连接窗口展示 SSH 命令。

发生断电或断网，不自动重试破坏性步骤。保留本地任务、远端 `journal.json`、`manifest.json` 和应用父目录下 `.<应用目录名>.field-deploy.lock`。先检查远端进程是否仍在执行、目标文件状态和备份，再决定恢复。确认远端已停止后，可执行 `acknowledge <job_id> --remote-checked` 将本地遗留任务标为已中断；该命令不会移除远端锁，需现场核实后手工处理。程序不会自行判断宕机锁为可删除。

## 错误日志与快速定位

任务失败、输入校验失败和本地程序异常会输出两份诊断报告：

```text
data/error-logs/YYYY-MM-DD/ERR-YYYYMMDD-HHMMSS-随机编号.log
data/error-logs/YYYY-MM-DD/ERR-YYYYMMDD-HHMMSS-随机编号.json
```

`.log` 为 UTF-8 中文报告，适合直接阅读；`.json` 保留结构化字段，方便后续接入现有 DevOps 平台。错误代码稳定区分问题类别，每次事件另有唯一报告编号。报告按以下顺序组织：结论 → 错误代码/编号 → 失败阶段和日期 → 目标主机及应用 → 原始错误 → 当前影响/恢复结果 → 可能原因（明确是待核实推测） → 排查步骤 → 备份与现场文件位置 → 事件时间线 → 本地/远端技术堆栈。

监测超时还会保留最后一次探测证据：匹配到的 PID 与端口所属 PID、日志文件是否存在/编码/读取起点/大小、Nacos HTTP 状态和匹配实例的健康字段。证据不包含 Token，也不把“可能原因”当作已确认结论。

| 错误代码 | 含义 | 首先检查 |
|---|---|---|
| FD-SSH-001 / 002 / 003 | 连接 / 认证 / 主机指纹失败 | 网络与 SSH、账号密码、可信控制台公钥 |
| FD-ARTIFACT-001 / 002 | 解包 / 上传校验失败 | 包结构、deploy.json、SHA-256 |
| FD-BACKUP-001 / 002 | 备份 / 备份后状态变化 | 权限、磁盘空间、清单及并发修改 |
| FD-DEPLOY-001 / 002 | 清理 / 替换失败 | 当前文件、恢复结果及备份清单 |
| FD-RESTORE-001 | 自动恢复失败 | 暂停后续操作，按备份清单核对 |
| FD-START-001 / 002 / 003 | 脚本 / 进程端口 / 新日志失败 | restart-output.log、进程 PID、日志路径与关键字 |
| FD-NACOS-001 | 注册检查失败 | 服务维度、鉴权及目标实例健康状态 |
| FD-LOG-001 / 002 | 采集 / 下载失败 | 远端读权限、本地目录、网络及校验 |
| FD-INPUT-001 / FD-INTERNAL-001 | 输入 / 程序异常 | 字段提示或技术堆栈 |

工作台“任务与日志”页可查看、下载报告；失败任务详情直接展示排查顺序。CLI 执行失败时向标准错误输出中文摘要和报告路径，使用 `errors <编号>` 可读取完整报告，无需再次解锁凭据。若磁盘已满导致日志无法写入，仍保留原始错误和摘要，不会让“写日志失败”掩盖部署故障。

错误报告不记录请求正文、SSH 密码或主口令；已知凭据和常见 password/token 字段会脱敏。脚本失败时采集最后 40 行、最多约 64 KiB 的输出并脱敏。应用原始业务日志仍按日志采集功能原样下载，应区别于诊断报告。完整示例见 `examples/错误诊断报告_示例.log`，它由沙盒故障注入生成，不代表真实服务器发生过故障。

## 凭据与本地边界

密码存储格式为 `sm4:v1:<Base64(version | IV | ciphertext | HMAC)>`。主口令经 scrypt（随机 salt，N=32768、r=8、p=1）派生独立 SM4 和 HMAC 密钥；SM4-CBC 使用随机 IV 与 PKCS#7，HMAC-SHA256 绑定项目/记录上下文，先验证再解密。Base64 只用于编码，保密来自 SM4 和主口令。

SQLite 保存项目、加密凭据、物料清单与任务审计。主口令仅驻留内存，不写配置文件；主口令遗失无法解密。普通 SSH 部署在发送密码前核验固定公钥指纹。仅显式“测试连接”允许首次获取指纹，登录与 SFTP 测试成功后由用户保存；之后严格比对。浏览器 API 需要每次启动随机生成的会话 Token，Token 使用 URL fragment 传入并转入 sessionStorage；监听仅限本机，拒绝跨来源请求。局域网共享、多用户 RBAC、远程 Web 服务不在本版范围。

## 源码维护索引

### 一次部署经过哪些程序

1. 页面由 `static/deployment.js` 提交请求，`api.py` 接收并校验。命令行从 `cli.py` 进入。两种入口都使用相同的部署引擎。
2. `engine.py` 登记物料、生成计划、创建任务。批量场景先由 `batch.py` 扫描并匹配每个应用实例，再分别生成计划。
3. `transport.py` 通过 SSH/SFTP 或本机子进程运行目标机的 `worker.py`。执行器来自 `remote_agent.py`，支持独立运行，依赖 Python 标准库。修改目标机行为时，维护这份源码并重新生成发行包和离线执行包。
4. 执行器在应用锁内复核计划，备份并校验通过后才清理和替换文件。执行器逐行输出 JSON 事件，管理端据此更新任务、保存业务包清单，失败时生成诊断报告。

例如，批量上传公共 JAR 后缺少某个应用，先查 `batch.py` 的扫描范围和物料分配。应用已经匹配但旧 JAR 位置错误，查 `remote_agent.py` 的模块识别和路径解析。界面展示的路径与任务结果不一致，再核对 `engine.py` 返回值与 `static/deployment.js` 的渲染。

### Python 模块

下表文件均位于 `field_deploy/`。日常操作使用工作台或 CLI，单独运行内部模块可能缺少任务上下文。

| 文件 | 维护内容与设计意图 |
|---|---|
| `__init__.py`、`__main__.py`、`cli.py` | 依次提供版本号、`python -m field_deploy` 入口和命令分发。`serve` 启动本机服务，其他子命令直接调用业务模块。 |
| `api.py` | 工作台 HTTP 接口、会话校验、上传下载和后台任务调度。页面与 CLI 行为不一致时先比较两个入口传入的参数。 |
| `models.py` | 项目、服务器、模块字典、应用、Nacos 和部署请求的数据结构。统一检查引用关系、目录重叠和参数范围。 |
| `store.py`、`crypto.py` | 前者管理 SQLite、任务互斥、分页索引和物料路径。后者负责密钥派生、SM4 加解密及完整性校验。调整凭据字段时同步检查读写与脱敏。 |
| `excel.py` | 生成服务器服务信息表、导入标准表和历史表、处理合并单元格及安全导出。修改模板字段时一并检查读回逻辑。 |
| `maintenance.py`、`application_batch.py` | 前者处理批量测试连接、加载、重新探测和单项删除。后者核对勾选的配置及日志副本关系，批量修改本地启动参数、Nacos 或删除配置。实际写回目标机 `boot.conf` 由全量部署策略控制。 |
| `materials.py` | 将页面和 CLI 提交的目录整理成保留层级的 ZIP，检查相对路径、文件类型和容量，再交由引擎登记。 |
| `engine.py` | 管理单应用计划、物料摘要、执行上下文、任务状态、重试和日志下载。负责把管理端保存的配置转成执行器请求。 |
| `batch.py`、`batch_bundle.py` | 前者匹配多主机、多模块和公共 JAR，按实例拆分物料。后者组织批量执行、导出扫描请求和现场重新扫描，前序失败时停止后续任务。 |
| `transport.py` | 校验 SSH 指纹、传输文件、运行子进程、读取阶段事件。SSH 与本机模式共用执行器协议。 |
| `remote_agent.py` | 探测应用和 JAR、解包、核对旧文件、备份、替换、失败恢复、回填启动参数、重启监测及日志采集。这里直接操作目标机文件。 |
| `retry.py` | 根据已完成阶段决定可重试的动作，核对原任务目标和暂存物料来源，避免重复上传或误用其他应用的备份。 |
| `offline.py` | 生成指定应用的离线命令集、复制加密项目快照和运行资源、生成 `cli.sh` 与 `verify.py`、校验后执行。批量扫描包也复用这些公共脚本。 |
| `business.py`、`project_versions.py` | 前者保存单应用业务包快照和手动修订，后者汇总各应用最新有效清单，按业务包和版本统计，生成项目 Excel。 |
| `diagnostics.py` | 将失败阶段、异常和任务现场整理成错误代码、排查步骤、脱敏报告及 CLI 摘要。 |

### 工作台页面与交互

以下文件位于 `field_deploy/static/`。`index.html` 按依赖顺序加载本地资源。新增脚本或样式后需要在此登记。

| 文件 | 维护内容 |
|---|---|
| `index.html`、`app.js` | 页面骨架、导航、项目切换、API 请求、视图刷新、弹窗与公共操作。 |
| `style.css`、`workbench.css` | 基础颜色、排版、通用控件，以及工作台布局、表格、侧栏和窄屏适配。 |
| `forms.js`、`lists.js` | 表单校验、服务器与应用编辑、日志采集、筛选分页、任务历史和离线命令选择。 |
| `workspace.js` | 连接状态、数据字典初始化和任务详情中的执行过程、应用日志、工具诊断。 |
| `maintenance.js`、`maintenance.css` | 模板下载、批量连接测试、应用加载、探测结果核对和删除确认。 |
| `application-batch.js`、`application-batch.css` | 应用跨页勾选、批量设置、重新探测和批量删除弹窗。 |
| `deployment.js` | 拖放物料、生成计划、确认 JAR 映射、勾选批量实例、提交部署和导出离线扫描包。 |
| `business.js`、`business.css` | 应用详情中的业务包清单、前缀字典、全量部署选项及新旧文件核对。 |
| `project-versions.js`、`project-versions.css` | 项目版本统计、按版本查看应用分布、应用覆盖和 Excel 下载。 |
| `retry.js`、`retry.css` | 根据后端返回的可重试阶段展示操作范围和确认弹窗。 |

## 构建与验证

首次从 Git 拉取代码后，请先阅读[开发环境与构建指南](dev_build.md)。仓库不保存 `.work/release-wheels/`，完整测试和打包前需要[准备离线依赖](dev_build.md#准备离线依赖)。开发时将模拟数据放在 `.work/dev-data/`，现场数据放在仓库之外。

### 构建和发布脚本

构建机需先安装 `requirements.lock` 中的依赖及 PyInstaller 6.16.0。下列命令从源码根目录执行。**构建脚本使用 `--clean --noconfirm`，会重建同名输出目录。请将正在使用的客户端和项目数据放在构建输出目录之外。**

| 脚本 | 何时执行 | 输入和产物 |
|---|---|---|
| `scripts/repository.py` | 暂存后或在 CI 中执行 `python scripts/repository.py`。 | 核对允许提交的路径、依赖版本、示例和部分敏感内容。为源码打包提供文件清单。 |
| `scripts/download_wheels.py` | 联网构建机运行 `python scripts/download_wheels.py`。 | 按 `requirements.lock` 准备 Linux 与两种 macOS 架构的 Python 3.11 依赖。 |
| `scripts/prepare_offline_runtime.py` | 两个原生构建脚本都会自动调用。单独检查资源时可执行 `python scripts/prepare_offline_runtime.py`。 | 将主程序、静态资源、锁文件、安装脚本和三套平台依赖打入 `.work/linux-runtime.tar.gz`。这个归档也包含 macOS 依赖，供打包后的客户端导出现场任务。 |
| `scripts/build_windows.ps1` | 在 Windows PowerShell 运行 `.\scripts\build_windows.ps1 -Python .\.venv\Scripts\python.exe`。 | 以 `run.py` 为入口生成 `dist/field-deploy/field-deploy.exe` 和运行资源，复制 `start-workbench.cmd`、README 和开发指南。 |
| `scripts/build_linux.sh` | 需要 Linux 原生可执行程序时，在目标兼容的 Linux 构建机运行 `bash scripts/build_linux.sh`。 | 调用 `python3` 和 PyInstaller，生成 `dist/field-deploy/`。常规 Linux 离线发行包使用 Python 源码和 wheels。 |
| `scripts/package_release.py` | Windows 程序构建完成后运行 `python scripts/package_release.py --windows-dir dist/field-deploy`。如使用版本目录，参数指向实际包含 EXE 的文件夹。 | 收集 Windows 程序、源码、测试、文档、示例及各平台依赖，写入 `releases/`。同版本压缩包和校验清单会被更新。 |
| `scripts/verify_release.py` | 生成发行文件后运行 `python scripts/verify_release.py`。 | 核对五个包的文件名、大小、SHA-256、源码、离线依赖、许可证及目录边界。 |

完整发布时，在 `.work/release-wheels/` 下分别准备 `linux-cp311/`、`macos-arm64-cp311/`、`macos-x64-cp311/`，每套依赖都应匹配 `requirements.lock`。准备内置资源时若根目录存在 `wheelhouse/`，脚本优先从中读取 Linux 依赖。发行打包始终从 `.work/release-wheels/linux-cp311/` 读取 Linux 依赖，两个来源应保持一致。

升版时核对 `pyproject.toml`、`field_deploy/__init__.py`、`field_deploy/remote_agent.py` 的 `WORKER_VERSION` 及 `field_deploy/static/index.html`。发行脚本从 `pyproject.toml` 读取版本。发布前复核文档、示例和依赖的许可及内容，交付时保留 [MIT 许可原文](LICENSE)。

### 验证入口

| 验证范围 | 命令或文件 | 重点 |
|---|---|---|
| Python 全量测试 | `python -m pytest -q` | 安装 `requirements-dev.txt`，并为离线快照测试准备 Linux 依赖。可在命令末尾追加某个 `tests/test_*.py` 路径进行定向验证。 |
| 前端逻辑 | `node tests/test_batch_ui.cjs` 等 | `tests/*.cjs` 可逐个运行，使用模拟数据检查表单、拖放、筛选、分页、跨页选择、映射与提交。 |
| 工作台基础联调 | `node tests/browser_ui_v07.mjs` | 使用本机模拟接口和独立的无界面 Edge，检查导航、长列表、任务详情和响应式布局。 |
| 工作台与后端联调 | `node tests/browser_ui_v08.mjs` | 自动启动 `tests/browser_maintenance_server.py`，使用临时 SQLite、真实 API 和模拟服务器，验证批量维护、版本统计、文件导出和重试。 |

两套浏览器测试均将结果写入 `.work/`，依赖支持内置 WebSocket 的 Node.js 和 Edge。可用 `EDGE_PATH` 指定浏览器位置，后端联调用 `PYTHON_EXE` 指定已装依赖的解释器。脚本名中的版本号表示最初引入版本，后续功能也会纳入测试。

| 修改的功能 | 优先检查的测试文件，均位于 `tests/` |
|---|---|
| 凭据、表格、协议、旧数据兼容 | `test_core.py`、`test_protocols.py`、`test_v02.py`、`test_v03.py`、`test_ui_v07.py` |
| 服务器、应用配置、启动参数、版本统计 | `test_maintenance.py`、`test_application_batch.py`、`test_boot_conf.py`、`test_business.py`、`test_project_versions.py` |
| 物料识别与计划复核 | `test_directory_material.py`、`test_jar_locations.py`、`test_material_planning.py`、`test_thin_batches.py`、`test_plan_*.py` |
| 批量匹配、部署和离线执行 | `test_batch_discovery.py`、`test_batch_engine.py`、`test_batch_api.py`、`test_batch_cli_bundle.py`、`test_local_platforms.py` |
| 备份、重试、锁、超时、诊断和任务查询 | `test_backup_naming.py`、`test_retry.py`、`test_lock_cleanup.py`、`test_timeout_v06.py`、`test_diagnostics.py`、`test_history_pagination.py` |
| 表单、列表、任务和应用编辑 | `test_forms.cjs`、`test_forms_v03.cjs`、`test_application_form.cjs`、`test_lists.cjs`、`test_workspace.cjs` |
| 物料上传、部署计划和批量选择 | `test_upload_ui.cjs`、`test_deployment.cjs`、`test_deployment_pagination.cjs`、`test_batch_ui.cjs` |

### 本地辅助脚本

`.work/` 下的脚本用于历次开发和验收，未随源码 ZIP 交付。部分脚本固定了旧版本、旧路径或本机服务地址，日常操作使用 `scripts/` 和 `tests/` 下的入口。

| 文件或模式 | 原用途 |
|---|---|
| `verify-v*-exe.py`、`smoke_binary.py`、`check-migration-v*.py` | 在独立测试目录中验证打包程序的启动、接口或历史版本数据迁移。 |
| `check-release.py`、`check-v*-package.py`、`validate_v*_release.py`、`test-release-worker-v*.py` | 核对依赖、归档内容、校验值或发布包内执行器。使用前核对目标版本和路径。 |
| `build-template.mjs`、`inspect-sheet.mjs`、`make-error-example.py` | 制作示例模板、检查表结构、生成模拟错误报告。生产程序的表格逻辑位于 `field_deploy/excel.py`。 |
| `check_longpath.py`、`previous-jar-resolver.py` | 验证长路径兼容性，保留旧版 JAR 定位逻辑供回归比对。 |
| `ui-seed.py`、`update*.py`、`*-ui.py`、`finish_ui.py`、`patch_check.py` | 为历史预览准备数据或一次性改写源码、文档及验证脚本。这些脚本可能写文件或调用本机服务，无需在当前版本重复执行。 |

[早期交付验证记录](docs/verification.md)涵盖截至 v0.5.1 的验证结果。后续版本的操作指南和截图见[版本与功能指南](#版本与功能指南)。正式发布前仍需在现场测试机核实 `restart.sh`、端口权限、日志编码与 Nacos 行为。
