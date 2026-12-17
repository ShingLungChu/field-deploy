"""Readiness deadlines and platform probes; fake clock/commands, no live services."""
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from field_deploy import remote_agent as worker


class Clock:
    def __init__(self):
        self.value = 0.0

    def monotonic(self):
        return self.value

    def sleep(self, seconds):
        self.value += seconds


def setup_clock(monkeypatch):
    clock = Clock()
    events = []
    monkeypatch.setattr(worker.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(worker.time, "sleep", clock.sleep)
    monkeypatch.setattr(worker, "emit", lambda stage, message, **data: events.append(dict(stage=stage, message=message, **data)))
    return clock, events


@pytest.mark.parametrize("line", [
    'tcp LISTEN 0 128 0.0.0.0:6002 0.0.0.0:* users:(("java",pid=123,fd=9))',
    'LISTEN 0 128 :::6002 :::* users:(("java",123,9))',
])
def test_ss_supported_layouts_do_not_create_false_empty_pid(monkeypatch, line):
    monkeypatch.setattr(worker.sys, "platform", "linux")
    monkeypatch.setattr(worker.shutil, "which", lambda name: "/usr/sbin/ss" if name == "ss" else None)
    monkeypatch.setattr(worker, "command", lambda *args, **kwargs: (0, line, ""))
    assert worker.listening_pids(6002) == {"123"}


def test_macos_listener_uses_lsof_fields_and_exact_port(monkeypatch):
    monkeypatch.setattr(worker.sys, "platform", "darwin")
    monkeypatch.setattr(worker.shutil, "which", lambda name: "/usr/sbin/lsof" if name == "lsof" else None)
    calls = []
    def command(args, **kwargs):
        calls.append(args)
        return 0, "p123\nn*:6002\np456\nn*:16002\n", ""
    monkeypatch.setattr(worker, "command", command)
    assert worker.listening_pids(6002) == {"123"}
    assert "-Fpn" in calls[0] and "-iTCP:6002" in calls[0]


def test_deadline_is_measured_and_no_extra_probe_after_limit(monkeypatch):
    clock, events = setup_clock(monkeypatch)
    checks = []
    def check():
        checks.append(clock.value)
        return False
    check.evidence = {"匹配PID": ["123"], "端口及监听PID": {"6002": []}}
    with pytest.raises(TimeoutError, match="180"):
        worker.poll("process", check, 180, "检查进程端口")
    final = events[-1]
    assert final["timeout_seconds"] == 180
    assert final["elapsed_seconds"] == 180
    assert final["attempts"] == len(checks) == 60
    assert final["evidence"] == check.evidence
    assert checks[-1] == 177


def test_success_observed_after_deadline_is_not_accepted(monkeypatch):
    clock, events = setup_clock(monkeypatch)
    def late_success():
        clock.value = 181
        return True
    with pytest.raises(TimeoutError, match="180"):
        worker.poll("process", late_success, 180, "检查进程端口")
    assert events[-1]["elapsed_seconds"] == 181


def test_probe_command_timeout_is_not_application_startup_timeout(monkeypatch):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])
    monkeypatch.setattr(worker.subprocess, "run", timeout)
    with pytest.raises(RuntimeError, match="探测命令"):
        worker.command(["ss", "-lntp"])


def test_command_budget_is_limited_to_remaining_stage_time(monkeypatch):
    clock, _ = setup_clock(monkeypatch)
    clock.value = 178
    used = []
    def run(args, **kwargs):
        used.append(kwargs["timeout"])
        return SimpleNamespace(returncode=0, stdout=b"ok", stderr=b"")
    monkeypatch.setattr(worker.subprocess, "run", run)
    token = worker._PROBE_DEADLINE.set(180)
    try:
        assert worker.command(["ps"])[0] == 0
        assert used == [2]
        clock.value = 180
        with pytest.raises(TimeoutError):
            worker.command(["ps"])
        assert used == [2]
    finally:
        worker._PROBE_DEADLINE.reset(token)


def test_listener_without_visible_pid_is_probe_failure_without_wait(monkeypatch):
    clock, events = setup_clock(monkeypatch)
    monkeypatch.setattr(worker, "matching_processes", lambda keyword: ["123"])
    monkeypatch.setattr(worker, "listening_pids", lambda port: worker.ListenerPids([], {
        "端口": port, "已监听": True, "PID可见": False, "探测工具": "ss"}))
    with pytest.raises(worker.ProbeExecutionError, match="已监听.*所属 PID"):
        worker.monitor({"name": "demo", "port": 6002, "timeout_seconds": 180}, "192.0.2.10", {})
    assert clock.value == 0
    assert events[-1]["outcome"] == "probe_error"
    assert events[-1]["attempts"] == 1
    assert events[-1]["evidence"]["端口探测"]["6002"]["已监听"] is True


@pytest.mark.parametrize("owners", [set(), {"456"}])
def test_no_listener_or_wrong_owner_is_true_readiness_deadline(monkeypatch, owners):
    clock, events = setup_clock(monkeypatch)
    monkeypatch.setattr(worker, "matching_processes", lambda keyword: ["123"])
    monkeypatch.setattr(worker, "listening_pids", lambda port: worker.ListenerPids(owners, {
        "端口": port, "已监听": bool(owners), "PID可见": bool(owners), "探测工具": "ss"}))
    with pytest.raises(TimeoutError, match="配置 180 秒，实测 180"):
        worker.monitor({"name": "demo", "port": 6002, "timeout_seconds": 180}, "192.0.2.10", {})
    assert clock.value == 180
    assert events[-1]["outcome"] == "timeout"
    assert events[-1]["evidence"]["端口及监听PID"]["6002"] == sorted(owners)


