"""Fresh material routing across hosts, separated from per-application execution.

Scan scopes describe where to look. Only discovered application instances can
become execution targets. The normal Engine owns receipts, locks and backups.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import tarfile
import tempfile
import uuid
import zipfile
from pathlib import Path, PurePosixPath

from .engine import Engine
from .models import Application, Project
from .remote_agent import _choose_jar, digest, inspect_package, jar_module, backup_preview
from .diagnostics import redact
from .store import now
from .transport import LocalTransport, SSH


def scan_root(value):
    if not isinstance(value, str):
        raise ValueError("扫描目录必须是绝对路径字符串")
    value = value.strip()
    path = PurePosixPath(value)
    if not value.startswith("/") or ".." in path.parts or "\\" in value or any(ord(c) < 32 for c in value):
        raise ValueError("扫描目录必须是无 .. 或控制字符的 POSIX 绝对路径")
    if len(path.parts) < 2 or path.parts[1] in {"etc", "usr", "System", "proc", "dev", "sys", "bin", "sbin"}:
        raise ValueError("不能扫描文件系统根目录或系统目录，请指定 /data 等业务目录")
    return str(path)


def normalize_targets(project, targets, execution):
    if execution not in {"ssh", "local"}:
        raise ValueError("执行方式必须为 ssh 或 local")
    if not isinstance(targets, list) or not targets:
        raise ValueError("请至少选择一台服务器及其扫描目录")
    servers = {s.id: s for s in project.servers}
    result, addresses = {}, {}
    for row in targets:
        server_id = row.get("server_id")
        if server_id not in servers:
            raise ValueError("扫描目标引用了不存在的服务器：" + str(server_id))
        roots = row.get("roots")
        if not isinstance(roots, list) or not roots:
            raise ValueError("每台服务器至少需要一个扫描目录")
        server = servers[server_id]
        address = (server.host.lower(), server.port)
        previous = addresses.setdefault(address, server_id)
        if previous != server_id:
            raise ValueError("同一主机存在多个服务器别名，请只选择一个，避免重复部署")
        result.setdefault(server_id, set()).update(scan_root(root) for root in roots)
    if execution == "local" and len(result) != 1:
        raise ValueError("本机执行每次只能选择当前机器对应的一个服务器记录")
    return [dict(server_id=key, roots=sorted(roots)) for key, roots in result.items()]


def _name(value):
    value = value.lower().rsplit(":", 1)[-1]
    return re.sub(r"[-_.](service|server|app)$", "", value)


def material_groups(metadata):
    """Keep product boundaries; loose JAR patches are routed individually."""
    groups = {}
    layout = {"target", "lib", "bin", "config", "logs", "classes", "static", "assets", "web"}
    for entry in metadata["files"]:
        parts = PurePosixPath(entry["path"]).parts
        marker = next((i for i, p in enumerate(parts[:-1]) if p in layout), None)
        if marker is not None:
            prefix = parts[:marker]
        elif len(parts) > 1 and parts[-2] not in {"materials", "release", "dist", "patch"}:
            prefix = parts[:-1]
        else:
            prefix = ()
        label = prefix[-1] if prefix else PurePosixPath(metadata.get("root") or ".").name
        if label in {"release", "dist", "patch", "materials", "target"}:
            label = ""
        relative = str(PurePosixPath(*parts[len(prefix):]))
        key = "/".join(prefix)
        group = groups.setdefault(key, dict(name=label, files=[], layout=marker is not None))
        group["files"].append({**entry, "relative": relative})
    return list(groups.values())


def _instance_names(instance, configured):
    values = [PurePosixPath(instance["directory"]).name]
    if configured:
        values.extend([configured.module_id, configured.name])
    return {_name(value) for value in values}


def route_material(metadata, instances):
    """Product folders match product evidence; loose modules fan out to all hits."""
    assignments = {i["id"]: [] for i in instances}
    matched, protected = set(), set()
    identities = metadata.get("jar_identities", {})
    for group in material_groups(metadata):
        entries = [e for e in group["files"] if PurePosixPath(e["relative"]).parts[0] not in {"bin", "config", "logs"}]
        protected.update(e["path"] for e in group["files"] if e not in entries)
        jars = [e for e in entries if e["path"].lower().endswith(".jar")]
        def product_evidence(instance):
            label = _name(group["name"])
            return bool(label) and (label in instance["names"] or any(
                _name(row.get("identity", {}).get("module", "")) == label
                and "lib" not in PurePosixPath(row["path"]).parts[:-1]
                for row in instance["inventory"]))
        # Explicit build/release wrappers carry no product identity. Unknown
        # product folders still retain their boundary, even if that product is
        # absent on every scanned host (shared dependencies are not evidence).
        wrapper = re.fullmatch(r"(?:release|build|dist|package|patch|output)(?:[-_.0-9].*)?", group["name"], re.I)
        named_group = bool(group["name"]) and not wrapper
        for instance in instances:
            inventory = instance["inventory"]
            names = instance["names"]
            declaration = metadata.get("manifest", {}).get("application")
            source_app = instance.get("configured")
            if declaration and (not source_app or declaration not in {source_app.id, source_app.module_id}):
                continue
            if named_group:
                chosen = entries if product_evidence(instance) else []
            else:
                hits = []
                for entry in jars:
                    selected, _, ambiguous = _choose_jar(entry["relative"], identities.get(entry["path"], {}), inventory)
                    if selected or ambiguous:
                        hits.append(entry)
                main_hit = any(_name(identities.get(e["path"], {}).get("module", "")) in names or
                               bool(jar_module(e["relative"]) and _name(jar_module(e["relative"])[1]) in names) for e in hits)
                # An unlabelled target tree can carry new dependencies/resources
                # only when its application module anchors the whole tree.
                chosen = entries if group["layout"] and main_hit else hits
            if chosen:
                assignments[instance["id"]].extend(chosen)
                matched.update(e["path"] for e in chosen)
    unmatched = [dict(source=e["path"], reason="未找到所属应用或已有模块；请核对扫描范围、产品文件夹名称，或使用单应用计划指定目标")
                 for e in metadata["files"] if e["path"] not in matched | protected]
    return assignments, unmatched, sorted(protected)


class BatchEngine:
    def __init__(self, store, ssh_factory=SSH):
        self.store, self.ssh_factory = store, ssh_factory
        self.engine = Engine(store, ssh_factory)

    def get_plan(self, plan_id):
        return self.store.batch_plan(plan_id)

    def _derive(self, artifact, entries):
        if artifact["kind"] == "jar":
            return artifact["id"]
        names = [e["relative"] for e in entries]
        if len(names) != len(set(names)):
            raise ValueError("多个产品文件夹在同一应用内产生重复路径，请拆分物料")
        folder = self.store.root / "batch-materials"
        folder.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=folder) as temporary:
            target = Path(temporary) / "instance.zip"
            with (zipfile.ZipFile(artifact["path"]) if artifact["kind"] == "zip" else tarfile.open(artifact["path"], "r:*")) as archive:
                with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as out:
                    for entry in entries:
                        source_name = entry.get("source", entry["path"])
                        source = archive.open(source_name) if artifact["kind"] == "zip" else archive.extractfile(source_name)
                        info = zipfile.ZipInfo(entry["relative"])
                        info.external_attr = (entry.get("mode", 0) or 0o644) << 16
                        info.compress_type = zipfile.ZIP_DEFLATED
                        with source, out.open(info, "w", force_zip64=True) as dest:
                            shutil.copyfileobj(source, dest, 1024 * 1024)
            return self.engine.ingest(target)["id"]

    def preview(self, project_id, artifact_id, targets, execution="ssh", restart=False, batch_id=""):
        self.store.require_vault()
        project = Project.model_validate(self.store.project(project_id, True))
        normalized = normalize_targets(project, targets, execution)
        public_before = self.store.project(project_id)
        public_apps = Project.model_validate(public_before).applications
        artifact = self.store.artifact(artifact_id)
        if digest(artifact["path"]) != artifact["sha256"]:
            raise ValueError("物料内容已变化，请重新上传")
        metadata = inspect_package(artifact["path"], artifact["filename"])
        plan_id = uuid.uuid4().hex
        batch_id = batch_id or plan_id
        if not re.fullmatch(r"[0-9a-f]{32}", batch_id):
            raise ValueError("部署批次编号无效，请重新生成批量计划")
        instances, warnings, failures = [], [], []
        for target in normalized:
            server = next(s for s in project.servers if s.id == target["server_id"])
            configured = [a for a in public_apps if a.server_id == server.id and not a.source_app_id]
            stage = f"{project.staging_root}/{project.id}/discover-{plan_id}-{server.id}"
            try:
                with (LocalTransport(server) if execution == "local" else self.ssh_factory(server)) as remote:
                    remote.mkdir(stage)
                    worker = stage + "/worker.py"
                    remote.upload(Path(__file__).with_name("remote_agent.py"), worker)
                    result = remote.run_worker(worker, "discover", dict(roots=target["roots"],
                        known_directories=[a.directory for a in configured],
                        excluded=[project.backup_root, project.staging_root]), lambda event: None)
                for row in result["instances"]:
                    source = next((a for a in configured if a.directory == row["directory"]), None)
                    instances.append({**row, "id": uuid.uuid4().hex, "server_id": server.id, "host": server.host,
                                      "configured": source, "names": _instance_names(row, source)})
            except Exception as exc:
                message = redact(str(exc), [server.password])
                failures.append(dict(id=uuid.uuid4().hex, server_id=server.id, host=server.host,
                    directory=", ".join(target["roots"]), application_id="", module_name="扫描未完成", files=[],
                    jar_mappings=[], backup_files=[], plan_id="", matched_sources=[], ready=False, reason=message))
                warnings.append(f"{server.host} 扫描失败：{message}")
        assignments, unmatched, ignored = route_material(metadata, instances)
        rows = []
        for instance in instances:
            entries = assignments[instance["id"]]
            if not entries:
                continue
            source = instance["configured"]
            app_id = "scan-" + instance["id"]
            base = source.model_dump() if source else dict(name=instance["name"], module_id="discovered",
                       server_id=instance["server_id"], directory=instance["directory"], process_keyword=instance["name"])
            # Batch discovery never inherits an old upload's fixed JAR path/name.
            base.update(id=app_id, source_app_id="", jar_directory="", jar_target="")
            if source:
                base["nacos"] = {**base["nacos"], "access_token": ""}
            else:
                base["log_path"] = str(PurePosixPath(instance["directory"]) / "logs" / (instance["name"] + ".log"))
            row = dict(id=instance["id"], server_id=instance["server_id"], host=instance["host"],
                       directory=instance["directory"], application_id=app_id, source_application_id=source.id if source else "",
                       module_name=source.name if source else instance["name"], matched_sources=sorted(e["path"] for e in entries),
                       files=[], jar_mappings=[], backup_files=[], plan_id="", ready=False, reason="")
            try:
                app = Application.model_validate(base)
                snapshot = source.model_dump() if source else {}
                if source:
                    snapshot["nacos"]["access_token"] = ""
                self.store.save_scan_target(dict(id=app_id, project_id=project_id, server_id=instance["server_id"],
                    source_application_id=source.id if source else "", source_snapshot=snapshot, application=app.model_dump()))
                derived = self._derive(artifact, entries)
                planned = self.engine.preview(project_id, app_id, derived, "incremental", execution=execution)
                row.update(artifact_id=derived, files=planned["files"], jar_mappings=planned.get("jar_mappings", []),
                           backup=backup_preview(project.backup_root, app.server_id, app.name, batch_id),
                           backup_files=planned.get("backup_files", []), plan_id=planned.get("plan_id", ""),
                           ready=not planned.get("jar_unresolved"), reason=planned["note"])
                if planned.get("jar_unresolved"):
                    row["reason"] = "目标文件不唯一，请使用单应用计划补充映射，或调整扫描范围/物料结构"
                    row["unresolved"] = planned["jar_unresolved"]
            except Exception as exc:
                row["reason"] = redact(str(exc), [s.password for s in project.servers] + [a.nacos.access_token for a in project.applications])
            rows.append(row)
        if public_before != self.store.project(project_id):
            raise ValueError("扫描期间项目配置已变化，请重新生成执行计划")
        rows.extend(failures)
        plan = dict(id=plan_id, batch_id=batch_id, project_id=project_id, artifact_id=artifact_id, targets=normalized, execution=execution,
                    restart=bool(restart), created_at=now(), instances=rows, unmatched=unmatched, warnings=warnings, ignored=ignored,
                    status="ready" if rows and not unmatched and all(row["ready"] for row in rows) else "needs_attention")
        self.store.save_batch_plan(plan)
        return plan

    def create_jobs(self, plan_id, instance_ids=None, execution=None):
        with self.store.lock:
            plan = self.get_plan(plan_id)
            if execution is not None and execution != plan["execution"]:
                raise ValueError("执行方式与扫描计划不一致，请重新生成计划")
            if instance_ids is None:
                instance_ids = [row["id"] for row in plan["instances"] if row["ready"]]
            if not instance_ids or len(instance_ids) != len(set(instance_ids)):
                raise ValueError("请选择至少一个不重复的可执行应用实例")
            by_id = {row["id"]: row for row in plan["instances"]}
            if any(key not in by_id or not by_id[key]["ready"] for key in instance_ids):
                raise ValueError("选择包含未识别或不属于该计划的应用实例")
            jobs = []
            try:
                for key in instance_ids:
                    row = by_id[key]
                    jobs.append(self.engine.create_job("deploy", plan["project_id"], row["application_id"],
                        row["artifact_id"], mode="incremental", restart=plan["restart"], execution=plan["execution"],
                        plan_id=row["plan_id"], batch_id=plan.get("batch_id", plan_id)))
            except Exception:
                with self.store.db() as db:
                    for job in jobs:
                        db.execute("DELETE FROM jobs WHERE id=? AND status='queued'", (job["id"],))
                raise
            return jobs
