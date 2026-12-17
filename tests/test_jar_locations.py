"""Nested JAR replacement uses sandbox files only, never a customer host."""
import json
import shutil
import zipfile
from pathlib import Path

import pytest

from field_deploy import remote_agent as worker
from field_deploy.store import native_path


@pytest.fixture
def nested_app(tmp_path):
    root = native_path(tmp_path)
    app = root / "apps/ptms-service"
    stage = root / "staging/site/ptms/job"
    for directory in (app / "target/lib", app / "bin", app / "config", app / "logs", stage):
        directory.mkdir(parents=True)
    jar = "bmms-service-1.2.3.jar"
    (app / "target/lib" / jar).write_bytes(b"old bmms")
    (app / "target/lib/other-4.5.6.jar").write_bytes(b"keep dependency")
    (app / "bin/restart.sh").write_text("keep restart")
    (app / "config/app.yml").write_text("keep config")
    with zipfile.ZipFile(stage / jar, "w") as archive:
        archive.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\n")
        archive.writestr("app.class", b"new bmms")
    spec = dict(action="deploy", app=dict(id="ptms", name="ptms", directory=str(app),
                jar_match_mode="module", jar_directory="", protected_dirs=["bin", "config", "logs"]),
                project_id="site", host="192.0.2.10", job_id="job", mode="incremental", restart=False,
                staging=str(stage), staging_root=str(root / "staging"), backup_root=str(root / "backup"),
                filename=jar, sha256=worker.digest(stage / jar))
    return app, stage, spec


def test_single_jar_replaces_existing_nested_location(nested_app):
    app, stage, spec = nested_app
    jar = spec["filename"]
    relative = "target/lib/" + jar
    spec["jar_resolution"] = worker.inspect_jar_locations({**spec, "files": [jar], "single_jar": True,
        "jar_identities": {jar: worker.jar_identity(stage / jar)}})
    result = worker.deploy(spec)
    assert (app / relative).read_bytes() == (stage / jar).read_bytes()
    assert not (app / jar).exists()
    assert (Path(result["backup"]) / "files" / relative).read_bytes() == b"old bmms"
    assert (app / "target/lib/other-4.5.6.jar").read_bytes() == b"keep dependency"
    assert (app / "bin/restart.sh").read_text() == "keep restart"
    assert (app / "config/app.yml").read_text() == "keep config"


def write_jar(path, artifact="bmms-service", version="1.2.3", group="com.example", extra=None):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("META-INF/maven/{}/{}/pom.properties".format(group, artifact),
                         "groupId={}\nartifactId={}\nversion={}\n".format(group, artifact, version))
        archive.writestr("app.class", "new " + version)
        if extra:
            archive.writestr("META-INF/maven/other/dependency/pom.properties", "groupId=other\nartifactId=dependency\nversion=2.0.0\n")


def preview(spec, files=None, choices=None):
    material = Path(spec["staging"]) / spec["filename"]
    plan = worker.inspect_package(material)
    files = files or [row["path"] for row in plan["files"]]
    return worker.inspect_jar_locations({**spec, "files": files, "jar_identities": plan.get("jar_identities", {}),
                                       "jar_choices": choices or {}, "single_jar": plan["kind"] == "jar"})


@pytest.mark.parametrize("version,expected", [("1.2.3", "bmms-service-1.2.3.jar"), ("1.2.4", "bmms-service-1.2.4.jar")])
def test_internal_module_identifies_renamed_upload_and_versions(nested_app, version, expected):
    app, stage, spec = nested_app
    old = app / "target/lib/bmms-service-1.2.3.jar"
    write_jar(old)
    original = old.read_bytes()
    spec["filename"] = "customer-patch.jar"
    write_jar(stage / spec["filename"], version=version)
    spec["sha256"] = worker.digest(stage / spec["filename"])
    spec["app"]["jar_match_mode"] = "exact"  # Flat JARs use the inspected module, not this legacy rule.
    spec["jar_resolution"] = preview(spec)
    assert spec["jar_resolution"]["resolved"]
    assert spec["jar_resolution"]["files"] == ["target/lib/" + expected]
    result = worker.deploy(spec)
    assert (app / "target/lib" / expected).read_bytes() == (stage / spec["filename"]).read_bytes()
    assert (Path(result["backup"]) / "files/target/lib/bmms-service-1.2.3.jar").read_bytes() == original
    assert not (app / "customer-patch.jar").exists()
    if version != "1.2.3":
        assert not old.exists()


def test_same_filename_with_conflicting_metadata_requires_selection(nested_app):
    app, stage, spec = nested_app
    write_jar(app / "target/lib" / spec["filename"], artifact="different-module")
    write_jar(stage / spec["filename"])
    result = preview(spec)
    assert not result["resolved"]
    assert result["unresolved"][0]["candidates"] == []


