"""All history checks use isolated SQLite stores and generated report files."""
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from field_deploy.store import Store, native_path
from field_deploy.diagnostics import record_error


def endpoint(app, path):
    return next(route.endpoint for route in app.routes if route.path == path)


def write_report(store, index, **overrides):
    error_id = f"ERR-20261202-000000-{index:08x}"
    report = dict(error_id=error_id, code="FD-TEST-001" if index % 2 == 0 else "FD-TEST-002", title=f"历史错误 {index}",
                  stage="install", stage_name="部署文件", at="2026-12-02T00:00:00+00:00", job_id=f"job-{index:04}",
                  original_error="big detail " * 100)
    report.update(overrides)
    path = store.root / "error-logs" / "2026-12-02" / (error_id + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    return report, path


def job(index, **overrides):
    return {"id": f"job-{index:04}", "target": f"192.0.2.10:22:/data/app-{index}",
            "project_id": "alpha" if index % 2 == 0 else "beta", "application_id": "app-a" if index % 3 == 0 else "app-b",
            "action": "logs" if index % 4 == 0 else "deploy", "status": "failed" if index % 5 == 0 else "succeeded",
            "stage": "complete", "created_at": "2026-12-01T16:00:00+00:00", "updated_at": "2026-12-01T16:01:00+00:00",
            "events": [{"message": "large historical event " * 50}], "result": {"payload": "large result " * 50}, **overrides}


@pytest.fixture
def history(tmp_path):
    store = Store(native_path(tmp_path) / "data")
    for index in range(305):
        store.new_job(job(index))
    return store


def test_history_over_300_is_retained(history):
    assert len(history.jobs()) == 305
    first = history.jobs_page(page=1, page_size=20)
    last = history.jobs_page(page=999, page_size=20)
    assert first["total"] == 305 and first["pages"] == 16
    assert last["page"] == 16 and len(last["items"]) == 5
    assert last["items"][-1]["id"] == "job-0000"
    assert all("events" not in row and "result" not in row and "diagnostic" not in row for row in first["items"])
    assert history.job("job-0000")["events"]


def test_old_active_job_blocks_locking_regardless_of_recent_limit(history):
    old = history.job("job-0000")
    old["status"] = "running"
    history.save_job(old)
    assert history.has_active_jobs()


def test_global_filters_and_accurate_statistics(history):
    expected = [row for row in history.jobs() if row["project_id"] == "alpha" and row["application_id"] == "app-a" and row["status"] == "failed"]
    result = history.jobs_page(project_id="alpha", application_id="app-a", status="failed", page_size=20)
    assert result["total"] == len(expected)
    assert [row["id"] for row in result["items"]] == [row["id"] for row in expected]
    assert history.jobs_page(q="192.0.2.10", page_size=100)["total"] == 305
    assert history.jobs_page(q="job-0000")["total"] == 1
    stats = history.job_stats()
    assert stats["total"] == 305 and stats["failed"] == 61
    assert stats["by_project"]["alpha"]["total"] == 153
    assert stats["by_status"]["succeeded"] == 244
    recent = history.recent_by_project()
    assert len(recent["alpha"]) == len(recent["beta"]) == 4
    assert recent["alpha"][0]["id"] == "job-0304"
    assert recent["beta"][0]["id"] == "job-0303"


@pytest.mark.parametrize("literal", ["%", "_", "\\", "模块"])
def test_literal_search_does_not_interpret_wildcards(tmp_path, literal):
    store = Store(tmp_path)
    store.new_job(job(1, target="literal " + literal))
    store.new_job(job(2, target="unrelated"))
    assert [row["id"] for row in store.jobs_page(q=literal)["items"]] == ["job-0001"]
    write_report(store, 1, title="literal " + literal)
    write_report(store, 2, title="unrelated")
    assert store.errors_page(q=literal)["total"] == 1


@pytest.mark.parametrize("kwargs", [{"page": 0}, {"page": -1}, {"page_size": 19}, {"page_size": 20.0},
    {"after": "2026-12-02"}, {"before": "bad date"}, {"after": "2026-12-03T00:00:00Z", "before": "2026-12-02T00:00:00Z"}, {"has_log": "true"}])
def test_invalid_filters_are_rejected(tmp_path, kwargs):
    store = Store(tmp_path)
    for listing in (store.jobs_page, store.errors_page):
        with pytest.raises(ValueError):
            listing(**kwargs)


def test_inclusive_after_exclusive_before_and_log_filter(history):
    assert history.jobs_page(after="2026-12-02T00:00:00+08:00")["total"] == 305
    assert history.jobs_page(before="2026-12-02T00:00:00+08:00")["total"] == 0
    assert history.jobs_page(after="2026-12-01T16:00:00Z", before="2026-12-01T16:00:00Z")["total"] == 0
    yes = history.jobs_page(has_log="yes")["total"]
    no = history.jobs_page(has_log="no")["total"]
    assert yes == len([row for row in history.jobs() if row["action"] == "logs" and row["status"] == "succeeded"])
    assert yes + no == 305


def test_old_reports_use_job_association_and_all_history_is_retained(history):
    before = {row["id"]: row for row in history.jobs()}
    saved = [write_report(history, index) for index in range(305)]
    unlinked, _ = write_report(history, 400, job_id="", title="公共错误")
    result = history.errors_page(project_id="alpha", code="FD-TEST-001", page=2, page_size=100)
    assert result["total"] == 153 and len(result["items"]) == 53 and result["pages"] == 2
    assert all(row["project_id"] == "alpha" for row in result["items"])
    assert result["items"][-1]["application_id"] == "app-a"
    assert "original_error" not in result["items"][0]
    assert history.errors_page(project_id="__unlinked__")["items"] == [{key: str(unlinked.get(key) or "") for key in
        ("error_id", "code", "title", "stage", "stage_name", "at", "job_id", "project_id", "application_id", "action", "plan_id")}]
    assert history.error_stats() == {"total": 306, "by_project": {"": 1, "alpha": 153, "beta": 152}, "unlinked": 1}
    assert history.errors_page(before="2026-12-02T00:00:00Z")["total"] == 0
    assert history.errors_page(after="2026-12-02T08:00:00+08:00")["total"] == 306
    assert history.errors_page(page=999)["page"] == 16
    assert {row["id"]: row for row in history.jobs()} == before
    assert all(json.loads(path.read_text(encoding="utf-8")) == report for report, path in saved)


def test_polling_does_not_reread_unchanged_report_json_and_new_errors_are_immediate(tmp_path, monkeypatch):
    store = Store(tmp_path)
    _, report_path = write_report(store, 1)
    assert store.errors_page()["total"] == 1
    original = Path.read_text
    reads = []
    def track(path, *args, **kwargs):
        reads.append(path)
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "read_text", track)
    store._reports_checked_at = None  # Force the metadata scan, as after restart.
    assert store.errors_page()["total"] == 1 and reads == []
    fresh = record_error(tmp_path, ValueError("新错误"), context={"project_id": "beta", "application_id": "app-b", "action": "deploy"})
    assert store.errors_page(project_id="beta")["items"][0]["error_id"] == fresh["error_id"]
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report["title"] = "已更新"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    store._reports_checked_at = None
    assert store.errors_page(q="已更新")["total"] == 1


