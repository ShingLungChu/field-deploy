"""Immutable observations and local revisions of each application inventory."""
import io
import json

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from .excel import safe_cell
from .models import Project, Model
from .store import now


def scope(project, app):
    server = next(s for s in project.servers if s.id == app.server_id)
    return json.dumps([app.server_id, server.host, server.port, app.directory, app.module_id, project.business_prefixes],
                      ensure_ascii=False)


def save_versions(store, project, app, rows, source, job_id="", captured=None):
    if rows is None:
        return
    fields = ("prefix", "module", "filename", "version", "version_source", "path", "sha256")
    clean = [{k: str(item.get(k, "")) for k in fields} for item in rows]
    identity = scope(project, app)
    with store.db() as db:
        db.execute("INSERT INTO business_versions(project_id,application_id,scope,at,source,job_id,rows) VALUES (?,?,?,?,?,?,?)",
                   (project.id, app.source_app_id or app.id, identity, captured or now(), source, job_id,
                    json.dumps(clean, ensure_ascii=False)))


_MATCH = ("project_id=? AND application_id=? AND json_remove(scope,'$[5]')=json_remove(?,'$[5]') "
          "ORDER BY at DESC,id DESC")


def _latest(db, project, app):
    key = (project.id, app.source_app_id or app.id, scope(project, app))
    return db.execute("SELECT id,at,scope,source,rows,scope=? AS same_rules FROM business_versions WHERE "
                      + _MATCH + " LIMIT 1", (key[2], *key)).fetchone()


class VersionRemoval(Model):
    snapshot: int
    path: str
    confirmed: bool = False


def remove_version(store, project_id, application_id, request):
    """Create a new local revision. Never address a remote path or modify the observed evidence."""
    if not request.confirmed or not request.path:
        raise ValueError("请先核对应用及要删除的业务包")
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        project = Project.model_validate(store.project_from_db(db, project_id))
        app = next((a for a in project.applications if a.id == application_id), None)
        if not app:
            raise ValueError("应用配置已不存在，请刷新后重试")
        latest = _latest(db, project, app)
        if not latest or latest["id"] != request.snapshot:
            raise ValueError("历史记录只读，或清单已更新。请刷新后核对最新清单")
        rows = json.loads(latest["rows"])
        remaining = [row for row in rows if row["path"] != request.path]
        if len(remaining) != len(rows)-1:
            raise ValueError("清单中找不到唯一的业务包路径，请重新核对")
        cursor = db.execute(
            "INSERT INTO business_versions(project_id,application_id,scope,at,source,job_id,rows) VALUES (?,?,?,?,?,?,?)",
            (project_id, app.source_app_id or app.id, latest["scope"], max(now(), latest["at"]), "手动删除", "",
             json.dumps(remaining, ensure_ascii=False)))
        return dict(snapshot=cursor.lastrowid, remaining=len(remaining))


def versions(store, project_id, application_id, snapshot=None):
    project = Project.model_validate(store.project(project_id))
    app = next((a for a in project.applications if a.id == application_id), None)
    if not app:
        raise ValueError("应用配置不存在，请刷新后重试")
    server = next(s for s in project.servers if s.id == app.server_id)
    key = (project_id, app.source_app_id or app.id, scope(project, app))
    with store.db() as db:
        records = [dict(r) for r in db.execute(
            "SELECT id,at,source,job_id,json_array_length(rows) AS count,scope=? AS same_rules FROM business_versions "
            "WHERE " + _MATCH, (key[2], *key))]
        current = next((r for r in records if r["id"] == snapshot), None) if snapshot is not None else (records[0] if records else None)
        if snapshot is not None and not current:
            raise ValueError("指定的业务版本记录不属于当前应用或服务器目录已变更")
        rows, captured_prefixes = [], []
        if current:
            record = db.execute("SELECT rows,scope FROM business_versions WHERE id=?", (current["id"],)).fetchone()
            rows, captured_prefixes = json.loads(record[0]), json.loads(record[1])[5]
    return dict(project_id=project.id, application_id=key[1], name=app.name, module_id=app.module_id,
                directory=app.directory, host=server.host, prefixes=project.business_prefixes,
                snapshots=records, current=current, captured_prefixes=captured_prefixes, rows=rows)


def version_workbook(data):
    if not data["current"]:
        raise ValueError("当前应用尚未采集业务包版本，请先探测")
    wb = Workbook()
    sheet = wb.active
    sheet.title = "应用业务版本"
    sheet.append(["项目", "应用", "应用标识", "服务器", "应用根目录", "记录时间", "记录来源", "前缀", "业务模块",
                  "版本", "版本来源", "JAR 文件名", "应用内相对路径", "SHA-256", "任务编号"])
    snap = data["current"]
    for row in data["rows"]:
        values = [data["project_id"], data["name"], data["module_id"], data["host"], data["directory"],
                  snap["at"], snap["source"], row["prefix"], row["module"], row["version"] or "未识别", row["version_source"],
                  row["filename"], row["path"], row["sha256"], snap["job_id"]]
        sheet.append([safe_cell(v) for v in values])
    for index, width in enumerate((18,22,25,20,38,29,15,16,32,23,16,48,60,69,36),1):
        sheet.column_dimensions[get_column_letter(index)].width = width
        cell = sheet.cell(1,index)
        cell.font = Font(color="FFFFFF",bold=True)
        cell.fill = PatternFill("solid", fgColor="106C70")
    sheet.freeze_panes = "C2"
    sheet.auto_filter.ref = sheet.dimensions
    stream = io.BytesIO()
    wb.save(stream)
    return stream.getvalue()
