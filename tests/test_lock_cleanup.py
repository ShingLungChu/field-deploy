"""Sandbox regression for a monitor timeout masked by lock cleanup failure."""
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from field_deploy import remote_agent as worker


@pytest.fixture
def restart_spec(tmp_path):
    app = tmp_path / "apps" / "ptms-service"
    stage = tmp_path / "staging" / "site" / "ptms" / "sandbox-job"
    app.mkdir(parents=True)
    stage.mkdir(parents=True)
    return dict(action="restart", app={"id": "ptms", "directory": str(app)},
                host="192.0.2.10", project_id="site", job_id="sandbox-job",
                backup_root=str(tmp_path / "backup"), staging_root=str(tmp_path / "staging"),
                staging=str(stage)), app.parent / ("." + app.name + ".field-deploy.lock")


def process_timeout(*args):
    worker.emit("process", "检查应用进程及其监听端口")
    raise TimeoutError("进程与端口检查超时（沙盒）")


@pytest.mark.parametrize("failed", [True, False])
def test_restart_with_legacy_unlink_signature(restart_spec, monkeypatch, failed):
    spec, lock = restart_spec
    original_unlink = Path.unlink
    # Reproduce the exact failing API signature, independent of installed Python.
    def legacy_unlink(self):
        return original_unlink(self)
    monkeypatch.setattr(Path, "unlink", legacy_unlink)
    monkeypatch.setattr(worker, "restart_and_monitor", process_timeout if failed else lambda *a: None)
    if failed:
        with pytest.raises(TimeoutError, match="进程与端口检查超时"):
            worker.deploy(spec)
    else:
        assert worker.deploy(spec) == {"restarted": True}
    assert not lock.exists()


def test_cleanup_permission_error_preserves_original_timeout(restart_spec, monkeypatch, capsys):
    spec, lock = restart_spec
    original_unlink = Path.unlink
    def deny_lock(self, *args, **kwargs):
        if self == lock:
            raise PermissionError("sandbox: directory became read-only")
        return original_unlink(self, *args, **kwargs)
    monkeypatch.setattr(Path, "unlink", deny_lock)
    monkeypatch.setattr(worker, "restart_and_monitor", process_timeout)
    with pytest.raises(TimeoutError, match="进程与端口检查超时"):
        worker.deploy(spec)
    assert lock.exists()
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert any(e.get("lock_path") == str(lock) and e.get("warning") for e in events)
    assert worker.CURRENT_STAGE == "process"


def test_cleanup_error_after_success_does_not_claim_restart_failed(restart_spec, monkeypatch):
    spec, lock = restart_spec
    def deny(*args, **kwargs):
        raise PermissionError("sandbox: cannot unlink")
    monkeypatch.setattr(Path, "unlink", deny)
    monkeypatch.setattr(worker, "restart_and_monitor", lambda *a: None)
    with pytest.raises(RuntimeError, match="动作已结束.*锁"):
        worker.deploy(spec)
    assert worker.CURRENT_STAGE == "lock_cleanup"
    assert lock.exists()


def test_existing_lock_explains_owner_and_is_never_removed(restart_spec, monkeypatch):
    spec, lock = restart_spec
    owner = dict(job="older-job", at="2026-11-30T07:49:30+00:00", pid=505802)
    lock.write_text(json.dumps(owner), encoding="utf-8")
    monkeypatch.setattr(worker, "restart_and_monitor", lambda *a: pytest.fail("must not restart"))
    with pytest.raises(FileExistsError) as error:
        worker.deploy(spec)
    message = str(error.value)
    assert all(value in message for value in (str(lock), "older-job", "505802", owner["at"]))
    assert json.loads(lock.read_text()) == owner


def test_worker_protocol_reports_original_error_and_actual_runtime(restart_spec, monkeypatch, capsys):
    spec, lock = restart_spec
    original_unlink = Path.unlink
    def legacy_unlink(self):
        return original_unlink(self)
    monkeypatch.setattr(Path, "unlink", legacy_unlink)
    monkeypatch.setattr(worker, "restart_and_monitor", process_timeout)
    monkeypatch.setattr(sys, "argv", ["worker.py", "restart"])
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(json.dumps(spec).encode())))
    assert worker.main() == 1
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    failure = events[-1]
    assert failure["stage"] == "process"
    assert failure["error_type"] == "TimeoutError"
    assert failure["technical_detail"] == ""
    runtime = next(e for e in events if e.get("runtime"))["runtime"]
    assert runtime["python_executable"] == sys.executable
    assert runtime["python_version"] == sys.version.split()[0]
    assert runtime["pathlib_file"]
    assert not runtime["unlink_supports_missing_ok"]
    assert not lock.exists()


def test_missing_lock_during_cleanup_is_harmless(restart_spec, monkeypatch):
    spec, lock = restart_spec
    def finish(*args):
        lock.unlink()
    monkeypatch.setattr(worker, "restart_and_monitor", finish)
    assert worker.deploy(spec) == {"restarted": True}


def test_lock_metadata_write_failure_releases_acquired_lock(restart_spec, monkeypatch):
    spec, lock = restart_spec
    original_fdopen = worker.os.fdopen
    class BrokenWriter:
        def __init__(self, fd, *args):
            self.stream = original_fdopen(fd, *args)
        def __enter__(self): return self
        def __exit__(self, *args): self.stream.close()
        def write(self, data): raise OSError("sandbox: disk full")
    monkeypatch.setattr(worker.os, "fdopen", BrokenWriter)
    with pytest.raises(OSError, match="disk full"):
        worker.deploy(spec)
    assert not lock.exists()


def test_existing_lock_error_keeps_details_through_protocol(restart_spec, monkeypatch, capsys):
    from field_deploy.diagnostics import classify
    spec, lock = restart_spec
    lock.write_text('{"job":"older-job","pid":505802,"at":"2026-11-30T07:49:30+00:00"}')
    monkeypatch.setattr(sys, "argv", ["worker.py", "restart"])
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(json.dumps(spec).encode())))
    assert worker.main() == 1
    failure = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert all(value in failure["message"] for value in (str(lock), "older-job", "505802"))
    assert classify(failure["stage"], RuntimeError(failure["message"]))[0] == "FD-LOCK-001"
    assert lock.exists()


def test_worker_runtime_reports_real_standard_library_capability():
    import inspect
    info = worker.runtime_details()
    assert info["unlink_supports_missing_ok"] == ("missing_ok" in inspect.signature(Path.unlink).parameters)
    assert info["python_version"] == sys.version.split()[0]
