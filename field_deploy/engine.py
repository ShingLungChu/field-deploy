from __future__ import annotations

import hashlib
import json
import shutil
import uuid
from pathlib import Path, PurePosixPath

from .models import Project, Application, LogOptions
from .diagnostics import record_error, redact, redact_data, STAGES
from .remote_agent import MAX_UPLOAD, digest, inspect_package, has_jars, public_boot, BOOT_SECRETS, BOOT_FILE, full_receipt, backup_preview
from .business import save_versions, versions
from .store import Store, now, native_path
from .transport import SSH, LocalTransport
from .retry import RetryRequest, retry_details, check_target


class Engine:
    def __init__(self, store: Store, ssh_factory=SSH):
        self.store = store
        self.ssh_factory = ssh_factory

    def ingest(self, source: Path, filename: str | None = None):
        original = filename or source.name
        if Path(original).name != original or "/" in original or "\\" in original or "\x00" in original:
            raise ValueError("非法物料文件名")
        artifact_id = uuid.uuid4().hex
        directory = self.store.root / "artifacts" / artifact_id
        directory.mkdir(parents=True, mode=0o700)
        target = directory / original
        try:
            if source.stat().st_size > MAX_UPLOAD:
                raise ValueError("单个物料不能超过 2 GiB")
            shutil.copyfile(source, target)
            plan = inspect_package(target, original)
            data = dict(id=artifact_id, filename=original, path=target.relative_to(self.store.root).as_posix(), size=target.stat().st_size, created_at=now(), **plan)
            self.store.put_artifact(data)
            return self.public_artifact(data)
        except Exception:
            shutil.rmtree(directory)
            raise

    @staticmethod
    def public_artifact(data):
        return {k: v for k, v in data.items() if k != "path"}

    def target(self, project_id, application_id, secrets=False):
        project = Project.model_validate(self.store.project(project_id, secrets))
        app = next((a for a in project.applications if a.id == application_id), None)
        if app is None:
            target = self.store.scan_target(application_id)
            if not target or target["project_id"] != project_id:
                raise ValueError("应用不存在")
            app = Application.model_validate(target["application"])
            if target.get("source_application_id"):
                source = next((a for a in project.applications if a.id == target["source_application_id"]), None)
                if source is None or source.model_copy(update={"nacos": source.nacos.model_copy(update={"access_token": ""}),
                                                               "boot_conf": public_boot(source.boot_conf)}).model_dump() != target["source_snapshot"]:
                    raise ValueError("扫描后源应用配置已变更，请重新生成执行计划")
                app.nacos.access_token = source.nacos.access_token
                app.boot_conf = source.boot_conf.copy()
        server = next((s for s in project.servers if s.id == app.server_id), None)
        if server is None:
            raise ValueError("扫描目标的服务器已删除，请重新生成执行计划")
        # Protect every log profile of this deployment, including custom locations.
        root = PurePosixPath(app.directory)
        protected = list(app.protected_dirs)
        for profile in project.applications:
            if profile.server_id == app.server_id and profile.directory == app.directory and root in PurePosixPath(profile.log_path).parents:
                protected.append(PurePosixPath(profile.log_path).relative_to(root).parts[0])
        app.protected_dirs = list(dict.fromkeys(protected))
        return project, app, server

    def scan_business(self, project_id, application_id, execution="ssh"):
        if execution not in {"ssh", "local"}:
            raise ValueError("未知探测执行方式")
        project, app, server = self.target(project_id, application_id, True)
        result = self.read_inventory(project, app, server, execution)
        save_versions(self.store, project, app, result["business_jars"], "单独探测")
        return versions(self.store, project_id, application_id)

    def read_inventory(self, project, app, server, execution="ssh", include_metadata=False):
        stage = f"{project.staging_root}/{project.id}/{app.id}/versions-{uuid.uuid4().hex}"
        spec = dict(app=app.model_dump(include={"id", "directory", "protected_dirs", "log_path", "module_id"}),
                    inventory_only=True, include_metadata=include_metadata,
                    staging_root=project.staging_root, backup_root=project.backup_root,
                    business_prefixes=project.business_prefixes)
        try:
            with (LocalTransport(server) if execution == "local" else self.ssh_factory(server)) as remote:
                remote.mkdir(stage)
                worker = stage + "/worker.py"
                remote.upload(Path(__file__).with_name("remote_agent.py"), worker)
                result = remote.run_worker(worker, "inspect", spec, lambda event: None)
        except Exception as exc:
            raise ValueError("采集业务版本失败，已保留原记录。" + redact(str(exc), [server.password])) from None
        return result

    def plan(self, project_id, application_id, artifact_id, mode, business_policy="keep", bin_policy="keep"):
        if mode not in {"incremental", "full"}:
            raise ValueError("必须选择增量或全量")
        project, app, server = self.target(project_id, application_id)
        artifact = self.store.artifact(artifact_id)
        if artifact["kind"] == "jar" and mode == "full":
            raise ValueError("单个 JAR 只支持增量部署；全量部署需要包含完整应用相对目录的物料")
        if app.source_app_id:
            raise ValueError("日志副本只用于采集日志，请选择其源部署配置执行部署")
        if artifact["manifest"].get("application") not in (None, "", app.id, app.module_id):
            raise ValueError("deploy.json 指定的应用与当前目标不匹配")
        protected = set(app.protected_dirs)
        if app.log_path and PurePosixPath(app.directory) in PurePosixPath(app.log_path).parents:
            protected.add(PurePosixPath(app.log_path).relative_to(app.directory).parts[0])
        files = [f["path"] for f in artifact["files"]]
        if artifact["kind"] == "jar":
            files = [app.jar_target or artifact["filename"]]
        ignored = [p for p in files if PurePosixPath(p).parts[0] in protected]
        if mode == "full" and bin_policy == "merge":
            ignored = [p for p in ignored if not p.startswith("bin/") or p == BOOT_FILE]
        excluded = set(ignored)
        deployed = [p for p in files if p not in excluded]
        if not deployed:
            raise ValueError("没有可部署文件，物料均位于保护目录")
        warnings = []
        needs_resolution = mode == "incremental" and (has_jars(deployed) or bool(self.store.scan_target(application_id)))
        options = {}
        if mode == "full":
            if business_policy not in {"keep", "replace"} or bin_policy not in {"keep", "merge"}:
                raise ValueError("全量部署选项无效，请重新选择业务包和 bin 处理方式")
            options = dict(business_policy=business_policy, bin_policy=bin_policy, business_prefixes=project.business_prefixes)
            needs_resolution = True
            warnings.append("保留现场业务 JAR，跳过物料中的业务 JAR。其他 JAR 先备份，再按新版清单替换，旧版本及新版缺少的依赖将移出运行目录。"
                            if business_policy == "keep" else "将替换业务包，备份后按新包重建非保护目录，新包中缺少的旧文件将移除。")
            warnings.append("config 始终保留现场文件。请使用完整应用物料。")
            if bin_policy == "keep":
                warnings.append("现场 bin 全部保留，boot.conf 不变。")
            else:
                warnings.append("bin 同名文件使用新版，保留现场独有文件。")
                if BOOT_FILE in ignored:
                    ignored.remove(BOOT_FILE)
                    warnings.append("bin/boot.conf 使用新版模板回填 9 项现场参数，优先使用已保存的应用属性。")
                elif any(p.endswith("/" + BOOT_FILE) for p in files):
                    raise ValueError("全量物料中 boot.conf 不在应用根目录的 bin 下，请核对 deploy.json 的 root")
                else:
                    warnings.append("包内没有 bin/boot.conf，沿用现场文件作为回填底稿。")
        if not server.host_key:
            warnings.append("尚未登记已核对的 SSH 主机指纹")
        return dict(**options, project=project.name, application=app.name, host=server.host, target=app.directory, mode=mode,
                    backup=backup_preview(project.backup_root, server.id, app.name),
                    sha256=artifact["sha256"], files=deployed, ignored=ignored, protected=sorted(protected), warnings=warnings,
                    needs_jar_resolution=needs_resolution, jar_directory=app.jar_directory,
                    note="全量发布前将核对业务版本和非业务依赖清单" if mode == "full" else "JAR 批次将在目标环境自动匹配实际路径；只有未识别项需要人工补充" if needs_resolution else "按物料内相对路径部署；远端实际备份文件将在部署时校验并记入 manifest.json")

    def plan_context(self, project_id, application_id, artifact_id, mode, execution, business_policy="keep", bin_policy="keep"):
        project, app, server = self.target(project_id, application_id)
        context = dict(project_id=project_id, app=app.model_dump(), server=server.model_dump(),
                       backup_root=project.backup_root, staging_root=project.staging_root,
                       artifact_id=artifact_id, sha256=self.store.artifact(artifact_id)["sha256"], mode=mode, execution=execution)
        if mode == "full":
            context.update(business_policy=business_policy, bin_policy=bin_policy, business_prefixes=project.business_prefixes)
        return hashlib.sha256(json.dumps(context, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

    def preview(self, project_id, application_id, artifact_id, mode, execution="ssh", jar_choices=None, jar_targets=None, business_policy="keep", bin_policy="keep"):
        for mapping in (jar_choices, jar_targets):
            if mapping is not None and (not isinstance(mapping, dict) or
                    any(not isinstance(k, str) or not isinstance(v, str) or not v.strip() for k, v in mapping.items())):
                raise ValueError("JAR 人工映射必须是 JSON 对象，键为物料内路径，值为应用内旧文件或新增目标的相对路径")
        plan = self.plan(project_id, application_id, artifact_id, mode, business_policy, bin_policy)
        if not plan["needs_jar_resolution"]:
            return plan
        if execution not in {"ssh", "local"}:
            raise ValueError("未知探测执行方式")
        # Bind the human-reviewed paths to a stable metadata snapshot.
        context = self.plan_context(project_id, application_id, artifact_id, mode, execution, business_policy, bin_policy)
        project, app, server = self.target(project_id, application_id, True)
        artifact = self.store.artifact(artifact_id)
        if mode == "full" and execution == "ssh" and not (server.host_key and server.username and server.password):
            plan["warnings"].append("请补齐 SSH 凭据和指纹后重新探测。当前仅显示本地物料，不能执行。")
            return dict(**plan, preview_only=True)
        if digest(artifact["path"]) != artifact["sha256"]:
            raise ValueError("本地物料已变更，请重新上传")
        metadata = inspect_package(Path(artifact["path"]), artifact["filename"])
        identities = metadata.get("jar_identities", {})
        if artifact["kind"] == "jar":
            identities = {plan["files"][0]: identities.get(artifact["filename"], {})}
        plan_id = uuid.uuid4().hex
        stage = f"{project.staging_root}/{project.id}/{app.id}/preview-{plan_id}"
        spec = dict(app=app.model_dump(exclude={"boot_conf","nacos"}), files=plan["files"], staging_root=project.staging_root, backup_root=project.backup_root,
                    jar_identities=identities, jar_choices=jar_choices or {}, jar_targets=jar_targets or {}, single_jar=artifact["kind"] == "jar")
        if mode == "full":
            spec.update(mode=mode, business_policy=business_policy, bin_policy=bin_policy, business_prefixes=project.business_prefixes)
        try:
            with (LocalTransport(server) if execution == "local" else self.ssh_factory(server)) as remote:
                remote.mkdir(stage)
                worker = stage + "/worker.py"
                remote.upload(Path(__file__).with_name("remote_agent.py"), worker)
                resolution = remote.run_worker(worker, "inspect", spec, lambda event: None)
        except Exception as exc:
            raise ValueError("JAR 探测失败（未修改应用）：" + redact(str(exc), [server.password, app.nacos.access_token])) from None
        if self.plan_context(project_id, application_id, artifact_id, mode, execution, business_policy, bin_policy) != context:
            raise ValueError("探测期间应用配置发生变化，请重新生成计划")
        if not resolution["resolved"]:
            return {**plan, "jar_unresolved": resolution["unresolved"], "jar_inventory": resolution["inventory"],
                    "jar_mappings": resolution["mappings"], "note": "探测完成，但尚不能唯一关联所有模块；选择旧文件后重新探测确认，当前不能部署"}
        receipt = resolution
        if mode == "full":
            save_versions(self.store, project, app, resolution["business_before"], "部署探测")
            receipt = full_receipt(resolution)
            if resolution["dependency_before"] and not resolution["dependency_incoming"]:
                plan["warnings"].insert(0, "物料没有非业务 JAR，现场的全部非业务 JAR 将移入备份。请确认物料完整。")
            for key in ("business_before", "business_incoming", "business_skipped", "dependency_before", "dependency_incoming"):
                plan[key] = resolution[key]
            plan["ignored"].extend(resolution["business_skipped"])
            if bin_policy == "merge" and (BOOT_FILE in [p["path"] for p in metadata["files"]] or app.boot_conf):
                plan["boot_merge"] = True
        self.store.save_deployment_plan(dict(id=plan_id, context=context, resolution=receipt, jar_choices=jar_choices or {}, jar_targets=jar_targets or {}, created_at=now()))
        return {**plan, "plan_id": plan_id, "files": resolution["files"], "jar_mappings": resolution["mappings"],
                "backup_files": resolution["selected"], "removed_files": resolution["removed_files"],
                "note": "已探测实际替换位置；执行前会在应用锁内重新核对路径及旧文件 SHA-256，变化时中止"}

    def create_job(self, action, project_id, application_id, artifact_id="", mode="incremental", restart=True, execution="ssh", log_options=None, plan_id="", business_policy="keep", bin_policy="keep", batch_id=""):
        with self.store.lock:
            return self._create_job(action, project_id, application_id, artifact_id, mode, restart, execution, log_options, plan_id, business_policy, bin_policy, batch_id=batch_id)

    def retry_job(self, job_id, request: RetryRequest):
        with self.store.lock:
            self.store.require_vault()
            original = self.store.job(job_id)
            project, app, server = self.target(original["project_id"], original["application_id"])
            retry = retry_details(original, request, project, app, server, self.store)
            only_restart = request.stage == "restart"
            restart_after = original["restart"] if request.restart is None else request.restart
            return self._create_job(
                "restart" if only_restart else "deploy", project.id, app.id,
                "" if only_restart else original["artifact_id"], original["mode"],
                False if only_restart else restart_after,
                original["execution"], None, original.get("plan_id", ""),
                original.get("business_policy", "keep"), original.get("bin_policy", "keep"), retry=retry)

    def _create_job(self, action, project_id, application_id, artifact_id, mode, restart, execution, log_options, plan_id, business_policy, bin_policy, retry=None, batch_id=""):
        self.store.require_vault()
        project, app, server = self.target(project_id, application_id, True)
        if action not in {"deploy", "restart", "monitor", "logs"} or execution not in {"local", "ssh"}:
            raise ValueError("不支持的操作或执行方式")
        if app.source_app_id and action != "logs":
            raise ValueError("日志副本只用于采集日志，请从源配置执行部署、重启和监测")
        if execution == "local":
            import sys
            if sys.platform not in {"linux", "darwin"}:
                raise ValueError("本机执行支持 Linux 和 macOS；Windows 请使用 SSH 或导出离线包")
        if execution == "ssh" and (not server.username or not server.password or not server.host_key):
            raise ValueError("请先补齐服务器登录用户、密码与已核对的 SSH 主机指纹")
        receipt = None
        if action == "deploy":
            planned = self.plan(project_id, application_id, artifact_id, mode, business_policy, bin_policy)
            if planned["needs_jar_resolution"]:
                receipt = self.store.deployment_plan(plan_id)
                if receipt["context"] != self.plan_context(project_id, application_id, artifact_id, mode, execution, business_policy, bin_policy):
                    raise ValueError("目标、物料或应用配置与探测计划不一致，请重新生成并确认计划")
        if action in {"restart", "monitor", "logs"} or restart:
            if not app.log_path:
                raise ValueError("请先配置应用日志完整路径")
        job_id = uuid.uuid4().hex
        job = dict(id=job_id, action=action, project_id=project_id, application_id=application_id, artifact_id=artifact_id, target=f"{server.host}:{server.port}:{app.directory}", execution=execution, mode=mode, restart=restart, status="queued", stage="queued", created_at=now(), updated_at=now(), events=[], result={})
        target = self.store.scan_target(application_id)
        if target:
            job["scan_target"] = {k: target.get(k, "") for k in ("server_id", "source_application_id")}
        job.update(application_name=app.name, module_id=app.module_id, server_id=server.id,
                   directory=app.directory, timeout_seconds=app.timeout_seconds)
        if action in {"deploy", "restart"}:
            job["server_pin"] = server.host_key
        if action == "deploy":
            artifact = self.store.artifact(artifact_id)
            job.update(artifact_filename=artifact["filename"], artifact_sha256=artifact["sha256"])
            if batch_id:
                job["batch_id"] = batch_id
        if retry:
            job.update(retry)
            check_target(self.store.job(retry["retry_of"]), app, server)
        if action == "deploy" and mode == "full":
            job.update(business_policy=business_policy, bin_policy=bin_policy)
        if receipt:
            job.update(plan_id=plan_id, plan_context=receipt["context"], jar_resolution=receipt["resolution"], jar_choices=receipt["jar_choices"], jar_targets=receipt.get("jar_targets", {}))
        options = LogOptions.model_validate(log_options or {})
        if action != "logs" and options.source_directory:
            raise ValueError("临时采集目录仅适用于日志采集操作")
        job["log_options"] = options.model_dump()
        job["log_path"] = str(PurePosixPath(options.source_directory) / PurePosixPath(app.log_path).name) if options.source_directory else app.log_path
        job["log_output_root"] = str(native_path(options.output_directory)) if options.output_directory else str(self.store.root / "logs" / project.id / app.id)
        self.store.new_job(job)
        return job

    def save_application_log(self, remote, job, result, app):
        from .remote_agent import assert_no_symlink
        filename = PurePosixPath(job.get("log_path") or app.log_path).name
        import os
        if not filename or filename in {".", ".."} or any(ord(c) < 32 for c in filename) or "\\" in filename:
            raise ValueError("应用日志文件名不合法")
        if os.name == "nt" and (any(c in filename for c in '<>:"|?*') or filename.endswith((".", " ")) or filename.split('.')[0].upper() in {"CON","PRN","AUX","NUL",*[f"COM{i}" for i in range(1,10)],*[f"LPT{i}" for i in range(1,10)]}):
            raise ValueError("原日志文件名不适用于 Windows；工具不会重命名，请在 Linux 环境采集")
        root = native_path(job.get("log_output_root") or self.store.root / "logs" / job["project_id"] / app.id)
        local = root / job["id"]
        assert_no_symlink(local)
        local.mkdir(parents=True, exist_ok=False, mode=0o700)
        output = local / filename
        try:
            remote.download(result["remote_path"], output)
            if digest(output) != result["sha256"]:
                raise ValueError("应用日志下载校验失败")
        except BaseException:
            output.unlink(missing_ok=True)
            raise
        return {**{k:v for k,v in result.items() if k != "remote_path"}, "local_path": str(output), "filename": filename,
                "source_path": job.get("log_path") or app.log_path, "log_encoding": app.log_encoding}

    def run(self, job_id, callback=None):
        job = self.store.job(job_id)
        if job["status"] != "queued":
            raise ValueError("任务不处于待执行状态，不能重复执行")
        self.store.claim_job(job_id)
        job["status"] = "running"
        self.store.save_job(job)
        secret_values = []

        def event(data):
            event_stage = data["stage"]
            if event_stage == "backup_verified" and data.get("backup") and not data.get("failed"):
                job["verified_backup"] = dict(path=data["backup"], job_id=data.get("backup_job_id", job_id),
                                              batch_id=data.get("backup_batch_id", ""),
                                              sha256=data.get("manifest_sha256", ""))
            if event_stage == "business_versions" and "inventory" in data:
                rows = data.pop("inventory")
                save_versions(self.store, project, app, rows, "部署前" if data["phase"] == "before" else "部署后", job_id)
            data = redact_data(data, secret_values)
            # A password may coincide with a stage identifier (e.g. "nacos").
            if event_stage in STAGES:
                data["stage"] = event_stage
            job["stage"] = data["stage"]
            job["updated_at"] = now()
            job["events"].append(data)
            self.store.save_job(job)
            if callback:
                callback(data)

        def report_failure(exc):
            job.setdefault("failed_at", now())
            job["failure_kind"] = "timeout" if isinstance(exc, TimeoutError) or getattr(exc, "error_type", "") == "TimeoutError" else "error"
            message = redact(str(exc), secret_values)
            job["error"] = message
            if not job["events"] or not job["events"][-1].get("failed") or job["events"][-1].get("message") != message:
                event(dict(stage=job["stage"], message=message, failed=True, at=now()))
            if not job.get("diagnostic"):
                job["diagnostic"] = record_error(self.store.root, exc, stage=job["stage"], job=job, secrets=secret_values)
            self.store.save_job(job)

        try:
            project, app, server = self.target(job["project_id"], job["application_id"], True)
            if job.get("retry_of"):
                check_target(job, app, server)
                if job.get("upload_root", project.staging_root) != project.staging_root:
                    raise ValueError("排队期间原物料的暂存目录已变化，请重新生成计划")
            if job.get("plan_context") and job["plan_context"] != self.plan_context(job["project_id"], job["application_id"], job["artifact_id"], job["mode"], job.get("execution", "ssh"), job.get("business_policy","keep"), job.get("bin_policy","keep")):
                raise ValueError("任务目标与已确认的 JAR 计划不一致，请重新探测")
            secret_values.extend([server.password, app.nacos.access_token])
            secret_values.extend(app.boot_conf.get(k) for k in BOOT_SECRETS if app.boot_conf.get(k))
            stage = f"{project.staging_root}/{project.id}/{app.id}/{job_id}"
            spec = dict(action=job["action"], app=app.model_dump(), host=server.host, project_id=project.id, backup_root=project.backup_root, staging_root=project.staging_root, staging=stage, job_id=job_id, mode=job["mode"], restart=job["restart"])
            if job.get("batch_id"):
                spec["batch_id"] = job["batch_id"]
            if job["action"] != "deploy" or job["mode"] != "full":
                spec["app"].pop("boot_conf", None)
            else:
                spec.update(business_policy=job["business_policy"], bin_policy=job["bin_policy"], business_prefixes=project.business_prefixes)
                if job["bin_policy"] == "keep":
                    spec["app"].pop("boot_conf", None)
            if job.get("jar_resolution"):
                spec["jar_resolution"] = job["jar_resolution"]
                spec["jar_choices"] = job.get("jar_choices", {})
                spec["jar_targets"] = job.get("jar_targets", {})
            if job["action"] == "logs":
                spec["app"]["log_path"] = job.get("log_path") or app.log_path
            job["remote_staging"] = stage
            local_mode = job.get("execution") == "local"
            if job.get("retry_of"):
                step = {"backup": "重新备份并替换", "replace": "复用已校验备份进行替换", "restart": "仅重启并监测"}[job["retry_stage"]]
                event(dict(stage="retry", message=f"来源任务 {job['retry_of']} · {step}，无需重新上传物料", at=now()))
            event(dict(stage="local" if local_mode else "connect", message="正在准备本机执行（Linux / macOS）" if local_mode else "正在校验主机指纹并连接 SSH", at=now()))
            with (LocalTransport(server) if local_mode else self.ssh_factory(server)) as remote:
                remote.mkdir(stage)
                worker_path = Path(__file__).with_name("remote_agent.py")
                remote_worker = stage + "/worker.py"
                remote.upload(worker_path, remote_worker)
                if job["action"] == "deploy":
                    artifact = self.store.artifact(job["artifact_id"])
                    if (artifact["sha256"] != job.get("artifact_sha256", artifact["sha256"]) or
                            artifact["filename"] != job.get("artifact_filename", artifact["filename"])):
                        raise ValueError("排队期间物料记录已变化，请重新生成计划")
                    if job.get("retry_of"):
                        spec.update(upload_job_id=job["upload_job_id"], previously_installed=job["previously_installed"],
                                    reuse_backup=job.get("reuse_backup"))
                        event(dict(stage="retry", message="复用目标机暂存物料，来源任务 " + job["upload_job_id"], at=now()))
                    else:
                        if digest(artifact["path"]) != artifact["sha256"]:
                            raise ValueError("本地物料已被修改，请重新上传")
                        event(dict(stage="upload", message="上传物料到任务临时目录", at=now()))
                        remote.upload(Path(artifact["path"]), stage + "/" + artifact["filename"])
                        job["upload_completed"] = True
                        event(dict(stage="upload", message="物料上传完成，等待目标机校验", at=now()))
                    spec.update(filename=artifact["filename"], sha256=artifact["sha256"])
                try:
                    result = remote.run_worker(remote_worker, job["action"], spec, event)
                except Exception as exc:
                    # Capture the application's log while the transport is still open.
                    # Ancillary collection must not replace the original failure stage.
                    if job["action"] in {"deploy", "restart", "monitor"}:
                        failure_stage = job["stage"]
                        job["collecting_failure_log"] = True
                        report_failure(exc)
                        try:
                            log_stage = stage + "/failure-application-log"
                            remote.mkdir(log_stage)
                            log_spec = {**spec, "action": "logs", "staging": log_stage}
                            log_spec["app"] = {k: v for k, v in spec["app"].items() if k != "boot_conf"}
                            captured = remote.run_worker(remote_worker, "logs", log_spec, lambda item: None)
                            job["application_log"] = self.save_application_log(remote, job, captured, app)
                        except Exception as capture_error:
                            job["application_log_error"] = redact(str(capture_error), secret_values)
                        job["collecting_failure_log"] = False
                        job["stage"] = failure_stage
                        self.store.save_job(job)
                    raise
                if job["action"] == "logs":
                    event(dict(stage="download", message="下载日志并校验 SHA-256", at=now()))
                    result = self.save_application_log(remote, job, result, app)
                    job["application_log"] = result
                    event(dict(stage="complete", message="日志已下载并校验通过", at=now()))
                job["result"] = result
                job["status"] = "succeeded"
        except Exception as exc:
            job["status"] = "failed"
            report_failure(exc)
        job["updated_at"] = now()
        self.store.save_job(job)
        return job
