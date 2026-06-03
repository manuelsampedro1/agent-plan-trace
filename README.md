# Agent Plan Trace

Audit an agent plan against real execution evidence before a handoff or closeout
claims the work is complete.

Coding agents often maintain a plan while they work, but reviewers usually see a
final answer, a diff, and maybe a few commands. `agent-plan-trace` checks whether
completed plan items have nearby evidence, whether verification-shaped steps
were actually backed by commands, and whether the final closeout ignores pending
or in-progress work.

It is intentionally local-first and dependency-free.

## What It Checks

- Completed plan items without matching evidence in diffs, commands, or closeout.
- Pending or in-progress items when the closeout sounds fully complete.
- Verification, build, test, lint, smoke, or CI steps without command or proof-packet evidence.
- Optional `agent-proof-packet.v1` proof packets that must be complete and
  aligned with the provided diff before they can support plan evidence.
- Changed files that are never mentioned by the plan or closeout.
- Closeout claims like "all tests passed" without matching command output.
- Empty or weak plans that cannot support a reviewer-facing completion claim.

## Install

```sh
python3 -m pip install .
```

For local development:

```sh
make test
make lint
make build
make smoke
```

## Usage

```sh
agent-plan-trace examples/agent-plan.md \
  --diff examples/sample.diff \
  --commands examples/commands.txt \
  --closeout examples/closeout.md
```

Use a proof packet as structured evidence:

```sh
agent-plan-trace examples/agent-plan.md \
  --diff examples/sample.diff \
  --closeout examples/closeout.md \
  --proof-packet examples/proof-packet.json
```

When both `--diff` and `--proof-packet` are provided, the proof packet's changed
files must match the diff. Incomplete packets, missing evidence, failing checks,
or mismatched changed files create high-severity issues.

Strict gate:

```sh
agent-plan-trace examples/agent-plan.md \
  --diff examples/sample.diff \
  --commands examples/commands.txt \
  --closeout examples/closeout.md \
  --min-score 90 \
  --fail-on medium
```

JSON output for automation:

```sh
agent-plan-trace examples/agent-plan.md \
  --diff examples/sample.diff \
  --commands examples/commands.txt \
  --closeout examples/closeout.md \
  --format json
```

## Plan Format

Markdown task lists are supported:

```md
- [x] Inspect repository state
- [x] Update README and TODO
- [x] Run tests
- [ ] Push branch
```

JSON plans are also supported:

```json
{
  "plan": [
    {"step": "Inspect repository state", "status": "completed"},
    {"step": "Run tests", "status": "completed"}
  ]
}
```

Recognized statuses: `completed`, `pending`, `in_progress`, `blocked`, and
`unknown`.

## Exit Codes

- `0`: Plan trace passed the configured gates.
- `1`: Score or issue-severity gate failed.
- `2`: Input or usage error.

## Why This Exists

Plans are useful only when they stay attached to evidence. This tool gives a
reviewer a small, inspectable check between "the agent says the plan is done"
and "the work is actually ready."
