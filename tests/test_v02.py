"""Sandbox-only behavior checks: no sockets, servers, browsers or real deployments."""
import json
import shutil
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from field_deploy.api import create_app
from field_deploy.engine import Engine
from field_deploy.excel import export_workbook, import_workbook
from field_deploy.models import Application, Project, Server
from field_deploy.offline import OfflineRequest, export_bundle, run_bundle, validate_commands
from field_deploy.store import Store, native_path
from field_deploy import transport


@pytest.fixture
def project():
    return Project(id="site", name="客户现场", servers=[Server(id="srv", host="192.0.2.10", username="deploy", password="server-SECRET")],
                   applications=[Application(id="app-a", name="服务 A", module_id="service-a", server_id="srv", directory="/data/apps/a", nacos={"access_token": "nacos-SECRET"})])


@pytest.fixture
def store(tmp_path, project):
    store = Store(tmp_path / "data")
    store.unlock("test-master-passphrase")
    store.save_project(project)
    return store


def endpoint(app, path):
    return next(route.endpoint for route in app.routes if getattr(route, "path", "") == path)


def add_profile(project):
    data = project.model_dump()
    data["applications"].append({**data["applications"][0], "id": "extra-log", "source_app_id": "app-a", "log_path": "/data/apps/a/audit/audit.log"})
    return Project.model_validate(data)


def test_legacy_dictionary_migration_and_log_default(project):
    assert project.module_dictionary[0].id == "service-a"
    assert project.applications[0].log_path == "/data/apps/a/logs/service-a.log"
    data = project.model_dump()
    data.pop("module_dictionary")
    data["applications"][0].pop("module_id")
    migrated = Project.model_validate(data)
    assert migrated.module_dictionary[0].id == "app-a"
    data = project.model_dump()
    data["module_dictionary"][0]["name"] = "统一更新名称"
    assert Project.model_validate(data).applications[0].name == "统一更新名称"
    data["module_dictionary"] = []
    with pytest.raises(ValueError, match="不在数据字典"):
        Project.model_validate(data)
    project.name = "可以编辑"
    assert project.applications[0].module_id == "service-a"


@pytest.mark.parametrize("name", ["", "   "])
def test_required_names_reject_blank(project, name):
    data = project.model_dump()
    data["name"] = name
    with pytest.raises(ValueError):
        Project.model_validate(data)
    data = project.model_dump()
    data["module_dictionary"][0]["name"] = name
    with pytest.raises(ValueError):
        Project.model_validate(data)


def test_log_profiles_share_deployment_but_keep_distinct_paths(store, project):
    linked = add_profile(project)
    store.save_project(linked)
    data = store.project("site")
    data["applications"][0]["directory"] = "/data/apps/moved"
    updated = Project.model_validate(data)
    assert updated.applications[1].directory == "/data/apps/moved"
    assert updated.applications[1].log_path == "/data/apps/a/audit/audit.log"
    engine = Engine(store)
    assert "audit" in engine.target("site", "app-a")[1].protected_dirs
    with pytest.raises(ValueError, match="日志副本"):
        engine.create_job("restart", "site", "extra-log")
    duplicate = project.model_dump()
    duplicate["applications"].append({**duplicate["applications"][0], "id": "unlinked"})
    with pytest.raises(ValueError, match="重叠"):
        Project.model_validate(duplicate)


def test_excel_roundtrip_keeps_dictionary_and_log_profiles(project):
    data = add_profile(project).model_dump()
    data["module_dictionary"].append({"id": "unused", "name": "待配置"})
    expected = Project.model_validate(data)
    imported, warnings = import_workbook(export_workbook(expected), expected.id, expected.name)
    assert not warnings
    assert imported.module_dictionary == expected.module_dictionary
    assert imported.applications[1].source_app_id == "app-a"
    assert imported.applications[1].module_id == "service-a"


