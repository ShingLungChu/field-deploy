"""Exercise real backups under temporary roots, never on live machines."""
import json
import shutil
import zipfile
from datetime import datetime
from pathlib import Path

import pytest

from field_deploy import offline, remote_agent as worker
from field_deploy.engine import Engine
from field_deploy.models import Project
from field_deploy.store import Store
from test_batch_engine import scenario, plan_for
from test_retry import site, deploy, retry, ok


def verify(job, root, name, batch=""):
    backup = Path(job["result"]["backup"])
    assert backup.parent == root
    manifest = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
    stamp = manifest["backup_time"]
    assert datetime.strptime(stamp, "%Y%m%d%H%M%S").strftime("%Y%m%d%H%M%S") == stamp
    assert backup.name == f"{job['server_id']}-{name}-{stamp}-{batch or job['id']}"
    assert manifest["backup_id"] == (batch or job["id"])
    assert manifest["batch_id"] == batch == job["verified_backup"]["batch_id"]
    assert manifest["job_id"] == job["id"] and manifest["project"] == "site"
    assert manifest["server_id"] == job["server_id"] and manifest["application_name"] == name
    assert manifest["application"] == job["application_id"] and manifest["mode"] == job["mode"]
    return backup


@pytest.fixture
def fixed_clock(monkeypatch):
    class TargetTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 14, 17, 3, 5) if tz is None else datetime.now(tz)
    monkeypatch.setattr(worker, "datetime", TargetTime)


@pytest.mark.parametrize("mode", ["incremental", "full"])
def test_single_backup_keeps_paths_and_local_time(site, mode, fixed_clock):
    if mode == "full":
        package = site.root / "new.zip"
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr("target/lib/dependency-1.0.jar", b"replacement")
        site.artifact = site.engine.ingest(package)
    plan = site.engine.plan("site", "ptms", site.artifact["id"], mode)
    assert plan["backup"] == "/backup/field/one-付款-<YYYYMMDDHHmiss>-<任务ID>"
    old = (site.app / "target/lib/common-1.0.0.jar").read_bytes()
    job = ok(deploy(site, mode=mode))
    backup = verify(job, site.hosts["one"] / "backup/field", "付款")
    assert "-20261214170305-" in backup.name
    assert (backup / "files/target/lib/common-1.0.0.jar").read_bytes() == old
    assert (backup / "files/target/lib/other-4.0.0.jar").exists() == (mode == "full")
    assert not (backup / "files/config").exists()


def test_each_machine_and_instance_uses_common_batch(site):
    plan = plan_for(site)
    assert plan["id"] == plan["batch_id"]
    jobs = site.batch.create_jobs(plan["id"])
    for job in jobs:
        server = job["server_id"]
        name = {"one": "付款", "two": "gtcp-service"}[server]
        row = next(r for r in plan["instances"] if r["server_id"] == server)
        assert row["backup"] == f"/backup/field/{server}-{name}-<YYYYMMDDHHmiss>-{plan['id']}"
        backup = verify(ok(site.engine.run(job["id"])), site.hosts[server] / "backup/field", name, plan["id"])
        assert (backup / "files/target/lib/common-1.0.0.jar").is_file()
    history = site.store.jobs_page(project_id="site", q=plan["batch_id"])
    assert history["total"] == len(jobs) == 2
    assert all(row["batch_id"] == plan["id"] for row in history["items"])


def test_batch_retry_reuses_then_creates_separate_backup(site):
    plan = plan_for(site)
    original = site.batch.create_jobs(plan["id"], [plan["instances"][0]["id"]])[0]
    job = ok(site.engine.run(original["id"]))
    first = Path(job["result"]["backup"])
    job.pop("verified_backup")
    site.store.save_job(job)
    second = ok(retry(site, job, "replace"))
    assert Path(second["result"]["backup"]) == first
    assert second["verified_backup"]["batch_id"] == plan["id"]
    third = ok(retry(site, second, "backup"))
    assert verify(third, first.parent, job["application_name"]) != first
    assert (first / "files/target/lib/common-1.0.0.jar").is_file()


def test_old_layout_remains_usable_in_place(site):
    job = ok(deploy(site))
    backup = Path(job["result"]["backup"])
    assert backup.parent == site.hosts["one"] / "backup/field"
    old = backup.parent / "site" / "ptms" / ("20261214T060000Z_incremental_" + job["id"])
    old.parent.mkdir(parents=True)
    backup.rename(old)
    meta = old / "manifest.json"
    manifest = json.loads(meta.read_text(encoding="utf-8"))
    for key in ("server_id", "application_name", "backup_id", "batch_id", "backup_time"):
        del manifest[key]
    worker.write_json(meta, manifest)
    job["result"]["backup"] = str(old)
    job["verified_backup"] = dict(path=str(old), job_id=job["id"], sha256=worker.digest(meta))
    site.store.save_job(job)
    assert Path(ok(retry(site, job, "replace"))["result"]["backup"]) == old
    assert worker.digest(meta) == job["verified_backup"]["sha256"]
    assert list(backup.parent.iterdir()) == [backup.parent / "site"]


