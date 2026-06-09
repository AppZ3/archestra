# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""result contract + report aggregation: the {task × model × arm} matrix and skill delta.

kept free of any I/O so it builds + tests offline. an `Arm` is one agent attempt with vs.
without the task's skills mounted; the with-minus-without delta is the skill-efficacy signal.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Arm = Literal["without_skill", "with_skill"]
ARMS: tuple[Arm, ...] = ("without_skill", "with_skill")


@dataclass(frozen=True)
class GateResult:
    """fidelity gate: the task's own oracle must reproduce a verifier-passing solution."""

    task_id: str
    passed: bool
    detail: str


@dataclass(frozen=True)
class ArmRunResult:
    """one agent attempt at a task under a given model + arm."""

    task_id: str
    model: str
    arm: Arm
    verifier_passed: bool
    finish_reason: str | None
    tool_call_count: int
    agent_error: str | None
    total_tokens: int | None


@dataclass(frozen=True)
class ReportRow:
    task_id: str
    model: str
    without_skill: bool | None
    with_skill: bool | None

    @property
    def delta(self) -> int | None:
        """with-minus-without pass, or None if either arm wasn't run."""
        if self.without_skill is None or self.with_skill is None:
            return None
        return int(self.with_skill) - int(self.without_skill)


def build_report(results: list[ArmRunResult]) -> list[ReportRow]:
    """fold per-arm results into one row per (task, model). raises on a duplicate cell -- a
    repeated (task, model, arm) would silently overwrite and hide a double-run bug."""
    cells: dict[tuple[str, str, Arm], bool] = {}
    for r in results:
        key = (r.task_id, r.model, r.arm)
        if key in cells:
            raise ValueError(f"duplicate result for {key}")
        cells[key] = r.verifier_passed

    pairs = sorted({(r.task_id, r.model) for r in results})
    return [
        ReportRow(
            task_id=task_id,
            model=model,
            without_skill=cells.get((task_id, model, "without_skill")),
            with_skill=cells.get((task_id, model, "with_skill")),
        )
        for task_id, model in pairs
    ]


def render_markdown(rows: list[ReportRow], gate: list[GateResult] | None = None) -> str:
    """render the matrix as markdown: a fidelity-gate section + the task×model×arm table."""
    lines: list[str] = ["# SkillsBench eval results", ""]

    if gate:
        lines += ["## Fidelity gate", ""]
        for g in gate:
            lines.append(f"- {_check(g.passed)} `{g.task_id}` — {g.detail}")
        lines.append("")

    lines += [
        "## Pass matrix (with vs. without skill)",
        "",
        "| task | model | without skill | with skill | skill delta |",
        "| --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        lines.append(
            f"| {row.task_id} | {row.model} | {_cell(row.without_skill)} | "
            f"{_cell(row.with_skill)} | {_delta(row.delta)} |"
        )
    return "\n".join(lines) + "\n"


def _check(passed: bool) -> str:
    return "✅ PASS" if passed else "❌ FAIL"


def _cell(value: bool | None) -> str:
    if value is None:
        return "—"
    return "✅" if value else "❌"


def _delta(value: int | None) -> str:
    if value is None:
        return "—"
    return f"+{value}" if value > 0 else str(value)
