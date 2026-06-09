"""offline tests for report aggregation."""
import pytest

from results import ArmRunResult, GateResult, build_report, render_markdown


def _run(arm: str, passed: bool, *, task: str = "t", model: str = "m") -> ArmRunResult:
    return ArmRunResult(
        task_id=task, model=model, arm=arm, verifier_passed=passed,
        finish_reason="stop", tool_call_count=3, agent_error=None, total_tokens=100,
    )


def test_build_report_folds_arms_and_computes_delta() -> None:
    rows = build_report([_run("without_skill", False), _run("with_skill", True)])
    assert len(rows) == 1
    row = rows[0]
    assert row.without_skill is False
    assert row.with_skill is True
    assert row.delta == 1


def test_delta_is_none_when_an_arm_is_missing() -> None:
    rows = build_report([_run("with_skill", True)])
    assert rows[0].without_skill is None
    assert rows[0].delta is None


def test_build_report_rejects_duplicate_cell() -> None:
    with pytest.raises(ValueError, match="duplicate result"):
        build_report([_run("with_skill", True), _run("with_skill", False)])


def test_render_markdown_includes_gate_and_matrix() -> None:
    rows = build_report([_run("without_skill", False), _run("with_skill", True)])
    gate = [GateResult(task_id="t", passed=True, detail="oracle reproduces a passing report")]
    md = render_markdown(rows, gate)
    assert "Fidelity gate" in md
    assert "`t`" in md
    assert "| t | m |" in md
    assert "+1" in md  # the skill delta
