"""Real batch planning, worker inspection and deployment on mapped sandbox hosts."""
import copy
import json
import shutil
import zipfile
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest

from field_deploy.batch import BatchEngine
from field_deploy.models import Application, Nacos, Project, Server
from field_deploy.store import Store, native_path
from field_deploy import remote_agent as worker


def write_jar(path, module="common", version="1.0.0", content="old"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"META-INF/maven/example/{module}/pom.properties",
                         f"groupId=example\nartifactId={module}\nversion={version}\n")
        archive.writestr("application.class", content)


@pytest.fixture
def scenario(tmp_path):
    root = native_path(tmp_path)
    passwords = ["batch-first-password-only", "batch-second-password-only"]
    token = "batch-nacos-token-only"
    boot_secrets = ["batch-boot-password-only", "batch-redis-password-only"]
    hosts = {name: root / "hosts" / name for name in ("one", "two")}
    locations = {("one", "/data/apps/ptms-service"), ("two", "/data/gtcp-service")}
    for server, location in locations:
        app = hosts[server].joinpath(*PurePosixPath(location).parts[1:])
        for directory in ("target/lib", "bin", "config", "logs"):
            (app / directory).mkdir(parents=True)
        write_jar(app / "target/lib/common-1.0.0.jar")
        write_jar(app / "target/lib/other-4.0.0.jar", "other", "4.0.0", "unchanged")
        (app / "bin/restart.sh").write_text("# sandbox script never executed")
        (app / "config/application.yml").write_text("keep configuration")
        (app / "logs" / (app.name + ".log")).write_text("sandbox application log")
    store = Store(root / "client")
    store.unlock("sandbox-batch-master-password")
    store.save_project(Project(id="site", name="sandbox", backup_root="/backup/field", staging_root="/stage/field",
        servers=[Server(id=name, host="192.0.2." + str(index+10), username="deploy", password=passwords[index], host_key="SHA256:"+"a"*43) for index, name in enumerate(hosts)],
        applications=[Application(id="ptms", module_id="ptms-service", name="付款", server_id="one", directory="/data/apps/ptms-service",
            boot_conf={"NACOS_PASSWORD":boot_secrets[0], "PLUMELOG_REDIS_AUTH":boot_secrets[1]},
            nacos=Nacos(enabled=True, url="http://nacos.example.invalid:8848/nacos", service="ptms-service", access_token=token)),
            Application(id="other", module_id="other-service", name="其他应用", server_id="one", directory="/data/apps/other-service")]))
    transport_calls = []
    class Transport:
        def __init__(self, server): self.base = hosts[server.id]
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def local(self, value): return self.base.joinpath(*PurePosixPath(value).parts[1:])
        def mkdir(self, remote): self.local(remote).mkdir(parents=True, exist_ok=True)
        def upload(self, local, remote): shutil.copyfile(local, self.local(remote))
        def download(self, remote, local): shutil.copyfile(remote, local)
        def run_worker(self, path, action, request, callback):
            transport_calls.append(action)
            request = copy.deepcopy(request)
            if action == "discover":
                for key in ("roots", "known_directories", "excluded"):
                    request[key] = [str(self.local(value)) for value in request[key]]
                result = worker.discover_applications(request)
                for row in result["instances"]:
                    row["directory"] = "/" + Path(row["directory"]).relative_to(self.base).as_posix()
                return result
            for key in ("staging_root", "backup_root", "staging"):
                if key in request: request[key] = str(self.local(request[key]))
            request["app"]["directory"] = str(self.local(request["app"]["directory"]))
            if request["app"].get("log_path"):
                request["app"]["log_path"] = str(self.local(request["app"]["log_path"]))
            original_emit = worker.emit
            def emit(stage, message, **data):
                worker.CURRENT_STAGE = stage
                callback(dict(stage=stage, message=message, at=worker.timestamp(), **data))
            worker.emit = emit
            try:
                if action == "inspect": return worker.inspect_jar_locations(request)
                if action == "deploy": return worker.deploy(request)
                if action == "logs": return worker.collect_log(request)
                raise AssertionError("unexpected sandbox action: " + action)
            finally:
                worker.emit = original_emit
    batch = BatchEngine(store, Transport)
    material = root / "customer-patch.jar"
    write_jar(material, version="1.1.0", content="new common library")
    artifact = batch.engine.ingest(material)
    targets = [dict(server_id="one", roots=["/data/apps/ptms-service"]), dict(server_id="two", roots=["/data"])]
    return SimpleNamespace(root=root, hosts=hosts, store=store, batch=batch, artifact=artifact, targets=targets,
        material=material, secrets=[*passwords, token, *boot_secrets], calls=transport_calls)