def test_renamed_backup_cannot_be_reused(site):
    job = ok(deploy(site))
    backup = Path(job["result"]["backup"])
    wrong = backup.with_name(backup.name.replace("付款", "其他应用"))
    backup.rename(wrong)
    job["verified_backup"]["path"] = str(wrong)
    site.store.save_job(job)
    child = retry(site, job, "replace")
    assert child["status"] == "failed" and "备份目录" in child["error"]
    assert not any(e["stage"] in {"clean", "install"} for e in child["events"])


def test_two_identical_application_names_share_one_volume(site, fixed_clock):
    project = Project.model_validate(site.store.project("site"))
    project.applications[1].module_id = "ptms-service"
    site.store.save_project(project)
    shutil.copytree(site.app, site.app.parent / "other-service")
    plan = site.batch.preview("site", site.artifact["id"], [dict(server_id="one", roots=["/data/apps"])])
    jobs = site.batch.create_jobs(plan["id"])
    assert len(jobs) == 2
    for job, suffix in zip(jobs, [plan["id"], jobs[1]["id"]]):
        result = ok(site.engine.run(job["id"]))
        backup = Path(result["result"]["backup"])
        assert backup.name == "one-付款-20261214170305-" + suffix
        manifest = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["batch_id"] == plan["id"] and manifest["job_id"] == job["id"]
        assert Path(manifest["directory"]).name == Path(job["directory"]).name
        assert (backup / "files/target/lib/common-1.0.0.jar").is_file()
    assert len(list((site.hosts["one"] / "backup/field").iterdir())) == 2


def test_collision_never_overwrites_existing_backup(tmp_path):
    spec = dict(app=dict(server_id="APP01", name="支付结算"), batch_id="a"*32, job_id="b"*32)
    stamp = "20261214172205"
    first, _ = worker.reserve_backup(tmp_path, spec, stamp)
    (first / "marker").write_bytes(b"do not overwrite")
    spec["job_id"] = "c"*32
    second, info = worker.reserve_backup(tmp_path, spec, stamp)
    assert first.name == "APP01-支付结算-20261214172205-" + spec["batch_id"]
    assert second.name == "APP01-支付结算-20261214172205-" + spec["job_id"]
    assert info["batch_id"] == spec["batch_id"]
    with pytest.raises(ValueError, match="拒绝覆盖"):
        worker.reserve_backup(tmp_path, spec, stamp)
    assert (first / "marker").read_bytes() == b"do not overwrite"


def test_safe_components_and_utf8_length():
    assert worker.backup_label("../支付:结算\\子模块") == "_支付_结算_子模块"
    name = worker.backup_name("A"*80, "集团"*90, "20261214170000", "9"*32)
    assert len(name.encode("utf-8")) <= 255 and "集团" in name
    assert worker.backup_label("集团"*90) != worker.backup_label("集团"*90 + "A")
    for server, ref in [("../x", "1"), ("APP01", "../../job")]:
        with pytest.raises(ValueError):
            worker.backup_name(server, "应用", "20261214170000", ref)


def test_two_deploy_commands_share_an_offline_batch(site, monkeypatch):
    shutil.copytree(site.app, site.app.parent / "other-service")
    request = offline.OfflineRequest(project_id="site", commands=[
        dict(application_id=app, action="deploy", artifact_id=site.artifact["id"], restart=False)
        for app in ("ptms", "other")])
    monkeypatch.setattr(offline, "copy_runtime", lambda path: path.mkdir())
    bundle = offline.export_bundle(site.store, request)
    path = Path(bundle["directory"])
    batch_id = bundle["id"].removeprefix("offline-")
    assert bundle["batch_id"] == batch_id
    assert all(item["plan"]["backup"].endswith("-" + batch_id) for item in bundle["commands"])
    local = Store(path / "data")
    local.unlock("sandbox-batch-master-password")
    results = offline.run_bundle(local, path / "commands.json", "one", "ssh", True,
                                 engine_factory=lambda db: Engine(db, site.engine.ssh_factory))
    assert len(results) == 2
    for job in results:
        verify(ok(job), site.hosts["one"] / "backup/field", job["application_name"], batch_id)
