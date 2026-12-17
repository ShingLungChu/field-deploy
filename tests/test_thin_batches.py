"""Real-worker integration for thin deployments; only disposable sandbox files."""
import io
import json
import tarfile
import zipfile
from pathlib import Path

import pytest

from field_deploy import remote_agent as worker
from test_jar_locations import nested_app, write_jar


def archive_material(stage, spec, entries, extension="zip"):
    spec["filename"] = "thin-batch." + extension
    archive_path = stage / spec["filename"]
    if extension == "zip":
        with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, value in entries.items():
                archive.writestr(name, value.read_bytes() if isinstance(value, Path) else value)
    else:
        with tarfile.open(archive_path, "w:gz" if extension == "tar.gz" else "w") as archive:
            for name, value in entries.items():
                payload = value.read_bytes() if isinstance(value, Path) else value
                info = tarfile.TarInfo(name)
                info.size, info.mode = len(payload), 0o644
                archive.addfile(info, io.BytesIO(payload))
    spec["sha256"] = worker.digest(archive_path)
    return worker.inspect_package(archive_path)


def inspect_for_deploy(spec, metadata):
    protected = worker.deployment_protected(spec["app"])
    files = [row["path"] for row in metadata["files"] if Path(row["path"]).parts[0] not in protected]
    return worker.inspect_jar_locations({**spec, "files": files,
        "jar_identities": metadata["jar_identities"], "single_jar": metadata["kind"] == "jar"})


def snapshot(app):
    return {path.relative_to(app).as_posix(): path.read_bytes() for path in app.rglob("*") if path.is_file()}


@pytest.mark.parametrize("extension", ["zip", "tar.gz", "tar"])
@pytest.mark.parametrize("prefix", ["", "release/"])
def test_two_thin_modules_new_dependency_resources_and_protection(nested_app, extension, prefix):
    app, stage, spec = nested_app
    old_a = app / "target/lib/bmms-service-1.2.3.jar"
    old_b = app / "target/lib/other-4.5.6.jar"
    write_jar(old_a)
    write_jar(old_b, artifact="other", version="4.5.6")
    (app / "target/classes").mkdir()
    (app / "target/classes/runtime.properties").write_bytes(b"old resource")
    old = snapshot(app)
    write_jar(stage / "module-one.jar", version="1.2.4")
    write_jar(stage / "module-two.jar", artifact="other", version="4.5.7")
    write_jar(stage / "new-dependency.jar", artifact="new-dependency", version="1.0.0", group="com.dependencies")
    metadata = archive_material(stage, spec, {
        prefix + "target/lib/customer-one.jar": stage / "module-one.jar",
        prefix + "target/lib/customer-two.jar": stage / "module-two.jar",
        prefix + "target/lib/new-dependency-1.0.0.jar": stage / "new-dependency.jar",
        prefix + "target/classes/runtime.properties": b"new resource",
        "bin/restart.sh": b"must not overwrite",
        "config/app.yml": b"must not overwrite",
    }, extension)
    plan = inspect_for_deploy(spec, metadata)
    assert plan["resolved"]
    assert plan["files"] == ["target/classes/runtime.properties", "target/lib/bmms-service-1.2.4.jar",
                            "target/lib/new-dependency-1.0.0.jar", "target/lib/other-4.5.7.jar"]
    assert all(row["selection"] == "auto" for row in plan["mappings"])
    spec["jar_resolution"] = plan
    result = worker.deploy(spec)
    assert result["deployed"] == 4
    assert not old_a.exists() and not old_b.exists()
    for name, source in [("bmms-service-1.2.4.jar", "module-one.jar"),
                         ("other-4.5.7.jar", "module-two.jar"),
                         ("new-dependency-1.0.0.jar", "new-dependency.jar")]:
        assert (app / "target/lib" / name).read_bytes() == (stage / source).read_bytes()
    assert (app / "target/classes/runtime.properties").read_bytes() == b"new resource"
    assert (app / "bin/restart.sh").read_bytes() == old["bin/restart.sh"]
    assert (app / "config/app.yml").read_bytes() == old["config/app.yml"]
    assert not (app / "release").exists()
    assert not (app / "target/target").exists()
    backup = Path(result["backup"])
    manifest = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
    assert {row["path"] for row in manifest["files"]} == {
        "target/lib/bmms-service-1.2.3.jar", "target/lib/other-4.5.6.jar", "target/classes/runtime.properties"}
    for row in manifest["files"]:
        assert (backup / "files" / row["path"]).read_bytes() == old[row["path"]]


