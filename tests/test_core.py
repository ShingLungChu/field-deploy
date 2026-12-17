import base64
import io
import json
import os
import tarfile
import zipfile
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from fastapi.testclient import TestClient

from field_deploy import remote_agent as worker
from field_deploy.api import create_app
from field_deploy.crypto import Vault
from field_deploy.engine import Engine
from field_deploy.excel import export_workbook, import_workbook
from field_deploy.models import Application, Module, Project, Server
from field_deploy.store import Store


def make_zip(path, files):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, value in files.items():
            entry = zipfile.ZipInfo()
            entry.filename = name
            entry.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(entry, value)
    return path


@pytest.fixture
def project():
    return Project(id="site", name="现场项目", servers=[Server(id="srv", host="192.0.2.10", username="deploy", password="Secret_Only_In_Memory", host_key="SHA256:" + "a" * 43)], applications=[Application(id="demo", name="demo", server_id="srv", directory="/data/apps/demo", port=8080, log_path="/data/apps/demo/logs/app.log")])


@pytest.fixture
def store(tmp_path, project):
    s = Store(tmp_path / "local")
    s.unlock("test-master-passphrase")
    s.save_project(project)
    return s


@pytest.mark.parametrize("model,fields", [
    (Module, {}),
    (Application, {"server_id": "srv", "directory": "/data/apps/demo"}),
    (Project, {}),
])
def test_shared_name_validator_handles_input_and_assignment(model, fields):
    instance = model(id="demo", name="  项目甲  ", **fields)
    assert instance.name == "项目甲"
    instance.name = "  项目乙  "
    assert instance.name == "项目乙"
    with pytest.raises(ValueError, match="名称不能为空"):
        instance.name = "   "


def test_sm4_standard_known_vector():
    key = bytes.fromhex("0123456789abcdeffedcba9876543210")
    cipher = Cipher(algorithms.SM4(key), modes.ECB()).encryptor()
    assert (cipher.update(key) + cipher.finalize()).hex() == "681edf34d206965e86b3e94f536e4246"


def test_envelope_random_iv_authentication_and_context():
    v = Vault("strong-master-passphrase", b"s" * 16)
    a = v.encrypt("密码🗝️+secret", "server-a")
    b = v.encrypt("密码🗝️+secret", "server-a")
    assert a != b and v.decrypt(a, "server-a") == "密码🗝️+secret"
    with pytest.raises(ValueError):
        v.decrypt(a, "server-b")
    data = bytearray(base64.b64decode(a[len(v.PREFIX):]))
    data[20] ^= 1
    with pytest.raises(ValueError):
        v.decrypt(v.PREFIX + base64.b64encode(data).decode(), "server-a")


def test_secrets_encrypted_and_no_plaintext_in_read_apis(store, project):
    assert project.servers[0].password.encode() not in store.path.read_bytes()
    assert store.project("site")["servers"][0]["password"] == ""
    assert store.project("site", True)["servers"][0]["password"] == project.servers[0].password
    edited = Project.model_validate(store.project("site"))
    edited.name = "已修改"
    store.save_project(edited)
    assert store.project("site", True)["servers"][0]["password"] == project.servers[0].password
    locked = Store(store.root)
    with pytest.raises(ValueError):
        locked.unlock("incorrect-master-password")
    assert locked.vault is None


def test_standard_workbook_roundtrip(project):
    project.applications[0].additional_ports = [8081, 8082]
    output = export_workbook(project)
    imported, warnings = import_workbook(output, "site", "现场项目")
    assert not warnings
    assert imported.applications[0].additional_ports == [8081, 8082]
    assert imported.applications[0].directory == project.applications[0].directory
    assert imported.servers[0].password == ""


