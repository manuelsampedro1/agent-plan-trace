# AGENTS.md

## Contract

- Keep this repo dependency-free and runnable with the Python standard library.
- Prefer small, explicit heuristics over opaque scoring.
- Do not add network calls, telemetry, secrets, or generated filler.
- Update tests when scoring, parsing, or report semantics change.

## Verification

Run before closeout:

```sh
make test
make lint
make build
make smoke
```

If a change affects CLI behavior, also run a direct command against the examples.

## Scope

This project audits plan traceability. It should not become a full project
manager, CI parser, or LLM grader.
