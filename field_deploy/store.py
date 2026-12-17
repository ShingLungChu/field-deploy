from __future__ import annotations

import base64
import json
import os
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock

from .crypto import Vault
from .models import Project
from .remote_agent import BOOT_SECRETS


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def native_path(path):
    path = Path(path).resolve()
    if os.name == "nt" and not str(path).startswith("\\\\?\\"):
        value = str(path)
        return Path("\\\\?\\UNC\\" + value[2:] if value.startswith("\\\\") else "\\\\?\\" + value)
    return path


def _history_time(value, *, required_timezone=False):
    if not value:
        return None if required_timezone else 0.0
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            if required_timezone:
                raise ValueError("timezone required")
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except (ValueError, TypeError, OverflowError, OSError) as exc:
        if required_timezone:
            raise ValueError("日期筛选必须是带时区的 ISO 时间，例如 2026-12-02T00:00:00+08:00") from exc
        return 0.0


def _history_filters(page, page_size, after, before):
    if type(page) is not int or page < 1 or type(page_size) is not int or page_size not in {20, 50, 100}:
        raise ValueError("页码必须从 1 开始，每页条数只能为 20、50 或 100")
    start = _history_time(after, required_timezone=True)
    end = _history_time(before, required_timezone=True)
    if start is not None and end is not None and start > end:
        raise ValueError("开始时间不能晚于结束时间")
    return start, end


def _like_keyword(value):
    value = str(value).strip().casefold()
    if len(value) > 500:
        raise ValueError("搜索关键词不能超过 500 个字符")
    return "%" + value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