def test_each_stage_gets_its_own_budget(monkeypatch):
    clock, events = setup_clock(monkeypatch)
    def first():
        clock.value += 170
        return True
    worker.poll("process", first, 180, "进程检查")
    with pytest.raises(TimeoutError):
        worker.poll("log", lambda: False, 180, "日志检查")
    assert clock.value == 350
    assert next(e for e in events if e.get("outcome") == "ready")["elapsed_seconds"] == 170
    assert events[-1]["elapsed_seconds"] == 180
    assert events[-1]["timeout_scope"] == "per_stage"


def test_macos_empty_lsof_exit_one_means_no_listener(monkeypatch):
    monkeypatch.setattr(worker.sys, "platform", "darwin")
    monkeypatch.setattr(worker.shutil, "which", lambda name: "/usr/sbin/lsof")
    monkeypatch.setattr(worker, "command", lambda *a, **kw: (1, "", ""))
    owners = worker.listening_pids(6002)
    assert owners == set() and owners.evidence["已监听"] is False


def test_netstat_uses_exact_port_and_keeps_pid_visibility(monkeypatch):
    monkeypatch.setattr(worker.sys, "platform", "linux")
    monkeypatch.setattr(worker.shutil, "which", lambda name: "/usr/bin/netstat" if name == "netstat" else None)
    monkeypatch.setattr(worker, "command", lambda *a, **kw: (0,
        "tcp 0 0 0.0.0.0:6002 0.0.0.0:* LISTEN 123/java\n"
        "tcp 0 0 0.0.0.0:16002 0.0.0.0:* LISTEN 456/java\n", ""))
    owners = worker.listening_pids(6002)
    assert owners == {"123"}
    assert owners.evidence["本地地址"] == ["0.0.0.0:6002"]


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_process_probe_uses_full_width_and_ignores_manual_grep(monkeypatch, platform):
    monkeypatch.setattr(worker.sys, "platform", platform)
    calls = []
    def command(args, **kwargs):
        calls.append(args)
        return 0, "123 /opt/jdk/bin/java -cp " + "x" * 150 + " demo-service\n456 grep demo-service\n", ""
    monkeypatch.setattr(worker, "command", command)
    assert worker.matching_processes("demo-service") == ["123"]
    assert "ww" in calls[0][1]


def test_nacos_auth_failure_does_not_wait_for_registration_timeout(tmp_path, monkeypatch):
    clock, events = setup_clock(monkeypatch)
    log = tmp_path / "demo.log"
    log.write_text("start demo success\n", encoding="utf-8")
    monkeypatch.setattr(worker, "matching_processes", lambda keyword: ["123"])
    monkeypatch.setattr(worker, "listening_pids", lambda port: {"123"})
    def denied(config, host, port, evidence):
        evidence["HTTP状态"] = 401
        return False
    monkeypatch.setattr(worker, "registration_ok", denied)
    with pytest.raises(worker.ProbeExecutionError, match="Nacos.*401"):
        worker.monitor({"name": "demo", "port": 6002, "timeout_seconds": 180, "log_path": str(log),
                        "success_patterns": ["start demo success"], "nacos": {"enabled": True}},
                       "192.0.2.10", {"inode": 0, "size": 0})
    assert clock.value == 0
    assert events[-1]["stage"] == "nacos" and events[-1]["outcome"] == "probe_error"


def test_restart_timeout_records_script_wait_and_does_not_retry(tmp_path, monkeypatch):
    clock, events = setup_clock(monkeypatch)
    app, stage = tmp_path / "app", tmp_path / "stage"
    (app / "bin").mkdir(parents=True)
    stage.mkdir()
    (app / "bin/restart.sh").write_text("# sandbox fixture", encoding="utf-8")
    calls = []
    class Process:
        pid = 123
        def __init__(self, args, **kwargs):
            calls.append(args)
        def wait(self, timeout):
            clock.value += timeout
            raise subprocess.TimeoutExpired("restart.sh", timeout)
    monkeypatch.setattr(worker.subprocess, "Popen", Process)
    monkeypatch.setattr(worker, "monitor", lambda *a: pytest.fail("must not proceed past script timeout"))
    with pytest.raises(TimeoutError, match="配置 180 秒，实测 180"):
        worker.restart_and_monitor({"directory": str(app), "log_path": str(app / "logs/demo.log"),
                                    "timeout_seconds": 180}, "192.0.2.10", stage)
    assert len(calls) == 1
    assert events[-1]["evidence"]["脚本PID"] == 123
    assert events[-1]["elapsed_seconds"] == 180


def test_timeout_and_probe_reports_have_distinct_codes_and_measured_evidence(tmp_path):
    from field_deploy.diagnostics import record_error
    job = {"events": [dict(stage="process", message="阶段等待已到时限", timeout_seconds=180,
                            elapsed_seconds=180.125, attempts=60, timeout_scope="per_stage", outcome="timeout",
                            evidence={"匹配PID": ["123"], "端口及监听PID": {"6002": []}})]}
    report = record_error(tmp_path, TimeoutError("阶段超时"), stage="process", job=job)
    text = Path(report["local_path"]).read_text(encoding="utf-8")
    assert report["code"] == "FD-TIMEOUT-001"
    assert report["monitoring"]["process"]["elapsed_seconds"] == 180.125
    assert "配置 180 秒；实测 180.125 秒；探测 60 次" in text
    assert "不是整项任务共用的总时限" in text
    probe = record_error(tmp_path, worker.ProbeExecutionError("ss 探测不可用"), stage="process")
    assert probe["code"] == "FD-PROBE-001"
    assert "证据不足" in probe["possible_cause"]
