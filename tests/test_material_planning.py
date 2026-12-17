"""Deployment planning for thin JAR batches and target trees; sandbox only."""
import tarfile
import zipfile
from pathlib import Path

import pytest

from field_deploy import remote_agent as worker
from test_jar_locations import nested_app, managed, write_jar, preview


def test_same_module_multiple_versions_prefers_exact_upload_name(nested_app):
    app, stage, spec = nested_app
    write_jar(app / "target/lib" / spec["filename"])
    write_jar(app / "target/lib/bmms-service-1.2.2.jar", version="1.2.2")
    write_jar(stage / spec["filename"])
    result = preview(spec)
    assert result["resolved"], "Exact matching module and filename must be selected automatically"
    assert result["selected"] == ["target/lib/bmms-service-1.2.3.jar"]


def test_nested_renamed_jar_is_resolved_by_module(nested_app):
    app, stage, spec = nested_app
    write_jar(app / "target/lib" / spec["filename"])
    write_jar(stage / "patch.jar", version="1.2.4")
    spec["filename"] = "target.zip"
    with zipfile.ZipFile(stage / spec["filename"], "w") as archive:
        archive.write(stage / "patch.jar", "target/lib/customer-patch.jar")
    result = preview(spec)
    assert result["files"] == ["target/lib/bmms-service-1.2.4.jar"]
    assert result["selected"] == ["target/lib/bmms-service-1.2.3.jar"]


def test_uncompressed_tar_material_supported(nested_app):
    app, stage, spec = nested_app
    spec["filename"] = "target.tar"
    with tarfile.open(stage / spec["filename"], "w") as archive:
        archive.add(app / "target/lib/bmms-service-1.2.3.jar", arcname="target/lib/bmms-service-1.2.3.jar")
    plan = worker.inspect_package(stage / spec["filename"])
    assert plan["kind"] == "tar"
    assert plan["files"][0]["path"] == "target/lib/bmms-service-1.2.3.jar"


def test_mixed_tree_does_not_move_resources_or_duplicate_target_prefix():
    mappings = [dict(source="target/app.jar", target="target/lib/app.jar")]
    existing = ["target/classes/X.class", "target/lib/app.jar"]
    assert worker._layout_destination("target/classes/X.class", mappings, existing, resource=True) == "target/classes/X.class"
    assert worker._layout_destination("target/lib/new.jar", [dict(source="app.jar", target="target/lib/app.jar")], existing) == "target/lib/new.jar"


def test_metadata_scheme_change_requires_resolution(nested_app):
    app, stage, spec = nested_app
    write_jar(app / "target/lib" / spec["filename"])
    new = "target/lib/bmms-service-1.2.4.jar"
    result = worker.resolve_jar_locations(spec["app"], [new], worker.tree_files(app, worker.deployment_protected(spec["app"])),
        {new: dict(kind="manifest", module="com.example.bmms", version="1.2.4")})
    assert not result["resolved"]


def test_manual_new_dependency_plan_reaches_actual_install(managed, tmp_path):
    engine, _, app, _ = managed
    source = tmp_path / "new-module.jar"
    write_jar(source, artifact="new-module", version="1.0.0")
    artifact = engine.ingest(source)
    plan = engine.preview("site", "ptms", artifact["id"], "incremental",
                          jar_targets={source.name: "target/lib/new-module-1.0.0.jar"})
    assert plan["jar_mappings"][0]["status"] == "add"
    job = engine.create_job("deploy", "site", "ptms", artifact["id"], restart=False, plan_id=plan["plan_id"])
    assert engine.run(job["id"])["status"] == "succeeded"
    assert (app / "target/lib/new-module-1.0.0.jar").read_bytes() == source.read_bytes()
    assert (app / "target/lib/bmms-service-1.2.3.jar").read_bytes() == b"old bmms"


@pytest.mark.parametrize("target", ["../escaped.jar", "config/new.jar", "/absolute/new.jar"])
def test_manual_new_target_rejects_unsafe_paths(managed, target):
    engine, artifact, _, _ = managed
    with pytest.raises(ValueError):
        engine.preview("site", "ptms", artifact["id"], "incremental",
                       jar_targets={artifact["filename"]: target})
