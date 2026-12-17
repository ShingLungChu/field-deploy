"""Batch route and scheduler contracts; direct endpoint calls, no HTTP/SSH servers."""
from types import SimpleNamespace

import pytest

import field_deploy.api as api_module
from field_deploy.store import Store, now


def job_record(job_id, target):
    return dict(id=job_id, target=target, status="queued", stage="queued", action="deploy",
                project_id="site", application_id=job_id, created_at=now(), updated_at=now(), events=[], result={})


@pytest.fixture
def client(tmp_path, monkeypatch):
    holder = {}
    class Pool:
        def __init__(self, **kwargs):
            self.submitted = []
            self.fail = False
            holder["pool"] = self
        def submit(self, fn, *args):
            if self.fail:
                raise RuntimeError("sandbox scheduling failure")
            self.submitted.append((fn, args))
    monkeypatch.setattr(api_module, "ThreadPoolExecutor", Pool)
    app = api_module.create_app(tmp_path / "data", "sandbox-token")
    store = app.state.store
    store.unlock("sandbox-master-passphrase")
    calls = []
    class Batch:
        def preview(self, *args, **kwargs):
            calls.append(("preview", args, kwargs))
            return dict(id="plan", project_id="site", instances=[], unmatched=[])
        def get_plan(self, plan_id):
            calls.append(("get_plan", plan_id))
            return dict(id=plan_id, project_id="site")
        def create_jobs(self, plan_id, ids, execution=None):
            calls.append(("create_jobs", plan_id, ids, execution))
            jobs = [job_record(name, "host:/data/" + name) for name in ids]
            for job in jobs:
                store.new_job(job)
            return jobs
    monkeypatch.setattr(api_module, "create_batch_engine", lambda store: Batch())
    routes = {route.path: route for route in app.routes if hasattr(route, "endpoint")}
    return SimpleNamespace(app=app, store=store, routes=routes, calls=calls, pool=holder["pool"])


def test_batch_plan_passes_all_host_roots_and_restart_policy(client):
    body = api_module.BatchPlanRequest(project_id="site", artifact_id="material", targets=[
        dict(server_id="linux", roots=["/data/apps/ptms", "/srv/apps"]),
        dict(server_id="mac", roots=["/Applications/apps"]),
    ])
    result = client.routes["/api/batch/plan"].endpoint(body)
    assert result["id"] == "plan"
    call = client.calls[0]
    assert call[1] == ("site", "material", [target.model_dump() for target in body.targets])
    assert call[2] == dict(execution="ssh", restart=False)
    assert all(client.routes[path].dependencies for path in ("/api/batch/plan", "/api/batch/deploy", "/api/batch/export"))


def test_batch_deploy_requires_confirmation_and_project_association(client):
    endpoint = client.routes["/api/batch/deploy"].endpoint
    body = dict(project_id="site", plan_id="plan", instance_ids=["first"])
    with pytest.raises(ValueError, match="必须确认"):
        endpoint(api_module.BatchDeployRequest(**body))
    assert client.calls == [] and client.store.jobs() == []
    with pytest.raises(ValueError, match="不属于当前项目"):
        endpoint(api_module.BatchDeployRequest(**{**body, "project_id": "different"}, confirmed=True))
    assert not any(call[0] == "create_jobs" for call in client.calls)
    assert client.store.jobs() == []


def test_batch_submission_uses_one_sequential_runner_and_selected_instances(client):
    body = api_module.BatchDeployRequest(project_id="site", plan_id="plan", instance_ids=["first", "second", "third"], confirmed=True)
    response = client.routes["/api/batch/deploy"].endpoint(body)
    assert response["batch_id"] == "plan"
    assert [job["id"] for job in response["jobs"]] == ["first", "second", "third"]
    assert len(client.pool.submitted) == 1
    called = []
    def run(job_id):
        called.append(job_id)
        job = client.store.job(job_id)
        job["status"] = "failed" if job_id == "second" else "succeeded"
        client.store.save_job(job)
        return job
    client.app.state.engine.run = run
    runner, arguments = client.pool.submitted[0]
    runner(*arguments)
    assert called == ["first", "second"]
    assert client.store.job("third")["status"] == "cancelled"
    assert "尚未执行" in client.store.job("third")["error"]
    # Cancellation must release the unique queued/running target reservation.
    client.store.new_job(job_record("replacement", "host:/data/third"))


def test_batch_unhandled_runner_failure_also_releases_queued_targets(client):
    jobs = [job_record("first", "host:/data/first"), job_record("second", "host:/data/second")]
    for job in jobs:
        client.store.new_job(job)
    def fail(_):
        raise RuntimeError("sandbox failure before task reporting")
    api_module.run_batch_jobs(client.store, SimpleNamespace(run=fail), jobs)
    assert client.store.job("first")["status"] == "failed"
    assert client.store.job("first")["diagnostic"]["error_id"]
    assert client.store.job("second")["status"] == "cancelled"
    client.store.new_job(job_record("replacement", "host:/data/second"))


def test_batch_queue_rejection_cancels_all_created_jobs(client):
    client.pool.fail = True
    body = api_module.BatchDeployRequest(project_id="site", plan_id="plan", instance_ids=["first", "second"], confirmed=True)
    with pytest.raises(RuntimeError, match="scheduling"):
        client.routes["/api/batch/deploy"].endpoint(body)
    assert {job["status"] for job in client.store.jobs()} == {"cancelled"}


def test_batch_export_checks_project_and_supports_unconnected_request(client, monkeypatch):
    import field_deploy.batch_bundle as bundle_module
    exports = []
    monkeypatch.setattr(bundle_module, "export_batch_plan", lambda store, plan_id, ids: exports.append((plan_id, ids)) or {"id": "bundle"})
    monkeypatch.setattr(bundle_module, "export_batch_bundle", lambda store, request: exports.append(request) or {"id": "bundle"})
    endpoint = client.routes["/api/batch/export"].endpoint
    with pytest.raises(ValueError, match="不属于当前项目"):
        endpoint(api_module.BatchExportRequest(project_id="other", plan_id="plan", instance_ids=["first"]))
    assert exports == []
    assert endpoint(api_module.BatchExportRequest(project_id="site", plan_id="plan", instance_ids=["first"]))["id"] == "bundle"
    assert exports == [("plan", ["first"])]
    client.calls.clear()
    endpoint(api_module.BatchExportRequest(project_id="site", artifact_id="material", targets=[dict(server_id="mac", roots=["/Applications/apps"])], restart=False))
    assert client.calls == []
    assert exports[-1] == dict(project_id="site", artifact_id="material", targets=[dict(server_id="mac", roots=["/Applications/apps"])], restart=False, execution="local")
    with pytest.raises(ValueError, match="不能混用"):
        endpoint(api_module.BatchExportRequest(project_id="site", plan_id="plan", instance_ids=["first"], artifact_id="other"))
