"""Readable plan comparison reports, using synthetic events only."""
import json
from pathlib import Path

import pytest

from field_deploy.diagnostics import classify, record_error
from field_deploy.transport import RemoteExecutionError


class PlanValidationError(ValueError):
    pass


@pytest.mark.parametrize("exc", [
    PlanValidationError("部署计划核对未通过"),
    RemoteExecutionError("部署计划核对未通过", "", "PlanValidationError"),
    ValueError("JAR 位置或旧文件状态与已确认计划不一致，或尚未确认实际位置；未修改应用，请重新探测并确认计划"),
])
def test_plan_failures_get_specific_guidance(exc):
    code, title, cause, steps = classify("preflight", exc)
    assert code == "FD-PLAN-001"
    assert "计划" in title
    assert any("SHA-256" in step for step in steps)
    assert any("当前版本" in step for step in steps)
    assert not any("锁" in step or "restart.sh" in step for step in steps)


def test_plan_report_exposes_paths_hashes_and_plan_id_without_technical_stack(tmp_path):
    comparison = {"reason": "changed", "differences": [
        {"field": "existing.sha256", "path": "target/lib/a.jar", "expected": "a" * 64, "actual": "b" * 64},
        {"field": "mappings.target", "path": "patch.jar", "expected": "target/lib/a.jar", "actual": "lib/a.jar"},
    ], "difference_count": 2, "truncated": False}
    job = {"id": "job-123", "plan_id": "plan-123", "action": "deploy", "events": [
        {"stage": "preflight", "message": "计划核对失败", "plan_comparison": comparison},
        {"stage": "preflight", "message": "任务停止", "failed": True},
    ]}
    report = record_error(tmp_path, PlanValidationError("计划与本次探测不同"), stage="preflight", job=job, include_trace=False)
    text = Path(report["local_path"]).read_text(encoding="utf-8")
    data = json.loads(Path(report["local_path"]).with_suffix(".json").read_text(encoding="utf-8"))
    assert "计划编号：plan-123" in text
    assert "计划核对差异" in text
    assert "旧文件 SHA-256" in text
    assert "确认计划" in text and "执行时探测" in text
    assert "target/lib/a.jar" in text and "a" * 64 in text and "b" * 64 in text
    assert "技术详情" not in text
    assert data["plan_id"] == "plan-123"
    assert data["plan_comparison"] == comparison


def test_legacy_plan_report_does_not_claim_file_changed_without_evidence(tmp_path):
    report = record_error(tmp_path, ValueError("JAR 位置或旧文件状态与已确认计划不一致"), stage="preflight", job={"remote_staging": "/tmp/task"})
    text = Path(report["local_path"]).read_text(encoding="utf-8")
    assert "未提供逐项差异" in text
    assert "不能仅凭该错误认定" in text
    assert "重启脚本输出" not in text
    assert report["plan_id"] == ""


def test_other_preflight_failures_keep_general_code():
    assert classify("preflight", ValueError("目录权限不足"))[0] == "FD-PREFLIGHT-001"


@pytest.mark.parametrize("reason,label", [("missing_plan", "缺少有效的确认计划"), ("unresolved", "执行时仍有模块无法确定对应关系")])
def test_missing_or_unresolved_reason_is_visible_without_stack(tmp_path, reason, label):
    job = {"plan_id": "plan-test", "events": [{"stage": "preflight", "plan_comparison": {
        "reason": reason, "differences": [], "difference_count": 0, "truncated": False}}]}
    report = record_error(tmp_path, PlanValidationError("计划核对失败"), stage="preflight", job=job, include_trace=False)
    assert label in Path(report["local_path"]).read_text(encoding="utf-8")


def test_plan_comparison_values_are_json_safe_and_redacted(tmp_path):
    secret = 'sandbox-password-"quoted"'
    comparison = {"reason": "changed", "differences": [
        {"field": "mappings.identity", "path": "target/lib/" + secret + ".jar",
         "expected": {"version": "1.0", "token": "unknown-credential"},
         "actual": {"path": Path("target/lib/a.jar"), "note": secret, "non_finite": float("inf")}},
    ], "difference_count": 3, "truncated": True}
    report = record_error(tmp_path, PlanValidationError("核对失败"), stage="preflight", secrets=[secret],
                          job={"plan_id": "plan-test", "events": [{"stage": "preflight", "plan_comparison": comparison}]})
    text = Path(report["local_path"]).read_text(encoding="utf-8")
    raw_json = Path(report["local_path"]).with_suffix(".json").read_text(encoding="utf-8")
    data = json.loads(raw_json, parse_constant=lambda value: pytest.fail("Non-JSON constant " + value))
    assert secret not in text and secret not in raw_json and "unknown-credential" not in text + raw_json
    assert data["plan_comparison"]["differences"][0]["actual"]["path"] == str(Path("target/lib/a.jar"))
    assert report["plan_comparison"]["difference_count"] == 3
    assert "仅显示部分明细" in text


def test_malformed_comparison_does_not_hide_original_error(tmp_path):
    job = {"events": [{"stage": "preflight", "plan_comparison": {"reason": ["bad"], "difference_count": "bad", "differences": [None, {"field": ["bad"], "actual": object()}]}}]}
    report = record_error(tmp_path, PlanValidationError("original-plan-failure"), stage="preflight", job=job)
    assert report["code"] == "FD-PLAN-001" and report["original_error"] == "original-plan-failure"
    assert Path(report["local_path"]).is_file()
