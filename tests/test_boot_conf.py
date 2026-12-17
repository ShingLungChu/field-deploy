"""Exercise discovery, encrypted project updates and full release on synthetic files only."""
import json
from pathlib import Path
import zipfile

import pytest

from field_deploy import remote_agent as worker
from field_deploy.store import native_path

SETTINGS = dict(NACOS_SEVER_ADDR="192.0.2.15:8848", NACOS_NAMESPACE="sandbox-a",
                NACOS_CONFIG_GROUP="group-01", NACOS_USERNAME="fixture",
                NACOS_PASSWORD="private fixture #1", PLUMELOG_REDIS_HOST="192.0.2.16:6379",
                PLUMELOG_REDIS_AUTH="redis-secret=13", APP_WCT="TONGWEB",
                JVM_OPT="-server -Xms1g -Xmx1g -XX:MetaspaceSize=256m ")
LIVE = "# site\n" + "".join("export {}='{}'   # site comment\n".format(k, v) for k,v in SETTINGS.items()) + "LEGACY_SETTING=1\n"


def test_boot_discovery_reads_only_permitted_literals_and_masks_passwords(tmp_path):
    root = native_path(tmp_path) / "apps"
    home = root / "ptms-service" / "bin"
    home.mkdir(parents=True)
    (home/"restart.sh").write_text("exit 97")
    (home/"boot.conf").write_bytes(("\ufeff" + LIVE.replace("\n", "\r\n")).encode())
    spec = {"roots":[str(root)], "include_metadata":True}
    row = worker.discover_applications(spec)["instances"][0]
    assert row["boot_conf"]["JVM_OPT"] == SETTINGS["JVM_OPT"]
    assert row["boot_conf"]["NACOS_PASSWORD"] is None
    assert row["boot_conf"]["PLUMELOG_REDIS_AUTH"] is None
    assert "LEGACY_SETTING" not in str(row)
    assert worker.discover_applications(dict(spec, include_boot_values=True))["instances"][0]["boot_conf"] == SETTINGS
    assert "boot_conf" not in str(worker.discover_applications({"roots":[str(root)]}))


