# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""skills-eval runner: drive the real Archestra HTTP surface to smoke-test the skill sandbox.

per task × model × arm: open a conversation, send the task instruction (with the input data as a
chat file-part), let the server-side agent loop run to completion in its skill sandbox, read the
agent's output back via the read-only sandbox route, and verify it in the harness.

LIVE-ONLY: this talks to a running instance (`tilt up`, sandbox flag on) with real provider keys;
it is not part of the offline unit suite. See README.md. The harness logic it composes
(client streaming, adaptation, verification, reporting) is unit-tested separately.

  export ARCHESTRA_BASE_URL=http://localhost:9000
  export ARCHESTRA_API_KEY=<minted key>
  uv run run.py --task bike-rebalance --model claude-sonnet-4-6 --arm both
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Mapping
from pathlib import Path

# reuse the migration-kit zero-dependency client by importing it off sys.path (no extraction);
# tests get this via tests/conftest.py, direct execution gets it here.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "migration-kit" / "scripts"))

from archestra_client import AgentCreate, ArchestraApiError, SkillCreate, SkillFile
from contracts import JsonValue
from eval_client import EvalClient, FilePart
from results import ARMS, Arm, ArmRunResult, GateResult, build_report, render_markdown
from task_configs import TASKS
from tasks import AdaptedSkill, AdaptedTask, FsUpstream, TaskConfig, adapt_task
from verify import run_gate, run_verifier

logger = logging.getLogger(__name__)

_EVAL_AGENT_NAME = "skills-eval-agent"


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = _parse_args(argv)
    config = TASKS[args.task]
    adapted = adapt_task(config, FsUpstream(config.upstream_dir))

    with _connect(args) as client:
        if args.gate_only:
            gate = _run_fidelity_gate(config)
            print(render_markdown([], [gate]))
            return 0 if gate.passed else 1

        agent_id = _ensure_agent(client)
        _ensure_sandbox_tools(client, agent_id)
        _ensure_skills(client, adapted.skills)
        client.enable_skill_defaults()

        results: list[ArmRunResult] = []
        for model_name in args.model:
            model_id, api_key_id = _resolve_model(client, model_name)
            for arm in args.arm:
                logger.info("running %s / %s / %s", args.task, model_name, arm)
                results.append(
                    _run_arm(client, agent_id, model_name, model_id, api_key_id, adapted, arm, config)
                )

    report = render_markdown(build_report(results))
    if args.out:
        args.out.write_text(report, encoding="utf-8")
        logger.info("wrote report to %s", args.out)
    else:
        print(report)
    return 0 if all(r.verifier_passed for r in results) else 1


# === orchestration ===


def _run_arm(client: EvalClient, agent_id: str, model_name: str, model_id: str,
             api_key_id: str | None, adapted: AdaptedTask, arm: Arm,
             config: TaskConfig) -> ArmRunResult:
    conversation = client.create_conversation(
        agent_id, title=f"{adapted.id}/{arm}", model_id=model_id, chat_api_key_id=api_key_id
    )
    conversation_id = require_str(conversation, "id")
    instruction = f"{_arm_preamble(arm)}\n\n{adapted.instruction}"
    files = tuple(
        FilePart(filename=f.filename, mime_type=f.mime_type, data=f.content)
        for f in adapted.agent_files
    )

    run = client.run_chat(conversation_id, text=instruction, files=files)

    verifier_passed = False
    try:
        report_bytes = client.read_sandbox_file(conversation_id, config.output_path)
    except ArchestraApiError as exc:
        # the agent never wrote the output file (or the run failed) -> a failed task, recorded.
        logger.info("  no output at %s: %s", config.output_path, exc.status)
    else:
        outcome = run_verifier(config.verifier, config.upstream_dir, report_bytes)
        verifier_passed = outcome.passed
        if not verifier_passed:
            logger.info("  verifier failed (exit %s)", outcome.exit_code)

    return ArmRunResult(
        task_id=adapted.id, model=model_name, arm=arm,
        verifier_passed=verifier_passed, finish_reason=run.finish_reason,
        tool_call_count=len(run.tool_calls), agent_error=run.stream_error,
        total_tokens=run.total_tokens,
    )


def _run_fidelity_gate(config: TaskConfig) -> GateResult:
    outcome = run_gate(config.verifier, config.upstream_dir)
    detail = (
        "oracle reproduces a verifier-passing solution"
        if outcome.passed
        else f"oracle output failed the verifier (exit {outcome.exit_code})"
    )
    return GateResult(task_id=config.id, passed=outcome.passed, detail=detail)


# === seeding ===


def _connect(args: argparse.Namespace) -> EvalClient:
    client = EvalClient(args.base_url, api_key=args.api_key)
    client.wait_ready()
    if args.api_key is None:
        if not (args.email and args.password):
            raise SystemExit("set ARCHESTRA_API_KEY, or pass --email and --password to sign in")
        client.sign_in(args.email, args.password)
        client.mint_api_key("skills-eval")
    return client