def plan_for(scenario):
    plan = scenario.batch.preview("site", scenario.artifact["id"], scenario.targets, restart=False)
    assert plan["status"] == "ready", plan
    assert len(plan["instances"]) == 2
    return plan


def test_batch_plan_to_real_worker_backups_and_nested_replacement(scenario):
    before = scenario.store.project("site", True)
    with scenario.store.db() as db:
        raw_before = db.execute("SELECT data FROM projects WHERE id='site'").fetchone()[0]
    plan = plan_for(scenario)
    assert {row["directory"] for row in plan["instances"]} == {"/data/apps/ptms-service", "/data/gtcp-service"}
    assert all(row["matched_sources"] == ["customer-patch.jar"] for row in plan["instances"])
    assert {row["source_application_id"] for row in plan["instances"]} == {"ptms", ""}
    jobs = scenario.batch.create_jobs(plan["id"], [row["id"] for row in plan["instances"]], execution="ssh")
    for job in jobs:
        result = scenario.batch.engine.run(job["id"])
        assert result["status"] == "succeeded", result.get("error")
        row = next(row for row in plan["instances"] if row["application_id"] == job["application_id"])
        app = scenario.hosts[row["server_id"]].joinpath(*PurePosixPath(row["directory"]).parts[1:])
        assert (app / "target/lib/common-1.1.0.jar").read_bytes() == scenario.material.read_bytes()
        assert not (app / "target/lib/common-1.0.0.jar").exists()
        assert not (app / "customer-patch.jar").exists()
        assert worker.jar_identity(app / "target/lib/other-4.0.0.jar")["version"] == "4.0.0"
        backup = Path(result["result"]["backup"])
        assert worker.jar_identity(backup / "files/target/lib/common-1.0.0.jar")["version"] == "1.0.0"
        assert (app / "config/application.yml").read_text() == "keep configuration"
    assert scenario.calls.count("discover") == scenario.calls.count("inspect") == scenario.calls.count("deploy") == 2
    assert scenario.store.project("site", True) == before
    with scenario.store.db() as db:
        assert db.execute("SELECT data FROM projects WHERE id='site'").fetchone()[0] == raw_before
        public_records = "\n".join(row[0] for table in ("scan_targets", "batch_plans", "deployment_plans") for row in db.execute("SELECT data FROM " + table))
    assert all(secret not in public_records for secret in scenario.secrets)


