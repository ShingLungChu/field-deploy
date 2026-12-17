"""Retry the actual worker against isolated mapped hosts. No server connections."""
import json
import zipfile
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

from field_deploy import remote_agent as worker
from field_deploy.api import create_app
from field_deploy.models import Project
from field_deploy.retry import RetryRequest, retry_options
from test_batch_engine import scenario, plan_for, write_jar


@pytest.fixture
def site(scenario, monkeypatch):
    s = scenario
    s.engine = s.batch.engine
    s.app = s.hosts["one"] / "data/apps/ptms-service"
    s.uploads = []
    s.starts = []
    transport = s.engine.ssh_factory
    upload = transport.upload
    run = transport.run_worker

    def tracked(self, local, remote):
        if Path(local).name != "remote_agent.py":
            s.uploads.append(remote)
        return upload(self, local, remote)

    def execute(self, path, action, spec, callback):
        if action == "restart":
            s.starts.append(spec["app"]["timeout_seconds"])
            return dict(restarted=True)
        return run(self, path, action, spec, callback)

    monkeypatch.setattr(transport, "upload", tracked)
    monkeypatch.setattr(transport, "run_worker", execute)
    return s


def deploy(site, restart=False, mode="incremental", business="keep", binary="keep"):
    plan = site.engine.preview("site","ptms",site.artifact["id"],mode,business_policy=business,bin_policy=binary)
    job = site.engine.create_job("deploy","site","ptms",site.artifact["id"],mode,restart,
                                 plan_id=plan.get("plan_id",""),business_policy=business,bin_policy=binary)
    return site.engine.run(job["id"])


def retry(site, job, stage, restart=False):
    request = RetryRequest(stage=stage, confirmed=True, restart=None if stage=="restart" else restart)
    child = site.engine.retry_job(job["id"], request)
    assert child["id"] != job["id"] and child["retry_of"] == job["id"]
    result = site.engine.run(child["id"])
    assert len(site.uploads)==1
    assert "upload" not in [e["stage"] for e in result["events"]]
    assert site.store.job(job["id"])==job
    return result


def ok(result):
    assert result["status"]=="succeeded",result.get("error")
    return result


def test_verified_upload_can_retry_after_backup_failure_without_local_archive(site,monkeypatch):
    with monkeypatch.context() as patch:
        def fail(*args):
            worker.emit("backup","备份中")
            raise OSError("空间不足")
        patch.setattr(worker,"backup_files",fail)
        job=deploy(site)
    assert job["status"]=="failed" and retry_options(job)["stages"]==["backup"]
    Path(site.store.artifact(job["artifact_id"])["path"]).unlink()
    child=ok(retry(site,job,"backup"))
    assert child["remote_staging"]!=job["remote_staging"]
    assert not (site.hosts["one"]/child["remote_staging"].lstrip("/")/child["artifact_filename"]).exists()
    assert (site.app/"target/lib/common-1.1.0.jar").read_bytes()==site.material.read_bytes()
    assert Path(child["result"]["backup"],"files/target/lib/common-1.0.0.jar").exists()