def test_legacy_merge_and_multiple_ports():
    from openpyxl import Workbook
    w = Workbook()
    s = w.active
    s.append(["服务器内网ip", "服务组", "组件/服务", "模块", "服务端口", "服务器用户名密码", "安装目录"])
    s.append(["192.0.2.1", "业务", "demo", "module1", "8012/18012", "用户名:deploy\n密码:secret", "/data/apps/demo"])
    s.append([None, None, None, "module2", None, None, None])
    for col in "ABCEFG":
        s.merge_cells(f"{col}2:{col}3")
    out = io.BytesIO()
    w.save(out)
    p, warnings = import_workbook(out.getvalue(), "site", "测试")
    assert len(p.servers) == len(p.applications) == 1
    assert p.servers[0].password == "secret"
    assert p.applications[0].modules == ["module1", "module2"]
    assert p.applications[0].additional_ports == [18012]
    assert "secret" not in str(warnings)


@pytest.mark.parametrize("name", ["../escape", "/absolute", "a/../../out", "C:/evil", "folder\\evil", "x\nname"])
def test_reject_archive_traversal(tmp_path, name):
    p = make_zip(tmp_path / "unsafe.zip", {name: "bad"})
    with pytest.raises(ValueError):
        worker.inspect_package(p)


def test_reject_symlinks_and_tar_hardlinks(tmp_path):
    p = tmp_path / "symlink.zip"
    with zipfile.ZipFile(p, "w") as z:
        info = zipfile.ZipInfo("link")
        info.external_attr = (0o120777 << 16)
        z.writestr(info, "../../etc/passwd")
    with pytest.raises(ValueError):
        worker.inspect_package(p)
    t = tmp_path / "hard.tar.gz"
    with tarfile.open(t, "w:gz") as z:
        info = tarfile.TarInfo("hard")
        info.type, info.linkname = tarfile.LNKTYPE, "outside"
        z.addfile(info)
    with pytest.raises(ValueError):
        worker.inspect_package(t)


def test_manifest_root_and_conservative_detection(tmp_path):
    p = make_zip(tmp_path / "package.zip", {"deploy.json": json.dumps({"mode": "full", "root": "release", "application": "demo"}), "release/lib/a.jar": "a", "release/config/a.yml": "keep"})
    plan = worker.inspect_package(p)
    assert plan["recommended_mode"] == "full"
    assert [x["path"] for x in plan["files"]] == ["lib/a.jar", "config/a.yml"]
    files, skipped = worker.extract_package(p, plan, tmp_path / "out", {"bin", "config"})
    assert files == ["lib/a.jar"] and skipped == ["config/a.yml"]
    unknown = make_zip(tmp_path / "patch.zip", {"templates/page.html": "new"})
    assert worker.inspect_package(unknown)["root"] == ""
    assert worker.inspect_package(unknown)["recommended_mode"] == "incremental"


def test_jar_remains_opaque(tmp_path):
    jar = make_zip(tmp_path / "app-v2.jar", {"META-INF/MANIFEST.MF": "Manifest-Version: 1.0"})
    p = worker.inspect_package(jar)
    files, _ = worker.extract_package(jar, p, tmp_path / "out", {"bin", "config"}, "app.jar")
    assert files == ["app.jar"]
    assert (tmp_path / "out/app.jar").read_bytes() == jar.read_bytes()


@pytest.fixture
def deployment(tmp_path):
    app = tmp_path / "apps/demo"
    backup = tmp_path / "backups"
    stage_root = tmp_path / "staging"
    stage = stage_root / "site/demo/job"
    for path in (app / "bin", app / "config", app / "logs", app / "lib", stage):
        path.mkdir(parents=True)
    (app / "bin/restart.sh").write_text("keep script")
    (app / "config/site.yml").write_text("keep config")
    (app / "logs/app.log").write_text("keep log")
    (app / "lib/a.jar").write_text("old")
    (app / "obsolete.txt").write_text("obsolete")
    package = make_zip(stage / "material.zip", {"lib/a.jar": "new", "new.txt": "new file", "config/site.yml": "do not overwrite", "bin/restart.sh": "do not overwrite"})
    spec = dict(action="deploy", app={"id": "demo", "name": "demo", "directory": str(app), "protected_dirs": ["bin", "config", "logs"], "log_path": str(app / "logs/app.log")}, project_id="site", host="192.0.2.1", backup_root=str(backup), staging_root=str(stage_root), staging=str(stage), job_id="test-job", mode="incremental", restart=False, filename=package.name, sha256=worker.digest(package))
    metadata = worker.inspect_package(package)
    spec["jar_resolution"] = worker.inspect_jar_locations({**spec, "files": [f["path"] for f in metadata["files"] if f["path"].split('/')[0] not in spec["app"]["protected_dirs"]], "jar_identities": metadata["jar_identities"]})
    return app, backup, stage, spec