def test_full_engine_restores_saved_boot_parameters_before_completion(scenario):
    app = scenario.hosts["one"] / "data/apps/ptms-service"
    (app / "bin/boot.conf").write_text("NACOS_NAMESPACE=old-site\nNACOS_PASSWORD=old-value\n")
    archive = scenario.root / "release.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("bin/boot.conf","NEW_PRODUCT_OPTION=yes\nNACOS_PASSWORD=placeholder\n")
        bundle.writestr("bin/restart.sh","new script")
        bundle.writestr("lib/program.txt","fixture")
    engine = scenario.batch.engine
    artifact = engine.ingest(archive)
    policies = dict(business_policy="replace", bin_policy="merge")
    plan = engine.preview("site","ptms",artifact["id"],"full",**policies)
    assert "bin/boot.conf" not in plan["ignored"] and "bin/restart.sh" in plan["files"]
    job = engine.create_job("deploy","site","ptms",artifact["id"],"full",restart=False, plan_id=plan["plan_id"], **policies)
    result = engine.run(job["id"])
    assert result["status"] == "succeeded" and result["result"]["boot_conf_updated"]
    assert any(event["stage"]=="boot_conf" for event in result["events"])
    assert all(secret not in json.dumps([job,plan,result]) for secret in scenario.secrets)
    assert (app / "bin/restart.sh").read_text() == "new script"
    updated = (app / "bin/boot.conf").read_text()
    assert "NACOS_NAMESPACE=old-site" in updated and "NEW_PRODUCT_OPTION=yes" in updated
    assert "NACOS_PASSWORD=batch-boot-password-only" in updated
    assert "PLUMELOG_REDIS_AUTH=batch-redis-password-only" in updated


def test_synthetic_active_job_allows_other_application_but_protects_dependencies(scenario):
    plan = plan_for(scenario)
    instance = next(row for row in plan["instances"] if row["source_application_id"] == "ptms")
    jobs = scenario.batch.create_jobs(plan["id"], [instance["id"]])
    assert jobs[0]["scan_target"] == dict(server_id="one", source_application_id="ptms")
    data = scenario.store.project("site")
    other = next(app for app in data["applications"] if app["id"] == "other")
    other["timeout_seconds"] = 240
    scenario.store.save_project(Project.model_validate(data))
    assert next(app for app in scenario.store.project("site")["applications"] if app["id"] == "other")["timeout_seconds"] == 240
    for change in ("source", "server", "backup", "staging", "token"):
        data = scenario.store.project("site")
        if change == "source": next(app for app in data["applications"] if app["id"] == "ptms")["version"] = "changed"
        if change == "token": next(app for app in data["applications"] if app["id"] == "ptms")["nacos"]["access_token"] = "changed-token"
        if change == "server": data["servers"][0]["username"] = "other-user"
        if change == "backup": data["backup_root"] = "/backup/elsewhere"
        if change == "staging": data["staging_root"] = "/stage/elsewhere"
        with pytest.raises(ValueError, match="运行或待处理任务"):
            scenario.store.save_project(Project.model_validate(data))
    # Editing another server is independent of the queued source application's scope.
    data = scenario.store.project("site")
    data["servers"][1]["username"] = "independent-user"
    scenario.store.save_project(Project.model_validate(data))


def test_batch_job_creation_failure_leaves_no_partial_queued_reservations(scenario):
    plan = plan_for(scenario)
    selected = [row["id"] for row in plan["instances"]]
    reserved = scenario.batch.create_jobs(plan["id"], [selected[1]])
    before = {job["id"] for job in scenario.store.jobs()}
    with pytest.raises(ValueError, match="已有运行或待处理任务"):
        scenario.batch.create_jobs(plan["id"], selected)
    assert {job["id"] for job in scenario.store.jobs()} == before == {reserved[0]["id"]}
    # The rolled-back first target can immediately obtain a fresh reservation.
    first = scenario.batch.create_jobs(plan["id"], [selected[0]])
    assert len(first) == 1


def test_batch_execution_rechecks_old_content_before_any_replacement(scenario):
    plan = plan_for(scenario)
    instance = plan["instances"][0]
    job = scenario.batch.create_jobs(plan["id"], [instance["id"]])[0]
    app = scenario.hosts[instance["server_id"]].joinpath(*PurePosixPath(instance["directory"]).parts[1:])
    write_jar(app / "target/lib/common-1.0.0.jar", content="external change after preview")
    changed = (app / "target/lib/common-1.0.0.jar").read_bytes()
    result = scenario.batch.engine.run(job["id"])
    assert result["status"] == "failed"
    assert (app / "target/lib/common-1.0.0.jar").read_bytes() == changed
    assert not (app / "target/lib/common-1.1.0.jar").exists()
    assert not (scenario.hosts[instance["server_id"]] / "backup/field").exists()


