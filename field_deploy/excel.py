"""Runtime XLSX adapter. Original customer workbooks are read-only input."""
from __future__ import annotations

import hashlib
import io
import re
import zipfile

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .models import Application, Project, Server

SERVER_HEADERS = ["服务器标识", "IP", "别名", "登录用户", "登录密码", "SSH端口", "SSH主机指纹"]
APP_HEADERS = ["应用标识", "应用名称", "服务器标识", "安装目录", "服务端口", "当前版本", "进程关键字", "启动参数", "日志完整路径", "启动超时秒", "JAR目标名", "保护目录", "日志编码", "启动成功关键字", "Nacos地址", "Nacos服务名", "Nacos命名空间", "Nacos分组", "Nacos实例IP", "Nacos实例端口", "Nacos集群", "其他监听端口", "模块字典标识", "源部署配置"]
APP_HEADERS += ["增量JAR匹配规则", "JAVA_HOME", "加载登录环境", "JAR替换子目录"]


def clean(value):
    return "" if value is None else str(value).strip()


def safe_cell(value):
    # Avoid spreadsheet formula injection when exporting imported names.
    return "'" + value if isinstance(value, str) and value.startswith(("=", "+", "-", "@")) else value


def export_workbook(project: Project | None = None) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    meta = wb.create_sheet("项目")
    meta.append(["项目标识", "项目名称", "统一备份目录", "临时目录"])
    meta.append([project.id, project.name, project.backup_root, project.staging_root] if project else ["demo", "示例项目", "/data/field-deploy-backups", "/tmp/field-deploy"])
    servers = wb.create_sheet("服务器")
    servers.append(SERVER_HEADERS)
    apps = wb.create_sheet("应用")
    apps.append(APP_HEADERS)
    dictionary = wb.create_sheet("应用字典")
    dictionary.append(["模块标识", "模块名称", "是否启用"])
    if project:
        for module in project.module_dictionary:
            dictionary.append([module.id, module.name, "是" if module.enabled else "否"])
        for s in project.servers:
            servers.append([s.id, s.host, s.alias, s.username, "", s.port, s.host_key])
        for a in project.applications:
            n = a.nacos
            apps.append([a.id, a.name, a.server_id, a.directory, a.port, a.version, a.process_keyword, " ".join(a.restart_args), a.log_path, a.timeout_seconds, a.jar_target, ",".join(a.protected_dirs), a.log_encoding, "|".join(a.success_patterns), n.url if n.enabled else "", n.service, n.namespace, n.group, n.instance_ip, n.instance_port, n.cluster])
            apps.cell(apps.max_row, 22, ",".join(str(p) for p in a.additional_ports))
            apps.cell(apps.max_row, 23, a.module_id)
            apps.cell(apps.max_row, 24, a.source_app_id)
            apps.cell(apps.max_row, 25, a.jar_match_mode)
            apps.cell(apps.max_row, 26, a.java_home)
            apps.cell(apps.max_row, 27, "是" if a.login_shell else "否")
            apps.cell(apps.max_row, 28, a.jar_directory)
    else:
        servers.append(["app-01", "192.0.2.10", "示例服务器（请修改）", "deploy", "", 22, ""])
        apps.append(["example-service", "example-service", "app-01", "/data/apps/example-service", 8080, "", "example-service", "", "/data/apps/example-service/logs/app.log", 180, "example-service.jar", "bin,config,logs", "utf-8", "启动成功|start {applicationName} success", "", "", "", "DEFAULT_GROUP", "", "", ""])
    notes = wb.create_sheet("填写说明")
    for row in [
        ["事项", "说明"],
        ["密码", "导出永远留空；导入时加密保存。已有服务器留空表示保留原密码。"],
        ["首次部署", "服务器应具备 Python3、bash、ps、ss 或 netstat，并预先准备应用目录、bin/restart.sh 和 config。"],
        ["主机指纹", "通过服务器连接测试成功后自动获取并填写，之后连接严格比对；也可通过控制台核对后填写。"],
        ["字典状态", "是否启用填写是或否；旧表缺少此列时默认启用。停用保留已有应用引用，限制新增部署配置。"],
        ["增量", "只备份并替换物料包含的同路径文件，不删除其他文件。"],
        ["全量", "可保留现场业务 JAR 或全部替换。非业务 JAR 备份后按新版清单更新。保留 config，默认保护 logs。"],
        ["启动配置", "在应用元数据中维护 bin/boot.conf。全量默认保留 bin。选择使用新版时覆盖同名文件，保留独有文件，按应用属性优先回填 9 项参数。此表不包含启动配置和密码。"],
        ["启动参数", "填写 -l y 或留空。启动成功关键字使用 | 分隔，按文本匹配。"],
        ["Nacos", "地址如 http://nacos:8848/nacos；填地址和服务名启用，检查匹配 IP/端口的健康实例。"],
        ["物料", "JAR 保持原文件，不解压。ZIP/TAR 可含 deploy.json，声明 mode、application 和 root。"],
        ["多JAR", "JAR目标名仅用于单个JAR改名，可留空；所有增量JAR统一自动探测模块、版本和实际路径，只有未识别项需要人工处理。"],
        ["JAR替换子目录", "可选，例如 target/lib，必须相对安装目录。留空扫描应用内非保护目录；所有JAR均探测模块与路径；新增依赖根据物料目录或同批匹配结果定位。"],
        ["增量JAR匹配规则", "exact（默认）：同路径完整文件名；module：同目录同模块的Maven版本JAR，备份校验后移除旧版本，保留其他依赖。"],
        ["登录环境", "加载登录环境默认是；JAVA_HOME可留空使用登录环境，显式填写时优先使用指定JDK。"],
    ]:
        notes.append(row)
    for sheet in wb:
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        sheet.sheet_view.showGridLines = False
        for row in sheet:
            for cell in row:
                cell.value = safe_cell(cell.value)
                cell.font = Font(name="Microsoft YaHei", size=11)
                cell.alignment = Alignment(vertical="top", wrap_text=True)
        for cell in sheet[1]:
            cell.font = Font(name="Microsoft YaHei", size=11, bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="173F46")
        for column in sheet.columns:
            width = min(60, max(16, max(len(clean(c.value)) for c in column) + 3))
            sheet.column_dimensions[get_column_letter(column[0].column)].width = width
        sheet.row_dimensions[1].height = 30
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def load_rows(content: bytes):
    if len(content) > 20 * 1024**2:
        raise ValueError("信息表不能超过 20 MiB")
    with zipfile.ZipFile(io.BytesIO(content)) as package:
        if sum(f.file_size for f in package.infolist()) > 100 * 1024**2 or len(package.infolist()) > 2000:
            raise ValueError("信息表解压大小超限")
    wb = load_workbook(io.BytesIO(content), data_only=False, keep_links=False)
    result = {}
    for sheet in wb:
        if sheet.max_row > 20000 or sheet.max_column > 128:
            raise ValueError("工作表行列超限")
        rows = [[clean(v) for v in row] for row in sheet.iter_rows(values_only=True)]
        # Fill only real merged ranges; never forward-fill unrelated rows.
        for merged in sheet.merged_cells.ranges:
            value = rows[merged.min_row - 1][merged.min_col - 1]
            for row in range(merged.min_row - 1, merged.max_row):
                for col in range(merged.min_col - 1, merged.max_col):
                    rows[row][col] = value
        result[sheet.title] = rows
    return result