@pytest.mark.parametrize("mode", ["incremental", "full"])
def test_deploy_backup_migration_and_preservation(deployment, mode):
    app, _, stage, spec = deployment
    spec["mode"] = mode
    result = worker.deploy(spec)
    assert (app / "lib/a.jar").read_text() == "new"
    assert (app / "config/site.yml").read_text() == "keep config"
    assert (app / "bin/restart.sh").read_text() == "keep script"
    assert (app / "logs/app.log").read_text() == "keep log"
    assert (app / "obsolete.txt").exists() == (mode == "incremental")
    backup = Path(result["backup"])
    assert (backup / "files/lib/a.jar").read_text() == "old"
    assert (backup / "files/obsolete.txt").exists() == (mode == "full")
    assert not (stage / "backup-pending").exists()
    manifest = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
    assert all(worker.digest(backup / "files" / x["path"]) == x["sha256"] for x in manifest["files"])


def test_backup_failure_blocks_target_changes(deployment, monkeypatch):
    app, _, _, spec = deployment
    original = worker.shutil.copy2
    def corrupt(source, target, *args, **kwargs):
        result = original(source, target, *args, **kwargs)
        Path(target).write_text("corrupted")
        return result
    monkeypatch.setattr(worker.shutil, "copy2", corrupt)
    with pytest.raises(ValueError, match="备份"):
        worker.deploy(spec)
    assert (app / "lib/a.jar").read_text() == "old"
    assert (app / "obsolete.txt").exists()


@pytest.mark.parametrize("mode", ["incremental", "full"])
def test_install_failure_restores_original_files(deployment, monkeypatch, mode):
    app, _, _, spec = deployment
    spec["mode"] = mode
    def failed_install(source, target, files):
        (target / "new.txt").write_text("partially installed")
        raise OSError("injected failure")
    monkeypatch.setattr(worker, "install_files", failed_install)
    with pytest.raises(OSError):
        worker.deploy(spec)
    assert (app / "lib/a.jar").read_text() == "old"
    assert (app / "obsolete.txt").read_text() == "obsolete"
    assert not (app / "new.txt").exists()
    assert (app / "config/site.yml").read_text() == "keep config"


def test_existing_remote_lock_blocks_deploy(deployment):
    app, _, _, spec = deployment
    lock = app.parent / ("." + app.name + ".field-deploy.lock")
    lock.write_text("someone else's lock")
    with pytest.raises(FileExistsError):
        worker.deploy(spec)
    assert lock.read_text() == "someone else's lock"
    assert (app / "lib/a.jar").read_text() == "old"


def test_local_application_exclusion_and_single_claim(store):
    e = Engine(store)
    first = e.create_job("logs", "site", "demo", restart=False)
    with pytest.raises(ValueError, match="运行"):
        e.create_job("logs", "site", "demo", restart=False)
    store.claim_job(first["id"])
    with pytest.raises(ValueError):
        store.claim_job(first["id"])