def test_real_worker_failure_cancels_unstarted_batch_instances(scenario):
    from field_deploy.api import run_batch_jobs
    plan = plan_for(scenario)
    jobs = scenario.batch.create_jobs(plan["id"], [row["id"] for row in plan["instances"]])
    first, second = plan["instances"]
    app = scenario.hosts[first["server_id"]].joinpath(*PurePosixPath(first["directory"]).parts[1:])
    write_jar(app / "target/lib/common-1.0.0.jar", content="external change before batch run")
    run_batch_jobs(scenario.store, scenario.batch.engine, jobs)
    assert scenario.store.job(jobs[0]["id"])["status"] == "failed"
    assert scenario.store.job(jobs[1]["id"])["status"] == "cancelled"
    other = scenario.hosts[second["server_id"]].joinpath(*PurePosixPath(second["directory"]).parts[1:])
    assert worker.jar_identity(other / "target/lib/common-1.0.0.jar")["version"] == "1.0.0"
    assert not (other / "target/lib/common-1.1.0.jar").exists()
    with scenario.store.db() as db:
        assert db.execute("SELECT count(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0] == 0


def business_fixture(scenario):
    engine = scenario.batch.engine
    project = Project.model_validate(scenario.store.project("site"))
    project.business_extra_prefixes=["custom-","AIMS-","Custom-"]
    scenario.store.save_project(project)
    assert project.business_extra_prefixes==["custom-"]
    app = scenario.hosts["one"] / "data/apps/ptms-service"
    write_jar(app/"target/lib/custom-one-1.1.jar","custom-one","1.1")
    write_jar(app/"target/lib/aims-source-1.2.jar","aims-source","1.2")
    (app/"bin/boot.conf").write_text("APP_WCT=BES\n")
    archive=scenario.root/"release.zip"
    with zipfile.ZipFile(archive,"w") as z:
        z.writestr("target/lib/aims-source-3.0.jar","new application")
        z.writestr("target/lib/custom-one-4.0.jar","new module")
        z.writestr("target/lib/common-3.0.jar","new library")
        z.writestr("bin/boot.conf","APP_WCT=TOMCAT\nEXTRA=yes\n")
        z.writestr("bin/restart.sh","new script")
    return engine,app,engine.ingest(archive)["id"]


@pytest.mark.parametrize("policy", ["keep","replace"])
def test_version_records_and_confirmed_release(scenario,policy):
    from field_deploy.business import versions
    engine,app,artifact=business_fixture(scenario)
    first=engine.scan_business("site","ptms")
    assert {r["version"] for r in first["rows"]}=={"1.1","1.2"}
    assert not versions(scenario.store,"site","other")["snapshots"]
    with pytest.raises(ValueError):
        versions(scenario.store,"site","other",first["current"]["id"])
    options=dict(business_policy=policy, bin_policy="merge")
    plan=engine.preview("site","ptms",artifact,"full",**options)
    assert len(plan["business_before"])==2 and len(plan["business_incoming"])==2
    with pytest.raises(ValueError,match="计划"):
        engine.create_job("deploy","site","ptms",artifact,"full",restart=False,plan_id=plan["plan_id"],business_policy=policy,bin_policy="keep")
    job=engine.create_job("deploy","site","ptms",artifact,"full",restart=False,plan_id=plan["plan_id"],**options)
    result=engine.run(job["id"])
    assert result["status"]=="succeeded",result.get("error")
    assert all("inventory" not in event for event in result["events"])
    latest=versions(scenario.store,"site","ptms")
    assert [row["source"] for row in latest["snapshots"]]==["部署后","部署前","部署探测","单独探测"]
    assert latest["current"]["job_id"]==job["id"]
    assert {r["version"] for r in latest["rows"]}==({"1.1","1.2"} if policy=="keep" else {"3.0","4.0"})
    assert versions(scenario.store,"site","ptms",first["current"]["id"])["rows"]==first["rows"]
    assert all(secret not in json.dumps([first,plan,result,latest]) for secret in scenario.secrets)
    assert not (app/"target/lib/other-4.0.0.jar").exists()


def test_release_receipt_invalidated_by_project_prefix_change(scenario):
    engine,app,artifact=business_fixture(scenario)
    plan=engine.preview("site","ptms",artifact,"full")
    project=Project.model_validate(scenario.store.project("site"))
    project.business_extra_prefixes=["bank-"]
    scenario.store.save_project(project)
    from field_deploy.business import versions
    old=versions(scenario.store,"site","ptms")
    assert not old["current"]["same_rules"] and "custom-" in old["captured_prefixes"]
    with pytest.raises(ValueError,match="计划"):
        engine.create_job("deploy","site","ptms",artifact,"full",plan_id=plan["plan_id"])
    assert (app/"target/lib/other-4.0.0.jar").exists()


@pytest.mark.parametrize("execution",["local","ssh"])
def test_full_offline_execution_and_cli_export(scenario,monkeypatch,execution,capsys):
    import sys
    from openpyxl import load_workbook
    from field_deploy import offline, cli
    from field_deploy.business import versions
    from field_deploy.engine import Engine
    engine,app,artifact=business_fixture(scenario)
    engine.scan_business("site","ptms")
    request=offline.OfflineRequest(project_id="site",commands=[dict(application_id="ptms",action="deploy",
        artifact_id=artifact,mode="full",business_policy="keep",bin_policy="merge",restart=False)])
    monkeypatch.setattr(offline,"copy_runtime",lambda path: path.mkdir())
    bundle=offline.export_bundle(scenario.store,request)
    assert set(bundle["scripts"])=={"run-one-local.sh","run-one-ssh.sh"}
    folder=Path(bundle["directory"])
    commands=folder/"commands.json"
    assert all(secret not in commands.read_text(encoding="utf-8") for secret in scenario.secrets)
    local=Store(folder/"data")
    local.unlock("sandbox-batch-master-password")
    assert versions(local,"site","ptms")["current"]["count"]==2
    with monkeypatch.context() as patch:
        if execution=="local":
            patch.setattr(sys,"platform","linux")
            patch.setattr("field_deploy.engine.LocalTransport",engine.ssh_factory)
        results=offline.run_bundle(local,commands,"one",execution,True,engine_factory=lambda db:Engine(db,engine.ssh_factory))
    assert results[0]["status"]=="succeeded" and results[0]["bin_policy"]=="merge"
    assert (app/"bin/restart.sh").read_text()=="new script"
    assert (app/"target/lib/custom-one-1.1.jar").exists() and not (app/"target/lib/custom-one-4.0.jar").exists()
    assert not (app/"target/lib/other-4.0.0.jar").exists() and (app/"target/lib/common-3.0.jar").exists()
    assert versions(scenario.store,"site","ptms")["current"]["source"]=="单独探测"
    monkeypatch.setenv("FIELD_DEPLOY_PASSPHRASE","sandbox-batch-master-password")
    output=folder/"versions.xlsx"
    capsys.readouterr()
    cli.main(["--data-dir",str(local.root),"business-versions","site","ptms","--output",str(output)])
    data=json.loads(capsys.readouterr().out)
    assert data["current"]["source"]=="部署后"
    wb=load_workbook(output,read_only=True)
    assert wb.active.max_row==3 and wb.active["O2"].value==results[0]["id"]
    assert wb.active["J2"].value=="1.2" and len(wb.active["N2"].value)==64
    assert all(secret not in str(list(wb.active.values)) for secret in scenario.secrets)
    wb.close()
