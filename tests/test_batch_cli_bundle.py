"""Batch CLI and transferable requests use synthetic stores and fake transports."""
import json
import shutil
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from field_deploy import batch_bundle as bundles, cli
from field_deploy.engine import Engine
from field_deploy.models import Project, Server
from field_deploy.store import Store, native_path


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    root = native_path(tmp_path)
    store = Store(root / "data")
    store.unlock("batch-sandbox-passphrase")
    store.save_project(Project(id="site", name="沙盒批次", servers=[
        Server(id="srv-a", host="192.0.2.10", username="deploy", password="private-sandbox-password"),
        Server(id="srv-b", host="192.0.2.11", username="deploy", password="private-second-password")]))
    artifact_path = root / "patch.zip"
    with zipfile.ZipFile(artifact_path, "w") as archive:
        archive.writestr("target/classes/message.txt", "sandbox resource")
    artifact = Engine(store).ingest(artifact_path)
    request = {"project_id": "site", "artifact_id": artifact["id"], "targets": [
        {"server_id": "srv-a", "roots": ["/data"]}, {"server_id": "srv-b", "roots": ["/data/apps"]}],
        "execution": "local", "restart": False}
    def copy_runtime(destination):
        (destination / "field_deploy").mkdir(parents=True)
        (destination / "field_deploy/__init__.py").write_text("# sandbox runtime")
        (destination / "requirements.lock").write_text("# sandbox requirements")
    monkeypatch.setattr(bundles, "copy_runtime", copy_runtime)
    return store, request, root


def manifest_for(store, request, root, instance_filter=None):
    from field_deploy.offline import project_digest
    manifest = {"schema": bundles.BATCH_SCHEMA, "id": "batch-sandbox", "request": request,
                "project_sha256": project_digest(store, request["project_id"]),
                "artifact_sha256": store.artifact(request["artifact_id"])["sha256"], "instance_filter": instance_filter}
    path = root / "commands.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


def ready_plan(request):
    return {"id": "batch-plan", **request, "status": "ready", "unmatched": [], "warnings": [], "instances": [
        {"id": "instance-a", "server_id": "srv-a", "host": "192.0.2.10", "directory": "/data/apps/a", "ready": True,
         "files": ["target/lib/a.jar"], "backup_files": ["target/lib/a-old.jar"], "jar_mappings": []},
        {"id": "instance-b", "server_id": "srv-a", "host": "192.0.2.10", "directory": "/data/apps/b", "ready": True,
         "files": ["target/lib/b.jar"], "backup_files": ["target/lib/b-old.jar"], "jar_mappings": []}]}


class SuccessfulEngine:
    def __init__(self, store): self.store = store
    def run(self, job_id, callback=None):
        job = self.store.job(job_id)
        job["status"] = "succeeded"
        self.store.save_job(job)
        return job


def fake_batch_factory(plan, calls):
    class FakeBatch:
        def __init__(self, store): self.store = store
        def get_plan(self, plan_id):
            calls.append(("get_plan", plan_id))
            return plan
        def preview(self, project_id, artifact_id, targets, **kwargs):
            calls.append(("preview", project_id, artifact_id, targets, kwargs))
            return plan
        def create_jobs(self, plan_id, instance_ids, execution=None):
            calls.append(("create_jobs", plan_id, instance_ids, execution))
            jobs = []
            for index, instance_id in enumerate(instance_ids):
                job = {"id": "job-" + instance_id, "target": instance_id, "status": "queued", "project_id": "site", "application_id": instance_id}
                self.store.new_job(job)
                jobs.append(job)
            return jobs
    return FakeBatch


