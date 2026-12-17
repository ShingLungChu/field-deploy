from __future__ import annotations

import ipaddress
import re
from pathlib import PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from .remote_agent import business_prefixes as normalize_business_prefixes


def identifier(value: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}", value):
        raise ValueError("标识仅允许字母、数字、点、下划线和短横线，最长 80 字符")
    return value


def nonblank_name(value: str) -> str:
    """Use a plain function so Pydantic never rebinds another model's classmethod."""
    value = value.strip()
    if not value:
        raise ValueError("名称不能为空")
    return value


def absolute_dir(value: str) -> str:
    path = PurePosixPath(value)
    if not value.startswith("/") or ".." in path.parts or "\x00" in value or "\n" in value:
        raise ValueError("必须是无 .. 的 Linux 绝对路径")
    if len(path.parts) < 3 or str(path) in {"/usr/bin", "/usr/lib", "/var/log", "/etc/init.d"}:
        raise ValueError("必须指定独立的应用/备份子目录，禁止系统目录")
    return str(path)


def readonly_linux_path(value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    path = PurePosixPath(value)
    if not value.startswith("/") or ".." in path.parts or any(ord(c) < 32 for c in value):
        raise ValueError("必须是无 .. 或控制字符的 Linux 绝对路径")
    return str(path)


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class Module(Model):
    id: str
    name: str = Field(min_length=1)
    enabled: bool = True

    _id = field_validator("id")(identifier)

    _name = field_validator("name")(nonblank_name)


class Server(Model):
    id: str
    host: str
    alias: str = ""
    username: str = ""
    port: int = Field(default=22, ge=1, le=65535)
    password: str = Field(default="", repr=False)
    host_key: str = ""

    _id = field_validator("id")(identifier)

    @field_validator("host")
    @classmethod
    def valid_host(cls, value: str) -> str:
        value = value.strip()
        try:
            ipaddress.ip_address(value)
        except ValueError:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", value):
                raise ValueError("请输入有效 IP 或主机名")
        return value

    @field_validator("host_key")
    @classmethod
    def valid_key(cls, value: str) -> str:
        if value and not re.fullmatch(r"SHA256:[A-Za-z0-9+/]{43}", value):
            raise ValueError("主机指纹格式应为 SHA256:…")
        return value


class Nacos(Model):
    enabled: bool = False
    url: str = ""
    service: str = ""
    namespace: str = ""
    group: str = "DEFAULT_GROUP"
    cluster: str = ""
    instance_ip: str = ""
    instance_port: int | None = Field(default=None, ge=1, le=65535)
    access_token: str = Field(default="", repr=False)

    @model_validator(mode="after")
    def configured(self):
        from urllib.parse import urlsplit
        if self.enabled:
            u = urlsplit(self.url)
            if u.scheme not in {"http", "https"} or not u.hostname or u.username or u.password or u.query or u.fragment:
                raise ValueError("Nacos URL 需为不含账号密码的 http(s) 地址")
            if not self.service:
                raise ValueError("启用 Nacos 检查需填写服务名")
        return self


class Application(Model):
    id: str
    name: str = Field(min_length=1)
    module_id: str = ""
    source_app_id: str = ""
    server_id: str
    directory: str
    port: int | None = Field(default=None, ge=1, le=65535)
    additional_ports: list[int] = Field(default_factory=list)
    version: str = ""
    modules: list[str] = Field(default_factory=list)
    process_keyword: str = ""
    restart_args: list[str] = Field(default_factory=list)
    log_path: str = ""
    log_encoding: str = "utf-8"
    success_patterns: list[str] = Field(default_factory=lambda: ["启动成功", "start {applicationName} success"])
    timeout_seconds: int = Field(default=180, ge=3, le=3600)
    protected_dirs: list[str] = Field(default_factory=lambda: ["bin", "config", "logs"])
    jar_target: str = ""
    jar_directory: str = ""
    jar_match_mode: Literal["exact", "module"] = "exact"
    login_shell: bool = True
    java_home: str = ""
    nacos: Nacos = Field(default_factory=Nacos)
    boot_conf: dict[str, str | None] = Field(default_factory=dict, repr=False)

    @field_validator("boot_conf")
    @classmethod
    def boot_settings(cls, value):
        from .remote_agent import validate_boot
        return validate_boot(value, masked=True)

    _id = field_validator("id", "server_id")(identifier)
    _directory = field_validator("directory")(absolute_dir)
    _name = field_validator("name")(nonblank_name)

    @field_validator("java_home")
    @classmethod
    def java_directory(cls, value):
        return readonly_linux_path(value)

    @field_validator("jar_directory")
    @classmethod
    def jar_subdirectory(cls, value):
        from .remote_agent import jar_subdirectory
        return jar_subdirectory(value)

    @model_validator(mode="after")
    def defaults(self):
        module_id = identifier(self.module_id or self.id)
        object.__setattr__(self, "module_id", module_id)
        if self.source_app_id:
            identifier(self.source_app_id)
        if not self.log_path:
            object.__setattr__(self, "log_path", f"{self.directory}/logs/{module_id}.log")
        if self.jar_directory and PurePosixPath(self.jar_directory).parts and PurePosixPath(self.jar_directory).parts[0] in self.protected_dirs:
            raise ValueError("JAR 替换子目录不能位于保护目录中")
        return self

    @field_validator("log_path")
    @classmethod
    def log_valid(cls, value):
        return absolute_dir(value) if value else ""

    @field_validator("additional_ports")
    @classmethod
    def ports(cls, values):
        if any(not 1 <= x <= 65535 for x in values):
            raise ValueError("端口必须在 1–65535 之间")
        return list(dict.fromkeys(values))

    @field_validator("protected_dirs")
    @classmethod
    def protected(cls, values):
        for value in values:
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", value) or value in {".", ".."}:
                raise ValueError("保护目录必须为应用根目录下的目录名")
        return list(dict.fromkeys(["bin", "config", *values]))

    @field_validator("restart_args")
    @classmethod
    def args(cls, values):
        if values not in ([], ["-l", "y"]):
            raise ValueError("启动参数支持留空或 -l y")
        return values

    @field_validator("jar_target")
    @classmethod
    def jar(cls, value):
        if value and (not re.fullmatch(r"[A-Za-z0-9_.-]+\.jar", value) or value.startswith(".")):
            raise ValueError("JAR 目标名应为不含路径的 .jar 文件名")
        return value

    @field_validator("log_encoding")
    @classmethod
    def encoding(cls, value):
        import codecs
        try:
            codecs.lookup(value)
        except LookupError as exc:
            raise ValueError("不支持的日志编码，请填写 utf-8、gbk 等有效编码") from exc
        return value


class Project(Model):
    id: str
    name: str = Field(min_length=1)
    backup_root: str = "/data/field-deploy-backups"
    staging_root: str = "/tmp/field-deploy"
    business_extra_prefixes: list[str] = Field(default_factory=list)
    servers: list[Server] = Field(default_factory=list)
    applications: list[Application] = Field(default_factory=list)
    module_dictionary: list[Module] = Field(default_factory=list)

    _id = field_validator("id")(identifier)
    _paths = field_validator("backup_root", "staging_root")(absolute_dir)
    _name = field_validator("name")(nonblank_name)

    @field_validator("business_extra_prefixes")
    @classmethod
    def validate_prefixes(cls, values):
        defaults = normalize_business_prefixes()
        return normalize_business_prefixes(defaults + values)[len(defaults):]

    @property
    def business_prefixes(self):
        return normalize_business_prefixes() + self.business_extra_prefixes

    @model_validator(mode="before")
    @classmethod
    def migrate_and_link(cls, value):
        if not isinstance(value, dict):
            return value
        import copy
        value = copy.deepcopy(value)
        apps = [a.model_dump() if isinstance(a, Application) else a for a in value.get("applications", [])]
        if "module_dictionary" not in value:
            value["module_dictionary"] = list({a.get("module_id") or a["id"]: {"id": a.get("module_id") or a["id"], "name": a["name"]} for a in apps}.values())
        by_id = {a["id"]: a for a in apps}
        for a in apps:
            if a.get("source_app_id"):
                source = by_id.get(a["source_app_id"])
                if not source or source.get("source_app_id") or source is a:
                    raise ValueError("日志副本必须引用一个独立部署配置")
                # A log profile shares deployment metadata; only its log settings differ.
                overrides = {k: a[k] for k in ("id", "source_app_id", "log_path", "log_encoding", "success_patterns") if k in a}
                a.update(source)
                a.update(overrides)
        value["applications"] = [Application.model_validate(a) for a in apps]
        return value

    @model_validator(mode="after")
    def relationships(self):
        dictionary = {m.id: m.name for m in self.module_dictionary}
        if len(dictionary) != len(self.module_dictionary):
            raise ValueError("字典中的应用标识重复")
        ids = [s.id for s in self.servers]
        if len(ids) != len(set(ids)):
            raise ValueError("服务器标识重复")
        apps = [a.id for a in self.applications]
        if len(apps) != len(set(apps)):
            raise ValueError("应用标识重复")
        paths = []
        for app in self.applications:
            if app.module_id not in dictionary:
                raise ValueError(f"应用模块 {app.module_id} 不在数据字典中；请先维护字典，已引用项不能删除")
            object.__setattr__(app, "name", dictionary[app.module_id])
            if app.server_id not in ids:
                raise ValueError(f"应用 {app.id} 引用了不存在的服务器")
            roots = [PurePosixPath(app.directory), PurePosixPath(self.backup_root), PurePosixPath(self.staging_root)]
            for i, a in enumerate(roots):
                for b in roots[i + 1:]:
                    if a == b or a in b.parents or b in a.parents:
                        raise ValueError("应用、备份和临时目录必须互不包含")
            host = next(s.host for s in self.servers if s.id == app.server_id)
            if app.source_app_id:
                continue
            for old_host, old in paths:
                if host == old_host and (roots[0] == old or roots[0] in old.parents or old in roots[0].parents):
                    raise ValueError("同一服务器上的应用目录不能重叠")
            paths.append((host, roots[0]))
        return self


class DeployRequest(Model):
    project_id: str
    application_id: str
    artifact_id: str
    mode: Literal["incremental", "full"]
    business_policy: Literal["keep", "replace"] = "keep"
    bin_policy: Literal["keep", "merge"] = "keep"
    restart: bool = True
    confirmed: bool = False
    plan_id: str = ""
    jar_choices: dict[str, str] = Field(default_factory=dict)
    jar_targets: dict[str, str] = Field(default_factory=dict)

    _ids = field_validator("project_id", "application_id", "artifact_id")(identifier)


class LogOptions(Model):
    source_directory: str = ""
    output_directory: str = ""

    @field_validator("source_directory")
    @classmethod
    def source(cls, value):
        return readonly_linux_path(value)

    @field_validator("output_directory")
    @classmethod
    def destination(cls, value):
        from pathlib import Path
        value = value.strip()
        if value and (not Path(value).is_absolute() or any(ord(c) < 32 for c in value)):
            raise ValueError("本地保存目录必须是当前电脑上的绝对路径")
        return value