@pytest.fixture
def client_store(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from field_deploy.api import create_app
    from field_deploy.models import Project, Server
    from field_deploy.maintenance import Maintenance
    app = create_app(tmp_path / "api", "fixture")
    store = app.state.store
    store.unlock("fixture-master-key")
    store.save_project(Project(id="test", name="测试", servers=[Server(id="host", host="192.0.2.2", username="op",
              password="ssh-fixture-pass", host_key="SHA256:"+"a"*43)]))
    row = dict(directory="/data/ptms", restart=True, port=8080, boot_status="read", boot_conf=SETTINGS.copy())
    monkeypatch.setattr(Maintenance, "_read_host", lambda *a: dict(instances=[row.copy()]))
    with TestClient(app, headers={"Authorization":"Bearer fixture"}) as client:
        yield client, store, row


def load_preview(client):
    r = client.post("/api/projects/test/maintenance/preview", json={"operation":"discover","server_ids":["host"]})
    for key in ("NACOS_PASSWORD", "PLUMELOG_REDIS_AUTH"):
        assert SETTINGS[key] not in r.text
    return r.json()["results"][0]["rows"][0]


def confirm(client, row):
    return client.post("/api/projects/test/maintenance/apply", json={"operation":"discover","selections":[{"token":row["token"]}]})


def test_load_edit_and_sync_boot_conf(client_store):
    client, store, remote = client_store
    row = load_preview(client)
    assert row["boot_conf"]["NACOS_NAMESPACE"] == "sandbox-a" and row["boot_conf"]["NACOS_PASSWORD"] is None
    app_id = confirm(client, row).json()["added"][0]
    assert store.project("test", True)["applications"][0]["boot_conf"] == SETTINGS
    assert load_preview(client)["status"] == "exists"
    current = client.get("/api/state")
    app = current.json()["projects"][0]["applications"][0]
    with store.db() as db:
        raw = db.execute("SELECT data FROM projects WHERE id='test'").fetchone()[0]
    for key in ("NACOS_PASSWORD", "PLUMELOG_REDIS_AUTH"):
        assert app["boot_conf"][key] is None and SETTINGS[key] not in current.text and SETTINGS[key] not in raw
        assert json.loads(raw)["applications"][0]["boot_conf"][key].startswith("sm4:v1:")
    app["boot_conf"]["APP_WCT"] = "BES"
    url = "/api/projects/test/applications/"+app_id
    assert client.put(url,json=app).status_code == 200
    saved = store.project("test", True)["applications"][0]
    assert saved["boot_conf"] == dict(SETTINGS, APP_WCT="BES")
    diff = load_preview(client)
    assert diff["boot_changed"] == ["APP_WCT"] and diff["status"] == "sync"
    app["boot_conf"]["NACOS_PASSWORD"] = "new-test-secret"
    assert client.put(url,json=app).status_code == 200
    assert confirm(client, diff).status_code == 400
    fresh = load_preview(client)
    assert set(fresh["boot_changed"]) == {"APP_WCT","NACOS_PASSWORD"}
    assert confirm(client, fresh).status_code == 200
    assert store.project("test", True)["applications"][0]["boot_conf"] == SETTINGS


@pytest.fixture
def deployment(tmp_path):
    base = native_path(tmp_path)
    app, stage = base / "apps/ptms", base / "staging/job"
    stage.mkdir(parents=True)
    (app/"bin").mkdir(parents=True)
    (app/"config").mkdir()
    (app/"bin/boot.conf").write_bytes(LIVE.encode())
    (app/"bin/restart.sh").write_text("site restart")
    (app/"config/site").write_text("site")
    (app/"app.txt").write_text("old")
    package = stage / "material.zip"
    def prepare(template, mode="full", values=None):
        with zipfile.ZipFile(package, "w") as z:
            z.writestr("ptms/bin/restart.sh","product restart")
            z.writestr("ptms/config/site","product")
            z.writestr("ptms/app.txt","new")
            if template is not None:
                z.writestr("ptms/bin/boot.conf",template)
        return dict(action="deploy", mode=mode, restart=False, host="192.0.2.1", project_id="test",
                    app=dict(id="ptms", directory=str(app),boot_conf=values or {}),
                    job_id="abc", backup_root=str(base/"backup"), staging_root=str(stage.parent),
                    staging=str(stage), filename=package.name, sha256=worker.digest(package))
    return app, prepare


TEMPLATE = "# product v2\r\nNACOS_SEVER_ADDR=default:8848 # server\r\nAPP_WCT=TOMCAT\r\nJVM_OPT='-Xmx256m'\r\nNEW_FLAG=true\r\n"


def test_full_uses_product_base_and_restores_nine_fields_with_verified_backup(deployment, capsys):
    app, prepare = deployment
    spec = prepare(TEMPLATE, values={"APP_WCT":"BES"})
    result = worker.deploy(spec)
    final = (app/"bin/boot.conf").read_bytes().decode()
    assert "NEW_FLAG=true\r\n" in final and "LEGACY_SETTING" not in final
    assert "NACOS_SEVER_ADDR=192.0.2.15:8848 # server\r\n" in final
    assert "APP_WCT=BES\r\n" in final and "JVM_OPT='"+SETTINGS["JVM_OPT"]+"'\r\n" in final
    assert "NACOS_PASSWORD='private fixture #1'" in final and "PLUMELOG_REDIS_AUTH=" in final
    assert (app/"app.txt").read_text() == "new" and (app/"bin/restart.sh").read_text() == "site restart"
    assert (app/"config/site").read_text() == "site"
    backup = Path(result["backup"])
    assert (backup/"files/bin/boot.conf").read_bytes() == LIVE.encode()
    manifest = json.loads((backup/"manifest.json").read_bytes())
    assert any(r["path"]=="bin/boot.conf" and r["sha256"]==worker.digest(backup/"files/bin/boot.conf") for r in manifest["files"])
    assert "bin/boot.conf" not in result["ignored"]
    for key in ("NACOS_PASSWORD","PLUMELOG_REDIS_AUTH"):
        assert SETTINGS[key] not in json.dumps([manifest,result]) + capsys.readouterr().out


def test_incremental_leaves_boot_and_its_backup_scope_alone(deployment):
    app, prepare = deployment
    result = worker.deploy(prepare(TEMPLATE, "incremental", {"APP_WCT":"BES"}))
    assert not result["boot_conf_updated"]
    assert (app/"bin/boot.conf").read_bytes() == LIVE.encode()
    assert not (Path(result["backup"])/"files/bin/boot.conf").exists()


def test_missing_package_boot_falls_back_to_site_and_safely_quotes_values(deployment):
    app, prepare = deployment
    special = "one's $var # ; end"
    worker.deploy(prepare(None, values={"PLUMELOG_REDIS_AUTH": special, "NACOS_NAMESPACE":"sandbox-b"}))
    final = (app/"bin/boot.conf").read_text()
    assert "LEGACY_SETTING=1" in final and "export NACOS_NAMESPACE=sandbox-b   # site comment" in final
    row = worker.discover_applications({"roots":[str(app)], "include_metadata":True, "include_boot_values":True})["instances"][0]
    assert row["boot_conf"]["PLUMELOG_REDIS_AUTH"] == special


@pytest.mark.parametrize("contents", ["NACOS_PASSWORD=one\nNACOS_PASSWORD=two", "JVM_OPT='unfinished", "NACOS_USERNAME=$(whoami)", "X" * (256 * 1024 + 1)], ids=["duplicate","quotes","expression","oversized"])
def test_bad_boot_stops_before_cleanup(deployment, contents):
    app, prepare = deployment
    with pytest.raises(ValueError, match="boot.conf"):
        worker.deploy(prepare(contents))
    assert (app/"app.txt").read_text() == "old"
    assert (app/"bin/boot.conf").read_bytes() == LIVE.encode()


@pytest.mark.parametrize("has_original",[True, False])
def test_rollback_after_boot_replacement(deployment, monkeypatch, has_original):
    app, prepare = deployment
    boot = app/"bin/boot.conf"
    if not has_original:
        boot.unlink()
    write = worker.write_json
    def fail(path, payload):
        if payload.get("stage") == "installed":
            assert "NEW_FLAG" in boot.read_text()
            raise OSError("fixture journal unavailable")
        return write(path, payload)
    monkeypatch.setattr(worker,"write_json", fail)
    with pytest.raises(OSError, match="fixture journal"):
        worker.deploy(prepare(TEMPLATE, values=SETTINGS))
    assert (app/"app.txt").read_text()=="old"
    assert (boot.read_bytes() if boot.exists() else None) == (LIVE.encode() if has_original else None)
    assert not list(boot.parent.glob(".field-boot-*"))


def test_standalone_worker_full_tar_and_shell_expressions(tmp_path, deployment):
    import subprocess
    import sys
    import tarfile
    import io
    app,prepare=deployment
    spec=prepare(TEMPLATE,values=dict(SETTINGS, JVM_OPT="-Xmx2g -Dfixture=ok"))
    archive = Path(spec["staging"])/"product.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for filename, payload in [("ptms/bin/boot.conf", TEMPLATE.replace("SEVER","SERVER").encode()),
                                  ("ptms/bin/restart.sh",b"no"),("ptms/app.txt",b"next")]:
            entry=tarfile.TarInfo(filename)
            entry.size=len(payload)
            tar.addfile(entry,io.BytesIO(payload))
    spec.update(filename=archive.name, sha256=worker.digest(archive))
    result = subprocess.run([sys.executable,"-X","utf8",worker.__file__,"deploy"],input=json.dumps(spec).encode(),capture_output=True,timeout=20)
    assert result.returncode == 0 and not result.stderr
    assert b'"boot_conf_updated": true' in result.stdout
    assert SETTINGS["NACOS_PASSWORD"].encode() not in result.stdout
    content=(app/"bin/boot.conf").read_text()
    assert "NACOS_SERVER_ADDR=192.0.2.15:8848" in content and "JVM_OPT='-Xmx2g -Dfixture=ok'" in content


