# Field Deploy 开发环境与构建指南

[返回 README](README.md) · [Git 提交范围](#git-提交范围) · [搭建开发环境](#搭建开发环境) · [验证开发环境](#验证开发环境) · [准备离线依赖](#准备离线依赖) · [构建和发布](#构建和发布)

所有命令都从含有 `pyproject.toml` 和 `field_deploy/` 的工程根目录执行。使用 Git 检出的源码或源码 ZIP 开发。现场使用 Windows 便携包、Linux 或 macOS 离线包时，直接按 [README 的启动说明](README.md#启动)操作。

## Git 提交范围

以 `field-deploy/` 为仓库根目录，避免把上级工作区里的其他项目一起加入 Git。

| 处理方式 | 文件或目录 | 原因 |
|---|---|---|
| 提交 | `field_deploy/`（含 `static/` 和 `remote_agent.py`）、`run.py`、`scripts/`、`tests/` | 运行工作台、执行部署、构建发行包和复现测试所需 |
| 提交 | `pyproject.toml`、`requirements.txt`、`requirements.lock`、`requirements-dev.txt` | 保留版本定义、运行依赖及开发测试依赖 |
| 提交 | `.gitignore`、`.gitattributes`、`.editorconfig`、`.github/` | 共享忽略、换行、编辑器规则和 GitHub 协作配置，保留工作流、评审人及模板 |
| 提交 | `LICENSE`、`README.md`、`dev_build.md`、`CONTRIBUTING.md`、`AGENTS.md`、`SECURITY.md`、`docs/` | 保留 MIT 许可、协作和安全约定、版本说明、引用的截图及模拟验收记录 |
| 仅留本机 | `.local/`、`.codex/`、`.agents/`、`.claude/`、`.cursor/`、`AGENTS.local.md`、IDE 设置和 `.env` | 个人偏好、任务记录和工具配置。需要共同遵守的规则经评审后写入 `AGENTS.md` |
| 仅提交指定示例 | `examples/project.json`、`deploy.json`、`demo-incremental.zip`、`服务器服务信息表_模板.xlsx`、`错误诊断报告_示例.log` | 五个文件均在 `examples/` 中。更新时复查服务器、口令、路径、日志及压缩包内容，禁止用客户文件覆盖 |
| 忽略并单独保管 | `data/`、SQLite 及附属文件、离线任务包、现场物料、日志、导出表格、私钥、`.env`、现场 `boot.conf` 和项目配置 | 即使凭据已经加密，项目快照仍包含服务器、应用和部署信息 |
| 忽略并按需重建 | `.venv/`、`.work/`、`wheelhouse/`、缓存、`*.whl`、`build/`、`field-deploy.spec`、`dist/` | 环境依赖平台，构建脚本从 `run.py` 重新生成打包配置 |
| 单独归档 | `releases/`、`outputs/`、`*.inspect.ndjson` | 发行包及校验值交给制品库或版本发布页保管。预览、导出和检查结果留在本地 |

`.gitattributes` 指定 Shell 和 Python 文件使用 LF，Windows 启动脚本使用 CRLF。这样在 Windows 构建时，随包交付给 Linux 和 macOS 的 Shell 脚本仍可直接由 Bash 读取。

### 协作开发与提交前检查

有仓库权限的协作者可用 `git clone https://github.com/ShingLungChu/field-deploy.git` 获取源码。进入 `field-deploy/`，按[贡献指南](CONTRIBUTING.md)开分支。可先运行 `git rev-parse --show-toplevel` 核对根目录。以下命令只预览文件，不暂存。

```bash
git -c core.quotepath=false status --short --ignored
git -c core.quotepath=false add --dry-run .
git check-ignore -v --no-index data/field-deploy.sqlite3 .work/dev-data/field-deploy.sqlite3 releases/app.zip
```

仅暂存本任务涉及的文件。以下以更新开发文档为例。

```bash
git add README.md dev_build.md
python scripts/repository.py
git -c core.quotepath=false diff --cached --stat
git diff --cached --check
git -c core.quotepath=false ls-files --cached --ignored --exclude-standard
```

`git diff --cached --check` 会报告空白格式问题，首次导入旧文件时可能出现 `new blank line at EOF`，表示文件末尾多了空行。最后一条命令列出已被跟踪但匹配忽略规则的文件，正常应无输出。

`.gitignore` 不会停止跟踪已入库的文件，也无法判断普通文件中是否含有真实凭据。若发现误入库的文件，先单独核实路径和备份，再用 `git rm --cached -- <文件路径>` 停止跟踪并保留本地副本。已泄露的凭据还需轮换并检查历史版本。

## 搭建开发环境

准备 Git、64 位 CPython 3.11 或更高版本、venv 和 pip。为贴近 Linux/macOS 离线运行环境，可选 Python 3.11。Windows 可用 Python 3.13。界面由本地 HTML、CSS 和 JavaScript 组成，启动工作台无需 npm。运行前端测试建议使用 Node.js 22.4+ 或 24，浏览器联调另需 Edge。

### Windows PowerShell

```powershell
python --version
python -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -r requirements-dev.txt
& $py -m pip check
& $py -m field_deploy --help
& $py -m field_deploy --data-dir ./.work/dev-data serve --port 8766
```

直接调用虚拟环境中的 Python 即可。新开 PowerShell 窗口时重新设置 `$py`。如果 `python` 指向其他版本，可在创建环境时改用已安装的 Python 完整路径或 `py -3.11`。

### Linux 和 macOS

```bash
python3 --version
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pip check
python -m field_deploy --help
python -m field_deploy --data-dir ./.work/dev-data serve --port 8766
```

新开终端后重新执行 `source .venv/bin/activate`。如果系统的 `python3` 低于 3.11，请用已安装的 `python3.11` 或更高版本创建虚拟环境。Linux 上缺少 venv 时，安装与解释器版本对应的 venv 组件。

### 首次运行

工作台只监听 `127.0.0.1`，默认打开浏览器。开发端口 `8766` 与日常使用的默认端口 `8765` 分开。若追加 `--no-browser`，请在本机打开终端打印的完整链接。链接中含会话令牌，请勿提交或转发。

首次设置至少 12 个字符的测试主口令，确认能打开项目总览。开发数据写入 `.work/dev-data/`，不要把现场 `data/` 复制过来。按 `Ctrl+C` 停止服务。修改 Python 代码后重启服务，修改静态资源后刷新浏览器。

### 不能联网时安装开发依赖

在与开发机操作系统、CPU 架构和 Python 小版本一致的联网环境中，先下载开发依赖。将 `.work/dev-wheels/` 单独拷贝到离线开发机同一位置。以下命令使用已激活的虚拟环境，PowerShell 未激活时将 `python` 换成 `& $py`。

```bash
# 联网准备机
python -m pip download --only-binary=:all: -r requirements-dev.txt -d .work/dev-wheels
# 离线开发机，先创建虚拟环境，用此命令替代在线安装
python -m pip install --no-index --find-links .work/dev-wheels -r requirements-dev.txt
python -m pip check
```

如需离线构建，在下载和安装命令末尾都追加 `PyInstaller==6.16.0`。现场发行包里的 `wheelhouse/` 只提供指定平台的运行依赖，开发测试还需要 pytest 和 HTTPX。

## 验证开发环境

先运行快速检查，只使用测试数据。下文的 `python` 均指虚拟环境解释器，PowerShell 可继续用 `& $py`。

```bash
python -m pytest -q tests/test_core.py tests/test_project_versions.py
node tests/test_batch_ui.cjs
```

运行全套 Python 测试前，按[准备离线依赖](#准备离线依赖)至少准备 Linux 这一套。`tests/test_boot_conf.py` 中的加密快照测试会实际生成离线包，没有运行依赖时会提示“缺少离线依赖”。完成准备后执行 `python -m pytest -q`。测试报告末尾应无失败项。

可用 `python -m pytest -q -rs` 查看跳过原因。`tests/test_plan_revalidation.py` 中有一项历史版本对照测试，需要从可信的 v0.4.0 Windows 发行包取出 `field-deploy/_internal/field_deploy/remote_agent.py`，放到 `dist/v0.4.0/field-deploy/_internal/field_deploy/remote_agent.py`。未准备时该项自动跳过。不要将历史执行器覆盖到当前源码中。非 Windows 系统还会跳过 Windows 专用的本机执行限制测试。

在 PowerShell 中运行全部前端逻辑测试。

```powershell
Get-ChildItem -Path tests -Filter 'test_*.cjs' | ForEach-Object {
    node $_.FullName
    if ($LASTEXITCODE -ne 0) { throw $_.Name }
}
```

在 Bash 中运行全部前端逻辑测试。

```bash
for file in tests/test_*.cjs; do node "$file" || break; done
```

浏览器联调可另行运行 `node tests/browser_ui_v07.mjs` 和 `node tests/browser_ui_v08.mjs`。需要可用的本机回环端口。默认路径按 Windows 配置，其他环境通过 `EDGE_PATH` 指定 Edge 可执行文件，通过 `PYTHON_EXE` 指定虚拟环境中的 Python。按功能选择测试见 [README 验证入口](README.md#验证入口)。

## 准备离线依赖

只做界面开发、启动 CLI 或运行上述快速检查时可跳过本节。生成离线执行包需准备目标平台依赖，构建内置运行资源和完整发行版需同时备齐下列三套 CPython 3.11 依赖。

在可访问软件源的构建机运行 `python scripts/download_wheels.py`，只需 Linux 测试依赖时追加 `--target linux-cp311`。下方是等价的手工命令，无需重复下载。PowerShell 下可用 `& $py` 替换开头的 `python`。

```bash
python -m pip download -r requirements.lock --only-binary=:all: --python-version 3.11 --implementation cp --abi cp311 --platform manylinux_2_28_x86_64 --platform manylinux_2_17_x86_64 --platform manylinux2014_x86_64 -d .work/release-wheels/linux-cp311
python -m pip download -r requirements.lock --only-binary=:all: --python-version 3.11 --implementation cp --abi cp311 --platform macosx_11_0_arm64 -d .work/release-wheels/macos-arm64-cp311
python -m pip download -r requirements.lock --only-binary=:all: --python-version 3.11 --implementation cp --abi cp311 --platform macosx_10_15_x86_64 -d .work/release-wheels/macos-x64-cp311
```

隔离构建机可接收整个 `.work/release-wheels/`。更新锁文件时在空目录重新准备，避免混入旧版 wheel。核对三套依赖与锁文件后，运行 `python scripts/prepare_offline_runtime.py` 验证资源可以归档，成功时输出 `.work/linux-runtime.tar.gz` 的位置。

**注意根目录的 `wheelhouse/`。** 若存在，内置资源准备脚本优先把其中平铺的 wheel 当成 Linux 依赖。发行打包脚本始终使用 `.work/release-wheels/linux-cp311/`。建议从干净的 Git 检出目录构建，开发机依赖放在 `.work/dev-wheels/`，避免混用。

## 构建和发布

在独立构建目录中操作。原生构建会重建 `dist/field-deploy/`，打包会覆盖 `releases/` 中同版本的产物和清单。不要在这里运行日常客户端或存放项目数据。源码清单在 Git 仓库中取自索引，文件内容读取工作区。无 Git 的源码 ZIP 按允许的目录和文件类型收集。构建前确认工作区干净，尤其检查示例内容、离线依赖和 Windows 运行库目录。

### Windows 便携包和五种发行文件

准备好三套离线依赖后，在 Windows x64 上执行。每一步成功后再继续。

```powershell
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install PyInstaller==6.16.0
.\scripts\build_windows.ps1 -Python $py
.\dist\field-deploy\field-deploy.exe --help
& $py scripts/package_release.py --windows-dir dist/field-deploy
& $py scripts/verify_release.py
```

检查 `releases/` 中的源码 ZIP、Windows x64 ZIP、Linux x64 和 macOS 两种架构的 TAR.GZ 共五个包。核对 `release-manifest-<版本>.json` 及 `SHA256SUMS-<版本>.txt` 中的文件名、大小和 SHA-256，确认不含项目数据库、客户物料或真实配置。

### Linux 原生程序

需要 Linux 原生程序时，在目标兼容的 Linux 系统激活虚拟环境，准备三套离线依赖，然后执行以下命令。

```bash
python3 -m pip install PyInstaller==6.16.0
bash scripts/build_linux.sh
./dist/field-deploy/field-deploy --help
```

Linux 原生程序与常规的 Linux Python 3.11 离线包分别构建。macOS 发行包使用源码和对应架构的 wheel。更新版本号、定位模块及确认发布范围见 [README 构建与验证](README.md#构建与验证)。

## GitHub Actions

[Test and build](https://github.com/ShingLungChu/field-deploy/actions/workflows/build.yml) 在 `main` 收到提交、指向 `main` 的 PR 更新时运行。维护者也可在 Actions 中选择 **Run workflow** 手动构建指定分支。工作流使用只读仓库权限，不需要现场密码或客户网络。

1. Linux 检查源码清单和 Shell 语法，在 Node.js 24、Python 3.11 上运行前端逻辑及 Python 测试。
2. Windows x64 使用 Python 3.13 构建可执行文件并检查 CLI，打包源码、Windows、Linux x64、macOS ARM64 和 macOS x64，校验后上传构建产物。
3. 两项通过后，Linux 下载同次构建的产物，检查 SHA-256，禁用 pip 在线索引，从包内依赖安装并运行 CLI、生成 Excel 模板。

请按提交号打开成功的运行记录，在 **Artifacts** 下载 `field-deploy-<运行编号>-<尝试次数>`。产物保留 7 天。需要长期交付时另行归档，并在对应系统验收。流水线不会自动创建 Release、向客户发包或执行部署。macOS 产物在流水线中检查归档和依赖，原生运行需在 Mac 上验证。
