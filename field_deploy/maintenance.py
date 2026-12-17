"""Project-scoped connection checks and application inventory, without deployment."""
from __future__ import annotations

import hmac
import json
import re
import secrets
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath
from threading import BoundedSemaphore
from typing import Literal

from pydantic import Field

from . import transport
from .batch import scan_root
from .application_batch import selected_applications, deployment_ids
from .business import save_versions
from .diagnostics import record_error
from .models import Application, Model, Module, Project, Server, absolute_dir
from .remote_agent import discover_applications, public_boot, validate_boot, BOOT_KEYS
from .store import now


class ReviewRequest(Model):
    operation: Literal["check", "discover"]
    server_ids: list[str] = Field(min_length=1)
    roots: list[str] = Field(default_factory=lambda: ["/data"])


class Selection(Model):
    token: str
    module_id: str = ""


class ApplyRequest(Model):
    operation: Literal["check", "discover"]
    selections: list[Selection] = Field(min_length=1)


def delete_application(store, project_id, app_id, expected=None):
    with store.lock:
        data = store.project(project_id)
        apps = data["applications"]
        current = next((a for a in apps if a["id"] == app_id), None)
        if not current:
            raise ValueError("应用配置已不存在，请刷新列表")
        if expected is not None and any(current[k] != expected.get(k) for k in
                                        ("server_id", "directory", "module_id", "log_path", "source_app_id")):
            raise ValueError("应用配置已变更，请刷新后重新确认删除")
        children = [a["log_path"] for a in apps if a["source_app_id"] == app_id]
        if children:
            raise ValueError(f"该应用仍有 {len(children)} 个日志副本，请先删除副本，再删除源配置")
        data["applications"].remove(current)
        store.save_project(Project.model_validate(data))
        return {"deleted": app_id}


def _overlap(a, b):
    return a == b or a in b.parents or b in a.parents


def _candidate(project, server, info, roots):
    directory = absolute_dir(info["directory"])
    path = PurePosixPath(directory)
    if not any(path == root or root in path.parents for root in roots):
        raise ValueError("探测结果超出所选目录，请重新加载")
    if any(_overlap(path, PurePosixPath(root)) for root in (project.backup_root, project.staging_root)):
        return None
    hosts = {s.id for s in project.servers if s.host.lower() == server.host.lower()}
    related = [a for a in project.applications if a.server_id in hosts and not a.source_app_id
               and _overlap(path, PurePosixPath(a.directory))]
    existing = next((a for a in related if a.directory == directory), None)
    dictionary = {m.id: m for m in project.module_dictionary}
    detected = info.get("application_name") or path.name
    module_id = detected if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}", detected) else ""
    module = dictionary.get(module_id)
    logs = [name for name in info.get("logs", []) if isinstance(name, str) and name.endswith(".log")
            and PurePosixPath(name).name == name and not re.search(r"[\\:\x00-\x1f]", name)]
    default_log = module_id + ".log"
    log_name = default_log if default_log in logs else logs[0] if len(logs) == 1 else ""
    port, version = info.get("port"), info.get("version", "")
    if type(port) is not int or not 1 <= port <= 65535:
        port = None
    if not isinstance(version, str) or not re.fullmatch(r"[a-zA-Z0-9_.+~-]{0,100}", version):
        version = ""
    boot = validate_boot(info.get("boot_conf", {}))
    changed = [k for k in BOOT_KEYS if k in boot and existing and existing.boot_conf.get(k) != boot[k]]
    status, reason = "new", "新增应用配置"
    if existing:
        status, reason = "exists", "同一主机与目录已登记，保留原配置"
        if existing.module_id != module_id:
            status, reason = "blocked", "目录已登记，但模块标识不一致，请核对应用配置"
        elif module and not module.enabled:
            status, reason = "blocked", "该应用模块已停用，保留原配置"
        elif existing.server_id == server.id and changed:
            status, reason = "sync", "勾选后同步所列 boot.conf 差异，并补齐空缺的端口和版本"
        elif existing.server_id == server.id and ((port and not existing.port) or (version and not existing.version)):
            status, reason = "fill", "仅补齐原配置中空缺的端口或版本"
    elif related:
        status, reason = "blocked", "目录与已有应用重叠，不能重复登记"
    elif module and not module.enabled:
        status, reason = "blocked", "模块已停用，请先在数据字典中启用"
    elif not module_id:
        status, reason = "choose", "目录名无法作为模块标识，请选择已启用的模块"
    elif not info.get("restart"):
        status, reason = "review", "未发现 bin/restart.sh，请核对应用根目录后勾选"
    elif not module:
        reason = "新增应用并补充同名字典项"
    if info.get("boot_status") == "error" and status == "new":
        status, reason = "review", "boot.conf 未成功读取，请核对后再加载"
    return dict(directory=directory, module_id=module_id, name=module.name if module else module_id,
                business_jars=info.get("business_jars", []), business_prefixes=project.business_prefixes,
                captured_at=now(),
                boot_conf=public_boot(boot), boot_changed=changed if status == "sync" else [], boot_status=info.get("boot_status", "missing"),
                boot_error=info.get("boot_error", ""),
                status=status, reason=reason, port=port, version=version, log_name=log_name,
                log_path=str(path / "logs" / (log_name or default_log)) if log_name or module_id else "",
                restart=bool(info.get("restart")), libraries=info.get("libraries", []),
                jar_count=info.get("jar_count", 0), new_module=bool(module_id and not module),
                existing_id=existing.id if existing else "",
                current={k: getattr(existing, k) for k in ("module_id", "port", "version", "log_path")} if existing else None)


