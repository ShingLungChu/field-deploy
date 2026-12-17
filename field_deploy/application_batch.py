"""Operations on a frozen set of registered application configurations."""
from typing import Literal

from pydantic import Field, ValidationError

from .models import Model, Project, Nacos
from .remote_agent import validate_boot


class ApplicationRef(Model):
    id: str
    module_id: str
    server_id: str
    directory: str
    log_path: str
    source_app_id: str = ""
    host: str
    port: int


class ApplicationBatch(Model):
    operation: Literal["reprobe", "delete", "boot_conf", "nacos"]
    applications: list[ApplicationRef] = Field(min_length=1)
    confirmed: bool = False
    changes: dict[str, str | int | bool] = Field(default_factory=dict, repr=False)
    service_from_module: bool = False


def application_references(project, ids):
    apps = {app.id: app for app in project.applications}
    servers = {s.id:s for s in project.servers}
    refs = []
    for key in ids:
        if key not in apps:
            raise ValueError(f"当前项目不存在应用 {key}")
        app = apps[key]
        server = servers[app.server_id]
        refs.append(ApplicationRef(host=server.host, port=server.port,
                                   **app.model_dump(include=set(ApplicationRef.model_fields)-{"host","port"})))
    return refs


def selected_applications(project, refs):
    by_id = {app.id: app for app in project.applications}
    servers = {server.id: server for server in project.servers}
    selected = {}
    for ref in refs:
        if ref.id in selected:
            raise ValueError("应用选择重复，请刷新后重新选择")
        app = by_id.get(ref.id)
        if not app or any(getattr(app, key) != getattr(ref, key) for key in
                          ("server_id", "directory", "module_id", "log_path", "source_app_id")):
            raise ValueError(f"应用 {ref.id} 已删除或配置已变化，请刷新后重新选择")
        server = servers[app.server_id]
        if (server.host, server.port) != (ref.host, ref.port):
            raise ValueError(f"应用 {ref.id} 的服务器已变化，请刷新后重新选择")
        selected[app.id] = app
    return selected


def deployment_ids(selected):
    # A log profile shares its source's boot.conf and Nacos settings.
    return list(dict.fromkeys(app.source_app_id or app.id for app in selected.values()))


def _settings(request):
    if request.service_from_module and (request.operation != "nacos" or "service" in request.changes):
        raise ValueError("按应用标识设置服务名时不能同时填写固定服务名")
    if not request.changes and not request.service_from_module:
        raise ValueError("请至少选择一个需要批量修改的字段")
    for value in request.changes.values():
        if isinstance(value, str) and (not value.strip() or len(value)>8192 or any(c in value for c in "\x00\r\n")):
            raise ValueError("勾选的字段必须填写有效的单行值，未勾选的字段保留原值")
    if request.operation == "boot_conf":
        return validate_boot(request.changes)
    changes = dict(request.changes)
    if set(changes).difference(Nacos.model_fields):
        raise ValueError("存在不支持的 Nacos 注册检查字段")
    for key, value in changes.items():
        if key == "enabled":
            if type(value) is not bool:
                raise ValueError("请选择启用或停用 Nacos 注册检查")
        elif key == "instance_port":
            if type(value) is not int or not 1 <= value <= 65535:
                raise ValueError("Nacos 实例端口应为 1 至 65535 的整数")
        elif not isinstance(value, str):
            raise ValueError("Nacos 配置项应填写文本")
    if "url" in changes:
        # Catch bad URLs even when the destination currently has checks disabled.
        Nacos(enabled=True, url=changes["url"], service="validation")
    return changes


def change_applications(store, project_id, request):
    if not request.confirmed or request.operation not in {"delete", "boot_conf", "nacos"}:
        raise ValueError("请核对所选应用并确认本次操作")
    with store.lock:
        project = Project.model_validate(store.project(project_id))
        selected = selected_applications(project, request.applications)
        data = project.model_dump()
        if request.operation == "delete":
            if request.changes or request.service_from_module:
                raise ValueError("删除时不能同时设置配置")
            remaining = [a for a in data["applications"] if a["id"] not in selected]
            children = [a["id"] for a in remaining if a["source_app_id"] in selected]
            if children:
                raise ValueError(f"还有 {len(children)} 条关联日志副本未选择，请同时勾选。未删除任何配置。")
            data["applications"] = remaining
            affected = list(selected)
        else:
            if any(a.source_app_id and a.source_app_id not in selected for a in selected.values()):
                raise ValueError("日志副本共用源应用配置，请同时勾选源应用后再设置")
            changes = _settings(request)
            affected = deployment_ids(selected)
            rows = {item["id"]:item for item in data["applications"]}
            for key in affected:
                item = rows[key]
                settings = item[request.operation]
                settings.update(changes)
                if request.service_from_module:
                    settings["service"] = item["module_id"]
                if request.operation == "nacos":
                    try:
                        Nacos.model_validate(settings)
                        if settings["enabled"] and not settings["group"].strip():
                            raise ValueError("启用注册检查需填写 Group")
                    except ValueError as exc:
                        reason = exc.errors()[0]["msg"] if isinstance(exc, ValidationError) else str(exc)
                        raise ValueError(f"应用 {key} 的 Nacos 配置不完整。{reason}。本批次未保存。") from None
        # One validated write for the whole selection, including active-job checks.
        store.save_project(Project.model_validate(data))
        return dict(selected=len(selected), affected=affected)