def test_multiple_locations_need_manual_choice_and_leave_other_copy(nested_app):
    app, stage, spec = nested_app
    (app / "another/lib").mkdir(parents=True)
    other = app / "another/lib" / spec["filename"]
    other.write_bytes(b"another instance")
    result = preview(spec)
    assert not result["resolved"] and len(result["unresolved"][0]["candidates"]) == 2
    spec["jar_choices"] = {spec["filename"]: "target/lib/" + spec["filename"]}
    spec["jar_resolution"] = preview(spec, choices=spec["jar_choices"])
    worker.deploy(spec)
    assert other.read_bytes() == b"another instance"


def test_unmatched_name_shows_inventory_without_mutation(nested_app):
    app, stage, spec = nested_app
    original = (app / "target/lib" / spec["filename"]).read_bytes()
    result = worker.inspect_jar_locations({**spec, "files": ["unknown-upload.jar"]})
    assert not result["resolved"]
    assert {row["path"] for row in result["inventory"]} == {"target/lib/bmms-service-1.2.3.jar", "target/lib/other-4.5.6.jar"}
    assert (app / "target/lib" / spec["filename"]).read_bytes() == original
    assert not (app / "unknown-upload.jar").exists()


@pytest.mark.parametrize("change", ["contents", "additional-copy"])
def test_execution_rechecks_confirmed_target_before_backup(nested_app, change):
    app, stage, spec = nested_app
    spec["jar_resolution"] = preview(spec)
    if change == "contents":
        (app / "target/lib" / spec["filename"]).write_bytes(b"changed after confirmation")
    else:
        (app / spec["filename"]).write_bytes(b"new conflicting copy")
    snapshot = {p.relative_to(app).as_posix(): p.read_bytes() for p in app.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match="变化|不一致"):
        worker.deploy(spec)
    assert {p.relative_to(app).as_posix(): p.read_bytes() for p in app.rglob("*") if p.is_file()} == snapshot
    assert not Path(spec["backup_root"]).exists()


def test_nested_renamed_jar_rollback_restores_original(nested_app, monkeypatch):
    app, stage, spec = nested_app
    old = app / "target/lib" / spec["filename"]
    write_jar(old)
    original = old.read_bytes()
    write_jar(stage / spec["filename"], version="1.2.4")
    spec["sha256"] = worker.digest(stage / spec["filename"])
    spec["jar_resolution"] = preview(spec)
    def fail(source, target, files):
        (target / files[0]).write_bytes(b"partial")
        raise OSError("sandbox install failure")
    monkeypatch.setattr(worker, "install_files", fail)
    with pytest.raises(OSError, match="sandbox install"):
        worker.deploy(spec)
    assert old.read_bytes() == original
    assert not (app / "target/lib/bmms-service-1.2.4.jar").exists()


def test_flat_multi_jar_archive_resolves_each_module(nested_app):
    app, stage, spec = nested_app
    write_jar(app / "target/lib" / spec["filename"])
    write_jar(app / "target/lib/other-4.5.6.jar", artifact="other", version="4.5.6")
    write_jar(stage / "one.jar", version="1.2.4")
    write_jar(stage / "two.jar", artifact="other", version="4.5.7")
    spec["filename"] = "batch.zip"
    with zipfile.ZipFile(stage / spec["filename"], "w") as archive:
        archive.write(stage / "one.jar", "one.jar")
        archive.write(stage / "two.jar", "two.jar")
    spec["sha256"] = worker.digest(stage / spec["filename"])
    spec["jar_resolution"] = preview(spec)
    assert spec["jar_resolution"]["files"] == ["target/lib/bmms-service-1.2.4.jar", "target/lib/other-4.5.7.jar"]
    result = worker.deploy(spec)
    assert result["deployed"] == 2
    assert not (app / "one.jar").exists()
    assert len(result["removed_files"]) == 2


def test_ambiguous_maven_metadata_does_not_guess(nested_app):
    app, stage, spec = nested_app
    write_jar(stage / spec["filename"], extra=True)
    assert worker.jar_identity(stage / spec["filename"])["kind"] == "ambiguous"
    assert not preview(spec)["resolved"]


@pytest.mark.parametrize("value", ["../elsewhere", "/target/lib", "target/../lib", "target\\lib", "bin"])
def test_jar_directory_cannot_escape_or_use_protected_path(value):
    from field_deploy.models import Application
    with pytest.raises(ValueError):
        Application(id="ptms", name="ptms", server_id="srv", directory="/data/apps/ptms", jar_directory=value)