class Maintenance:
    """Keep short-lived, server-bound previews. The browser submits only references."""
    def __init__(self, store):
        self.store = store
        self._pending = {}
        self._key = secrets.token_bytes(32)
        self._slots = BoundedSemaphore(4)

    def clear(self):
        with self.store.lock:
            self._pending.clear()

    def _stamp(self, server):
        return hmac.digest(self._key, server.model_dump_json().encode(), "sha256")

    def _remember(self, project, server, operation, row, values=None):
        token = secrets.token_urlsafe(24)
        with self.store.lock:
            private = row.copy()
            if values:
                private["boot_encrypted"] = self.store.require_vault().encrypt(json.dumps(values), token)
                if row["existing_id"]:
                    prior = next(a for a in project.applications if a.id == row["existing_id"])
                    private["boot_stamp"] = self._boot_stamp(prior.boot_conf)
            self._pending[token] = (time.monotonic(), project.id, operation, server.id, self._stamp(server), private)
        return token

    def _boot_stamp(self, values):
        return hmac.digest(self._key, json.dumps(values, sort_keys=True).encode(), "sha256")

    def _expire(self):
        with self.store.lock:
            cutoff = time.monotonic() - 1800
            while self._pending:
                first = next(iter(self._pending))
                if self._pending[first][0] >= cutoff:
                    break
                del self._pending[first]

    def _read_host(self, project, server, roots, execution):
        spec = dict(roots=roots, include_metadata=True, include_boot_values=True,
                    business_prefixes=project.business_prefixes,
                    protected_by_directory={a.directory:a.protected_dirs for a in project.applications if a.server_id == server.id},
                    known_directories=[a.directory for a in project.applications if a.server_id == server.id and not a.source_app_id],
                    excluded=[project.backup_root, project.staging_root])
        if execution == "local":
            if sys.platform not in {"linux", "darwin"}:
                raise ValueError("本机加载支持 Linux 和 macOS，Windows 请通过 SSH 加载")
            return discover_applications(spec)
        if not server.host_key:
            raise ValueError("尚未登记 SSH 指纹，请先在服务器维护中测试连接并保存首次指纹")
        stage = f"{project.staging_root}/{project.id}/inventory-{uuid.uuid4().hex}"
        with transport.SSH(server) as remote:
            remote.mkdir(stage)
            worker = stage + "/worker.py"
            remote.upload(Path(__file__).with_name("remote_agent.py"), worker)
            return remote.run_worker(worker, "discover", spec, lambda event: None)

    def preview(self, project_id, request: ReviewRequest, execution="ssh"):
        self._expire()
        project = Project.model_validate(self.store.project(project_id, True))
        servers = {s.id: s for s in project.servers}
        ids = request.server_ids
        if len(set(ids)) != len(ids) or any(key not in servers for key in ids):
            raise ValueError("请仅选择当前项目中已登记且不重复的服务器")
        if execution not in {"ssh", "local"} or (execution == "local" and (request.operation != "discover" or len(ids) != 1)):
            raise ValueError("本机加载只能选择当前机器对应的一台服务器")
        roots = []
        if request.operation == "discover":
            roots = list(dict.fromkeys(scan_root(root) for root in request.roots))
            if not roots:
                raise ValueError("请输入至少一个业务扫描目录")
            if len({servers[key].host.lower() for key in ids}) != len(ids):
                raise ValueError("同一主机有多个别名，请只选一个进行加载")

        def inspect_host(key):
            server = servers[key]
            result = dict(server_id=key, host=server.host, port=server.port, username=server.username, rows=[])
            stage = "connect"
            try:
                with self._slots:
                    if request.operation == "check":
                        checked = transport.test_connection(server)
                        fingerprint = checked["fingerprint"]
                        if not checked.get("authenticated") or not checked.get("sftp") or not fingerprint:
                            raise ValueError("未通过 SSH 登录或 SFTP 校验")
                        if server.host_key and server.host_key != fingerprint:
                            raise ValueError("SSH 主机指纹不一致，已拒绝连接")
                        result.update(fingerprint=fingerprint, first=not server.host_key,
                                      message="首次指纹待核对" if not server.host_key else "SSH 与 SFTP 通过，指纹一致")
                        if not server.host_key:
                            result["token"] = self._remember(project, server, "check", {"fingerprint": fingerprint})
                    else:
                        stage = "inventory"
                        info = self._read_host(project, server, roots, execution)
                        paths = [PurePosixPath(root) for root in roots]
                        for instance in info["instances"]:
                            row = _candidate(project, server, instance, paths)
                            if row is None:
                                continue
                            if row["existing_id"] and row["status"] != "blocked" and "business_jars" in instance:
                                app = next(a for a in project.applications if a.id == row["existing_id"])
                                if app.server_id == key:
                                    save_versions(self.store, project, app, row["business_jars"], "一键加载", captured=row["captured_at"])
                            if row["status"] not in {"exists", "blocked"}:
                                row["token"] = self._remember(project, server, "discover", row, instance.get("boot_conf"))
                            result["rows"].append(row)
                        result["message"] = f"发现 {len(result['rows'])} 个应用目录"
                return dict(**result, ok=True, at=now())
            except Exception as exc:
                target = f"{server.host}:{server.port}"
                if roots:
                    target += " " + "、".join(roots)
                report = record_error(self.store.root, exc, stage=stage,
                    context={"project_id": project_id, "target": target, "operation":
                             ("测试服务器连接 " if stage == "connect" else "加载应用元数据 ") + server.id},
                    secrets=[server.password])
                result.update(rows=[], ok=False, at=now(), message=report["original_error"],
                              error_id=report["error_id"], code=report["code"], has_report=bool(report.get("local_path")))
                return result

        with ThreadPoolExecutor(max_workers=min(len(ids), 4), thread_name_prefix="inventory") as pool:
            return {"results": list(pool.map(inspect_host, ids))}

    def reprobe(self, project_id, request, engine, execution='ssh'):
        """Read only the requested roots. Each failure belongs to one application."""
        if request.changes or request.service_from_module:
            raise ValueError("重新探测不接受配置更改")
        self._expire()
        project = Project.model_validate(self.store.project(project_id, True))
        selected = selected_applications(project, request.applications)
        ids = deployment_ids(selected)
        if execution not in {"local", "ssh"} or (execution == "local" and len({a.server_id for a in selected.values()}) != 1):
            raise ValueError("本机重新探测只能选择同一台服务器上的应用")
        servers = {s.id:s for s in project.servers}
        apps = {a.id:a for a in project.applications}
        for profile in project.applications:
            if profile.source_app_id:
                source = apps[profile.source_app_id]
                directory, log = PurePosixPath(source.directory), PurePosixPath(profile.log_path)
                if directory in log.parents:
                    source.protected_dirs.append(log.relative_to(directory).parts[0])

        def inspect(key):
            app = apps[key]
            server = servers[app.server_id]
            result = dict(server_id=server.id, application_id=app.id, host=server.host, port=server.port,
                          username=server.username, rows=[], target_directory=app.directory)
            try:
                with self._slots:
                    info = engine.read_inventory(project, app, server, execution, include_metadata=True)
                if info.get("directory") != app.directory:
                    raise ValueError("探测返回的目录与所选应用不一致，已跳过")
                if not info.get("application_name"):
                    info["application_name"] = app.module_id
                row = _candidate(project, server, info, [PurePosixPath(app.directory)])
                if not row or row["existing_id"] != key:
                    raise ValueError("所选应用与现场目录不匹配，已跳过")
                save_versions(self.store, project, app, info["business_jars"], "批量重新探测", captured=row["captured_at"])
                if row["status"] in {"sync", "fill"}:
                    row["token"] = self._remember(project, server, "discover", row, info.get("boot_conf"))
                result["rows"].append(row)
                return dict(**result, ok=True, at=now())
            except Exception as exc:
                report = record_error(self.store.root, exc, stage="inventory", include_trace=False,
                    context=dict(project_id=project_id, application_id=app.id, operation="批量重新探测",
                                 target=f"{server.host}:{server.port}:{app.directory}"),
                    secrets=[server.password, app.nacos.access_token])
                return dict(**result, ok=False, at=now(), message=report["original_error"],
                            error_id=report["error_id"], code=report["code"], has_report=bool(report.get("local_path")))

        with ThreadPoolExecutor(max_workers=min(len(ids), 4), thread_name_prefix="reprobe") as pool:
            return dict(selected=len(selected), results=list(pool.map(inspect, ids)))

    def apply(self, project_id, request: ApplyRequest):
        tokens = [s.token for s in request.selections]
        if len(tokens) != len(set(tokens)):
            raise ValueError("不能重复提交同一条结果")
        with self.store.lock:
            self._expire()
            data = self.store.project(project_id)
            private = self.store.project(project_id, True)
            servers = {s["id"]: Server.model_validate(s) for s in private["servers"]}
            previous = {a["id"]: a["boot_conf"] for a in private["applications"]}
            public = {s["id"]: s for s in data["servers"]}
            dictionary = {m["id"]: m for m in data["module_dictionary"]}
            added, filled, pinned, modules = [], [], [], []
            inventories = []
            active_prefixes = Project.model_validate(data).business_prefixes
            for item in request.selections:
                draft = self._pending.get(item.token)
                if not draft or draft[1:3] != (project_id, request.operation):
                    raise ValueError("结果已失效或不属于当前项目，请重新测试或加载")
                _, _, _, key, stamp, row = draft
                if key not in servers or not hmac.compare_digest(stamp, self._stamp(servers[key])):
                    raise ValueError(f"服务器 {key} 的连接配置已变更，请重新测试或加载")
                if request.operation == "check":
                    if public[key]["host_key"]:
                        raise ValueError("指纹已登记，请刷新列表")
                    public[key]["host_key"] = row["fingerprint"]
                    pinned.append(key)
                    continue
                if row["business_prefixes"] != active_prefixes:
                    raise ValueError("业务包前缀已变更，请重新加载")
                boot = json.loads(self.store.require_vault().decrypt(row["boot_encrypted"], item.token)) if "boot_encrypted" in row else {}
                if row["status"] in {"fill", "sync"}:
                    module = dictionary.get(row["module_id"])
                    if not module or not module["enabled"]:
                        raise ValueError("应用模块已删除或停用，请重新加载后核对")
                    current = next((a for a in data["applications"] if a["id"] == row["existing_id"]), None)
                    if not current or current["server_id"] != key or current["directory"] != row["directory"] or current["source_app_id"] or any(
                            current[k] != v for k, v in row["current"].items()):
                        raise ValueError("已有应用配置发生变化，请重新加载后核对")
                    if row["status"] == "sync":
                        if not hmac.compare_digest(row["boot_stamp"], self._boot_stamp(previous[current["id"]])):
                            raise ValueError("boot.conf 应用属性已变更，请重新加载后核对")
                        current["boot_conf"].update(boot)
                    if not current["port"] and row["port"]:
                        current["port"] = row["port"]
                    if not current["version"] and current["module_id"] == row["module_id"]:
                        current["version"] = row["version"]
                    filled.append(current["id"])
                    continue
                module_id = item.module_id or row["module_id"]
                if not module_id:
                    raise ValueError("请选择应用模块")
                if module_id not in dictionary:
                    if module_id != row["module_id"] or not row["new_module"]:
                        raise ValueError("所选模块已不存在，请重新加载")
                    entry = Module(id=module_id, name=module_id).model_dump()
                    dictionary[module_id] = entry
                    data["module_dictionary"].append(entry)
                    modules.append(module_id)
                module = dictionary[module_id]
                if not module["enabled"]:
                    raise ValueError(f"模块 {module_id} 已停用，请重新选择")
                directory = row["directory"]
                app = Application(id="app-" + uuid.uuid4().hex[:20], name=module["name"], module_id=module_id,
                                  directory=directory, server_id=key, port=row["port"], boot_conf=boot,
                                  log_path=f"{directory}/logs/{row['log_name']}" if row["log_name"] else "",
                                  version=row["version"] if module_id == row["module_id"] else "")
                data["applications"].append(app.model_dump())
                added.append(app.id)
                inventories.append((app, row))
            project = Project.model_validate(data)
            self.store.save_project(project)
            for app, row in inventories:
                save_versions(self.store, project, app, row["business_jars"], "一键加载", captured=row["captured_at"])
            for token in tokens:
                del self._pending[token]
            return dict(added=added, filled=filled, pinned=pinned, modules=modules)
