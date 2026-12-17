import io
import secrets
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile as StarletteUploadFile
from starlette.formparsers import MultiPartException

from .engine import Engine
from .retry import RetryRequest, retry_options
from .diagnostics import record_error, report_path
from .excel import export_workbook, import_workbook
from .models import DeployRequest, Project, Server, LogOptions, Application, Module
from .remote_agent import MAX_UPLOAD, MAX_FILES, BUSINESS_PREFIXES
from .business import VersionRemoval, remove_version, versions, version_workbook
from .project_versions import project_versions, project_version_workbook
from .materials import ingest_uploaded_directory
from .store import Store, native_path, now
from .transport import probe_host
from .transport import test_connection
from .offline import OfflineRequest, export_bundle
from .maintenance import ApplyRequest, Maintenance, ReviewRequest, delete_application
from .application_batch import ApplicationBatch, change_applications


DIRECTORY_MULTIPART_ALLOWANCE = 64 * 1024**2


class BatchTargetRequest(BaseModel):
    server_id: str
    roots: list[str] = Field(min_length=1)


class BatchPlanRequest(BaseModel):
    project_id: str
    artifact_id: str
    targets: list[BatchTargetRequest] = Field(min_length=1)
    restart: bool = False


class BatchDeployRequest(BaseModel):
    project_id: str
    plan_id: str
    instance_ids: list[str] = Field(min_length=1)
    confirmed: bool = False


class BatchExportRequest(BaseModel):
    project_id: str
    plan_id: str = ""
    instance_ids: list[str] | None = None
    artifact_id: str = ""
    targets: list[BatchTargetRequest] = Field(default_factory=list)
    restart: bool = False


def create_batch_engine(store):
    from .batch import BatchEngine
    return BatchEngine(store)


def cancel_queued_batch_jobs(store, jobs, reason):
    """Release queued target reservations when a sequential batch cannot continue."""
    with store.lock:
        for requested in jobs:
            job = store.job(requested["id"])
            if job["status"] != "queued":
                continue
            at = now()
            job.update(status="cancelled", stage="cancelled", updated_at=at, error=reason)
            job.setdefault("events", []).append(dict(at=at, stage="cancelled", message=reason))
            store.save_job(job)


def run_batch_jobs(store, engine, jobs):
    """Run reviewed instances sequentially and stop after the first failed task."""
    for index, job in enumerate(jobs):
        try:
            result = engine.run(job["id"])
        except Exception as exc:
            # Engine.run normally records its own failures. Cover failures before
            # it can do so, otherwise later queued targets remain locked forever.
            current = store.job(job["id"])
            if current["status"] in {"queued", "running"}:
                report = record_error(store.root, exc, stage="api", job=current)
                current.update(status="failed", updated_at=now(), error=report["original_error"], diagnostic=report)
                store.save_job(current)
            result = {"status": "failed"}
        if result.get("status") != "succeeded":
            cancel_queued_batch_jobs(store, jobs[index + 1:], "前序任务 " + job["id"] + " 失败，当前实例尚未执行；请核对结果后重新生成计划")
            break