def test_sql_updates_and_deletes_invalidate_summaries_across_store_instances(tmp_path):
    first, second = Store(tmp_path), Store(tmp_path)
    first.new_job(job(1, status="queued"))
    assert first.jobs_page()["items"][0]["status"] == "queued"
    second.claim_job("job-0001")
    assert first.jobs_page()["items"][0]["status"] == "running"
    with second.db() as db:
        updated = job(1, status="failed", stage="process")
        db.execute("UPDATE jobs SET status=?,data=? WHERE id=?", ("failed", json.dumps(updated), updated["id"]))
    assert first.jobs_page()["items"][0]["stage"] == "process"
    with second.db() as db:
        db.execute("DELETE FROM jobs WHERE id=?", (updated["id"],))
    assert first.jobs_page()["total"] == 0


def test_pending_sync_holds_write_lock_until_summary_and_pending_are_committed(tmp_path):
    first, second = Store(tmp_path), Store(tmp_path)
    first.new_job(job(1))
    attempted = threading.Event()
    def writer():
        attempted.set()
        second.save_job(job(1, status="failed", stage="nacos"))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with first.db() as db:
            first._sync_job_index(db)
            assert db.in_transaction
            future = pool.submit(writer)
            assert attempted.wait(2)
            assert not future.done()
        future.result(timeout=5)
    row = first.jobs_page()["items"][0]
    assert row["status"] == "failed" and row["stage"] == "nacos"
    with first.db() as db:
        assert db.execute("SELECT COUNT(*) FROM job_index_pending").fetchone()[0] == 0


def test_state_is_small_and_details_remain_available(history):
    from field_deploy.api import create_app
    history.put_artifact(dict(id="large", filename="large.zip", size=123, sha256="sha", kind="zip", recommended_mode="incremental",
                              files=["huge"] * 1000, jar_identities={"secret-detail": "large metadata"}))
    write_report(history, 1)
    app = create_app(history.root)
    state = endpoint(app, "/api/state")
    assert state()["stats"]["jobs"]["total"] == 0
    app.state.store.unlock("history-test-passphrase")
    data = state()
    assert data["stats"]["jobs"]["total"] == 305
    assert data["stats"]["errors"]["total"] == 1
    assert len(data["jobs"]) == 20
    assert data["artifacts"][0]["files_count"] == 1000
    assert "files" not in data["artifacts"][0] and "jar_identities" not in data["artifacts"][0]
    assert "events" not in data["jobs"][0] and "result" not in data["jobs"][0]
    assert endpoint(app, "/api/jobs")(page=16)["total"] == 305
    assert endpoint(app, "/api/errors")(project_id="beta")["total"] == 1
    assert endpoint(app, "/api/jobs/{job_id}")("job-0000")["events"]
    app.state.store.save_job(job(0, status="running"))
    with pytest.raises(ValueError, match="任务执行期间"):
        endpoint(app, "/api/lock")()