def test_server_save_required_fields_and_immutable_pin(tmp_path, project):
    app = create_app(tmp_path / "api", "sandbox-token")
    app.state.store.unlock("test-master-passphrase")
    save = endpoint(app, "/api/projects/{project_id}")
    data = project.model_dump()
    data["servers"][0]["password"] = ""
    with pytest.raises(ValueError, match="密码") as caught:
        save("site", Project.model_validate(data))
    assert caught.value.fields[0]["field"] == "password"
    save("site", project)
    assert app.state.store.credential_flags() == {"site": {"srv": True}}
    data = app.state.store.project("site")
    data["servers"][0]["host_key"] = "SHA256:" + "a" * 43
    save("site", Project.model_validate(data))
    data["servers"][0]["host_key"] = ""
    with pytest.raises(ValueError, match="指纹"):
        save("site", Project.model_validate(data))


def test_connection_api_reuses_secret_and_pinned_key(tmp_path, project, monkeypatch):
    app = create_app(tmp_path / "api", "sandbox-token")
    store = app.state.store
    store.unlock("test-master-passphrase")
    project.servers[0].host_key = "SHA256:" + "a" * 43
    store.save_project(project)
    tested = []
    def fake(server):
        tested.append(server)
        return {"fingerprint": server.host_key, "authenticated": True, "sftp": True}
    monkeypatch.setattr("field_deploy.api.test_connection", fake)
    public = Server.model_validate(store.project("site")["servers"][0])
    public.host_key = ""
    result = endpoint(app, "/api/connection-test")(SimpleNamespace(project_id="site", server=public))
    assert tested[0].password == "server-SECRET"
    assert tested[0].host_key == project.servers[0].host_key
    assert "server-SECRET" not in str(result)


def test_ssh_tofu_requires_auth_and_rejects_changed_key(project, monkeypatch):
    key = SimpleNamespace(asbytes=lambda:b"sandbox-host-key")
    clients = []
    class Client:
        def __init__(self):
            self.closed = False
            self.authenticated = False
            clients.append(self)
        def set_missing_host_key_policy(self, policy): self.policy = policy
        def connect(self, host, **kwargs):
            self.policy.missing_host_key(self, host, key)
            if kwargs["password"] != "server-SECRET":
                raise RuntimeError("Authentication failed")
            self.authenticated = True
        def get_transport(self): return SimpleNamespace(set_keepalive=lambda x:None)
        def open_sftp(self): return SimpleNamespace(get_channel=lambda:SimpleNamespace(settimeout=lambda x:None))
        def close(self): self.closed = True
    monkeypatch.setattr(transport.paramiko, "SSHClient", Client)
    server = project.servers[0]
    result = transport.test_connection(server)
    assert result["fingerprint"] == transport.fingerprint(key)
    assert result["sftp"] and clients[-1].authenticated and clients[-1].closed
    server.host_key = "SHA256:" + "b" * 43
    with pytest.raises(ValueError, match="指纹不一致"):
        transport.test_connection(server)
    assert not clients[-1].authenticated and clients[-1].closed
    server.host_key = ""
    server.password = "wrong"
    with pytest.raises(RuntimeError, match="Authentication"):
        transport.test_connection(server)
    assert clients[-1].closed


def test_copy_api_reencrypts_secrets_and_checks_log_path(tmp_path, project):
    app = create_app(tmp_path / "api", "sandbox-token")
    store = app.state.store
    store.unlock("test-master-passphrase")
    store.save_project(project)
    copy = endpoint(app, "/api/projects/{project_id}/applications/{application_id}/copy")
    item = store.project("site")["applications"][0]
    item["id"] = "copy"
    with pytest.raises(ValueError, match="日志路径已存在"):
        copy("site", "app-a", SimpleNamespace(application=item))
    item["log_path"] = "/data/apps/a/logs/error.log"
    result = copy("site", "app-a", SimpleNamespace(application=item))
    assert result["applications"][1]["source_app_id"] == "app-a"
    assert store.project("site", True)["applications"][1]["nacos"]["access_token"] == "nacos-SECRET"
    assert b"nacos-SECRET" not in store.path.read_bytes()
    assert "nacos-SECRET" not in str(result)


@pytest.fixture
def bundled(tmp_path, store, monkeypatch):
    package = tmp_path / "new.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("deploy.json", json.dumps({"application":"service-a","mode":"incremental"}))
        archive.writestr("lib/new.jar", "sandbox-material")
    artifact = Engine(store).ingest(package)
    # Only mock bulky runtime copying here; packaging checks exercise the real runtime separately.
    def runtime(dest):
        dest.mkdir(parents=True)
        (dest / "runtime-proof.txt").write_text("test runtime")
    monkeypatch.setattr("field_deploy.offline.copy_runtime", runtime)
    request = OfflineRequest(project_id="site", commands=[dict(application_id="app-a",action="deploy",artifact_id=artifact["id"],restart=False),dict(application_id="app-a",action="logs")])
    result = export_bundle(store, request)
    return result, request


