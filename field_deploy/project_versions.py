"""Project reporting from the latest saved observation for each deployment."""
from collections import defaultdict
import io
import json
from pathlib import PurePosixPath

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from .business import _latest
from .excel import safe_cell
from .models import Project
from .store import now


APPLICATION_STATES = {"ready":"已记录", "empty":"清单为空", "stale":"前缀已变", "missing":"未探测"}
PACKAGE_STATES = {"multiple":"多个版本", "different":"同版本内容不同", "unknown":"版本未识别",
                  "consistent":"版本一致", "single":"单应用"}


def _package(module, files, apps):
    # Stored capture times are UTC ISO strings. Keep one complete observation
    # together when choosing the latest JAR, app, host and path for display.
    files.sort(key=lambda r: apps[r["app_id"]]["at"], reverse=True)
    grouped = defaultdict(list)
    for row in files:
        grouped[row["version"]].append(row)
    distribution = []
    for version, entries in sorted(grouped.items(), key=lambda item: (not item[0], item[0])):
        hashes = {r["sha256"] for r in entries if r["sha256"]}
        distribution.append(dict(version=version, apps=len({r["app_id"] for r in entries}),
                                 files=len(entries), different=bool(version) and len(hashes)>1))
    app_ids = {r["app_id"] for r in files}
    versions = sum(bool(item["version"]) for item in distribution)
    flags = []
    if versions > 1:
        flags.append("multiple")
    if any(item["different"] for item in distribution):
        flags.append("different")
    if "" in grouped:
        flags.append("unknown")
    if not flags:
        flags.append("consistent" if len(app_ids)>1 else "single")
    package = dict(module=module, app_count=len(app_ids), version_count=versions, flags=flags,
                   file_count=len(files), distribution=distribution, files=files)
    summaries = []
    for part in distribution:
        version = part["version"]
        entries = grouped[version]
        latest = entries[0]
        app = apps[latest["app_id"]]
        states = []
        if not version:
            states.append("unknown")
        elif versions > 1:
            states.append("multiple")
        if part["different"]:
            states.append("different")
        if not states:
            states.append("consistent" if part["apps"] > 1 else "single")
        summaries.append(dict(module=module, version=version, flags=states,
                              filename=latest["filename"], app_id=app["id"], application_name=app["name"],
                              host=app["host"], at=app["at"], file_directory=latest["file_directory"],
                              app_count=part["apps"], file_count=part["files"],
                              host_count=len({apps[r["app_id"]]["host"] for r in entries}),
                              filename_count=len({r["filename"] for r in entries}),
                              directory_count=len({r["file_directory"] for r in entries})))
    return package, summaries


def project_versions(store, project_id):
    # Read a consistent set of current scopes. Historical rows and log copies
    # never contribute additional versions, even for a shared package.
    with store.db() as db:
        db.execute("BEGIN")
        project = Project.model_validate(store.project_from_db(db, project_id))
        observations = [(app, _latest(db, project, app)) for app in project.applications if not app.source_app_id]
    servers = {s.id:s for s in project.servers}
    applications = []
    groups = defaultdict(list)
    for app, record in observations:
        server = servers[app.server_id]
        rows = json.loads(record["rows"]) if record else []
        state = ("missing" if not record else "stale" if not record["same_rules"] else
                 "ready" if rows else "empty")
        entry = dict(id=app.id, name=app.name, module_id=app.module_id, directory=app.directory,
                     server_id=server.id, host=server.host, port=server.port, alias=server.alias,
                     state=state, snapshot=record["id"] if record else None, at=record["at"] if record else "",
                     source=record["source"] if record else "", files=len(rows), modules=0, unknown=0)
        applications.append(entry)
        if state != "ready":
            continue
        names = set()
        for row in rows:
            module = row["module"] or row["filename"] or row["path"]
            names.add(module)
            absolute = PurePosixPath(app.directory) / row["path"]
            groups[module].append(dict(row, app_id=app.id, file_directory=str(absolute.parent),
                                       absolute_path=str(absolute)))
            if not row["version"]:
                entry["unknown"] += 1
        entry["modules"] = len(names)

    apps = {a["id"]: a for a in applications}
    reports = [_package(module, files, apps) for module,files in groups.items()]
    order = {status:i for i,status in enumerate(PACKAGE_STATES)}
    reports.sort(key=lambda pair:(order[pair[0]["flags"][0]], -pair[0]["app_count"], pair[0]["module"].casefold()))
    packages = [package for package, _ in reports]
    version_rows = [row for _, rows in reports for row in rows]
    counts = {flag:sum(flag in pkg["flags"] for pkg in packages) for flag in PACKAGE_STATES}
    counts.update({state:sum(a["state"]==state for a in applications) for state in APPLICATION_STATES})
    counts.update(apps=len(applications), covered=counts["ready"]+counts["empty"], modules=len(packages),
                  files=sum(p["file_count"] for p in packages), version_rows=len(version_rows))
    return dict(project_id=project.id, name=project.name, generated_at=now(), applications=applications,
                packages=packages, version_rows=version_rows, counts=counts,
                application_states=APPLICATION_STATES, package_states=PACKAGE_STATES)