@pytest.mark.parametrize("newline", [True, False])
def test_large_log_exact_first_and_last_20000(tmp_path, newline):
    source = tmp_path / "app.log"
    lines = [f"line-{i:06d}:".encode() + b"x" * 120 + b"\n" for i in range(45000)]
    content = b"".join(lines)
    if not newline:
        content = content[:-1]
        lines[-1] = lines[-1][:-1]
    source.write_bytes(content)
    stage = tmp_path / "stage"
    stage.mkdir()
    result = worker.collect_log({"app": {"log_path": str(source)}, "staging": str(stage)})
    assert result["sampled"]
    head, tail = Path(result["remote_path"]).read_bytes().split(b"\n\n--- FIELD-DEPLOY: LAST 20000 LINES ---\n\n")
    assert head == b"".join(lines[:20000])
    assert tail == b"".join(lines[-20000:])


@pytest.mark.parametrize("length", [0, 5 * 1024**2])
def test_small_and_threshold_log_exact_download(tmp_path, length):
    source = tmp_path / "app.log"
    source.write_bytes(b"x" * length)
    result = worker.collect_log({"app": {"log_path": str(source)}, "staging": str(tmp_path)})
    assert not result["sampled"]
    assert Path(result["remote_path"]).read_bytes() == source.read_bytes()


def test_log_monitor_ignores_historical_success(tmp_path, monkeypatch):
    log = tmp_path / "app.log"
    log.write_text("启动成功\n", encoding="utf-8")
    cursor = worker.log_cursor(log)
    checks = []
    monkeypatch.setattr(worker, "matching_processes", lambda key: ["123"])
    monkeypatch.setattr(worker, "listening_pids", lambda port: {"123"})
    def poll(stage, check, timeout, desc):
        if stage == "log":
            assert not check()
            with log.open("a", encoding="utf-8") as out:
                out.write("start demo success\n")
            assert check()
        else:
            assert check()
        checks.append(stage)
    monkeypatch.setattr(worker, "poll", poll)
    worker.monitor({"name": "demo", "port": 8080, "log_path": str(log), "success_patterns": ["启动成功", "start {applicationName} success"]}, "192.0.2.10", cursor)
    assert checks == ["process", "log"]


def test_process_port_requires_same_pid(monkeypatch, tmp_path):
    monkeypatch.setattr(worker, "matching_processes", lambda k: ["123"])
    monkeypatch.setattr(worker, "listening_pids", lambda p: {"456"})
    def poll(stage, check, timeout, desc):
        assert stage == "process" and not check()
        raise TimeoutError("wrong process owns port")
    monkeypatch.setattr(worker, "poll", poll)
    with pytest.raises(TimeoutError):
        worker.monitor({"name": "demo", "port": 8080}, "192.0.2.10", {})


def test_api_auth_origin_validation_and_secret_redaction(tmp_path, project):
    app = create_app(tmp_path / "api", "test-session-token")
    client = TestClient(app)
    assert client.get('/api/state').status_code == 401
    headers = {"Authorization": "Bearer test-session-token"}
    assert client.get('/api/state', headers={**headers, "Origin": "https://evil.example"}).status_code == 403
    assert client.post('/api/unlock', headers=headers, json={"passphrase": "test-master-passphrase"}).status_code == 200
    saved = client.put('/api/projects/site', headers=headers, json=project.model_dump())
    assert saved.status_code == 200
    assert project.servers[0].password not in saved.text
    project.servers[0].password = "private-secret-do-not-output"
    data = project.model_dump()
    data["servers"][0]["port"] = "bad-port"
    response = client.put('/api/projects/site', headers=headers, json=data)
    assert response.status_code == 422
    assert project.servers[0].password not in response.text
    response = client.post('/api/deploy', headers=headers, json={"project_id": "site", "application_id": "demo", "artifact_id": "abc", "mode": "full", "confirmed": False})
    assert response.status_code == 400


def test_engine_failure_has_stage_and_collection_time(store):
    class BrokenSSH:
        def __init__(self, s):
            raise OSError("connection failure")
    e = Engine(store, BrokenSSH)
    j = e.create_job("logs", "site", "demo", restart=False)
    result = e.run(j["id"])
    assert result["status"] == "failed"
    assert result["stage"] == "connect"
    assert result["failed_at"] and result["events"][-1]["at"]
