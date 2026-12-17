"""Execution compares unordered plan records but still rejects actual changes."""
import copy
import json
from pathlib import Path

import pytest

from field_deploy import remote_agent as worker
from test_plan_revalidation import unchanged_batch, material, plan_through_json, file_snapshot
from test_jar_locations import managed, nested_app


def test_reordered_receipt_deploys_same_files(unchanged_batch):
    app, stage, spec = unchanged_batch
    metadata = material(stage, spec, worker, "zip")
    plan = plan_through_json(worker, spec, metadata)
    for key in ("files", "selected", "removed_files", "mappings", "existing", "file_mappings"):
        plan[key].reverse()
    spec["jar_resolution"] = json.loads(json.dumps(plan))
    assert worker.deploy(spec)["deployed"] == 2


@pytest.mark.parametrize("change", ["hash", "target", "missing_plan", "duplicate_record"])
def test_plan_failure_explains_difference_before_mutation(unchanged_batch, change, monkeypatch):
    app, stage, spec = unchanged_batch
    metadata = material(stage, spec, worker, "zip")
    plan = plan_through_json(worker, spec, metadata)
    spec["jar_resolution"] = copy.deepcopy(plan)
    if change == "hash":
        (app / "target/lib/alpha-1.0.0.jar").write_bytes(b"changed existing content")
    elif change == "target":
        spec["jar_resolution"]["mappings"][0]["target"] = "wrong-folder/alpha.jar"
    elif change == "missing_plan":
        del spec["jar_resolution"]
    else:
        spec["jar_resolution"]["files"].append(spec["jar_resolution"]["files"][0])
    before = file_snapshot(app)
    events = []
    monkeypatch.setattr(worker, "emit", lambda stage, message, **data: events.append(dict(stage=stage, message=message, **data)))
    with pytest.raises(ValueError, match="计划"):
        worker.deploy(spec)
    assert file_snapshot(app) == before
    assert not Path(spec["backup_root"]).exists()
    evidence = next(event["plan_comparison"] for event in events if "plan_comparison" in event)
    assert evidence["difference_count"] > 0
    if change == "hash":
        diff = next(d for d in evidence["differences"] if d["field"] == "existing.sha256")
        assert diff["path"] == "target/lib/alpha-1.0.0.jar"
        assert diff["expected"] != diff["actual"]
    elif change == "target":
        assert any(d["field"] == "mappings.target" for d in evidence["differences"])
    elif change == "missing_plan":
        assert evidence["reason"] == "missing_plan"


def test_engine_failure_report_preserves_worker_comparison(managed, monkeypatch):
    engine, artifact, app, transport = managed
    plan = engine.preview("site", "ptms", artifact["id"], "incremental")
    (app / "target/lib/bmms-service-1.2.3.jar").write_bytes(b"changed after plan")
    class EventTransport(transport):
        def run_worker(self, path, action, spec, callback):
            with monkeypatch.context() as context:
                context.setattr(worker, "emit", lambda stage, message, **data:
                    callback(dict(stage=stage, message=message, at=worker.timestamp(), **data)))
                return super().run_worker(path, action, spec, callback)
    engine.ssh_factory = EventTransport
    job = engine.create_job("deploy", "site", "ptms", artifact["id"], restart=False, plan_id=plan["plan_id"])
    result = engine.run(job["id"])
    assert result["status"] == "failed" and result["diagnostic"]["code"] == "FD-PLAN-001"
    report = result["diagnostic"]
    assert report["plan_id"] == plan["plan_id"]
    assert any(d["field"] == "existing.sha256" for d in report["plan_comparison"]["differences"])
    text = Path(report["local_path"]).read_text(encoding="utf-8")
    assert "计划核对差异" in text and "确认计划" in text and "执行时探测" in text
    assert "target/lib/bmms-service-1.2.3.jar" in text
    assert (app / "target/lib/bmms-service-1.2.3.jar").read_bytes() == b"changed after plan"