def test_single_jar_full_deployment_refused(nested_app):
    app, stage, spec = nested_app
    spec["mode"] = "full"
    with pytest.raises(ValueError, match="单个 JAR 只支持增量"):
        worker.deploy(spec)
    assert (app / "target/lib" / spec["filename"]).read_bytes() == b"old bmms"


@pytest.fixture
def managed(nested_app, tmp_path):
    from field_deploy.models import Application, Project, Server
    from field_deploy.store import Store
    from field_deploy.engine import Engine
    app, stage, spec = nested_app
    store = Store(tmp_path / "client-data")
    store.unlock("sandbox-master-passphrase")
    store.save_project(Project(id="site", name="sandbox", servers=[Server(id="srv", host="192.0.2.10", username="deploy", password="sandbox", host_key="SHA256:"+"a"*43)],
        applications=[Application(id="ptms", name="ptms", server_id="srv", directory="/data/nstcapp/ptms-service")]))
    class Transport:
        def __init__(self, server): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def mkdir(self, remote):
            self.stage = Path(spec["staging_root"]) / Path(remote).name
            self.stage.mkdir(parents=True, exist_ok=True)
        def upload(self, local, remote):
            shutil.copyfile(local, self.stage / Path(remote).name)
        def run_worker(self, path, action, request, callback):
            request = {**request, "app": {**request["app"], "directory": str(app)},
                       "backup_root": spec["backup_root"], "staging_root": spec["staging_root"], "staging": str(self.stage)}
            if action == "inspect": return worker.inspect_jar_locations(request)
            if action == "deploy": return worker.deploy(request)
            raise ValueError("sandbox: no application log")
    engine = Engine(store, Transport)
    artifact = engine.ingest(stage / spec["filename"])
    return engine, artifact, app, Transport


def test_engine_requires_inspection_and_passes_bound_resolution(managed):
    engine, artifact, app, _ = managed
    with pytest.raises(ValueError, match="计划"):
        engine.create_job("deploy", "site", "ptms", artifact["id"], restart=False)
    plan = engine.preview("site", "ptms", artifact["id"], "incremental")
    assert plan["target"] == "/data/nstcapp/ptms-service"
    assert plan["files"] == ["target/lib/bmms-service-1.2.3.jar"]
    job = engine.create_job("deploy", "site", "ptms", artifact["id"], restart=False, plan_id=plan["plan_id"])
    result = engine.run(job["id"])
    assert result["status"] == "succeeded"
    assert (app / "target/lib/bmms-service-1.2.3.jar").read_bytes() != b"old bmms"
    assert not (app / "bmms-service-1.2.3.jar").exists()


def test_changed_application_invalidates_plan(managed):
    from field_deploy.models import Project
    engine, artifact, app, _ = managed
    plan = engine.preview("site", "ptms", artifact["id"], "incremental")
    data = engine.store.project("site")
    data["applications"][0]["jar_directory"] = "target/lib"
    engine.store.save_project(Project.model_validate(data))
    with pytest.raises(ValueError, match="配置与探测计划不一致"):
        engine.create_job("deploy", "site", "ptms", artifact["id"], restart=False, plan_id=plan["plan_id"])
    assert engine.store.jobs() == []


def test_manual_choice_is_carried_into_execution(managed, tmp_path):
    engine, _, app, _ = managed
    upload = tmp_path / "unknown-name.jar"
    with zipfile.ZipFile(upload, "w") as archive: archive.writestr("app.class", b"unidentified module")
    artifact = engine.ingest(upload)
    first = engine.preview("site", "ptms", artifact["id"], "incremental")
    assert first["jar_unresolved"] and "plan_id" not in first
    choice = {"unknown-name.jar": "target/lib/bmms-service-1.2.3.jar"}
    plan = engine.preview("site", "ptms", artifact["id"], "incremental", jar_choices=choice)
    job = engine.create_job("deploy", "site", "ptms", artifact["id"], restart=False, plan_id=plan["plan_id"])
    assert job["jar_choices"] == choice
    assert engine.run(job["id"])["status"] == "succeeded"
    assert (app / "target/lib/bmms-service-1.2.3.jar").read_bytes() == upload.read_bytes()


def test_excel_roundtrip_keeps_jar_subdirectory(managed):
    from field_deploy.models import Project
    from field_deploy.excel import export_workbook, import_workbook
    engine, _, _, _ = managed
    data = engine.store.project("site")
    data["applications"][0]["jar_directory"] = "target/lib"
    restored, warnings = import_workbook(export_workbook(Project.model_validate(data)), "site", "sandbox")
    assert not warnings
    assert restored.applications[0].jar_directory == "target/lib"