def test_boot_only_discovery_does_not_run_shell_or_return_invalid_values(tmp_path):
    root=native_path(tmp_path)/"apps"
    app=root/"example/bin"
    app.mkdir(parents=True)
    (app/"boot.conf").write_text("NACOS_PASSWORD=$(test-secret-unsafe)\n")
    row=worker.discover_applications({"roots":[str(root)],"include_metadata":True})["instances"][0]
    assert not row["restart"] and row["boot_status"]=="error"
    assert "test-secret-unsafe" not in json.dumps(row)


def test_concurrent_edit_during_install_is_preserved(deployment, monkeypatch):
    app,prepare=deployment
    install=worker.install_files
    def change(*args):
        install(*args)
        (app/"bin/boot.conf").write_bytes(b"APP_WCT=BES\n")
    monkeypatch.setattr(worker,"install_files",change)
    with pytest.raises(ValueError,match="变更"):
        worker.deploy(prepare(TEMPLATE))
    assert (app/"bin/boot.conf").read_bytes()==b"APP_WCT=BES\n"
    assert (app/"app.txt").read_text()=="old"


def test_boot_profile_and_offline_snapshot_keep_encrypted_fields(client_store, tmp_path):
    from field_deploy.engine import Engine
    from field_deploy.offline import OfflineRequest,export_bundle
    from field_deploy.store import Store
    client,store,_=client_store
    app_id=confirm(client,load_preview(client)).json()["added"][0]
    url="/api/projects/test/applications/"+app_id
    app=store.project("test")["applications"][0]
    copy={**app, "id":"profile", "log_path":"/data/ptms/logs/copy.log"}
    assert client.post(url+"/copy",json={"application":copy}).status_code==200
    app["boot_conf"]["NACOS_NAMESPACE"]="different"
    assert client.put(url,json=app).status_code==200
    for item in store.project("test",True)["applications"]:
        assert item["boot_conf"]==dict(SETTINGS,NACOS_NAMESPACE="different")
    package=tmp_path/"product.zip"
    with zipfile.ZipFile(package,"w") as z:
        z.writestr("bin/boot.conf",TEMPLATE)
        z.writestr("app.txt","new")
    artifact=Engine(store).ingest(package)
    request=OfflineRequest(project_id="test", commands=[dict(action="deploy",mode="full",application_id=app_id,artifact_id=artifact["id"])])
    result=export_bundle(store,request)
    root=Path(result["directory"])
    assert "bin/boot.conf" in (root/"commands.json").read_text(encoding="utf8")
    with zipfile.ZipFile(result["archive"]) as archive:
        for name in archive.namelist():
            if name.endswith((".sqlite3",".json",".sh")):
                raw=archive.read(name)
                assert SETTINGS["NACOS_PASSWORD"].encode() not in raw and SETTINGS["PLUMELOG_REDIS_AUTH"].encode() not in raw
    offline=Store(root/"data")
    offline.unlock("fixture-master-key")
    assert offline.project("test",True)["applications"][0]["boot_conf"]==dict(SETTINGS,NACOS_NAMESPACE="different")


def test_cli_sync_boot_only_by_opt_in(client_store, monkeypatch,capsys):
    from field_deploy import cli
    client, store, remote=client_store
    confirm(client,load_preview(client))
    remote["boot_conf"]["APP_WCT"]="BES"
    monkeypatch.setenv("FIELD_DEPLOY_PASSPHRASE","fixture-master-key")
    args=["--data-dir",str(store.root),"load-apps","test","host"]
    cli.main(args+["--apply"])
    assert store.project("test",True)["applications"][0]["boot_conf"]["APP_WCT"]=="TONGWEB"
    cli.main(args+["--sync-boot"])
    assert store.project("test",True)["applications"][0]["boot_conf"]["APP_WCT"]=="BES"
    output=capsys.readouterr().out
    assert SETTINGS["NACOS_PASSWORD"] not in output and SETTINGS["PLUMELOG_REDIS_AUTH"] not in output
