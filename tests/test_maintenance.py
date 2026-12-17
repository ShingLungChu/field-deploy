"""v0.8 project maintenance, using synthetic data and simulated connections only."""
import io
import json
import threading
from pathlib import Path
from types import SimpleNamespace
import time
import zipfile

from fastapi.testclient import TestClient
from openpyxl import load_workbook
import pytest

from field_deploy import cli, maintenance, remote_agent, transport
from field_deploy.api import create_app
from field_deploy.maintenance import Maintenance, ReviewRequest, delete_application
from field_deploy.models import Application, Project, Server
from field_deploy.store import native_path

KEY = "SHA256:" + "a" * 43
FIRST = "SHA256:" + "b" * 43
SECRET = "generated-password-123"
BASE = "/api/projects/test"
PREVIEW = BASE + "/maintenance/preview"
APPLY = BASE + "/maintenance/apply"


@pytest.fixture
def site(tmp_path):
    app = create_app(tmp_path / "data", "sandbox-session")
    store = app.state.store
    store.unlock("sandbox-only-master-pass")
    store.save_project(Project(id="test", name="测试项目",
        servers=[Server(id="s"+str(i), alias=f"节点 {i}", host=f"192.0.2.{i}", username="deploy",
                        password=SECRET, host_key="" if i == 1 else KEY) for i in range(1, 9)],
        applications=[Application(id="ptms", name="支付", module_id="ptms-service", server_id="s2",
                                  directory="/data/ptms-service", log_path="/var/log/custom.log",
                                  nacos={"access_token": "secret-nacos-token"})]))
    with TestClient(app, headers={"Authorization": "Bearer sandbox-session"}) as client:
        yield client, store, app.state.engine


class SandboxSSH:
    calls = []

    def __init__(self, server):
        self.server = server
        assert server.password == SECRET and server.host_key == KEY

    def __enter__(self):
        if self.server.id == "s3":
            raise ValueError("连接失败 " + SECRET)
        return self

    def __exit__(self, *args):
        return None

    def mkdir(self, directory):
        assert directory.startswith("/tmp/field-deploy/test/inventory-")

    def upload(self, local, remote):
        assert local.name == "remote_agent.py" and remote.endswith("/worker.py")

    def run_worker(self, worker, action, spec, callback):
        assert action == "discover" and spec["include_metadata"]
        assert "/data/field-deploy-backups" in spec["excluded"]
        assert SECRET not in json.dumps(spec)
        self.calls.append((self.server.id, spec))
        return {"instances": [
            dict(directory="/data/ptms-service", application_name="ptms-service", port=8001,
                 version="2.0", restart=True, logs=["ptms-service.log"]),
            dict(directory="/data/gtcp-service", application_name="gtcp-service", port=9001,
                 restart=True, version="1.4", logs=["gtcp-service.log", "other.log"],
                 libraries=["target/lib"], jar_count=18),
            dict(directory="/data/unknown lib", port=None, restart=False, logs=[]),
            dict(directory="/data/no-restart", restart=False, logs=["x.log"]),
            dict(directory="/data/ptms-service/nested", restart=True),
        ]}


@pytest.fixture(autouse=True)
def simulated(monkeypatch):
    SandboxSSH.calls.clear()
    monkeypatch.setattr(transport, "SSH", SandboxSSH)

    def test(server):
        assert server.password == SECRET
        if server.id == "s3":
            raise ValueError("登录失败 " + SECRET)
        return dict(authenticated=True, sftp=True, fingerprint=FIRST if server.id in ("s1", "s4") else KEY)
    monkeypatch.setattr(transport, "test_connection", test)


def preview(client, op="discover", servers=("s2",), roots=("/data",)):
    response = client.post(PREVIEW, json=dict(operation=op, server_ids=list(servers), roots=list(roots)))
    assert response.status_code == 200, response.text
    assert SECRET not in response.text and "secret-nacos-token" not in response.text
    return response.json()["results"]


def apply(client, op, *rows, url=APPLY):
    return client.post(url, json=dict(operation=op, selections=[
        {"token": row["token"], "module_id": row.get("choice", "")} for row in rows]))