def test_rollback_then_reuse_original_backup_and_recheck_every_file(site,monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(worker,"install_files",lambda *args: (_ for _ in ()).throw(OSError("模拟替换失败")))
        job=deploy(site)
    assert job["status"]=="failed" and retry_options(job)["recommended"]=="replace"
    assert (site.app/"target/lib/common-1.0.0.jar").exists()
    original=Path(job["verified_backup"]["path"])
    saved=(original/"manifest.json").read_bytes()
    child=ok(retry(site,job,"replace"))
    assert child["result"]["backup"]==str(original)
    assert not any(e["stage"]=="backup" for e in child["events"])
    assert (original/"manifest.json").read_bytes()==saved
    assert (site.app/"target/lib/common-1.1.0.jar").read_bytes()==site.material.read_bytes()


def test_restart_after_timeout_uses_new_monitor_settings_even_if_archive_deleted(site,monkeypatch):
    def timeout(*args):
        worker.emit("process","模拟等待超时")
        raise TimeoutError("等待超时")
    monkeypatch.setattr(worker,"restart_and_monitor",timeout)
    job=deploy(site,True)
    assert job["status"]=="failed" and retry_options(job)["recommended"]=="restart"
    (site.hosts["one"]/site.uploads[0].lstrip("/")).unlink()
    Path(site.store.artifact(job["artifact_id"])["path"]).unlink()
    p=Project.model_validate(site.store.project("site"))
    p.applications[0].timeout_seconds=360
    site.store.save_project(p)
    child=ok(retry(site,job,"restart"))
    assert child["action"]=="restart" and site.starts==[360]
    assert child["application_id"]=="ptms" and child["artifact_id"]==""
    ok(retry(site,child,"restart"))
    assert site.starts==[360,360]


def test_repeat_installed_chain_uses_initial_archive_and_preserves_first_backup(site):
    job=ok(deploy(site))
    first=Path(job["result"]["backup"])
    manifest=(first/"manifest.json").read_bytes()
    assert retry_options(job)["stages"]==["backup","replace","restart"]
    second=ok(retry(site,job,"replace"))
    assert second["result"]["backup"]==str(first)
    third=ok(retry(site,second,"backup"))
    assert third["upload_job_id"]==job["id"] and third["result"]["backup"]!=str(first)
    assert Path(third["result"]["backup"],"files/target/lib/common-1.1.0.jar").is_file()
    assert (first/"manifest.json").read_bytes()==manifest
    with pytest.raises(ValueError,match="更新的替换任务"):
        retry(site,job,"restart")


@pytest.mark.parametrize("damage",["archive","missing","backup","manifest","installed","old"])
def test_retry_refuses_stale_inputs_before_mutating_target(site,damage):
    job=ok(deploy(site))
    original=Path(job["result"]["backup"])
    archive=site.hosts["one"]/site.uploads[0].lstrip("/")
    live=site.app/"target/lib/common-1.1.0.jar"
    if damage=="archive": archive.write_bytes(b"x")
    if damage=="missing": archive.unlink()
    if damage=="backup": (original/"files/target/lib/common-1.0.0.jar").write_bytes(b"x")
    if damage=="manifest": (original/"manifest.json").write_bytes(b"{}")
    if damage=="installed": live.write_bytes(b"new release")
    if damage=="old": (live.parent/"common-1.0.0.jar").write_bytes(b"old")
    before=live.read_bytes()
    child=retry(site,job,"replace")
    assert child["status"]=="failed", child
    assert child["diagnostic"]["original_error"] and live.read_bytes()==before
    assert child["diagnostic"]["retry_of"]==job["id"]
    assert not any(e["stage"] in {"clean","install","restart"} for e in child["events"])
    assert not list(site.app.parent.glob("*.lock"))


@pytest.mark.parametrize("policy",["keep","replace"])
def test_full_release_retry_keeps_bin_merge_config_and_business_policy(site,policy):
    write_jar(site.app/"target/lib/aims-core-1.0.jar","aims-core","1.0")
    (site.app/"bin/boot.conf").write_text("APP_WCT=BES\n")
    archive=site.root/"product.zip"
    with zipfile.ZipFile(archive,"w") as z:
        z.writestr("target/lib/aims-core-2.0.jar",b"new business")
        z.writestr("target/lib/dependency-1.0.jar",b"new dependency")
        z.writestr("bin/boot.conf","PRODUCT=yes\nAPP_WCT=TOMCAT\n")
        z.writestr("bin/restart.sh","new bin")
        z.writestr("config/application.yml","never use")
    site.artifact=site.engine.ingest(archive)
    job=ok(deploy(site,mode="full",business=policy,binary="merge"))
    child=ok(retry(site,job,"replace"))
    ok(retry(site,child,"backup"))
    assert (site.app/"target/lib/aims-core-1.0.jar").exists()==(policy=="keep")
    assert (site.app/"target/lib/aims-core-2.0.jar").exists()==(policy=="replace")
    assert (site.app/"config/application.yml").read_text()=="keep configuration"
    assert "APP_WCT=BES" in (site.app/"bin/boot.conf").read_text()
    for secret in site.secrets:
        assert secret not in json.dumps(site.store.jobs())


def test_batch_only_retries_selected_instance(site):
    plan=plan_for(site)
    job=site.batch.create_jobs(plan["id"],[plan["instances"][0]["id"]])[0]
    child=ok(retry(site,ok(site.engine.run(job["id"])),"replace"))
    assert child["application_id"]==job["application_id"] and child["target"]==job["target"]


def test_retry_requires_confirmation_and_unchanged_target_and_no_concurrent_job(site):
    job=ok(deploy(site))
    with pytest.raises(ValueError,match="确认"):
        site.engine.retry_job(job["id"],RetryRequest(stage="backup"))
    with pytest.raises(ValueError,match="不能同时"):
        site.engine.retry_job(job["id"],RetryRequest(stage="restart",restart=False,confirmed=True))
    p=Project.model_validate(site.store.project("site"))
    p.applications[0].directory="/data/apps/new"
    site.store.save_project(p)
    with pytest.raises(ValueError,match="部署目录"):
        retry(site,job,"restart")
    p.applications[0].directory="/data/apps/ptms-service"
    site.store.save_project(p)
    child=site.engine.retry_job(job["id"],RetryRequest(stage="backup",confirmed=True))
    with pytest.raises(ValueError,match="待处理任务"):
        retry(site,job,"restart")
    with pytest.raises(ValueError,match="不允许"):
        retry(site,child,"backup")


def test_legacy_milestones_and_unknown_rollback():
    job=dict(id="old",action="deploy",status="failed",remote_staging="/tmp/tasks/old",
             artifact_id="art",events=[dict(stage="upload")])
    assert not retry_options(job)["stages"]
    job["events"].extend([dict(stage="extract"),dict(stage="backup_verified",backup="/backup/site"),dict(stage="install")])
    assert not retry_options(job)["stages"]
    job["events"].append(dict(stage="restart"))
    assert retry_options(job)["recommended"]=="restart"
    job["events"].pop()
    job["events"].append(dict(stage="rollback",failed=True))
    assert not retry_options(job)["stages"]


def test_api_rejects_injected_paths_and_retries_only_confirmed_job(site):
    import time
    job=ok(deploy(site))
    app=create_app(site.store.root,"fixture")
    app.state.store.unlock("sandbox-batch-master-password")
    app.state.engine.ssh_factory=site.engine.ssh_factory
    path="/api/jobs/"+job["id"]
    with TestClient(app) as client:
        assert client.post(path+"/retry",json={"stage":"restart","confirmed":True}).status_code==401
        client.headers["Authorization"]="Bearer fixture"
        assert client.get(path).json()["retry_options"]["recommended"]=="restart"
        for request in [dict(stage="replace"),dict(stage="replace",path="/evil",confirmed=True),
                        dict(stage="restart",confirmed="false"),dict(stage="unknown",confirmed=True)]:
            assert client.post(path+"/retry",json=request).status_code==(400 if len(request)==1 else 422)
        child=client.post(path+"/retry",json=dict(stage="replace",confirmed=True)).json()
        for _ in range(150):
            current=client.get("/api/jobs/"+child["id"]).json()
            if current["status"] not in ("queued","running"): break
            time.sleep(.02)
        assert ok(current)["retry_of"]==job["id"]
        assert len(site.uploads)==1


def test_previous_release_job_can_retry_by_cli(site,monkeypatch,capsys):
    from field_deploy import cli
    job=ok(deploy(site))
    for key in ("server_pin","verified_backup","artifact_filename","artifact_sha256","upload_completed"):
        job.pop(key,None)
    job["events"]=[e for e in job["events"] if e["stage"]!="installed"]
    for e in job["events"]:
        e.pop("manifest_sha256",None)
    site.store.save_job(job)
    monkeypatch.setattr(cli,"Engine",lambda store:site.engine)
    monkeypatch.setenv("FIELD_DEPLOY_PASSPHRASE","sandbox-batch-master-password")
    args=["--data-dir",str(site.store.root),"retry",job["id"],"--stage","replace","--no-restart"]
    with pytest.raises(SystemExit):
        cli.main(args)
    assert len(site.store.jobs())==1
    cli.main(args+["--yes"])
    child=site.store.jobs()[0]
    assert ok(child)["retry_of"]==job["id"]
    assert len(site.uploads)==1 and len(site.starts)==0
    assert job["id"] in capsys.readouterr().out


def test_full_rollback_reuse_checks_business_and_boot_backup(site, monkeypatch):
    archive=site.root/"release.zip"
    (site.app/"bin/boot.conf").write_text("APP_WCT=BES\n")
    with zipfile.ZipFile(archive,"w") as z:
        z.writestr("target/lib/dependency-1.0.jar",b"new dependency")
        z.writestr("bin/boot.conf","PRODUCT=yes\nAPP_WCT=TOMCAT\n")
    site.artifact=site.engine.ingest(archive)
    with monkeypatch.context() as patch:
        patch.setattr(worker,"install_files",lambda *args: (_ for _ in ()).throw(OSError("模拟替换失败")))
        job=deploy(site,mode="full",binary="merge")
    assert retry_options(job)["recommended"]=="replace"
    original=Path(job["verified_backup"]["path"])
    saved=(original/"business-versions.json").read_bytes()
    child=ok(retry(site,job,"replace"))
    assert Path(child["result"]["backup"])==original
    assert (original/"business-versions.json").read_bytes()==saved
    assert "APP_WCT=BES" in (site.app/"bin/boot.conf").read_text()


def test_local_retry_stays_local_and_reuses_upload(site,monkeypatch):
    import sys
    monkeypatch.setattr(sys,"platform","linux")
    monkeypatch.setattr("field_deploy.engine.LocalTransport",site.engine.ssh_factory)
    site.engine.ssh_factory=lambda *_:pytest.fail("local retry cannot connect to SSH")
    plan=site.engine.preview("site","ptms",site.artifact["id"],"incremental",execution="local")
    job=site.engine.create_job("deploy","site","ptms",site.artifact["id"],execution="local",restart=False,plan_id=plan["plan_id"])
    assert ok(retry(site,ok(site.engine.run(job["id"])),"backup"))["execution"]=="local"
