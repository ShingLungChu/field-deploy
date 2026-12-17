"""Plan/JSON/execution parity using synthetic JARs and disposable local trees."""
import importlib.util
import json
import tarfile
import zipfile
from pathlib import Path

import pytest

from field_deploy import remote_agent as worker
from field_deploy.store import native_path
from test_jar_locations import write_jar


@pytest.fixture
def unchanged_batch(tmp_path):
    root = native_path(tmp_path)
    app, stage = root / "apps/demo", root / "staging/site/demo/task"
    (app / "target/lib").mkdir(parents=True)
    stage.mkdir(parents=True)
    for module in ("alpha", "zeta"):
        write_jar(app / "target/lib" / (module + "-1.0.0.jar"), artifact=module, version="1.0.0")
        write_jar(stage / (module + "-2.0.0.jar"), artifact=module, version="2.0.0")
    spec = dict(action="deploy", app=dict(id="demo", name="demo", directory=str(app),
                jar_match_mode="module", jar_directory="", protected_dirs=["bin", "config", "logs"]),
                project_id="site", host="192.0.2.20", job_id="task", mode="incremental", restart=False,
                staging=str(stage), staging_root=str(root / "staging"), backup_root=str(root / "backup"))
    return app, stage, spec


def material(stage, spec, module, extension, reverse=True):
    spec["filename"] = "modules." + extension
    order = ["zeta-2.0.0.jar", "alpha-2.0.0.jar"] if reverse else ["alpha-2.0.0.jar", "zeta-2.0.0.jar"]
    path = stage / spec["filename"]
    if extension == "zip":
        with zipfile.ZipFile(path, "w") as archive:
            for name in order:
                archive.write(stage / name, name)
    else:
        with tarfile.open(path, "w:gz" if extension == "tar.gz" else "w") as archive:
            for name in order:
                archive.add(stage / name, arcname=name)
    spec["sha256"] = module.digest(path)
    return module.inspect_package(path)


def plan_through_json(module, spec, metadata):
    # Match UI metadata -> SSH stdin -> worker stdout -> SQLite -> deploy stdin.
    request = json.loads(json.dumps({**spec, "files": [row["path"] for row in metadata["files"]],
                                   "jar_identities": metadata["jar_identities"], "single_jar": False}))
    result = module.inspect_jar_locations(request)
    return json.loads(json.dumps(result))


def file_snapshot(app):
    return {path.relative_to(app).as_posix(): path.read_bytes() for path in app.rglob("*") if path.is_file()}


@pytest.fixture
def legacy_worker():
    source = Path(__file__).resolve().parents[1] / "dist/v0.4.0/field-deploy/_internal/field_deploy/remote_agent.py"
    if not source.is_file():
        pytest.skip("Historical v0.4.0 executable source is not shipped with the source package")
    spec = importlib.util.spec_from_file_location("field_deploy_v040_plan_regression", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_legacy_reversed_archive_order_refuses_unchanged_target(unchanged_batch, legacy_worker):
    app, stage, spec = unchanged_batch
    metadata = material(stage, spec, legacy_worker, "zip")
    plan = plan_through_json(legacy_worker, spec, metadata)
    assert [row["source"] for row in plan["mappings"]] == ["zeta-2.0.0.jar", "alpha-2.0.0.jar"]
    before = file_snapshot(app)
    spec["jar_resolution"] = plan
    with pytest.raises(ValueError, match="位置或旧文件状态与已确认计划不一致") as failure:
        legacy_worker.deploy(json.loads(json.dumps(spec)))
    assert file_snapshot(app) == before
    assert not Path(spec["backup_root"]).exists()
    print("REPRODUCED v0.4.0 unchanged-target failure:", str(failure.value))
    print("preview mappings: zeta, alpha; extracted mappings: alpha, zeta")


@pytest.mark.parametrize("extension", ["zip", "tar.gz", "tar"])
@pytest.mark.parametrize("reverse", [False, True])
def test_current_revalidation_deploys_unchanged_json_roundtrip(unchanged_batch, extension, reverse):
    app, stage, spec = unchanged_batch
    metadata = material(stage, spec, worker, extension, reverse)
    plan = plan_through_json(worker, spec, metadata)
    assert plan["resolved"]
    assert plan["files"] == ["target/lib/alpha-2.0.0.jar", "target/lib/zeta-2.0.0.jar"]
    before = file_snapshot(app)
    spec["jar_resolution"] = plan
    result = worker.deploy(json.loads(json.dumps(spec)))
    assert result["deployed"] == 2
    backup = Path(result["backup"]) / "files"
    for module in ("alpha", "zeta"):
        old_path = "target/lib/" + module + "-1.0.0.jar"
        new_path = "target/lib/" + module + "-2.0.0.jar"
        assert not (app / old_path).exists()
        assert (backup / old_path).read_bytes() == before[old_path]
        assert (app / new_path).read_bytes() == (stage / (module + "-2.0.0.jar")).read_bytes()