def test_export_is_disconnected_and_preserves_encrypted_snapshot_and_material(prepared, monkeypatch):
    store, request, root = prepared
    monkeypatch.setattr(bundles, "_batch_factory", lambda *_: pytest.fail("export must not scan"))
    result = bundles.export_batch_bundle(store, request)
    output = Path(result["directory"])
    manifest = json.loads((output / "commands.json").read_text(encoding="utf-8"))
    assert manifest["request"] == request and manifest["instance_filter"] is None
    assert sorted(result["scripts"]) == ["run-srv-a-local.sh", "run-srv-a-ssh.sh", "run-srv-b-local.sh", "run-srv-b-ssh.sh"]
    for file in output.glob("*.sh"):
        script = file.read_bytes()
        assert b"\r\n" not in script and b"set -euo pipefail" in script
    assert "batch-run" in (output / "run-srv-a-local.sh").read_text(encoding="utf-8")
    with zipfile.ZipFile(result["archive"]) as archive:
        assert archive.testzip() is None
    moved = root / "moved with spaces"
    shutil.copytree(output, moved)
    snapshot = Store(moved / "data")
    snapshot.unlock("batch-sandbox-passphrase")
    assert snapshot.project("site", True)["servers"][0]["password"] == "private-sandbox-password"
    assert Path(snapshot.artifact(request["artifact_id"])["path"]).is_file()
    assert b"private-sandbox-password" not in snapshot.path.read_bytes()
    checks = json.loads((output / "checksums.json").read_text(encoding="utf-8"))
    assert "data/field-deploy.sqlite3" not in checks
    assert all(bundles.digest(output / file) == value for file, value in checks.items())
    assert "runtime/scripts/install_posix.sh" in checks


def test_plan_export_keeps_selected_directories_not_old_discovery_ids(prepared):
    store, request, _ = prepared
    plan = ready_plan(request)
    result = bundles.export_batch_plan(store, plan["id"], ["instance-b"], batch_factory=fake_batch_factory(plan, []))
    assert result["instance_filter"] == [{"server_id": "srv-a", "directory": "/data/apps/b"}]
    assert result["request"]["targets"] == [request["targets"][0]]
    manifest = json.loads((Path(result["directory"]) / "commands.json").read_text(encoding="utf-8"))
    assert "instance-b" not in json.dumps(manifest)


def test_run_scans_current_host_and_cancellation_creates_no_jobs(prepared, monkeypatch):
    store, request, root = prepared
    calls = []
    monkeypatch.setattr("builtins.input", lambda prompt: "cancel")
    with pytest.raises(ValueError, match="未确认"):
        bundles.run_batch_bundle(store, manifest_for(store, request, root), "srv-a", "local", batch_factory=fake_batch_factory(ready_plan(request), calls), engine_factory=SuccessfulEngine)
    assert calls[0] == ("preview", "site", request["artifact_id"], [request["targets"][0]], {"execution": "local", "restart": False})
    assert not store.jobs()


def test_noninteractive_never_ignores_unmatched_material(prepared):
    store, request, root = prepared
    calls, plan = [], ready_plan(request)
    plan["unmatched"] = [{"source": "unknown.jar"}]
    with pytest.raises(ValueError, match="--yes"):
        bundles.run_batch_bundle(store, manifest_for(store, request, root), "srv-a", "local", True, batch_factory=fake_batch_factory(plan, calls))
    assert not store.jobs() and not any(call[0] == "create_jobs" for call in calls)


def test_run_fresh_selection_and_replay_block(prepared):
    store, request, root = prepared
    calls, plan = [], ready_plan(request)
    path = manifest_for(store, request, root, [{"server_id": "srv-a", "directory": "/data/apps/b"}])
    result = bundles.run_batch_bundle(store, path, "srv-a", "local", True, batch_factory=fake_batch_factory(plan, calls), engine_factory=SuccessfulEngine)
    assert [row["id"] for row in result] == ["job-instance-b"]
    assert calls[-1] == ("create_jobs", "batch-plan", ["instance-b"], "local")
    with pytest.raises(ValueError, match="不自动重放"):
        bundles.run_batch_bundle(store, path, "srv-a", "local", True, batch_factory=fake_batch_factory(plan, calls), engine_factory=SuccessfulEngine)
    assert len([call for call in calls if call[0] == "preview"]) == 1


def test_missing_preselected_directory_aborts_before_jobs(prepared):
    store, request, root = prepared
    path = manifest_for(store, request, root, [{"server_id": "srv-a", "directory": "/data/apps/gone"}])
    with pytest.raises(ValueError, match="已消失"):
        bundles.run_batch_bundle(store, path, "srv-a", "local", True, batch_factory=fake_batch_factory(ready_plan(request), []))
    assert not store.jobs()