def test_batch_mixed_results_first_pin_and_no_overwrites(site):
    client, store, _ = site
    first, pinned, failed, mismatch = preview(client, "check", ["s1", "s2", "s3", "s4"])
    assert [r["ok"] for r in (first, pinned, failed, mismatch)] == [True, True, False, False]
    assert first["first"] and first["fingerprint"] == FIRST and "token" not in pinned
    assert "指纹" in mismatch["message"] and failed["error_id"]
    assert failed["has_report"] and "192.0.2.3:22" in client.get("/api/errors/" + failed["error_id"]).text
    assert store.project("test")["servers"][0]["host_key"] == ""
    for path in (store.root / "error-logs").rglob("*.log"):
        assert SECRET not in path.read_text(encoding="utf8")
    assert apply(client, "check", first).json()["pinned"] == ["s1"]
    servers = store.project("test", True)["servers"]
    assert servers[0]["host_key"] == FIRST and servers[3]["host_key"] == KEY
    assert servers[0]["password"] == SECRET
    assert apply(client, "check", first).status_code == 400


def test_batch_bounds_parallelism_and_rejects_unregistered(site, monkeypatch):
    client, _, _ = site
    active = peak = 0
    lock = threading.Lock()
    def check(server):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(active, peak)
        time.sleep(0.04)
        with lock:
            active -= 1
        return dict(authenticated=True, sftp=True, fingerprint=KEY)
    monkeypatch.setattr(transport, "test_connection", check)
    assert len(preview(client, "check", ["s"+str(i) for i in range(1,9)])) == 8
    assert 1 < peak <= 4
    for ids in [["s1", "x"], ["s1", "s1"], []]:
        assert client.post(PREVIEW, json={"operation":"check", "server_ids":ids}).status_code in (400, 422)


def test_first_pin_cannot_be_reused_after_credential_change(site):
    client, store, _ = site
    result = preview(client, "check", ["s1"])[0]
    data = store.project("test")
    data["servers"][0]["password"] = "updated-password"
    store.save_project(Project.model_validate(data))
    assert apply(client, "check", result).status_code == 400
    assert store.project("test")["servers"][0]["host_key"] == ""


def test_workbook_downloads_are_distinct_and_exclude_secrets(site):
    client, _, _ = site
    template = client.get("/api/template")
    current = client.get(BASE + "/export")
    assert template.status_code == current.status_code == 200
    for response, expected in ((template, "demo"), (current, "test")):
        workbook = load_workbook(io.BytesIO(response.content), read_only=True)
        assert workbook["项目"]["A2"].value == expected
        assert workbook["服务器"]["E2"].value in (None, "")
        if expected == "test":
            assert workbook["应用"]["D2"].value == "/data/ptms-service"
            assert workbook["应用字典"]["A2"].value == "ptms-service"
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            for name in archive.namelist():
                data = archive.read(name)
                assert SECRET.encode() not in data and b"secret-nacos-token" not in data


def test_delete_requires_confirmation_and_handles_log_profiles(site):
    client, store, _ = site
    data = store.project("test")
    original = data["applications"][0]
    child = {**original, "id":"audit", "source_app_id":"ptms", "log_path":"/data/ptms-service/logs/audit.log"}
    data["applications"].append(child)
    store.save_project(Project.model_validate(data))
    def delete(item, confirmed=True):
        return client.request("DELETE", BASE+"/applications/"+item["id"], json={"confirmed":confirmed,"expected":item})
    assert delete(original, False).status_code == 400
    assert "副本" in delete(original).json()["detail"]
    assert delete({**child, "directory":"/data/stale"}).status_code == 400
    assert delete(child).status_code == 200
    assert len(store.project("test")["applications"]) == 1
    assert delete(original).status_code == 200
    assert not store.project("test")["applications"] and store.project("test")["module_dictionary"]
    assert delete(original).status_code == 400
    assert not SandboxSSH.calls


def test_delete_blocks_active_jobs_and_keeps_history_and_file(site):
    client, store, engine = site
    job = engine.create_job("logs", "test", "ptms", restart=False)
    with pytest.raises(ValueError, match="运行或待处理"):
        delete_application(store, "test", "ptms")
    log = Path(job["log_output_root"]) / job["id"] / "ptms.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("historical log", encoding="utf8")
    job.update(status="succeeded", result={"local_path":str(log)})
    store.save_job(job)
    delete_application(store, "test", "ptms")
    assert store.jobs_page(q="ptms-service")["total"] == 1
    assert client.get("/api/jobs/"+job["id"]+"/log").text == "historical log"