def integer(value, default=None):
    return int(float(value)) if value else default


def parse_ports(value):
    return [integer(p) for p in re.split(r"[/、,，;；\s]+", value) if p]


def parse_credentials(value):
    if not value:
        return "", "", False
    user = re.search(r"(?:用户名|用户|账号|username|user)\s*[:：=]\s*([^\s,，;；]+)", value, re.I)
    password = re.search(r"(?:密码|password|pwd)\s*[:：=]\s*(.+)", value, re.I)
    if user and password:
        return user[1], password[1].strip(), False
    # Ambiguous combined cells never guess a login or password.
    return "", "", True


def import_workbook(content: bytes, project_id: str, project_name: str):
    sheets = load_rows(content)
    servers, apps, warnings = [], [], []
    backup_root, staging_root = "/data/field-deploy-backups", "/tmp/field-deploy"
    if "服务器" in sheets and "应用" in sheets:
        if "项目" in sheets and len(sheets["项目"]) > 1:
            values = sheets["项目"][1]
            if len(values) >= 4:
                backup_root, staging_root = values[2] or backup_root, values[3] or staging_root
        for row_index, values in enumerate(sheets["服务器"][1:], 2):
            if not any(values):
                continue
            row = dict(zip(sheets["服务器"][0], values))
            try:
                servers.append(Server(id=row["服务器标识"], host=row["IP"], alias=row.get("别名", ""), username=row.get("登录用户", ""), password=row.get("登录密码", ""), port=integer(row.get("SSH端口"), 22), host_key=row.get("SSH主机指纹", "")))
            except Exception:
                warnings.append(f"服务器 第 {row_index} 行无法导入，请检查必填字段/IP/端口/指纹")
        for row_index, values in enumerate(sheets["应用"][1:], 2):
            if not any(values):
                continue
            row = dict(zip(sheets["应用"][0], values))
            try:
                application = Application(id=row["应用标识"], module_id=row.get("模块字典标识", ""), source_app_id=row.get("源部署配置", ""), name=row["应用名称"], server_id=row["服务器标识"], directory=row["安装目录"], port=integer(row.get("服务端口")), version=row.get("当前版本", ""), process_keyword=row.get("进程关键字", ""), restart_args=row.get("启动参数", "").split(), log_path=row.get("日志完整路径", ""), timeout_seconds=integer(row.get("启动超时秒"), 180), jar_target=row.get("JAR目标名", ""), protected_dirs=row.get("保护目录", "bin,config,logs").split(","), log_encoding=row.get("日志编码") or "utf-8", success_patterns=(row.get("启动成功关键字") or "启动成功|start {applicationName} success").split("|"), nacos=dict(enabled=bool(row.get("Nacos地址")), url=row.get("Nacos地址", ""), service=row.get("Nacos服务名", ""), namespace=row.get("Nacos命名空间", ""), group=row.get("Nacos分组") or "DEFAULT_GROUP", instance_ip=row.get("Nacos实例IP", ""), instance_port=integer(row.get("Nacos实例端口")), cluster=row.get("Nacos集群", "")))
                application.additional_ports = parse_ports(row.get("其他监听端口", ""))
                application.jar_match_mode = row.get("增量JAR匹配规则") or "exact"
                application.java_home = row.get("JAVA_HOME", "")
                application.jar_directory = row.get("JAR替换子目录", "")
                login = row.get("加载登录环境", "").lower()
                if login not in {"", "是", "否", "true", "false", "1", "0"}:
                    raise ValueError("加载登录环境应为是或否")
                application.login_shell = login not in {"否", "false", "0"}
                apps.append(application)
            except Exception:
                warnings.append(f"应用 第 {row_index} 行无法导入，请检查标识、路径、端口及启动参数")
    else:
        server_map, app_map = {}, {}
        found_headers = False
        for title, rows in sheets.items():
            header_index = next((i for i, row in enumerate(rows[:20]) if "服务器内网ip" in [x.lower() for x in row] and "安装目录" in row), None)
            if header_index is None:
                continue
            found_headers = True
            headers = [x.lower() for x in rows[header_index]]
            for index, values in enumerate(rows[header_index + 1:], header_index + 2):
                row = dict(zip(headers, values))
                host, directory = row.get("服务器内网ip", ""), row.get("安装目录", "")
                if not host or not directory or not directory.startswith("/"):
                    if row.get("组件/服务") and not directory:
                        warnings.append(f"{title} 第 {index} 行缺少安装目录，仅作原表记录，未生成部署应用")
                    continue
                try:
                    sid = "srv-" + hashlib.sha256(host.encode()).hexdigest()[:10]
                    if host not in server_map:
                        username, password, ambiguous = parse_credentials(row.get("服务器用户名密码", ""))
                        server_map[host] = Server(id=sid, host=host, alias=row.get("服务组", "") or host, username=username, password=password)
                        if ambiguous:
                            warnings.append(f"{title} 第 {index} 行账号密码格式不明确，未导入该凭据，请在服务器页面补录")
                        if "xx" in host.lower():
                            warnings.append(f"{title} 第 {index} 行 IP 含脱敏占位符，请替换后连接")
                    key = (host, directory.rstrip("/"))
                    name = row.get("组件/服务", "") or directory.rstrip("/").rsplit("/", 1)[-1]
                    module = row.get("模块", "")
                    if key in app_map:
                        if module and module not in app_map[key].modules:
                            app_map[key].modules.append(module)
                        continue
                    aid = re.sub(r"[^A-Za-z0-9_.-]", "-", name).strip("-.")[:60] or "app"
                    aid += "-" + hashlib.sha256((host + directory).encode()).hexdigest()[:6]
                    ports = parse_ports(row.get("服务端口", ""))
                    app_map[key] = Application(id=aid, name=name, server_id=sid, directory=directory, port=ports[0] if ports else None, additional_ports=ports[1:], version=row.get("当前版本", ""), modules=[module] if module else [], process_keyword=name)
                except Exception:
                    warnings.append(f"{title} 第 {index} 行无法导入，请检查 IP、目录及端口格式")
        if not found_headers:
            raise ValueError("未识别表头。支持标准“服务器/应用”页或“服务器内网ip/安装目录”旧表")
        servers, apps = list(server_map.values()), list(app_map.values())
        warnings.append("旧表缺少 SSH 指纹、启动日志、Nacos 等部署元数据，请在部署前补齐")
    server_ids = {s.id for s in servers}
    valid_apps = []
    for app in apps:
        if app.server_id in server_ids:
            valid_apps.append(app)
        else:
            warnings.append(f"应用 {app.id} 引用缺失的服务器，已跳过")
    dictionary_args = {}
    if sheets.get("应用字典") and len(sheets["应用字典"]) > 1:
        entries = []
        for values in sheets["应用字典"][1:]:
            row = dict(zip(sheets["应用字典"][0], values))
            if not row.get("模块标识"):
                continue
            enabled = row.get("是否启用", "").lower()
            if enabled not in {"", "是", "否", "true", "false", "1", "0", "启用", "停用"}:
                raise ValueError(f"应用字典 {row['模块标识']} 的是否启用应为是或否")
            entries.append({"id": row["模块标识"], "name": row.get("模块名称", ""), "enabled": enabled not in {"否", "false", "0", "停用"}})
        dictionary_args["module_dictionary"] = entries
    project = Project(id=project_id, name=project_name, backup_root=backup_root, staging_root=staging_root, servers=servers, applications=valid_apps, **dictionary_args)
    if not project.servers:
        raise ValueError("没有可导入的服务器记录")
    return project, warnings