def create_app(root: Path, token: str | None = None):
    app = FastAPI(title="现场部署工作台", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]", "testserver"])
    store = Store(root)
    engine = Engine(store)
    maintenance = Maintenance(store)
    session_token = token or secrets.token_urlsafe(32)
    pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="deploy")
    previews = {}
    unlock_state = {"failures": 0, "after": 0.0}
    app.state.store, app.state.engine, app.state.token = store, engine, session_token

    @app.middleware("http")
    async def browser_boundary(request: Request, call_next):
        origin = request.headers.get("origin")
        if origin and origin != str(request.base_url).rstrip("/"):
            return JSONResponse({"detail": "拒绝跨来源访问"}, status_code=403)
        response = await call_next(request)
        response.headers.update({"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store", "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"})
        return response

    def auth(authorization: str = Header(default="")):
        if not secrets.compare_digest(authorization, "Bearer " + session_token):
            raise HTTPException(401, "请使用程序启动时给出的专用地址打开工作台")

    def unlocked(_=Depends(auth)):
        store.require_vault()

    def bind_error_context(request, body, action):
        if request is not None:
            request.state.diagnostic_context = {key: getattr(body, key, "") for key in ("project_id", "application_id", "plan_id")}
            request.state.diagnostic_context["action"] = action

    def error_context(request):
        # Only routing identifiers and explicitly selected model fields belong in
        # reports. Never inspect the request body, which may contain credentials.
        context = {key: str(value) for key, value in getattr(request, "path_params", {}).items()
                   if key in {"project_id", "application_id", "action", "plan_id"}}
        context.update(getattr(getattr(request, "state", None), "diagnostic_context", {}))
        context["operation"] = request.method + " " + request.url.path
        return context

    @app.exception_handler(ValueError)
    async def value_error(request, exc):
        report = record_error(store.root, exc, stage="input", context=error_context(request), include_trace=False)
        return JSONResponse({"detail": getattr(exc, "fields", report["original_error"]), "diagnostic": report}, status_code=400)

    @app.exception_handler(ValidationError)
    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        details = [{"field": ".".join(map(str, e["loc"])), "message": e["msg"]} for e in exc.errors()]
        safe_error = ValueError("；".join(f"{item['field']}：{item['message']}" for item in details))
        report = record_error(store.root, safe_error, stage="input", context=error_context(request), include_trace=False)
        return JSONResponse({"detail": details, "diagnostic": report}, status_code=422)

    @app.exception_handler(Exception)
    async def unexpected(request, exc):
        report = record_error(store.root, exc, stage="api", context=error_context(request), secrets=[session_token])
        return JSONResponse({"detail": report["title"] + "，请打开错误报告定位", "diagnostic": report}, status_code=500)

    @app.get("/api/state", dependencies=[Depends(auth)])
    def state():
        opened = store.vault is not None
        return dict(initialized=store.initialized(), unlocked=opened, business_defaults=list(BUSINESS_PREFIXES),
                    projects=store.projects() if opened else [],
                    jobs=store.jobs_page()["items"] if opened else [],
                    errors=store.errors_page()["items"] if opened else [],
                    recent_by_project=store.recent_by_project() if opened else {},
                    stats=dict(jobs=store.job_stats(), errors=store.error_stats()) if opened else
                        dict(jobs=dict(total=0, active=0, failed=0, by_project={}, by_status={}),
                             errors=dict(total=0, by_project={}, unlinked=0)),
                    credentials=store.credential_flags() if opened else {},
                    artifacts=store.artifact_summaries() if opened else [])

    @app.get("/api/jobs", dependencies=[Depends(unlocked)])
    def jobs(page: int = 1, page_size: int = 20, q: str = "", project_id: str = "", application_id: str = "",
             status: str = "", action: str = "", has_log: str = "", after: str = "", before: str = ""):
        return store.jobs_page(page=page, page_size=page_size, q=q, project_id=project_id, application_id=application_id,
                               status=status, action=action, has_log=has_log, after=after, before=before)

    @app.get("/api/errors", dependencies=[Depends(unlocked)])
    def errors(page: int = 1, page_size: int = 20, q: str = "", project_id: str = "", application_id: str = "",
               action: str = "", code: str = "", stage: str = "", status: str = "", has_log: str = "", after: str = "", before: str = ""):
        return store.errors_page(page=page, page_size=page_size, q=q, project_id=project_id, application_id=application_id,
                                 action=action, code=code, stage=stage, status=status, has_log=has_log, after=after, before=before)

    @app.get("/api/errors/{error_id}", dependencies=[Depends(auth)])
    def error_report(error_id: str):
        return FileResponse(report_path(store.root, error_id), media_type="text/plain; charset=utf-8", filename=error_id + ".log")

    class Unlock(BaseModel):
        passphrase: str

    @app.post("/api/unlock", dependencies=[Depends(auth)])
    def unlock(body: Unlock):
        if time.monotonic() < unlock_state["after"]:
            raise HTTPException(429, "尝试次数过多，请稍后重试")
        try:
            store.unlock(body.passphrase)
            unlock_state.update(failures=0, after=0.0)
            return {"ok": True}
        except ValueError:
            unlock_state["failures"] += 1
            if unlock_state["failures"] >= 5:
                unlock_state["after"] = time.monotonic() + 30
            raise

    @app.post("/api/lock", dependencies=[Depends(auth)])
    def lock():
        if store.has_active_jobs():
            raise ValueError("任务执行期间不能锁定凭据库")
        store.vault = None
        previews.clear()
        maintenance.clear()
        return {"ok": True}

    @app.put("/api/projects/{project_id}", dependencies=[Depends(unlocked)])
    def save_project(project_id: str, body: Project):
        if project_id != body.id:
            raise ValueError("项目标识不一致")
        old = next((p for p in store.projects() if p["id"] == project_id), None)
        previous = {s["id"]: s for s in old["servers"]} if old else {}
        flags = store.credential_flags().get(project_id, {})
        for server in body.servers:
            prior = previous.get(server.id)
            if prior and prior["host_key"] and prior["host_key"] != server.host_key:
                field_error("host_key", "已登记指纹仅作比对，不允许直接覆盖或清空；请检查目标服务器是否变更")
            if not prior or server.model_dump() != prior:
                if not server.username.strip():
                    field_error("username", "请填写登录用户")
                if not server.password and not flags.get(server.id):
                    field_error("password", "请填写登录密码")
        store.save_project(body)
        return store.project(project_id)

    def field_error(field, message):
        error = ValueError(message)
        error.fields = [{"field": field, "message": message}]
        raise error

    @app.put("/api/projects/{project_id}/servers/{server_id}", dependencies=[Depends(unlocked)])
    def save_server(project_id: str, server_id: str, body: Server):
        if body.id != server_id:
            field_error("id", "服务器标识不一致")
        with store.lock:
            data = store.project(project_id)
            if any(s["id"] == server_id for s in data["servers"]):
                data["servers"] = [body.model_dump() if s["id"] == server_id else s for s in data["servers"]]
            else:
                data["servers"].append(body.model_dump())
            return save_project(project_id, Project.model_validate(data))

    class ModuleMutation(BaseModel):
        entry: Module
        original_name: str | None = None

    @app.put("/api/projects/{project_id}/modules/{module_id}", dependencies=[Depends(unlocked)])
    def save_module(project_id: str, module_id: str, body: ModuleMutation):
        if body.entry.id != module_id:
            field_error("id", "模块标识不一致")
        with store.lock:
            data = store.project(project_id)
            existing = next((m for m in data["module_dictionary"] if m["id"] == module_id), None)
            if existing and body.original_name is None:
                field_error("id", "模块标识已存在，请编辑已有条目")
            if body.original_name is not None and (not existing or existing["name"] != body.original_name):
                field_error("name", "字典条目已被修改，请重新打开后编辑")
            if existing:
                data["module_dictionary"] = [body.entry.model_dump() if m["id"] == module_id else m for m in data["module_dictionary"]]
            else:
                data["module_dictionary"].append(body.entry.model_dump())
            store.save_project(Project.model_validate(data))
        return store.project(project_id)

    @app.delete("/api/projects/{project_id}/modules/{module_id}", dependencies=[Depends(unlocked)])
    def delete_module(project_id: str, module_id: str):
        with store.lock:
            data = store.project(project_id)
            if any(a["module_id"] == module_id for a in data["applications"]):
                raise ValueError("已被应用引用的模块不能删除，可以停用以限制新建应用")
            data["module_dictionary"] = [m for m in data["module_dictionary"] if m["id"] != module_id]
            store.save_project(Project.model_validate(data))
        return store.project(project_id)

    @app.post("/api/projects/{project_id}/modules/initialize", dependencies=[Depends(unlocked)])
    def initialize_modules(project_id: str, body: list[Module]):
        with store.lock:
            data = store.project(project_id)
            existing = {m["id"]: m for m in data["module_dictionary"]}
            groups = {}
            for module in body:
                groups.setdefault(module.id, []).append(module)
            added, skipped, conflicts = [], [], []
            for module_id, entries in groups.items():
                entry = entries[0]
                prior = existing.get(module_id)
                if len({m.name for m in entries}) > 1 or (prior and prior["name"] != entry.name):
                    conflicts.append(module_id)
                elif prior:
                    skipped.append(module_id)
                else:
                    data["module_dictionary"].append(entry.model_dump())
                    added.append(module_id)
            if added:
                store.save_project(Project.model_validate(data))
        return {"added": added, "skipped": skipped, "conflicts": conflicts}

    @app.put("/api/projects/{project_id}/applications/{application_id}", dependencies=[Depends(unlocked)])
    def save_application(project_id: str, application_id: str, body: Application):
        if body.id != application_id:
            raise ValueError("应用配置编号不一致")
        # Merge one edited application into current data; stale browser forms must
        # not replace unrelated application records.
        with store.lock:
            data = store.project(project_id)
            data["applications"] = [a for a in data["applications"] if a["id"] != application_id] + [body.model_dump()]
            store.save_project(Project.model_validate(data))
        return store.project(project_id)

    @app.delete("/api/projects/{project_id}/applications/{application_id}", dependencies=[Depends(unlocked)])
    def remove_application(project_id: str, application_id: str, body: dict):
        if body.get("confirmed") is not True or not isinstance(body.get("expected"), dict):
            raise ValueError("请核对并确认要删除的应用配置")
        return delete_application(store, project_id, application_id, body["expected"])

    @app.post("/api/projects/{project_id}/applications/batch", dependencies=[Depends(unlocked)])
    def application_batch(project_id: str, body: ApplicationBatch):
        if body.operation == "reprobe":
            return maintenance.reprobe(project_id, body, engine)
        return change_applications(store, project_id, body)

    @app.post("/api/projects/{project_id}/maintenance/preview", dependencies=[Depends(unlocked)])
    def preview_maintenance(project_id: str, body: ReviewRequest):
        return maintenance.preview(project_id, body)

    @app.post("/api/projects/{project_id}/maintenance/apply", dependencies=[Depends(unlocked)])
    def apply_maintenance(project_id: str, body: ApplyRequest):
        return maintenance.apply(project_id, body)

    class ConnectionTest(BaseModel):
        project_id: str
        server: Server

    @app.post("/api/connection-test", dependencies=[Depends(unlocked)])
    def connection_test(body: ConnectionTest, request: Request = None):
        bind_error_context(request, body, "test-connection")
        server = body.server.model_copy(deep=True)
        saved = store.project(body.project_id, True)
        previous = next((s for s in saved["servers"] if s["id"] == server.id), None)
        if previous:
            if previous["host_key"]:
                # Saved pin wins even if a client tries to clear/replace it.
                server.host_key = previous["host_key"]
            if not server.password:
                server.password = previous["password"]
        if not server.username.strip():
            field_error("username", "请填写登录用户后测试")
        if not server.password:
            field_error("password", "请填写登录密码后测试")
        try:
            return test_connection(server)
        except Exception as exc:
            report = record_error(store.root, exc, stage="connect", context={"operation": "测试服务器连接", "host": server.host}, secrets=[server.password])
            return JSONResponse({"detail": report["original_error"], "diagnostic": report}, status_code=400)

    class CopyApplication(BaseModel):
        application: dict

    @app.post("/api/projects/{project_id}/applications/{application_id}/copy", dependencies=[Depends(unlocked)])
    def copy_application(project_id: str, application_id: str, body: CopyApplication):
        data = store.project(project_id, True)
        source = next((a for a in data["applications"] if a["id"] == application_id), None)
        if not source:
            raise ValueError("源应用不存在")
        copied = {**source, **body.application}
        if copied["id"] in {a["id"] for a in data["applications"]}:
            field_error("id", "副本配置编号必须唯一")
        if not copied["nacos"].get("access_token"):
            copied["nacos"]["access_token"] = source["nacos"]["access_token"]
        if isinstance(copied.get("boot_conf"), dict):
            for key, value in source["boot_conf"].items():
                if copied["boot_conf"].get(key) is None:
                    copied["boot_conf"][key] = value
        if copied["server_id"] == source["server_id"] and copied["directory"] == source["directory"]:
            if copied.get("module_id") != source["module_id"]:
                field_error("module_id", "同目录日志副本必须使用源应用的模块；其他模块请指定独立部署目录")
            copied["source_app_id"] = source.get("source_app_id") or source["id"]
            if copied["log_path"] in {a["log_path"] for a in data["applications"] if a["directory"] == source["directory"] and a["server_id"] == source["server_id"]}:
                field_error("log_path", "同一部署实例的日志路径已存在，请填写另一份日志的完整路径")
        else:
            copied["source_app_id"] = ""
        data["applications"].append(copied)
        store.save_project(Project.model_validate(data))
        return store.project(project_id)

    @app.post("/api/offline/export", dependencies=[Depends(unlocked)])
    def offline_export(body: OfflineRequest, request: Request = None):
        bind_error_context(request, body, "offline-export")
        return export_bundle(store, body)

    @app.get("/api/offline/{bundle_id}/download", dependencies=[Depends(unlocked)])
    def offline_download(bundle_id: str):
        import re
        if not re.fullmatch(r"offline-[a-f0-9]{32}", bundle_id):
            raise ValueError("离线包标识不合法")
        return FileResponse(store.root / "offline" / (bundle_id + ".zip"), filename=bundle_id + ".zip")

    @app.get("/api/template", dependencies=[Depends(auth)])
    def template():
        return Response(export_workbook(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    @app.get("/api/projects/{project_id}/export", dependencies=[Depends(unlocked)])
    def export(project_id: str):
        return Response(export_workbook(Project.model_validate(store.project(project_id))), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    @app.post("/api/import/preview", dependencies=[Depends(unlocked)])
    async def import_preview(file: UploadFile = File(...), project_id: str = Form(...), name: str = Form(...)):
        content = await file.read(20 * 1024**2 + 1)
        await file.close()
        project, warnings = import_workbook(content, project_id, name)
        key = secrets.token_urlsafe(24)
        for old in list(previews):
            if time.monotonic() - previews[old][2] > 600:
                del previews[old]
        if len(previews) > 10:
            raise ValueError("待确认导入过多，请先完成已有导入")
        previews[key] = (project, warnings, time.monotonic())
        data = project.model_dump()
        for server in data["servers"]:
            server["password"] = ""
        for application in data["applications"]:
            application["nacos"]["access_token"] = ""
        return dict(import_token=key, project=data, warnings=warnings, replacing=any(p["id"] == project_id for p in store.projects()))

    class BusinessPrefixes(BaseModel):
        prefixes: list[str]

    @app.put("/api/projects/{project_id}/business-prefixes", dependencies=[Depends(unlocked)])
    def update_business_prefixes(project_id: str, body: BusinessPrefixes):
        with store.lock:
            data = store.project(project_id)
            data["business_extra_prefixes"] = body.prefixes
            store.save_project(Project.model_validate(data))
            return store.project(project_id)

    @app.get("/api/projects/{project_id}/applications/{application_id}/versions", dependencies=[Depends(unlocked)])
    def get_versions(project_id: str, application_id: str, snapshot: int | None = None):
        return versions(store, project_id, application_id, snapshot)

    @app.delete("/api/projects/{project_id}/applications/{application_id}/versions", dependencies=[Depends(unlocked)])
    def remove_business_record(project_id: str, application_id: str, body: VersionRemoval):
        return remove_version(store, project_id, application_id, body)

    @app.get("/api/projects/{project_id}/versions", dependencies=[Depends(unlocked)])
    def list_project_versions(project_id: str):
        return project_versions(store, project_id)

    @app.get("/api/projects/{project_id}/versions/export", dependencies=[Depends(unlocked)])
    def export_project_versions(project_id: str):
        return Response(project_version_workbook(project_versions(store, project_id)),
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    @app.post("/api/projects/{project_id}/applications/{application_id}/versions/scan", dependencies=[Depends(unlocked)])
    def scan_versions(project_id: str, application_id: str):
        return engine.scan_business(project_id, application_id)

    @app.get("/api/projects/{project_id}/applications/{application_id}/versions/export", dependencies=[Depends(unlocked)])
    def export_versions(project_id: str, application_id: str, snapshot: int | None = None):
        return Response(version_workbook(versions(store, project_id, application_id, snapshot)),
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    class ImportConfirm(BaseModel):
        import_token: str

    @app.post("/api/import/confirm", dependencies=[Depends(unlocked)])
    def import_confirm(body: ImportConfirm):
        value = previews.pop(body.import_token, None)
        if not value or time.monotonic() - value[2] > 600:
            raise ValueError("导入预览已过期，请重新选择表格")
        project, warnings, _ = value
        store.save_project(project)
        return dict(project=store.project(project.id), warnings=warnings)

    class Probe(BaseModel):
        host: str
        port: int = 22

    @app.post("/api/host-key", dependencies=[Depends(unlocked)])
    def host_key(body: Probe):
        target = Server(id="probe", host=body.host, port=body.port)
        return probe_host(target.host, target.port)

    @app.post("/api/artifacts", dependencies=[Depends(unlocked)])
    async def upload(file: UploadFile = File(...)):
        folder = store.root / "uploads"
        folder.mkdir(exist_ok=True, mode=0o700)
        total = 0
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=folder, delete=False) as out:
                temporary = Path(out.name)
                while chunk := await file.read(1024 * 1024):
                    total += len(chunk)
                    if total > MAX_UPLOAD:
                        raise ValueError("单个物料不能超过 2 GiB")
                    out.write(chunk)
            return engine.ingest(temporary, file.filename)
        finally:
            await file.close()
            if temporary:
                temporary.unlink(missing_ok=True)

    @app.post("/api/artifacts/directory", dependencies=[Depends(unlocked)])
    async def upload_directory(request: Request):
        # Folder uploads can exceed Starlette's default 1,000 multipart files.
        # Bound receiving before multipart spooling; the builder separately enforces
        # the exact file-byte limit after removing multipart headers and boundaries.
        original_stream = request.stream
        async def bounded_stream():
            received = 0
            async for chunk in original_stream():
                received += len(chunk)
                if received > MAX_UPLOAD + DIRECTORY_MULTIPART_ALLOWANCE:
                    # Starlette closes all partially spooled files on this exception.
                    raise MultiPartException("目录上传大小超限：文件总大小不能超过 2 GiB，请拆分物料")
                yield chunk
        request.stream = bounded_stream
        try:
            async with request.form(max_files=MAX_FILES, max_fields=0) as form:
                entries = form.multi_items()
                if not entries or any(key != "files" or not isinstance(value, StarletteUploadFile) for key, value in entries):
                    raise ValueError("请选择一个目录；目录文件必须通过 files 字段上传并保留相对路径")
                return await run_in_threadpool(ingest_uploaded_directory, engine, [value for _, value in entries])
        finally:
            request.stream = original_stream

    @app.post("/api/plan", dependencies=[Depends(unlocked)])
    def plan(body: DeployRequest, request: Request = None):
        bind_error_context(request, body, "plan")
        return engine.preview(body.project_id, body.application_id, body.artifact_id, body.mode, jar_choices=body.jar_choices, jar_targets=body.jar_targets, business_policy=body.business_policy, bin_policy=body.bin_policy)

    @app.post("/api/deploy", dependencies=[Depends(unlocked)])
    def deploy(body: DeployRequest, request: Request = None):
        bind_error_context(request, body, "deploy")
        if not body.confirmed:
            raise ValueError("执行部署前必须确认计划")
        job = engine.create_job("deploy", body.project_id, body.application_id, body.artifact_id, body.mode, body.restart, plan_id=body.plan_id, business_policy=body.business_policy, bin_policy=body.bin_policy)
        pool.submit(engine.run, job["id"])
        return job

    @app.post("/api/batch/plan", dependencies=[Depends(unlocked)])
    def batch_plan(body: BatchPlanRequest, request: Request = None):
        bind_error_context(request, body, "batch-plan")
        return create_batch_engine(store).preview(body.project_id, body.artifact_id,
            [target.model_dump() for target in body.targets], execution="ssh", restart=body.restart)

    @app.post("/api/batch/deploy", dependencies=[Depends(unlocked)])
    def batch_deploy(body: BatchDeployRequest, request: Request = None):
        bind_error_context(request, body, "batch-deploy")
        if not body.confirmed:
            raise ValueError("执行批量部署前必须确认所选实例的执行范围")
        batch = create_batch_engine(store)
        plan = batch.get_plan(body.plan_id)
        if plan["project_id"] != body.project_id:
            raise ValueError("批量计划不属于当前项目，请重新生成计划")
        jobs = batch.create_jobs(body.plan_id, body.instance_ids, execution="ssh")
        try:
            pool.submit(run_batch_jobs, store, engine, jobs)
        except Exception:
            cancel_queued_batch_jobs(store, jobs, "批量执行未能排入后台队列，尚未执行；请重新生成计划")
            raise
        return {"batch_id": plan.get("batch_id", body.plan_id), "jobs": jobs}

    @app.post("/api/batch/export", dependencies=[Depends(unlocked)])
    def batch_export(body: BatchExportRequest, request: Request = None):
        bind_error_context(request, body, "batch-export")
        from .batch_bundle import export_batch_bundle, export_batch_plan
        if body.plan_id:
            if body.artifact_id or body.targets:
                raise ValueError("已探测计划导出与未探测请求导出不能混用")
            if not body.instance_ids:
                raise ValueError("请选择要导出的应用实例")
            plan = create_batch_engine(store).get_plan(body.plan_id)
            if plan["project_id"] != body.project_id:
                raise ValueError("批量计划不属于当前项目，请重新生成计划")
            return export_batch_plan(store, body.plan_id, body.instance_ids)
        if body.instance_ids is not None:
            raise ValueError("未探测请求不能指定实例编号")
        return export_batch_bundle(store, dict(project_id=body.project_id, artifact_id=body.artifact_id,
            targets=[target.model_dump() for target in body.targets], restart=body.restart, execution="local"))

    class Operation(BaseModel):
        project_id: str
        application_id: str
        confirmed: bool = False
        log_options: LogOptions = LogOptions()

    @app.post("/api/operations/{action}", dependencies=[Depends(unlocked)])
    def operation(action: str, body: Operation, request: Request = None):
        bind_error_context(request, body, action)
        if action not in {"restart", "monitor", "logs"}:
            raise ValueError("未知操作")
        if action == "restart" and not body.confirmed:
            raise ValueError("请先确认重启")
        job = engine.create_job(action, body.project_id, body.application_id, restart=False, log_options=body.log_options.model_dump())
        pool.submit(engine.run, job["id"])
        return job

    @app.get("/api/jobs/{job_id}", dependencies=[Depends(unlocked)])
    def get_job(job_id: str):
        job = store.job(job_id)
        return dict(job, retry_options=retry_options(job))

    @app.post("/api/jobs/{job_id}/retry", dependencies=[Depends(unlocked)])
    def retry_job(job_id: str, body: RetryRequest, request: Request):
        source = store.job(job_id)
        request.state.diagnostic_context = {k: source.get(k, "") for k in ("project_id", "application_id", "action")}
        job = engine.retry_job(job_id, body)
        try:
            pool.submit(engine.run, job["id"])
        except Exception:
            cancel_queued_batch_jobs(store, [job], "重试任务未能排入后台队列，尚未执行")
            raise
        return job

    @app.get("/api/jobs/{job_id}/log", dependencies=[Depends(unlocked)])
    def log_file(job_id: str):
        job = store.job(job_id)
        captured = job.get("application_log") or (job["result"] if job["action"] == "logs" and job["status"] == "succeeded" else {})
        if not captured.get("local_path"):
            raise ValueError("日志尚未采集成功")
        path = native_path(captured["local_path"])
        root = native_path(job.get("log_output_root") or store.root / "logs")
        if root not in path.parents:
            raise ValueError("日志文件路径不合法")
        from .remote_agent import assert_no_symlink
        assert_no_symlink(path)
        return FileResponse(path, media_type="text/plain", filename=path.name)

    static = Path(__file__).with_name("static")
    app.mount("/static", StaticFiles(directory=static), name="static")

    @app.get("/")
    def index():
        return FileResponse(static / "index.html")

    return app