def test_failure_stops_later_jobs_and_releases_unstarted_queue(prepared):
    store, request, _ = prepared
    plan, calls = ready_plan(request), []
    class FailedEngine(SuccessfulEngine):
        def run(self, job_id, callback=None):
            job = self.store.job(job_id)
            job["status"] = "failed"
            self.store.save_job(job)
            calls.append(("run", job_id))
            return job
    with pytest.raises(RuntimeError, match="后续实例未执行"):
        bundles.deploy_batch_plan(store, plan["id"], batch_factory=fake_batch_factory(plan, calls), engine_factory=FailedEngine)
    assert calls[-1] == ("run", "job-instance-a")
    assert store.job("job-instance-b")["status"] == "interrupted"


def test_changed_project_or_artifact_refuses_scan(prepared):
    store, request, root = prepared
    path = manifest_for(store, request, root)
    project = Project.model_validate(store.project("site"))
    project.name = "changed"
    store.save_project(project)
    with pytest.raises(ValueError, match="快照不一致"):
        bundles.run_batch_bundle(store, path, "srv-a", "local", True, batch_factory=lambda *_: pytest.fail("must not scan"))


def test_explicit_selection_required_when_plan_has_unresolved_instances(prepared):
    _, request, _ = prepared
    plan = ready_plan(request)
    plan["instances"][1]["ready"] = False
    with pytest.raises(ValueError, match="--instances"):
        bundles.select_ready_instances(plan)
    assert [row["id"] for row in bundles.select_ready_instances(plan, ["instance-a"])] == ["instance-a"]
    with pytest.raises(ValueError, match="未就绪"):
        bundles.select_ready_instances(plan, ["instance-b"])


def test_cli_batch_commands_parse_and_require_explicit_deploy_confirmation(tmp_path, monkeypatch):
    args = cli.parser().parse_args(["batch-plan", "site", "artifact", "--targets", "targets.json"])
    assert args.execution == "ssh" and args.restart is False
    assert cli.parser().parse_args(["batch-run", "commands.json", "--server", "srv-a"]).execution == "local"
    monkeypatch.setenv("FIELD_DEPLOY_PASSPHRASE", "batch-sandbox-passphrase")
    monkeypatch.setattr(cli, "deploy_batch_plan", lambda *_args, **_kwargs: pytest.fail("unconfirmed deployment"))
    with pytest.raises(SystemExit):
        cli.main(["--data-dir", str(native_path(tmp_path) / "data"), "batch-deploy", "plan-id"])


def test_cli_plan_passes_roots_and_execution_to_shared_engine(prepared, monkeypatch):
    store, request, root = prepared
    calls = []
    class Batch:
        def __init__(self, actual_store): pass
        def preview(self, *args, **kwargs): calls.append((args, kwargs)); return {"id": "plan"}
    monkeypatch.setitem(sys.modules, "field_deploy.batch", SimpleNamespace(BatchEngine=Batch))
    target_file = root / "targets.json"
    target_file.write_text(json.dumps(request["targets"]))
    monkeypatch.setenv("FIELD_DEPLOY_PASSPHRASE", "batch-sandbox-passphrase")
    monkeypatch.setattr(cli, "output", lambda *_: None)
    cli.main(["--data-dir", str(store.root), "batch-plan", "site", request["artifact_id"], "--targets", str(target_file), "--execution", "local", "--restart"])
    assert calls == [(("site", request["artifact_id"], request["targets"]), {"execution": "local", "restart": True})]


def test_cli_request_export_never_requires_previous_scan(prepared, monkeypatch):
    store, request, root = prepared
    path = root / "request.json"
    path.write_text(json.dumps(request))
    outputs = []
    monkeypatch.setenv("FIELD_DEPLOY_PASSPHRASE", "batch-sandbox-passphrase")
    monkeypatch.setattr(cli, "output", outputs.append)
    cli.main(["--data-dir", str(store.root), "batch-export", str(path)])
    assert Path(outputs[0]["archive"]).is_file()


def test_installer_keeps_platform_wheels_separate_and_never_uses_network():
    source = (Path(__file__).parents[1] / "scripts/install_posix.sh").read_text(encoding="utf-8")
    assert "darwin-arm64" in source and "darwin-x86_64" in source and "linux-x86_64" in source
    assert "--no-index" in source and "FIELD_DEPLOY_WHEELHOUSE" in source
    assert '"$PYTHON"' in source
    assert "curl " not in source and "https://" not in source