def project_version_workbook(data):
    wb = Workbook()
    wb.remove(wb.active)

    def sheet(name, headings, widths):
        ws = wb.create_sheet(name)
        ws.append(headings)
        for col,width in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(col)].width = width
            cell = ws.cell(1,col)
            cell.font = Font(color="FFFFFF", bold=True)
            cell.fill = PatternFill("solid", fgColor="106C70")
        ws.freeze_panes = "C2"
        return ws

    def append(ws, *values):
        ws.append([safe_cell(v) for v in values])

    summary = sheet("业务包版本分布", ["项目","业务包编号","业务包jar","版本号","所属应用名称","机器IP","记录时间",
                                "文件目录（绝对路径）","该版本应用数","机器数","文件数","核对结果","项目编号",
                                "业务包关联应用数","已识别版本数","同版本内容不同"],
                    [24,36,48,24,24,22,30,58,16,12,12,32,22,20,16,20])
    coverage = sheet("应用覆盖", ["项目","应用配置编号","应用名称","应用标识","服务器","应用根目录","状态","业务模块数","清单文件数","未识别版本文件数","记录时间","记录来源"],
                     [20,30,24,26,26,44,14,15,14,22,30,18])
    details = sheet("应用业务包明细", ["项目编号","业务包编号","版本号","应用配置编号","所属应用名称","应用标识","服务器","应用根目录","相对路径","版本来源","SHA-256","记录时间","记录来源",
                                 "项目","业务包jar","机器IP","文件目录（绝对路径）","文件绝对路径"],
                    [20,36,23,30,22,26,26,42,54,14,68,29,18,24,48,22,58,84])
    apps = {a["id"]:a for a in data["applications"]}
    for a in apps.values():
        valid = a["state"] in {"ready","empty"}
        append(coverage, data["project_id"], a["id"], a["name"], a["module_id"], f'{a["host"]}:{a["port"]}',
               a["directory"], APPLICATION_STATES[a["state"]], a["modules"] if valid else None,
               a["files"] if valid else None, a["unknown"] if valid else None, a["at"], a["source"])
    packages = {pkg["module"]: pkg for pkg in data["packages"]}
    for item in data["version_rows"]:
        pkg = packages[item["module"]]
        append(summary, data["name"], item["module"], item["filename"], item["version"] or "未识别",
               item["application_name"], item["host"], item["at"], item["file_directory"],
               item["app_count"], item["host_count"], item["file_count"],
               "、".join(PACKAGE_STATES[k] for k in item["flags"]), data["project_id"],
               pkg["app_count"], pkg["version_count"], "是" if "different" in item["flags"] else "否")
    for pkg in data["packages"]:
        for row in pkg["files"]:
            a = apps[row["app_id"]]
            append(details, data["project_id"], pkg["module"], row["version"] or "未识别", a["id"], a["name"],
                   a["module_id"], f'{a["host"]}:{a["port"]}', a["directory"], row["path"], row["version_source"],
                   row["sha256"], a["at"], a["source"], data["name"], row["filename"], a["host"],
                   row["file_directory"], row["absolute_path"])
    for ws in wb:
        ws.auto_filter.ref = ws.dimensions
    stream = io.BytesIO()
    wb.save(stream)
    return stream.getvalue()