def test_inventory_single_and_multi_host_partial_failure_never_deploys(site):
    client, store, _ = site
    untrusted, complete, failed = preview(client, servers=["s1","s2","s3"])
    assert not untrusted["ok"] and "指纹" in untrusted["message"]
    assert not failed["ok"] and SECRET not in str(failed)
    assert "192.0.2.3:22 /data" in client.get("/api/errors/" + failed["error_id"]).text
    assert complete["ok"] and len(store.project("test")["applications"]) == 1
    rows = complete["rows"]
    assert [r["status"] for r in rows] == ["fill","new","choose","review","blocked"]
    assert "token" not in rows[4]
    assert rows[1]["log_path"] == "/data/gtcp-service/logs/gtcp-service.log"
    assert len(SandboxSSH.calls) == 1 and SandboxSSH.calls[0][1]["roots"] == ["/data"]
    response = apply(client, "discover", rows[1], {**rows[2],"choice":"ptms-service"})
    assert response.status_code == 200, response.text
    assert response.json()["modules"] == ["gtcp-service"]
    after = store.project("test", True)
    assert len(after["applications"]) == 3
    original, new, manual = after["applications"]
    assert original["port"] is None and original["nacos"]["access_token"] == "secret-nacos-token"
    assert new["port"] == 9001 and new["version"] == "1.4" and not new["jar_directory"]
    assert manual["module_id"] == "ptms-service" and manual["log_path"].endswith("/ptms-service.log")
    assert store.jobs_page()["total"] == 0
    assert apply(client, "discover", rows[1]).status_code == 400
    assert preview(client)[0]["rows"][1]["status"] == "exists"


def test_inventory_fill_only_missing_values_and_preserve_edits(site):
    client, store, _ = site
    row = preview(client)[0]["rows"][0]
    assert apply(client, "discover", row).json()["filled"] == ["ptms"]
    app = store.project("test", True)["applications"][0]
    assert app["port"] == 8001 and app["version"] == "2.0"
    assert app["log_path"] == "/var/log/custom.log" and app["nacos"]["access_token"] == "secret-nacos-token"
    assert preview(client)[0]["rows"][0]["status"] == "exists"


def test_inventory_same_path_different_module_cannot_fill(site):
    client, store, _ = site
    data = store.project("test")
    data["module_dictionary"].append({"id":"legacy", "name":"旧应用"})
    data["applications"][0]["module_id"] = "legacy"
    store.save_project(Project.model_validate(data))
    row = preview(client)[0]["rows"][0]
    assert row["status"] == "blocked" and "不一致" in row["reason"]
    assert "token" not in row and store.project("test")["applications"][0]["port"] is None


def test_inventory_disabled_module_cannot_be_filled_after_preview(site):
    client, store, _ = site
    row = preview(client)[0]["rows"][0]
    data = store.project("test")
    data["module_dictionary"][0]["enabled"] = False
    store.save_project(Project.model_validate(data))
    assert apply(client, "discover", row).status_code == 400
    assert preview(client)[0]["rows"][0]["status"] == "blocked"
    assert store.project("test")["applications"][0]["port"] is None


def test_inventory_stale_server_or_expired_preview_is_rejected(site):
    client, store, _ = site
    row = preview(client)[0]["rows"][1]
    assert apply(client, "check", row).status_code == 400
    assert apply(client, "discover", row, url="/api/projects/another/maintenance/apply").status_code == 400
    assert apply(client, "discover", row, row).status_code == 400
    data = store.project("test"); data["servers"][1]["host"] = "192.0.2.200"
    store.save_project(Project.model_validate(data))
    assert apply(client, "discover", row).status_code == 400
    fresh = preview(client)[0]["rows"][1]
    client.post("/api/lock")
    store.unlock("sandbox-only-master-pass")
    assert apply(client, "discover", fresh).status_code == 400
    assert len(store.project("test")["applications"]) == 1