def test_offline_resolves_locally_before_confirmation(managed, tmp_path, monkeypatch):
    from field_deploy.offline import OfflineRequest, validate_commands, project_digest, run_bundle
    import field_deploy.engine as engine_module
    engine, artifact, app, transport = managed
    request = OfflineRequest(project_id="site", commands=[dict(application_id="ptms", action="deploy", artifact_id=artifact["id"], restart=False)])
    commands = validate_commands(engine.store, request)
    assert commands[0]["plan"]["needs_jar_resolution"]
    manifest = dict(version=1, project_id="site", project_sha256=project_digest(engine.store, "site"), commands=commands)
    file = tmp_path / "commands.json"
    file.write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setattr(engine_module, "LocalTransport", transport)
    monkeypatch.setattr("builtins.input", lambda prompt: "cancel")
    with pytest.raises(ValueError, match="未确认"):
        run_bundle(engine.store, file, "srv", "local", False)
    assert (app / "target/lib/bmms-service-1.2.3.jar").read_bytes() == b"old bmms"
    assert not engine.store.jobs()


def test_offline_yes_never_guesses_unidentified_module(managed, tmp_path, monkeypatch):
    from field_deploy.offline import OfflineRequest, validate_commands, project_digest, run_bundle
    import field_deploy.engine as engine_module
    engine, _, app, transport = managed
    upload = tmp_path / "unknown.jar"
    with zipfile.ZipFile(upload, "w") as archive: archive.writestr("app.class", b"unknown")
    artifact = engine.ingest(upload)
    request = OfflineRequest(project_id="site", commands=[dict(application_id="ptms", action="deploy", artifact_id=artifact["id"], restart=False)])
    file = tmp_path / "commands.json"
    file.write_text(json.dumps(dict(version=1, project_id="site", project_sha256=project_digest(engine.store, "site"), commands=validate_commands(engine.store, request))))
    monkeypatch.setattr(engine_module, "LocalTransport", transport)
    with pytest.raises(ValueError, match="不会自动选择"):
        run_bundle(engine.store, file, "srv", "local", True)
    assert not engine.store.jobs()


def test_explicit_subdirectory_limits_duplicate_candidates(nested_app):
    app, stage, spec = nested_app
    (app / spec["filename"]).write_bytes(b"root copy must stay")
    spec["app"]["jar_directory"] = "target/lib"
    spec["jar_resolution"] = preview(spec)
    assert spec["jar_resolution"]["files"] == ["target/lib/" + spec["filename"]]
    worker.deploy(spec)
    assert (app / spec["filename"]).read_bytes() == b"root copy must stay"


def test_tar_flat_jar_uses_internal_module(nested_app):
    import tarfile
    app, stage, spec = nested_app
    write_jar(app / "target/lib" / spec["filename"])
    write_jar(stage / "patch.jar", version="1.2.4")
    spec["filename"] = "patch.tar.gz"
    with tarfile.open(stage / spec["filename"], "w:gz") as archive:
        archive.add(stage / "patch.jar", arcname="patch.jar")
    spec["sha256"] = worker.digest(stage / spec["filename"])
    spec["jar_resolution"] = preview(spec)
    worker.deploy(spec)
    assert (app / "target/lib/bmms-service-1.2.4.jar").read_bytes() == (stage / "patch.jar").read_bytes()


@pytest.mark.parametrize("choice", ["../outside.jar", "/outside.jar", "config/old.jar", "missing.jar"])
def test_manual_mapping_must_be_an_inspected_unprotected_file(nested_app, choice):
    app, stage, spec = nested_app
    (app / "config/old.jar").write_bytes(b"protected")
    with pytest.raises(ValueError, match="不在本次探测范围"):
        preview(spec, choices={spec["filename"]: choice})
    assert (app / "config/old.jar").read_bytes() == b"protected"


@pytest.mark.parametrize("choice", [[], ["old.jar"], "old.jar", {"new.jar": 2}, {"new.jar": ""}])
def test_engine_rejects_invalid_cli_mapping_before_connection(managed, choice):
    engine, artifact, _, _ = managed
    with pytest.raises(ValueError, match="映射必须是 JSON 对象"):
        engine.preview("site", "ptms", artifact["id"], "incremental", jar_choices=choice)


def test_preview_error_redacts_credentials(managed):
    engine, artifact, _, transport = managed
    class FailedTransport(transport):
        def run_worker(self, *args):
            raise ValueError("cannot inspect with sandbox")
    engine.ssh_factory = FailedTransport
    with pytest.raises(ValueError, match="探测失败（未修改应用）") as error:
        engine.preview("site", "ptms", artifact["id"], "incremental")
    assert "sandbox" not in str(error.value)
