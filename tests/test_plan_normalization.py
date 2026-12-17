"""Canonical plan comparison ignores ordering only, never deployment evidence."""
import copy

import pytest

from field_deploy import remote_agent as worker


def receipt():
    return {
        "resolved": True,
        "files": ["target/lib/a-2.jar", "target/lib/b-2.jar"],
        "selected": ["target/lib/a-0.jar", "target/lib/a-1.jar", "target/lib/b-1.jar"],
        "removed_files": ["target/lib/a-0.jar", "target/lib/a-1.jar", "target/lib/b-1.jar"],
        "existing": [{"path": "target/lib/a-0.jar", "sha256": "0" * 64},
                     {"path": "target/lib/a-1.jar", "sha256": "1" * 64},
                     {"path": "target/lib/b-1.jar", "sha256": "2" * 64}],
        "mappings": [{"source": "a-2.jar", "target": "target/lib/a-2.jar",
                      "existing": ["target/lib/a-0.jar", "target/lib/a-1.jar"],
                      "identity": {"module": "example:a", "version": "2", "kind": "maven"},
                      "future_evidence": ["first", "second"]},
                     {"source": "b-2.jar", "target": "target/lib/b-2.jar", "existing": ["target/lib/b-1.jar"]}],
        "future_contract": {"sequence": ["first", "second"], "enabled": True},
    }


def test_only_documented_collections_are_unordered_and_inputs_unchanged():
    expected = receipt()
    actual = copy.deepcopy(expected)
    for field in ("files", "selected", "removed_files", "existing", "mappings"):
        actual[field].reverse()
    actual["mappings"][1]["existing"].reverse()
    saved = copy.deepcopy(actual)
    assert worker.compare_deployment_plan(expected, actual) is None
    assert actual == saved
    actual["mappings"][1]["future_evidence"].reverse()
    assert worker.compare_deployment_plan(expected, actual) is not None


@pytest.mark.parametrize("change", ["duplicate_mapping", "duplicate_old_file", "duplicate_hash", "module", "version", "unknown_field", "unknown_order", "absent_vs_null"])
def test_normalization_preserves_every_evidence_difference(change):
    expected = receipt()
    actual = copy.deepcopy(expected)
    if change == "duplicate_mapping":
        actual["mappings"].append(copy.deepcopy(actual["mappings"][0]))
    elif change == "duplicate_old_file":
        actual["mappings"][0]["existing"].append(actual["mappings"][0]["existing"][0])
    elif change == "duplicate_hash":
        actual["existing"].append(copy.deepcopy(actual["existing"][0]))
    elif change in {"module", "version"}:
        actual["mappings"][0]["identity"][change] = "changed"
    elif change == "unknown_field":
        actual["future_contract"]["new_rule"] = "must remain checked"
    elif change == "unknown_order":
        actual["future_contract"]["sequence"].reverse()
    else:
        actual["future_contract"]["new_rule"] = None
    difference = worker.compare_deployment_plan(expected, actual)
    assert difference is not None
    assert difference["reason"] == "changed"
    assert difference["difference_count"] >= 1


def test_many_large_differences_are_bounded_without_becoming_a_match():
    expected = receipt()
    actual = copy.deepcopy(expected)
    for number in range(40):
        actual["new_field_{:02d}".format(number)] = "x" * 5000
    difference = worker.compare_deployment_plan(expected, actual)
    assert difference["difference_count"] == 40
    assert len(difference["differences"]) == 25
    assert difference["truncated"] is True
    assert all(len(row["actual"]) < 2100 for row in difference["differences"])


def test_actual_unresolved_takes_priority_over_missing_receipt():
    actual = {"resolved": False, "unresolved": [{"source": "patch.jar", "reason": "多个目录", "candidates": ["a/old.jar", "b/old.jar"]}]}
    difference = worker.compare_deployment_plan(None, actual)
    assert difference["reason"] == "unresolved"
    assert difference["differences"][0]["path"] == "patch.jar"
    assert difference["differences"][0]["actual"]["candidates"] == ["a/old.jar", "b/old.jar"]


@pytest.mark.parametrize("old,new", [(True, 1), (1, 1.0)])
def test_future_contract_json_type_changes_are_not_equal(old, new):
    expected = receipt()
    actual = copy.deepcopy(expected)
    expected["future_contract"]["typed_value"] = old
    actual["future_contract"]["typed_value"] = new
    comparison = worker.compare_deployment_plan(expected, actual)
    assert comparison is not None
    assert any(row["field"] == "future_contract" for row in comparison["differences"])