class Store:
    def __init__(self, root: Path):
        # Windows offline bundles have deep paths (wheel and artifact names).
        # Extended paths also prevent SQLite journal creation hitting MAX_PATH.
        self.root = native_path(root)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.root / "field-deploy.sqlite3"
        self.lock = RLock()
        self.vault: Vault | None = None
        self._reports_checked_at = None
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS projects (id TEXT PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS business_versions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT NOT NULL, application_id TEXT NOT NULL,
                    scope TEXT NOT NULL, at TEXT NOT NULL, source TEXT NOT NULL, job_id TEXT NOT NULL, rows TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS idx_business_app ON business_versions(project_id, application_id, id DESC);
                CREATE TABLE IF NOT EXISTS artifacts (id TEXT PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS deployment_plans (id TEXT PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS scan_targets (id TEXT PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS batch_plans (id TEXT PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, target TEXT NOT NULL, status TEXT NOT NULL, data TEXT NOT NULL);
                CREATE UNIQUE INDEX IF NOT EXISTS active_target ON jobs(target) WHERE status IN ('queued','running');
                CREATE TABLE IF NOT EXISTS job_index (
                    id TEXT PRIMARY KEY, ordinal INTEGER NOT NULL, project_id TEXT NOT NULL,
                    application_id TEXT NOT NULL, action TEXT NOT NULL, status TEXT NOT NULL,
                    at REAL NOT NULL, has_log INTEGER NOT NULL, summary TEXT NOT NULL, search_text TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS job_index_pending (id TEXT PRIMARY KEY);
                CREATE INDEX IF NOT EXISTS job_history_project ON job_index(project_id, ordinal DESC);
                CREATE INDEX IF NOT EXISTS job_history_status ON job_index(status, ordinal DESC);
                CREATE INDEX IF NOT EXISTS job_history_date ON job_index(at);
                CREATE TRIGGER IF NOT EXISTS jobs_history_insert AFTER INSERT ON jobs BEGIN
                    INSERT OR IGNORE INTO job_index_pending VALUES (NEW.id);
                END;
                CREATE TRIGGER IF NOT EXISTS jobs_history_update AFTER UPDATE ON jobs BEGIN
                    INSERT OR IGNORE INTO job_index_pending VALUES (NEW.id);
                END;
                CREATE TRIGGER IF NOT EXISTS jobs_history_delete AFTER DELETE ON jobs BEGIN
                    DELETE FROM job_index WHERE id=OLD.id;
                    DELETE FROM job_index_pending WHERE id=OLD.id;
                END;
                INSERT OR IGNORE INTO job_index_pending SELECT jobs.id FROM jobs
                    LEFT JOIN job_index ON job_index.id=jobs.id WHERE job_index.id IS NULL;
                CREATE TABLE IF NOT EXISTS error_index (
                    error_id TEXT PRIMARY KEY, relative_path TEXT NOT NULL, mtime_ns INTEGER NOT NULL, size INTEGER NOT NULL,
                    at REAL NOT NULL, project_id TEXT NOT NULL, application_id TEXT NOT NULL, action TEXT NOT NULL,
                    job_id TEXT NOT NULL, code TEXT NOT NULL, stage TEXT NOT NULL, summary TEXT NOT NULL, search_text TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS error_history_date ON error_index(at DESC, error_id DESC);
                CREATE INDEX IF NOT EXISTS error_history_project ON error_index(project_id, at DESC);
                CREATE INDEX IF NOT EXISTS error_history_job ON error_index(job_id);
            """)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    @contextmanager
    def db(self):
        with self.lock:
            db = sqlite3.connect(self.path, timeout=15)
            db.row_factory = sqlite3.Row
            try:
                with db:
                    yield db
            finally:
                db.close()

    def initialized(self):
        with self.db() as db:
            return bool(db.execute("SELECT 1 FROM meta WHERE key='salt'").fetchone())

    def unlock(self, passphrase: str):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT value FROM meta WHERE key='salt'").fetchone()
            salt = base64.b64decode(row[0]) if row else os.urandom(16)
            vault = Vault(passphrase, salt)
            if row:
                check = db.execute("SELECT value FROM meta WHERE key='check'").fetchone()[0]
                if vault.decrypt(check, "vault-check") != "field-deploy":
                    raise ValueError("主口令错误")
            else:
                db.execute("INSERT INTO meta VALUES ('salt',?)", (base64.b64encode(salt).decode(),))
                db.execute("INSERT INTO meta VALUES ('check',?)", (vault.encrypt("field-deploy", "vault-check"),))
            self.vault = vault

    def require_vault(self) -> Vault:
        if self.vault is None:
            raise ValueError("请先解锁本地凭据库")
        return self.vault

    def save_project(self, project: Project):
        vault = self.require_vault()
        data = project.model_dump()
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT data FROM projects WHERE id=?", (project.id,)).fetchone()
            old = json.loads(row[0]) if row else {"servers": [], "applications": []}
            # Disabling a dictionary entry preserves existing application references,
            # but cannot introduce new references through the UI, CLI, or import.
            disabled = {m["id"] for m in data["module_dictionary"] if not m.get("enabled", True)}
            old_apps = {a["id"]: a for a in old["applications"]}
            for application in data["applications"]:
                if row and application["module_id"] in disabled and old_apps.get(application["id"], {}).get("module_id") != application["module_id"]:
                    source = old_apps.get(application.get("source_app_id", ""), {})
                    if not source or source.get("module_id") != application["module_id"] or source.get("server_id") != application["server_id"] or source.get("directory") != application["directory"]:
                        raise ValueError(f"应用模块 {application['module_id']} 已停用，不能用于新增应用；请先在数据字典中启用")
            if row:
                old_plain = self.decode_project(project.id, old, True)
                if "business_extra_prefixes" not in project.model_fields_set:
                    data["business_extra_prefixes"] = old_plain["business_extra_prefixes"]
                if old_plain["business_extra_prefixes"] != data["business_extra_prefixes"] and db.execute(
                    "SELECT 1 FROM jobs WHERE status IN ('queued','running') AND json_extract(data,'$.project_id')=? AND json_extract(data,'$.mode')='full'",
                    (project.id,)).fetchone():
                    raise ValueError("当前项目有全量任务，结束后再修改业务包前缀")
                previous = {a["id"]: a for a in old_plain["applications"]}
                for item in data["applications"]:
                    prior = previous.get(item["id"])
                    if not prior:
                        continue
                    settings = item["boot_conf"]
                    # A workbook or older editor may omit this field entirely.
                    if not settings and all(prior[k] == item[k] for k in ("module_id", "directory", "server_id")):
                        settings.update(prior["boot_conf"])
                    for key in BOOT_SECRETS:
                        if key in settings and settings[key] is None and key in prior["boot_conf"]:
                            settings[key] = prior["boot_conf"][key]
                # Resolve masked secrets on the source before linking its log profiles.
                sources = {item["id"]: item["boot_conf"] for item in data["applications"] if not item["source_app_id"]}
                for item in data["applications"]:
                    if item["source_app_id"]:
                        item["boot_conf"] = sources[item["source_app_id"]].copy()
                effective = json.loads(json.dumps(data))
                for group, field in (("servers", "password"), ("applications", "access_token")):
                    previous = {x["id"]: x for x in old_plain[group]}
                    for item in effective[group]:
                        obj = item if group == "servers" else item["nacos"]
                        prior = previous.get(item["id"], {})
                        prevobj = prior if group == "servers" else prior.get("nacos", {})
                        if not obj[field]:
                            obj[field] = prevobj.get(field, "")
                effective = Project.model_validate(effective).model_dump()
                active = [json.loads(r[0]) for r in db.execute("SELECT data FROM jobs WHERE status IN ('queued','running')")]
                self.check_active_edits(old_plain, effective, active)
            for group, field in (("servers", "password"), ("applications", "access_token")):
                previous = {x["id"]: x for x in old[group]}
                for item in data[group]:
                    obj = item if group == "servers" else item["nacos"]
                    prev = previous.get(item["id"], {})
                    prevobj = prev if group == "servers" else prev.get("nacos", {})
                    context = f"{project.id}/{group}/{item['id']}/{field}"
                    if obj[field]:
                        obj[field] = vault.encrypt(obj[field], context)
                    elif prevobj.get(field):
                        # Blank fields in an edit keep the secret; never expose it to the UI.
                        obj[field] = prevobj[field]
            for app in data["applications"]:
                for key in BOOT_SECRETS:
                    if key in app["boot_conf"]:
                        value = app["boot_conf"][key]
                        if value is None:
                            raise ValueError(f"该应用没有已保存的 {key}，请重新加载或填写")
                        context = f"{project.id}/applications/{app['id']}/boot_conf/{key}"
                        app["boot_conf"][key] = vault.encrypt(value, context)
            db.execute("INSERT OR REPLACE INTO projects VALUES (?,?)", (project.id, json.dumps(data, ensure_ascii=False)))
            db.execute("INSERT OR IGNORE INTO job_index_pending SELECT id FROM job_index WHERE project_id=?", (project.id,))

    @staticmethod
    def check_active_edits(old, new, jobs):
        def scope(data, application_id):
            apps = {a["id"]: a for a in data["applications"]}
            app = apps.get(application_id)
            if not app:
                return None
            source_id = app.get("source_app_id") or app["id"]
            family = sorted((a for a in apps.values() if (a.get("source_app_id") or a["id"]) == source_id), key=lambda a:a["id"])
            server = next((s for s in data["servers"] if s["id"] == app["server_id"]), None)
            return (data["backup_root"], data["staging_root"], server, family)
        for job in jobs:
            def job_scope(data):
                if not job.get("scan_target"):
                    return scope(data, job["application_id"])
                target = job["scan_target"]
                return (data["backup_root"], data["staging_root"],
                        next((s for s in data["servers"] if s["id"] == target["server_id"]), None),
                        scope(data, target.get("source_application_id", "")))
            if job["project_id"] == old["id"] and job_scope(old) != job_scope(new):
                raise ValueError(f"应用 {job['application_id']} 有运行或待处理任务，不能修改该应用、关联日志、连接凭据或共用备份/临时目录；其他应用可以正常保存")

    def save_scan_target(self, data):
        with self.db() as db:
            db.execute("INSERT INTO scan_targets VALUES (?,?)", (data["id"], json.dumps(data, ensure_ascii=False)))

    def scan_target(self, target_id):
        with self.db() as db:
            row = db.execute("SELECT data FROM scan_targets WHERE id=?", (target_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def save_batch_plan(self, data):
        with self.db() as db:
            db.execute("INSERT INTO batch_plans VALUES (?,?)", (data["id"], json.dumps(data, ensure_ascii=False)))

    def batch_plan(self, plan_id):
        with self.db() as db:
            row = db.execute("SELECT data FROM batch_plans WHERE id=?", (plan_id,)).fetchone()
        if not row:
            raise ValueError("批量计划不存在，请重新生成执行计划")
        return json.loads(row[0])

    def project(self, project_id: str, secrets: bool = False) -> dict:
        with self.db() as db:
            return self.project_from_db(db, project_id, secrets)

    def project_from_db(self, db, project_id: str, secrets: bool = False) -> dict:
        """Read the project in the same transaction as its dependent records."""
        row = db.execute("SELECT data FROM projects WHERE id=?", (project_id,)).fetchone()
        if not row:
            raise ValueError("项目不存在")
        return self.decode_project(project_id, json.loads(row[0]), secrets)

    def decode_project(self, project_id, data, secrets=False):
        data = json.loads(json.dumps(data))
        for app in data["applications"]:
            for key in BOOT_SECRETS:
                if key in app.get("boot_conf", {}):
                    context = f"{project_id}/applications/{app['id']}/boot_conf/{key}"
                    app["boot_conf"][key] = self.require_vault().decrypt(app["boot_conf"][key], context) if secrets else None
        for group, field in (("servers", "password"), ("applications", "access_token")):
            for item in data[group]:
                obj = item if group == "servers" else item["nacos"]
                value = obj.get(field, "")
                obj[field] = self.require_vault().decrypt(value, f"{project_id}/{group}/{item['id']}/{field}") if secrets and value else ""
        return Project.model_validate(data).model_dump()

    def projects(self):
        with self.db() as db:
            ids = [row[0] for row in db.execute("SELECT id FROM projects ORDER BY id")]
        return [self.project(i) for i in ids]

    def put_artifact(self, data):
        with self.db() as db:
            db.execute("INSERT INTO artifacts VALUES (?,?)", (data["id"], json.dumps(data, ensure_ascii=False)))

    def save_deployment_plan(self, data):
        with self.db() as db:
            db.execute("INSERT INTO deployment_plans VALUES (?,?)", (data["id"], json.dumps(data, ensure_ascii=False)))

    def deployment_plan(self, plan_id):
        with self.db() as db:
            row = db.execute("SELECT data FROM deployment_plans WHERE id=?", (plan_id,)).fetchone()
        if not row:
            raise ValueError("实际替换位置尚未探测或计划不存在，请重新生成执行计划")
        return json.loads(row[0])

    def artifact(self, artifact_id):
        with self.db() as db:
            row = db.execute("SELECT data FROM artifacts WHERE id=?", (artifact_id,)).fetchone()
        if not row:
            raise ValueError("物料不存在")
        data = json.loads(row[0])
        # Resolve artifacts relative to the data directory after a Windows/Linux move.
        relative = Path("artifacts") / data["id"] / data["filename"]
        candidate = (self.root / relative).resolve()
        if self.root / "artifacts" not in candidate.parents:
            raise ValueError("物料存储路径不合法")
        data["path"] = str(candidate)
        return data

    def artifacts(self):
        with self.db() as db:
            ids = [r[0] for r in db.execute("SELECT id FROM artifacts ORDER BY rowid DESC")]
        return [self.artifact(i) for i in ids]

    def artifact_summaries(self):
        keys = ("id", "filename", "size", "sha256", "kind", "type", "recommended_mode")
        columns = ",".join("json_extract(data,'$." + key + "')" for key in keys)
        with self.db() as db:
            rows = db.execute("SELECT " + columns + ",COALESCE(json_array_length(data,'$.files'),0) FROM artifacts ORDER BY rowid DESC").fetchall()
        return [{**dict(zip(keys, row[:-1])), "files_count": row[-1]} for row in rows]

    def credential_flags(self):
        with self.db() as db:
            return {r["id"]: {s["id"]: bool(s.get("password")) for s in json.loads(r["data"])["servers"]} for r in db.execute("SELECT * FROM projects")}

    def new_job(self, job):
        try:
            with self.db() as db:
                if job.get("retry_of"):
                    db.execute("BEGIN IMMEDIATE")
                    # Do not replay an obsolete release over a more recent deployment.
                    newer = db.execute("""
                        SELECT id FROM jobs WHERE target=? AND rowid>(SELECT rowid FROM jobs WHERE id=?)
                        AND json_extract(data,'$.action')='deploy' AND status<>'cancelled'
                        AND (status='succeeded' OR EXISTS (
                            SELECT 1 FROM json_each(jobs.data,'$.events') e
                            WHERE json_extract(e.value,'$.stage') IN ('clean','install','installed','rollback')
                        )) ORDER BY rowid DESC LIMIT 1
                    """, (job["target"], job["retry_of"])).fetchone()
                    if newer:
                        raise ValueError("同一部署目录已有更新的替换任务，请先查看任务 " + newer[0])
                db.execute("INSERT INTO jobs VALUES (?,?,?,?)", (job["id"], job["target"], job["status"], json.dumps(job, ensure_ascii=False)))
        except sqlite3.IntegrityError as exc:
            raise ValueError("该应用已有运行或待处理任务，请先检查任务记录") from exc

    def save_job(self, job):
        with self.db() as db:
            db.execute("UPDATE jobs SET status=?,data=? WHERE id=?", (job["status"], json.dumps(job, ensure_ascii=False), job["id"]))

    def claim_job(self, job_id):
        with self.db() as db:
            changed = db.execute("UPDATE jobs SET status='running' WHERE id=? AND status='queued'", (job_id,)).rowcount
            if not changed:
                raise ValueError("任务不能重复执行")

    def jobs(self):
        with self.db() as db:
            return [json.loads(r[0]) for r in db.execute("SELECT data FROM jobs ORDER BY rowid DESC")]

    def has_active_jobs(self):
        with self.db() as db:
            return bool(db.execute("SELECT 1 FROM jobs WHERE status IN ('queued','running') LIMIT 1").fetchone())

    def _sync_job_index(self, db):
        from .retry import retry_options
        # Serialize pending reads and removal across processes and Store instances.
        # Otherwise a concurrent UPDATE can be lost when this sync clears its id.
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        pending = db.execute("SELECT jobs.rowid AS ordinal,jobs.id,jobs.status,jobs.target,jobs.data FROM jobs JOIN job_index_pending p ON p.id=jobs.id ORDER BY jobs.rowid").fetchall()
        if not pending:
            return
        # Read display metadata only; credentials are never selected or decrypted.
        names = {(row[0], row[1]): dict(application_name=row[2] or "", module_id=row[3] or "", server_id=row[4] or "", directory=row[5] or "") for row in db.execute(
            "SELECT p.id,json_extract(a.value,'$.id'),json_extract(a.value,'$.name'),json_extract(a.value,'$.module_id'),json_extract(a.value,'$.server_id'),json_extract(a.value,'$.directory') FROM projects p,json_each(p.data,'$.applications') a")}
        projects = {row[0]: row[1] or "" for row in db.execute("SELECT id,json_extract(data,'$.name') FROM projects")}
        keys = ("id", "project_id", "application_id", "artifact_id", "action", "target", "status", "stage", "created_at", "updated_at", "failed_at", "execution", "mode")
        for row in pending:
            try:
                data = json.loads(row["data"])
            except (ValueError, TypeError):
                data = {}
            summary = {key: data.get(key) or "" for key in keys}
            summary.update(id=row["id"], target=row["target"], status=row["status"])
            project_id, application_id = str(summary["project_id"] or ""), str(summary["application_id"] or "")
            metadata = names.get((project_id, application_id), {})
            if not metadata and application_id:
                target = db.execute("SELECT json_extract(data,'$.application.name'),json_extract(data,'$.application.module_id'),json_extract(data,'$.server_id'),json_extract(data,'$.application.directory') FROM scan_targets WHERE id=?", (application_id,)).fetchone()
                if target:
                    metadata = dict(zip(("application_name", "module_id", "server_id", "directory"), (value or "" for value in target)))
            summary.update(metadata)
            for key in ("application_name", "module_id", "server_id", "directory"):
                summary.setdefault(key, str(data.get(key) or ""))
            summary["project_name"] = projects.get(project_id, "")
            summary["has_application_log"] = bool(data.get("application_log") or (data.get("action") == "logs" and row["status"] == "succeeded"))
            summary["collecting_failure_log"] = bool(data.get("collecting_failure_log"))
            if data.get("retry_of"):
                summary["retry_of"] = data["retry_of"]
            if data.get("batch_id"):
                summary["batch_id"] = data["batch_id"]
            if data.get("action") in {"deploy", "restart"} and data.get("status"):
                summary["retry_available"] = bool((retry_options(data) or {}).get("stages"))
            search = " ".join(str(value) for value in summary.values()).casefold()
            db.execute("INSERT OR REPLACE INTO job_index VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (row["id"], row["ordinal"], project_id, application_id, summary["action"], row["status"],
                        _history_time(summary["created_at"] or summary["updated_at"]), int(summary["has_application_log"]), json.dumps(summary, ensure_ascii=False), search))
            db.execute("DELETE FROM job_index_pending WHERE id=?", (row["id"],))

    @staticmethod
    def _paged(db, source, where, values, order, page, page_size, columns="summary"):
        clause = " WHERE " + " AND ".join(where) if where else ""
        total = db.execute("SELECT COUNT(*) FROM " + source + clause, values).fetchone()[0]
        pages = max(1, (total + page_size - 1) // page_size)
        page = min(page, pages)
        rows = db.execute("SELECT " + columns + " FROM " + source + clause + " ORDER BY " + order + " LIMIT ? OFFSET ?", [*values, page_size, (page - 1) * page_size]).fetchall()
        return rows, dict(total=total, page=page, page_size=page_size, pages=pages)

    def jobs_page(self, *, page=1, page_size=20, q="", project_id="", application_id="", status="", action="", has_log="", after="", before=""):
        start, end = _history_filters(page, page_size, after, before)
        if has_log not in {"", "yes", "no"}:
            raise ValueError("日志筛选只能为 yes、no 或留空")
        where, values = [], []
        for key, value in (("project_id", project_id), ("application_id", application_id), ("status", status), ("action", action)):
            if value:
                where.append(key + "=?"); values.append("" if key == "project_id" and value == "__unlinked__" else value)
        if q:
            where.append("search_text LIKE ? ESCAPE '\\'"); values.append(_like_keyword(q))
        if has_log:
            where.append("has_log=?"); values.append(int(has_log == "yes"))
        if start is not None:
            where.append("at>=?"); values.append(start)
        if end is not None:
            where.append("at<?"); values.append(end)
        with self.db() as db:
            self._sync_job_index(db)
            rows, meta = self._paged(db, "job_index", where, values, "ordinal DESC", page, page_size)
        return {**meta, "items": [json.loads(row[0]) for row in rows]}

    def job_stats(self):
        with self.db() as db:
            self._sync_job_index(db)
            rows = db.execute("SELECT project_id,status,COUNT(*) FROM job_index GROUP BY project_id,status").fetchall()
        result = dict(total=0, active=0, failed=0, by_project={}, by_status={})
        for project_id, status, count in rows:
            project = result["by_project"].setdefault(project_id, dict(total=0, active=0, failed=0))
            project["total"] += count; result["total"] += count
            result["by_status"][status] = result["by_status"].get(status, 0) + count
            if status in {"queued", "running"}:
                project["active"] += count; result["active"] += count
            if status == "failed":
                project["failed"] += count; result["failed"] += count
        return result

    def recent_by_project(self):
        with self.db() as db:
            self._sync_job_index(db)
            rows = db.execute("SELECT project_id,summary FROM (SELECT project_id,summary,ROW_NUMBER() OVER (PARTITION BY project_id ORDER BY ordinal DESC) AS position FROM job_index) WHERE position<=4 ORDER BY project_id,position").fetchall()
        result = {}
        for project_id, summary in rows:
            result.setdefault(project_id, []).append(json.loads(summary))
        return result

    def index_report(self, report, path):
        if not isinstance(report, dict):
            return
        path = native_path(path)
        info = path.stat()
        relative = path.relative_to(self.root).as_posix()
        keys = ("error_id", "code", "title", "stage", "stage_name", "at", "job_id", "project_id", "application_id", "action", "plan_id")
        summary = {key: str(report.get(key) or "") for key in keys}
        if not summary["error_id"]:
            return
        search = (" ".join(summary.values()) + " " + str(report.get("original_error") or "")).casefold()
        with self.db() as db:
            db.execute("INSERT OR REPLACE INTO error_index VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (summary["error_id"], relative, info.st_mtime_ns, info.st_size, _history_time(summary["at"]),
                        summary["project_id"], summary["application_id"], summary["action"], summary["job_id"], summary["code"], summary["stage"], json.dumps(summary, ensure_ascii=False), search))

    def _sync_report_index(self):
        checked = time.monotonic()
        if self._reports_checked_at is not None and checked - self._reports_checked_at < 60:
            return
        with self.db() as db:
            indexed = {row[0]: (row[1], row[2]) for row in db.execute("SELECT relative_path,mtime_ns,size FROM error_index")}
        for path in (self.root / "error-logs").glob("*/ERR-*.json"):
            try:
                info = path.stat()
                relative = path.relative_to(self.root).as_posix()
                if indexed.get(relative) == (info.st_mtime_ns, info.st_size):
                    continue
                self.index_report(json.loads(path.read_text(encoding="utf-8")), path)
            except (OSError, ValueError, TypeError):
                continue
        self._reports_checked_at = checked

    @staticmethod
    def _error_source():
        return "error_index e LEFT JOIN job_index j ON j.id=e.job_id"

    def errors_page(self, *, page=1, page_size=20, q="", project_id="", application_id="", action="", code="", stage="", status="", has_log="", after="", before=""):
        start, end = _history_filters(page, page_size, after, before)
        if has_log not in {"", "yes", "no"}:
            raise ValueError("日志筛选只能为 yes、no 或留空")
        where, values = [], []
        project = "COALESCE(NULLIF(e.project_id,''),j.project_id,'')"
        application = "COALESCE(NULLIF(e.application_id,''),j.application_id,'')"
        operation = "COALESCE(NULLIF(e.action,''),j.action,'')"
        for column, value in ((project, "" if project_id == "__unlinked__" else project_id), (application, application_id), (operation, action), ("e.code", code), ("e.stage", stage)):
            if value or (column == project and project_id == "__unlinked__"):
                where.append(column + "=?"); values.append(value)
        if q:
            where.append("(e.search_text LIKE ? ESCAPE '\\' OR j.search_text LIKE ? ESCAPE '\\')")
            values.extend([_like_keyword(q), _like_keyword(q)])
        if status:
            where.append("j.status=?"); values.append(status)
        if has_log:
            where.append("COALESCE(j.has_log,0)=?"); values.append(int(has_log == "yes"))
        if start is not None:
            where.append("e.at>=?"); values.append(start)
        if end is not None:
            where.append("e.at<?"); values.append(end)
        self._sync_report_index()
        with self.db() as db:
            self._sync_job_index(db)
            rows, meta = self._paged(db, self._error_source(), where, values, "e.at DESC,e.error_id DESC", page, page_size,
                                    columns="e.summary," + project + " AS project_id," + application + " AS application_id," + operation + " AS action")
        return {**meta, "items": [{**json.loads(row[0]), "project_id": row[1], "application_id": row[2], "action": row[3]} for row in rows]}

    def error_stats(self):
        self._sync_report_index()
        with self.db() as db:
            self._sync_job_index(db)
            rows = db.execute("SELECT COALESCE(NULLIF(e.project_id,''),j.project_id,''),COUNT(*) FROM " + self._error_source() + " GROUP BY 1").fetchall()
        by_project = dict(rows)
        return dict(total=sum(by_project.values()), by_project=by_project, unlinked=by_project.get("", 0))

    def job(self, job_id):
        with self.db() as db:
            row = db.execute("SELECT data FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not row:
            raise ValueError("任务不存在")
        return json.loads(row[0])