def test_runtime_and_classifier_upgrade_independently(nested_app):
    app, stage, spec = nested_app
    write_jar(app / "target/lib/bmms-service-1.2.3.jar")
    write_jar(app / "target/lib/bmms-service-1.2.3-tests.jar")
    write_jar(app / "target/lib/bmms-service-1.2.3-sources.jar")
    sources_before = (app / "target/lib/bmms-service-1.2.3-sources.jar").read_bytes()
    write_jar(stage / "runtime.jar", version="1.2.4")
    write_jar(stage / "test-classes.jar", version="1.2.4")
    metadata = archive_material(stage, spec, {
        "target/lib/bmms-service-1.2.4.jar": stage / "runtime.jar",
        "target/lib/bmms-service-1.2.4-tests.jar": stage / "test-classes.jar",
    })
    spec["jar_resolution"] = inspect_for_deploy(spec, metadata)
    assert spec["jar_resolution"]["resolved"]
    assert spec["jar_resolution"]["selected"] == ["target/lib/bmms-service-1.2.3-tests.jar", "target/lib/bmms-service-1.2.3.jar"]
    result = worker.deploy(spec)
    assert (app / "target/lib/bmms-service-1.2.4-tests.jar").read_bytes() == (stage / "test-classes.jar").read_bytes()
    assert (app / "target/lib/bmms-service-1.2.4.jar").read_bytes() == (stage / "runtime.jar").read_bytes()
    assert (app / "target/lib/bmms-service-1.2.3-sources.jar").read_bytes() == sources_before
    assert "target/lib/bmms-service-1.2.3-sources.jar" not in result["removed_files"]


def test_same_directory_old_version_group_backed_up_and_removed(nested_app):
    app, stage, spec = nested_app
    write_jar(app / "target/lib/bmms-service-1.2.3.jar")
    write_jar(app / "target/lib/bmms-service-1.2.2.jar", version="1.2.2")
    before = snapshot(app)
    write_jar(stage / "upgrade.jar", version="1.2.4")
    metadata = archive_material(stage, spec, {"target/lib/customer-upgrade.jar": stage / "upgrade.jar"})
    plan = inspect_for_deploy(spec, metadata)
    assert plan["resolved"]
    old_files = ["target/lib/bmms-service-1.2.2.jar", "target/lib/bmms-service-1.2.3.jar"]
    assert plan["mappings"][0]["existing"] == old_files
    assert plan["selected"] == plan["removed_files"] == old_files
    spec["jar_resolution"] = plan
    result = worker.deploy(spec)
    for old in old_files:
        assert not (app / old).exists()
        assert (Path(result["backup"]) / "files" / old).read_bytes() == before[old]
    assert (app / "target/lib/bmms-service-1.2.4.jar").read_bytes() == (stage / "upgrade.jar").read_bytes()


def test_cross_directory_same_module_blocks_entire_batch_without_mutation(nested_app):
    app, stage, spec = nested_app
    write_jar(app / "target/lib/bmms-service-1.2.3.jar")
    (app / "other-instance/lib").mkdir(parents=True)
    write_jar(app / "other-instance/lib/bmms-service-1.2.3.jar")
    write_jar(app / "target/lib/other-4.5.6.jar", artifact="other", version="4.5.6")
    write_jar(stage / "unknown-location.jar", version="1.2.4")
    write_jar(stage / "known-location.jar", artifact="other", version="4.5.7")
    metadata = archive_material(stage, spec, {
        "unknown-location.jar": stage / "unknown-location.jar",
        "known-location.jar": stage / "known-location.jar",
    })
    before = snapshot(app)
    plan = inspect_for_deploy(spec, metadata)
    assert not plan["resolved"]
    assert len(plan["unresolved"]) == 1
    assert len(plan["unresolved"][0]["candidates"]) == 2
    assert plan["mappings"][0]["status"] == "replace"
    spec["jar_resolution"] = plan
    with pytest.raises(ValueError, match="不明确|变化"):
        worker.deploy(spec)
    assert snapshot(app) == before
    assert not Path(spec["backup_root"]).exists()


def test_more_than_100_nested_dependency_jars_are_accepted(nested_app):
    app, stage, spec = nested_app
    entries = {}
    for number in range(121):
        name = "dependency-{:03d}".format(number)
        path = stage / (name + "-1.0.0.jar")
        write_jar(path, artifact=name, version="1.0.0", group="com.dependencies")
        entries["target/lib/" + path.name] = path
    metadata = archive_material(stage, spec, entries)
    assert len(metadata["jar_identities"]) == 121
    plan = inspect_for_deploy(spec, metadata)
    assert plan["resolved"] and len(plan["mappings"]) == 121
    assert all(row["status"] == "add" for row in plan["mappings"])
    spec["jar_resolution"] = plan
    result = worker.deploy(spec)
    assert result["deployed"] == 121
    assert len(list((app / "target/lib").glob("dependency-*.jar"))) == 121


def test_newly_appeared_addition_target_invalidates_plan(nested_app):
    app, stage, spec = nested_app
    write_jar(stage / "new-dependency.jar", artifact="new-dependency", version="1.0.0")
    target = "target/lib/new-dependency-1.0.0.jar"
    metadata = archive_material(stage, spec, {target: stage / "new-dependency.jar"})
    spec["jar_resolution"] = inspect_for_deploy(spec, metadata)
    assert spec["jar_resolution"]["resolved"]
    write_jar(app / target, artifact="new-dependency", version="1.0.0")
    before = snapshot(app)
    with pytest.raises(ValueError, match="不一致|变化"):
        worker.deploy(spec)
    assert snapshot(app) == before
    assert not Path(spec["backup_root"]).exists()