def test_inventory_preview_expires_without_writing(site, monkeypatch):
    client, store, _ = site
    row = preview(client)[0]["rows"][1]
    later = time.monotonic() + 1801
    monkeypatch.setattr(maintenance, "time", SimpleNamespace(monotonic=lambda: later))
    assert apply(client, "discover", row).status_code == 400
    assert len(store.project("test")["applications"]) == 1


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_local_inventory_uses_one_host_and_no_ssh(site, monkeypatch, platform):
    _, store, _ = site
    service = Maintenance(store)
    monkeypatch.setattr(maintenance, "sys", SimpleNamespace(platform=platform))
    def local(spec):
        assert spec["roots"] == ["/data"] and spec["include_metadata"]
        return {"instances":[{"directory":"/data/example", "restart":True}]}
    monkeypatch.setattr(maintenance, "discover_applications", local)
    result = service.preview("test", ReviewRequest(operation="discover", server_ids=["s1"]), "local")
    assert result["results"][0]["rows"][0]["module_id"] == "example"
    with pytest.raises(ValueError, match="一台服务器"):
        service.preview("test", ReviewRequest(operation="discover", server_ids=["s1","s2"]), "local")
    assert not SandboxSSH.calls


def test_inventory_atomic_duplicate_and_disabled_module(site):
    client, store, _ = site
    rows = preview(client)[0]["rows"]
    data = store.project("test")
    data["module_dictionary"].append({"id":"gtcp-service","name":"已停用","enabled":False})
    store.save_project(Project.model_validate(data))
    assert apply(client, "discover", rows[0], rows[1]).status_code == 400
    assert store.project("test")["applications"][0]["port"] is None
    assert preview(client)[0]["rows"][1]["status"] == "blocked"


@pytest.mark.parametrize("roots", [[],["/"],["/usr"],["/data/../etc"],["relative"]])
def test_inventory_rejects_invalid_roots_before_ssh(site, roots):
    client, _, _ = site
    assert client.post(PREVIEW, json={"operation":"discover","server_ids":["s2"],"roots":roots}).status_code == 400
    assert not SandboxSSH.calls


def test_worker_reads_only_supported_metadata_no_script_execution(tmp_path):
    root = native_path(tmp_path) / "apps"
    app = root / "billing"
    for sub in ("target/lib", "bin", "config", "logs"):
        (app / sub).mkdir(parents=True)
    (app/"bin/restart.sh").write_text("exit 97", encoding="utf8")
    (app/"target/lib/gtcp-service-2.4.1.jar").write_bytes(b"fixture")
    (app/"target/lib/common-8.0.0.jar").write_bytes(b"dependency")
    (app/"config/application.yml").write_text("server:\n  port: 8081\nspring:\n  application:\n    name: gtcp-service\nsecret: hidden-test-value\n",encoding="utf8")
    (app/"logs/gtcp-service.log").write_text("secret-log-body", encoding="utf8")
    other = root/"no-jars"
    (other/"bin").mkdir(parents=True)
    (other/"bin/restart.sh").write_text("exit 99",encoding="utf8")
    (other/"application.properties").write_text("server.port=9090\nspring.application.name=ctms-service",encoding="utf8")
    result = remote_agent.discover_applications({"roots":[str(root)],"include_metadata":True})
    assert len(result["instances"]) == 2
    row, empty = result["instances"]
    assert row["application_name"] == "gtcp-service" and row["port"] == 8081 and row["version"] == "2.4.1"
    assert row["jar_count"] == 2 and row["libraries"] == ["target/lib"] and row["logs"] == ["gtcp-service.log"]
    assert empty["restart"] and empty["port"] == 9090 and not empty["jar_count"]
    assert "secret-log-body" not in str(result) and "hidden-test-value" not in str(result)
    (app/"application.properties").write_text("server.port=8099\n",encoding="utf8")
    assert remote_agent._application_settings(app)[1] is None
    assert len(remote_agent.discover_applications({"roots":[str(root)]})["instances"]) == 1


def test_cli_batch_preview_load_and_delete(site, monkeypatch, capsys):
    _, store, _ = site
    monkeypatch.setenv("FIELD_DEPLOY_PASSPHRASE","sandbox-only-master-pass")
    def invoke(*args):
        cli.main(["--data-dir",str(store.root),*args])
        return json.loads(capsys.readouterr().out)
    assert invoke("check-servers","test","s1","s2","--save-first")["saved"]["pinned"] == ["s1"]
    assert "saved" not in invoke("load-apps","test","s2")
    app_id = invoke("load-apps","test","s2","--apply")["saved"]["added"][0]
    assert invoke("remove-app","test",app_id,"--yes")["deleted"] == app_id
    assert len(store.project("test")["applications"]) == 1