def test_offline_export_cannot_duplicate_one_host_under_two_aliases(prepared):
    store, request, _ = prepared
    project = Project.model_validate(store.project("site"))
    project.servers[1].host = project.servers[0].host
    store.save_project(project)
    with pytest.raises(ValueError, match="多个服务器别名"):
        bundles.export_batch_bundle(store, request)


def test_exported_request_runs_real_scan_plan_backup_and_multi_instance_install(prepared, monkeypatch):
    from field_deploy import remote_agent as worker
    from field_deploy.batch import BatchEngine
    from field_deploy.store import now
    store, request, root = prepared
    project = Project.model_validate(store.project("site"))
    project.servers[0].host_key = "SHA256:" + "a" * 43
    store.save_project(project)
    host_root = root / "sandbox-host"
    old_contents = {}
    def write_jar(path, module, version):
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(f"META-INF/maven/example/{module}/pom.properties", f"groupId=example\nartifactId={module}\nversion={version}\n")
            archive.writestr("App.class", version)
    for module in ("a", "b"):
        old = host_root / "data/apps" / module / f"target/lib/{module}-1.0.0.jar"
        write_jar(old, module, "1.0.0")
        old_contents[module] = old.read_bytes()
    material = root / "multi-app.zip"
    with zipfile.ZipFile(material, "w") as archive:
        for module in ("a", "b"):
            patch = root / f"{module}-1.1.0.jar"
            write_jar(patch, module, "1.1.0")
            archive.write(patch, f"{module}/target/lib/{module}-1.1.0.jar")
    request = {**request, "artifact_id": Engine(store).ingest(material)["id"], "targets": [request["targets"][0]], "execution": "ssh"}
    exported = bundles.export_batch_bundle(store, request)
    snapshot = Store(Path(exported["directory"]) / "data")
    snapshot.unlock("batch-sandbox-passphrase")
    class Transport:
        def __init__(self, server): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def mkdir(self, remote):
            self.stage = root / "staging" / Path(remote).name
            self.stage.mkdir(parents=True, exist_ok=True)
        def upload(self, local, remote): shutil.copyfile(local, self.stage / Path(remote).name)
        def run_worker(self, path, action, spec, callback):
            monkeypatch.setattr(worker, "emit", lambda stage, message, **details: callback({"stage": stage, "message": message, "at": now(), **details}))
            if action == "discover":
                result = worker.discover_applications({**spec, "roots": [str(host_root / value.lstrip("/")) for value in spec["roots"]], "known_directories": [], "excluded": []})
                for row in result["instances"]:
                    row["directory"] = "/" + Path(row["directory"]).relative_to(host_root).as_posix()
                return result
            request = {**spec, "app": {**spec["app"], "directory": str(host_root / spec["app"]["directory"].lstrip("/"))},
                       "backup_root": str(root / "backups"), "staging_root": str(root / "staging"), "staging": str(self.stage)}
            return worker.inspect_jar_locations(request) if action == "inspect" else worker.deploy(request)
    results = bundles.run_batch_bundle(snapshot, Path(exported["directory"]) / "commands.json", "srv-a", "ssh", True,
                                       batch_factory=lambda data: BatchEngine(data, Transport), engine_factory=lambda data: Engine(data, Transport))
    assert len(results) == 2 and all(result["status"] == "succeeded" for result in results)
    assert snapshot.project("site")["applications"] == []
    batch_id = exported["id"].removeprefix("batch-offline-")
    assert exported["batch_id"] == batch_id
    assert batch_id in (Path(exported["directory"]) / "README.txt").read_text(encoding="utf-8")
    assert {result["batch_id"] for result in results} == {batch_id}
    for module in ("a", "b"):
        backup = Path(next(r["result"]["backup"] for r in results if r["directory"].endswith("/" + module)))
        assert backup.parent == root / "backups"
        assert backup.name.startswith(f"srv-a-{module}-") and backup.name.endswith("-" + batch_id)
        assert (backup / f"files/target/lib/{module}-1.0.0.jar").read_bytes() == old_contents[module]
        assert not (host_root / "data/apps" / module / f"target/lib/{module}-1.0.0.jar").exists()
        assert (host_root / "data/apps" / module / f"target/lib/{module}-1.1.0.jar").is_file()
        assert any(path.read_bytes() == old_contents[module] for path in (root / "backups").rglob(f"{module}-1.0.0.jar"))