def test_export_relocatable_encrypted_and_safe_scripts(tmp_path, store, bundled):
    result, request = bundled
    directory = Path(result["directory"])
    assert store.root / "offline" in directory.parents
    with zipfile.ZipFile(result["archive"]) as archive:
        assert archive.testzip() is None
        assert not any("error-logs" in name for name in archive.namelist())
    for file in directory.rglob("*"):
        if file.is_file():
            content = file.read_bytes()
            for secret in (b"server-SECRET", b"nacos-SECRET", b"test-master-passphrase"):
                assert secret not in content
            if file.suffix == ".sh":
                assert b"\r\n" not in content
                assert b"set -euo pipefail" in content
    moved = native_path(tmp_path / "Linux folder with spaces")
    shutil.copytree(directory, moved)
    migrated = Store(moved / "data")
    migrated.unlock("test-master-passphrase")
    assert migrated.project("site", True)["servers"][0]["password"] == "server-SECRET"
    artifact = migrated.artifact(request.commands[0].artifact_id)
    assert Path(artifact["path"]).is_file() and migrated.root in Path(artifact["path"]).parents
    assert validate_commands(migrated, request) == result["commands"]
    assert migrated.jobs() == []


def test_batch_stops_on_first_failure_and_blocks_replay(store, bundled):
    result, _ = bundled
    snapshot = Store(Path(result["directory"]) / "data")
    snapshot.unlock("test-master-passphrase")
    created = []
    class FakeEngine(Engine):
        def preview(self, *args, **kwargs):
            return dict(plan_id="sandbox-plan", target="/data/apps/demo", jar_mappings=[], backup_files=[])
        def create_job(self, *args, **kwargs):
            created.append(args)
            return {"id":"injected"}
        def run(self, job, callback): return {"status":"failed"}
    with pytest.raises(RuntimeError, match="已停止"):
        run_bundle(snapshot, Path(result["directory"])/"commands.json", "srv", "local", True, FakeEngine)
    assert len(created) == 1
    with pytest.raises(ValueError, match="已执行或中断"):
        run_bundle(snapshot, Path(result["directory"])/"commands.json", "srv", "local", True, FakeEngine)
    assert len(created) == 1


def test_batch_validates_entire_snapshot_before_start(store, bundled):
    result, _ = bundled
    snapshot = Store(Path(result["directory"])/"data")
    snapshot.unlock("test-master-passphrase")
    data = snapshot.project("site")
    data["applications"][0]["directory"] = "/data/apps/elsewhere"
    snapshot.save_project(Project.model_validate(data))
    with pytest.raises(ValueError, match="不一致"):
        run_bundle(snapshot, Path(result["directory"])/"commands.json", "srv", "local", True)
    assert snapshot.jobs() == []


def test_batch_duplicate_deployment_rejected(store, bundled):
    _, request = bundled
    request.commands.append(request.commands[0])
    with pytest.raises(ValueError, match="重复"):
        validate_commands(store, request)


def test_local_engine_works_without_ssh_credentials(store, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    class Local:
        def __init__(self, server): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def mkdir(self, path): pass
        def upload(self, *args): pass
        def run_worker(self, worker, action, spec, callback):
            assert action == "monitor"
            callback({"stage":"complete","message":"沙盒完成","at":"2026-11-25T00:00:00Z"})
            return {"monitored":True}
    monkeypatch.setattr("field_deploy.engine.LocalTransport", Local)
    engine = Engine(store, lambda s:pytest.fail("local must never connect SSH"))
    job = engine.create_job("monitor", "site", "app-a", restart=False, execution="local")
    result = engine.run(job["id"])
    assert result["status"] == "succeeded" and result["execution"] == "local"


def test_local_mode_rejected_on_windows(store):
    if sys.platform != "win32":
        pytest.skip("Windows guard")
    with pytest.raises(ValueError, match="Linux"):
        Engine(store).create_job("logs", "site", "app-a", execution="local")
    assert store.jobs() == []
