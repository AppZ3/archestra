# skills-eval — SkillsBench skill/sandbox smoke-eval

A lightweight, **internal** eval that drives Archestra's real HTTP surface end-to-end to smoke-test
the **skill + sandbox** pipeline: it uploads a task's skills, runs a conversation to completion with
a chosen model, reads the agent's output back out of the sandbox, and verifies it.

Two purposes:

1. **Smoke test** the skill + sandbox pipeline as a real client would (import skills → run the agent
   in its sandbox → read the result → verify), over HTTP — not in-process.
2. **Quick LLM read** — pass/fail per model, with vs. without the task's skills. The delta is a rough
   skill-efficacy signal (instruction-level arms; see *Limitations*).

It reuses the zero-dependency `migration-kit` `ArchestraClient` (imported off `sys.path`, not
vendored) and extends it with the chat-driving and read-only-sandbox calls the eval needs.

Tasks are vendored verbatim from [SkillsBench](https://github.com/benchflow-ai/skillsbench) under
`tasks/<id>/upstream/` (Apache-2.0; see each task's `NOTICE`) and adapted at run time.

## How it works

```
seed agent + skills (enable_skill_defaults)
  → create conversation (gives a conversationId → a per-conversation skill sandbox)
  → run_chat: send the instruction + input data as a chat file-part
       (auto-stages into /home/sandbox/attachments/ on the agent's first run_command)
       → server-side model+tool loop runs to completion in the sandbox
  → read_sandbox_file(/home/sandbox/report.json)   ← the one new backend route (read-only)
  → verify the report in an isolated uv env in the harness (the verifier never enters the sandbox)
```

The verifier and oracle run **in the harness**, never in the sandbox, so the agent cannot read or
game them. The only backend addition is `GET /api/skill-sandbox/conversations/:conversationId/file?path=…`:
it runs no command (so it cannot alter the agent's work), materializing the conversation's sandbox to
read a file the agent wrote. Like `download_file`, materializing may stage pending chat attachments and
it records the read bytes as an artifact row.

## Prerequisites (live run)

- A running instance with the skill sandbox enabled. In `platform/.env`:
  `ARCHESTRA_CODE_RUNTIME_ENABLED=true`, then `tilt up` (deploys the Dagger engine). For heavier
  tasks, raise `ARCHESTRA_SKILLS_SANDBOX_CPU_LIMIT_SECONDS` / `…_MEMORY_LIMIT_BYTES`.
- A configured provider key and a synced model row for the model you pass (e.g. `claude-sonnet-4-6`).
- Local `uv` (the harness builds the verifier's dependency environment with it).

## Run

```bash
export ARCHESTRA_BASE_URL=http://localhost:9000
export ARCHESTRA_API_KEY=<minted key>     # or pass --email/--password to sign in + mint

# full eval, both arms, one model:
uv run run.py --task bike-rebalance --model claude-sonnet-4-6 --arm both

# fidelity gate only (no agent): run the task's oracle, confirm it passes the verifier:
uv run run.py --task bike-rebalance --gate-only
```

`--model` is repeatable. The report (a `{task × model × arm}` pass matrix + skill delta) prints to
stdout, or to `--out report.md`.

## Tests

CI runs **only the offline** suite (the live eval needs a real instance + provider keys):

```bash
uv run --group dev ruff check .
uv run --group dev ty check
uv run --group dev pytest -q
```

These cover the harness logic with real components (no mocks): chat-stream parsing against a stdlib
HTTP server, task adaptation, verification orchestration (incl. a negative fixture), and report
aggregation. `bike-rebalance`'s real pyscipopt verifier and the fidelity gate run live only.

## Limitations

- **Arms are instruction-level.** The with/without-skill distinction is conveyed in the prompt, not
  enforced by tool assignment. Rigorous isolation (per-arm tool assignment, or a fresh instance per
  arm) is future work; treat the delta as a rough signal, not a measurement.
- **Not leaderboard-comparable.** A maintained fork of a SkillsBench subset, not the full benchmark.
- **`bike-rebalance` needs `pyscipopt`** both in the sandbox (the agent solves a SCIP MIP) and in the
  harness verifier env. If the sandbox can't install it, that's a real finding the smoke surfaces.
- **Seeding is idempotent by name.** A skill that already exists (by name) is reused as-is, and a
  model name resolves to the first matching row. Run against a fresh instance for a clean signal;
  against a dirty one the harness may reuse stale skill content.