def test_application_and_scan_target_metadata_search_without_credentials(tmp_path):
    from field_deploy.models import Application, Project, Server
    store = Store(tmp_path)
    store.unlock("history-test-passphrase")
    project = Project(id="alpha", name="现场甲", servers=[Server(id="s", host="192.0.2.10", password="never-in-history")],
                      applications=[Application(id="app-a", name="资金模块", module_id="funds", server_id="s", directory="/data/funds")])
    store.save_project(project)
    store.new_job(job(0))
    original_job = store.job("job-0000")
    assert store.jobs_page(q="资金模块")["total"] == 1
    assert store.jobs_page(q="funds")["total"] == 1
    assert store.jobs_page(q="never-in-history")["total"] == 0
    project.applications[0].name = "新版资金模块"
    store.save_project(project)
    assert store.jobs_page(q="新版资金模块")["total"] == 1
    assert store.job("job-0000") == original_job
    store.save_scan_target(dict(id="scan-1", project_id="alpha", server_id="s", application=dict(name="扫描模块", module_id="scan-module", directory="/data/scanned")))
    store.new_job(job(1, project_id="alpha", application_id="scan-1"))
    assert store.jobs_page(q="扫描模块")["total"] == 1


def test_cli_pagination_and_detail_compatibility(history, monkeypatch, capsys):
    from field_deploy.cli import main
    monkeypatch.setenv("FIELD_DEPLOY_PASSPHRASE", "history-test-passphrase")
    prefix = ["--data-dir", str(history.root)]
    main(prefix + ["jobs"])
    result = json.loads(capsys.readouterr().out)
    assert result["total"] == 305 and len(result["items"]) == 20
    main(prefix + ["jobs", "--project", "alpha", "--query", "job-0000", "--page-size", "50"])
    assert json.loads(capsys.readouterr().out)["total"] == 1
    main(prefix + ["jobs", "job-0000"])
    assert json.loads(capsys.readouterr().out)["events"]
    report = record_error(history.root, RuntimeError("CLI 错误详情"), stage="install", job=history.job("job-0000"))
    main(prefix + ["errors", "--project", "alpha", "--action", "logs", "--status", "failed"])
    assert json.loads(capsys.readouterr().out)["total"] == 1
    main(prefix + ["errors", report["error_id"]])
    assert "CLI 错误详情" in capsys.readouterr().out


@pytest.mark.parametrize("path", ["/api/plan", "/api/batch/plan"])
def test_pre_job_plan_failure_reports_belong_to_selected_project(tmp_path, monkeypatch, path):
    from fastapi import Request
    from field_deploy import api
    from field_deploy.models import DeployRequest
    app = api.create_app(tmp_path)
    def fail(*args, **kwargs):
        raise ValueError("隔离测试探测失败")
    if path == "/api/plan":
        monkeypatch.setattr(app.state.engine, "preview", fail)
        body = DeployRequest(project_id="alpha", application_id="app-a", artifact_id="material", mode="incremental")
    else:
        class FakeBatch:
            preview = staticmethod(fail)
        monkeypatch.setattr(api, "create_batch_engine", lambda store: FakeBatch())
        body = api.BatchPlanRequest(project_id="alpha", artifact_id="material", targets=[api.BatchTargetRequest(server_id="server", roots=["/data/apps"])])
    request = Request({"type": "http", "method": "POST", "path": path, "headers": [], "server": ("127.0.0.1", 80), "scheme": "http"})
    try:
        endpoint(app, path)(body, request=request)
    except ValueError as exc:
        coroutine = app.exception_handlers[ValueError](request, exc)
        with pytest.raises(StopIteration) as completed:
            coroutine.send(None)  # These handlers have no async I/O; no network/event loop is needed.
        assert completed.value.value.status_code == 400
    else:
        pytest.fail("Injected plan failure did not run")
    listed = app.state.store.errors_page(project_id="alpha")
    assert listed["total"] == 1 and listed["items"][0]["action"] == ("plan" if path == "/api/plan" else "batch-plan")
    assert app.state.store.errors_page(project_id="__unlinked__")["total"] == 0


def test_cli_pre_job_failure_preserves_known_project_context(tmp_path, monkeypatch, capsys):
    from field_deploy.cli import main
    from field_deploy.models import Project
    store = Store(tmp_path)
    store.unlock("history-test-passphrase")
    store.save_project(Project(id="alpha", name="现场甲"))
    monkeypatch.setenv("FIELD_DEPLOY_PASSPHRASE", "history-test-passphrase")
    with pytest.raises(SystemExit) as failure:
        main(["--data-dir", str(tmp_path), "plan", "alpha", "missing-app", "missing-material", "--mode", "incremental"])
    assert failure.value.code == 1
    assert "FD-" in capsys.readouterr().err
    result = store.errors_page(project_id="alpha", action="plan")
    assert result["total"] == 1 and result["items"][0]["application_id"] == "missing-app"