def _ensure_agent(client: EvalClient) -> str:
    existing = client.list_agents(name=_EVAL_AGENT_NAME)
    for agent in existing:
        if agent.get("name") == _EVAL_AGENT_NAME:
            return require_str(agent, "id")
    created = client.create_agent(
        AgentCreate(
            name=_EVAL_AGENT_NAME, scope="org", agentType="agent",
            systemPrompt="You are an expert software engineer completing a benchmark task.",
        )
    )
    return require_str(created, "id")


# the sandbox MCP tools the agent needs to do work in its sandbox. they are NOT auto-attached
# to a chat agent (CLAUDE.md: archestra tools must be explicitly assigned), so the eval assigns
# them; skill tools (list/activate/read) are handled separately by enable_skill_defaults.
_SANDBOX_TOOL_SHORT_NAMES = ("run_command", "upload_file", "download_file")


def _ensure_sandbox_tools(client: EvalClient, agent_id: str) -> None:
    """assign the archestra sandbox tools to the eval agent (idempotent via bulk-assign)."""
    # match the exact archestra-prefixed names, not just the suffix, so a same-named tool from
    # another MCP server (e.g. github__run_command) can't be mistaken for the sandbox tool.
    wanted: dict[str, str] = {f"archestra__{short}": short for short in _SANDBOX_TOOL_SHORT_NAMES}
    resolved: dict[str, str] = {}
    for tool in client.list_tools():
        name = tool.get("name")
        tool_id = tool.get("id")
        if not isinstance(name, str) or not isinstance(tool_id, str):
            continue
        short = wanted.get(name)
        if short is not None:
            resolved[short] = tool_id

    missing = [short for short in _SANDBOX_TOOL_SHORT_NAMES if short not in resolved]
    if missing:
        raise SystemExit(
            f"sandbox tools {missing} not found; is the skill sandbox enabled on this instance?"
        )
    assignments: list[dict[str, JsonValue]] = [
        {"agentId": agent_id, "toolId": tool_id} for tool_id in resolved.values()
    ]
    result = client.bulk_assign_tools(assignments)
    failed = result.get("failed")
    if isinstance(failed, list) and failed:
        raise SystemExit(f"failed to assign sandbox tools to the eval agent: {failed}")


def _ensure_skills(client: EvalClient, skills: tuple[AdaptedSkill, ...]) -> None:
    """create each task skill idempotently (skip if a skill with that name already exists)."""
    existing = {s.get("name") for s in client.list_skills()}
    for skill in skills:
        if skill.name in existing:
            continue
        client.create_skill(
            SkillCreate(
                content=skill.skill_markdown,
                scope="org",
                files=[SkillFile(path=path, content=_as_text(data)) for path, data in skill.files],
            )
        )


def _resolve_model(client: EvalClient, model_name: str) -> tuple[str, str | None]:
    """resolve a provider model name (e.g. claude-sonnet-4-6) to its UUID + a linked api-key id."""
    for model in client.list_models():
        if model.get("modelId") == model_name:
            api_keys = model.get("apiKeys")
            api_key_id = None
            if isinstance(api_keys, list) and api_keys and isinstance(api_keys[0], dict):
                raw = api_keys[0].get("id")
                api_key_id = raw if isinstance(raw, str) else None
            if api_key_id is None:
                raise SystemExit(
                    f"model {model_name!r} has no linked provider api key; add one in the instance"
                )
            return require_str(model, "id"), api_key_id
    raise SystemExit(f"model {model_name!r} not found; sync the provider's models first")


# === helpers ===


def _arm_preamble(arm: Arm) -> str:
    # smoke-test-grade arm distinction (instruction-level). Rigorous isolation (per-arm tool
    # assignment or fresh instances) is future work; see README.
    if arm == "with_skill":
        return "Use the available Archestra skills (list and activate them) to help you."
    return "Solve this using only your own knowledge and the sandbox tools; do not use any skills."


def _as_text(data: bytes) -> str:
    return data.decode("utf-8")


def require_str(obj: Mapping[str, object], key: str) -> str:
    value = obj.get(key)
    if not isinstance(value, str):
        raise ArchestraApiError("GET", key, 0, f"expected string field {key!r}, got {value!r}")
    return value


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="SkillsBench skill/sandbox smoke-eval.")
    parser.add_argument("--base-url", default=os.environ.get("ARCHESTRA_BASE_URL", "http://localhost:9000"))
    parser.add_argument("--api-key", default=os.environ.get("ARCHESTRA_API_KEY"))
    parser.add_argument("--email", default=os.environ.get("ARCHESTRA_AUTH_ADMIN_EMAIL"))
    parser.add_argument("--password", default=os.environ.get("ARCHESTRA_AUTH_ADMIN_PASSWORD"))
    parser.add_argument("--task", choices=sorted(TASKS), default="bike-rebalance")
    parser.add_argument("--model", action="append", help="provider model name (repeatable)")
    parser.add_argument("--arm", choices=[*ARMS, "both"], default="both")
    parser.add_argument("--gate-only", action="store_true", help="run only the fidelity gate")
    parser.add_argument("--out", type=_path, help="write the markdown report here (default: stdout)")
    args = parser.parse_args(argv)
    if not args.model:
        args.model = ["claude-sonnet-4-6"]
    args.arm = list(ARMS) if args.arm == "both" else [args.arm]
    return args


def _path(value: str) -> Path:
    return Path(value)


if __name__ == "__main__":
    sys.exit(main())
