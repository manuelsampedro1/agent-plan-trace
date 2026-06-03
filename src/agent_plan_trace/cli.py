from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable, Sequence


STOPWORDS = {
    "about",
    "actual",
    "after",
    "agent",
    "also",
    "and",
    "before",
    "build",
    "check",
    "code",
    "commit",
    "current",
    "done",
    "final",
    "for",
    "from",
    "have",
    "into",
    "local",
    "make",
    "new",
    "now",
    "repo",
    "repository",
    "run",
    "state",
    "step",
    "task",
    "test",
    "that",
    "the",
    "this",
    "to",
    "update",
    "verify",
    "with",
    "work",
}

VERIFY_TERMS = {
    "test",
    "tests",
    "verify",
    "verification",
    "lint",
    "build",
    "smoke",
    "ci",
    "flightcheck",
    "audit",
    "check",
}

DONE_CLAIMS = (
    "done",
    "complete",
    "completed",
    "finished",
    "ready",
    "shipped",
    "resolved",
    "all set",
)

ALL_TESTS_CLAIMS = (
    "all tests passed",
    "tests passed",
    "test suite passed",
    "verification passed",
    "checks passed",
)

HIGH_RISK_PATH_MARKERS = (
    ".github/workflows/",
    "scripts/",
    "package.json",
    "pyproject.toml",
    "setup.py",
    "requirements.txt",
    "Dockerfile",
    "AGENTS.md",
    "DECISIONS.md",
)


@dataclass(frozen=True)
class PlanItem:
    status: str
    step: str
    source_line: int | None = None


@dataclass(frozen=True)
class ChangedFile:
    path: str
    added: int = 0
    removed: int = 0


@dataclass(frozen=True)
class Issue:
    severity: str
    code: str
    message: str
    item: str | None = None


@dataclass(frozen=True)
class ProofPacketTrace:
    path: str
    status: str
    verdict: str
    changed_files: list[str]
    checks: list[str]
    issues: list[Issue]


@dataclass(frozen=True)
class Report:
    status: str
    score: int
    summary: dict[str, int]
    plan_items: list[PlanItem]
    changed_files: list[ChangedFile]
    proof_packets: list[ProofPacketTrace]
    issues: list[Issue]
    evidence: dict[str, bool | int]


def normalize_status(value: str | None) -> str:
    if value is None:
        return "unknown"
    if value == " ":
        return "pending"
    status = value.lower().strip().replace("-", "_")
    aliases = {
        "x": "completed",
        "done": "completed",
        "complete": "completed",
        "completed": "completed",
        "pass": "completed",
        " ": "pending",
        "todo": "pending",
        "open": "pending",
        "pending": "pending",
        "~": "in_progress",
        ".": "in_progress",
        "doing": "in_progress",
        "progress": "in_progress",
        "in_progress": "in_progress",
        "blocked": "blocked",
        "!": "blocked",
    }
    return aliases.get(status, "unknown")


def parse_plan(text: str) -> list[PlanItem]:
    stripped = text.strip()
    if not stripped:
        return []
    parsed = parse_json_plan(stripped)
    if parsed is not None:
        return parsed
    return parse_markdown_plan(text)


def parse_json_plan(text: str) -> list[PlanItem] | None:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return None
    if isinstance(payload, dict):
        if isinstance(payload.get("plan"), list):
            raw_items = payload["plan"]
        elif isinstance(payload.get("items"), list):
            raw_items = payload["items"]
        else:
            raw_items = [payload]
    elif isinstance(payload, list):
        raw_items = payload
    else:
        return []

    items: list[PlanItem] = []
    for idx, raw in enumerate(raw_items, start=1):
        if isinstance(raw, str):
            items.append(PlanItem(status="unknown", step=raw.strip(), source_line=idx))
        elif isinstance(raw, dict):
            step = str(raw.get("step") or raw.get("task") or raw.get("title") or "").strip()
            if step:
                items.append(
                    PlanItem(
                        status=normalize_status(str(raw.get("status", ""))),
                        step=step,
                        source_line=idx,
                    )
                )
    return items


def parse_markdown_plan(text: str) -> list[PlanItem]:
    items: list[PlanItem] = []
    checkbox = re.compile(r"^\s*[-*]\s+\[(?P<mark>[xX ~.!-])\]\s+(?P<step>.+?)\s*$")
    labeled = re.compile(
        r"^\s*[-*]\s+(?P<status>completed|done|pending|todo|in[-_ ]progress|blocked)\s*[:|-]\s*(?P<step>.+?)\s*$",
        re.IGNORECASE,
    )
    numbered = re.compile(r"^\s*\d+[.)]\s+(?P<step>.+?)\s*$")

    for line_no, line in enumerate(text.splitlines(), start=1):
        match = checkbox.match(line)
        if match:
            items.append(
                PlanItem(
                    status=normalize_status(match.group("mark")),
                    step=clean_step(match.group("step")),
                    source_line=line_no,
                )
            )
            continue
        match = labeled.match(line)
        if match:
            items.append(
                PlanItem(
                    status=normalize_status(match.group("status")),
                    step=clean_step(match.group("step")),
                    source_line=line_no,
                )
            )
            continue
        match = numbered.match(line)
        if match:
            items.append(
                PlanItem(status="unknown", step=clean_step(match.group("step")), source_line=line_no)
            )
    return [item for item in items if item.step]


def clean_step(step: str) -> str:
    return re.sub(r"\s+", " ", step).strip()


def parse_diff(text: str) -> list[ChangedFile]:
    files: dict[str, ChangedFile] = {}
    current: str | None = None
    added = 0
    removed = 0

    def flush() -> None:
        nonlocal added, removed, current
        if current:
            existing = files.get(current)
            if existing:
                files[current] = ChangedFile(current, existing.added + added, existing.removed + removed)
            else:
                files[current] = ChangedFile(current, added, removed)
        current = None
        added = 0
        removed = 0

    for line in text.splitlines():
        if line.startswith("diff --git "):
            flush()
            parts = line.split()
            if len(parts) >= 4:
                current = normalize_diff_path(parts[3])
            continue
        if line.startswith("+++ ") and current is None:
            current = normalize_diff_path(line[4:].strip())
            continue
        if line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            removed += 1
    flush()
    return sorted(files.values(), key=lambda item: item.path)


def normalize_diff_path(path: str) -> str:
    path = path.strip()
    if path.startswith("b/") or path.startswith("a/"):
        return path[2:]
    return path


def tokenize(text: str) -> set[str]:
    words = {
        word.lower()
        for word in re.findall(r"[a-zA-Z][a-zA-Z0-9_-]{2,}", text)
        if len(word) >= 3
    }
    return {word for word in words if word not in STOPWORDS}


def path_tokens(path: str) -> set[str]:
    return tokenize(path.replace("/", " ").replace(".", " ").replace("_", " ").replace("-", " "))


def has_command_evidence(commands_text: str, terms: Iterable[str]) -> bool:
    lower = commands_text.lower()
    return any(term in lower for term in terms)


def command_success_present(commands_text: str) -> bool:
    lower = commands_text.lower()
    return any(
        marker in lower
        for marker in (
            "exit code 0",
            "process exited with code 0",
            "passed",
            "success",
            "ok",
            "completed success",
        )
    )


def proof_packet_success_present(proof_packets: Sequence[ProofPacketTrace]) -> bool:
    return any(
        packet.status == "pass"
        and packet.verdict == "complete"
        and any(check.startswith("pass:") for check in packet.checks)
        for packet in proof_packets
    )


def proof_packet_has_check(proof_packets: Sequence[ProofPacketTrace], terms: Iterable[str]) -> bool:
    lower = "\n".join(check for packet in proof_packets if packet.status == "pass" for check in packet.checks).lower()
    return any(term in lower for term in terms)


def closeout_claims_done(closeout_text: str) -> bool:
    lower = closeout_text.lower()
    return any(claim in lower for claim in DONE_CLAIMS)


def closeout_claims_tests(closeout_text: str) -> bool:
    lower = closeout_text.lower()
    return any(claim in lower for claim in ALL_TESTS_CLAIMS)


def is_high_risk_path(path: str) -> bool:
    return any(marker in path for marker in HIGH_RISK_PATH_MARKERS)


def audit_proof_packet(path: Path, diff_files: Sequence[ChangedFile]) -> ProofPacketTrace:
    issues: list[Issue] = []
    verdict = ""
    changed_files: list[str] = []
    checks: list[str] = []

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        return ProofPacketTrace(
            path=str(path),
            status="fail",
            verdict="",
            changed_files=[],
            checks=[],
            issues=[Issue("high", "proof_packet.unreadable", f"Proof packet could not be read: {exc}")],
        )
    except json.JSONDecodeError as exc:
        return ProofPacketTrace(
            path=str(path),
            status="fail",
            verdict="",
            changed_files=[],
            checks=[],
            issues=[Issue("high", "proof_packet.invalid_json", f"Proof packet is not valid JSON: {exc}")],
        )

    if payload.get("schema_version") != "agent-proof-packet.v1":
        issues.append(
            Issue(
                "high",
                "proof_packet.wrong_schema",
                "Proof packet schema_version is not agent-proof-packet.v1.",
            )
        )

    verdict = str(payload.get("verdict", ""))
    if verdict != "complete":
        issues.append(
            Issue(
                "high",
                "proof_packet.incomplete",
                f"Proof packet verdict is {verdict or 'missing'}, not complete.",
            )
        )

    raw_changed_files = payload.get("changed_files")
    if not isinstance(raw_changed_files, list) or not raw_changed_files:
        issues.append(
            Issue(
                "high",
                "proof_packet.missing_changed_files",
                "Proof packet has no changed-file evidence.",
            )
        )
    else:
        for item in raw_changed_files:
            if isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"]:
                changed_files.append(item["path"].strip("./"))
            else:
                issues.append(
                    Issue(
                        "high",
                        "proof_packet.invalid_changed_file",
                        "Proof packet contains an invalid changed_files entry.",
                    )
                )

    raw_checks = payload.get("checks")
    check_statuses: list[str] = []
    if not isinstance(raw_checks, list) or not raw_checks:
        issues.append(Issue("high", "proof_packet.missing_checks", "Proof packet has no checks."))
    else:
        for item in raw_checks:
            if isinstance(item, dict):
                name = str(item.get("name", "")).strip()
                status = str(item.get("status", "")).strip()
                if name and status:
                    checks.append(f"{status}: {name}")
                    check_statuses.append(status)
                else:
                    issues.append(
                        Issue(
                            "high",
                            "proof_packet.invalid_check",
                            "Proof packet contains a nameless or statusless check.",
                        )
                    )
            else:
                issues.append(Issue("high", "proof_packet.invalid_check", "Proof packet contains an invalid check."))

    if check_statuses and any(status == "fail" for status in check_statuses):
        issues.append(Issue("high", "proof_packet.failing_checks", "Proof packet includes failing checks."))
    if not any(status == "pass" for status in check_statuses):
        issues.append(Issue("high", "proof_packet.no_passing_checks", "Proof packet has no passing checks."))

    missing_evidence = payload.get("missing_evidence")
    if isinstance(missing_evidence, list) and missing_evidence:
        issues.append(Issue("high", "proof_packet.missing_evidence", "Proof packet still has missing evidence."))
    open_questions = payload.get("open_questions")
    if isinstance(open_questions, list) and open_questions:
        issues.append(Issue("medium", "proof_packet.open_questions", "Proof packet still has open questions."))

    diff_file_set = {file.path for file in diff_files}
    packet_file_set = set(changed_files)
    if diff_file_set and packet_file_set and diff_file_set != packet_file_set:
        issues.append(
            Issue(
                "high",
                "proof_packet.diff_mismatch",
                "Proof packet changed files do not match the provided diff.",
            )
        )

    status = "fail" if any(issue.severity == "high" for issue in issues) else "pass"
    return ProofPacketTrace(str(path), status, verdict, changed_files, checks, issues)


def audit(
    plan_text: str,
    diff_text: str = "",
    commands_text: str = "",
    closeout_text: str = "",
    proof_packet_paths: Sequence[Path] = (),
) -> Report:
    plan_items = parse_plan(plan_text)
    changed_files = parse_diff(diff_text)
    proof_packets = [audit_proof_packet(path, changed_files) for path in proof_packet_paths]
    issues: list[Issue] = []
    for packet in proof_packets:
        issues.extend(
            Issue(issue.severity, issue.code, f"{packet.path}: {issue.message}", issue.item)
            for issue in packet.issues
        )
    if not changed_files and proof_packets:
        packet_paths = sorted({path for packet in proof_packets for path in packet.changed_files})
        changed_files = [ChangedFile(path) for path in packet_paths]

    completed = [item for item in plan_items if item.status == "completed"]
    pending = [item for item in plan_items if item.status in {"pending", "in_progress", "blocked"}]
    unknown = [item for item in plan_items if item.status == "unknown"]

    if not plan_items:
        issues.append(Issue("high", "plan.empty", "No plan items were found."))
    if unknown:
        issues.append(
            Issue(
                "low",
                "plan.unknown_status",
                f"{len(unknown)} plan item(s) have no explicit status.",
            )
        )
    if not completed and plan_items:
        issues.append(
            Issue(
                "medium",
                "plan.no_completed_items",
                "The plan has no completed items to trace against evidence.",
            )
        )

    evidence_text = "\n".join(
        [
            " ".join(file.path for file in changed_files),
            diff_text,
            commands_text,
            closeout_text,
            "\n".join(
                "\n".join(
                    [
                        packet.verdict,
                        " ".join(packet.changed_files),
                        " ".join(packet.checks),
                    ]
                )
                for packet in proof_packets
            ),
        ]
    ).lower()
    has_any_evidence = bool(diff_text.strip() or commands_text.strip() or closeout_text.strip() or proof_packets)
    if not has_any_evidence and completed:
        issues.append(
            Issue(
                "high",
                "evidence.missing",
                "Completed plan items were provided without diff, command, or closeout evidence.",
            )
        )

    for item in completed:
        terms = tokenize(item.step)
        if terms and has_any_evidence and not any(term in evidence_text for term in terms):
            issues.append(
                Issue(
                    "medium",
                    "plan.completed_without_matching_evidence",
                    "Completed item has no obvious matching evidence in diff, commands, closeout, or proof packets.",
                    item=item.step,
                )
            )
        if terms & VERIFY_TERMS and not (
            has_command_evidence(commands_text, VERIFY_TERMS)
            or proof_packet_has_check(proof_packets, VERIFY_TERMS)
        ):
            issues.append(
                Issue(
                    "high",
                    "verification.no_command",
                    "Verification-shaped completed item has no command or proof-packet evidence.",
                    item=item.step,
                )
            )

    if pending and closeout_claims_done(closeout_text):
        issues.append(
            Issue(
                "high",
                "closeout.pending_plan_items",
                "Closeout sounds complete while plan still has pending, in-progress, or blocked items.",
            )
        )

    if closeout_claims_tests(closeout_text) and not (
        (
            has_command_evidence(commands_text, {"test", "tests", "pytest", "unittest", "make test"})
            and command_success_present(commands_text)
        )
        or (
            proof_packet_has_check(proof_packets, {"test", "tests", "pytest", "unittest", "make test"})
            and proof_packet_success_present(proof_packets)
        )
    ):
        issues.append(
            Issue(
                "high",
                "closeout.tests_without_receipt",
                "Closeout claims tests passed without matching successful command evidence.",
            )
        )

    plan_and_closeout_text = f"{plan_text}\n{closeout_text}".lower()
    for file in changed_files:
        tokens = path_tokens(file.path)
        if tokens and not any(token in plan_and_closeout_text for token in tokens):
            severity = "medium" if is_high_risk_path(file.path) else "low"
            issues.append(
                Issue(
                    severity,
                    "diff.changed_file_unmentioned",
                    f"Changed file is not mentioned by plan or closeout: {file.path}",
                )
            )

    score = score_issues(issues)
    status = "pass" if score >= 80 and not any(issue.severity == "high" for issue in issues) else "fail"
    summary = {
        "total": len(plan_items),
        "completed": len(completed),
        "pending": len([item for item in plan_items if item.status == "pending"]),
        "in_progress": len([item for item in plan_items if item.status == "in_progress"]),
        "blocked": len([item for item in plan_items if item.status == "blocked"]),
        "unknown": len(unknown),
        "changed_files": len(changed_files),
        "proof_packets": len(proof_packets),
        "issues": len(issues),
    }
    evidence = {
        "has_diff": bool(diff_text.strip()),
        "has_commands": bool(commands_text.strip()),
        "has_closeout": bool(closeout_text.strip()),
        "has_proof_packets": bool(proof_packets),
        "command_success_present": command_success_present(commands_text),
        "proof_packet_success_present": proof_packet_success_present(proof_packets),
    }
    return Report(
        status=status,
        score=score,
        summary=summary,
        plan_items=plan_items,
        changed_files=changed_files,
        proof_packets=proof_packets,
        issues=issues,
        evidence=evidence,
    )


def score_issues(issues: Sequence[Issue]) -> int:
    score = 100
    penalties = {"high": 25, "medium": 12, "low": 4}
    for issue in issues:
        score -= penalties.get(issue.severity, 4)
    return max(0, score)


def report_to_dict(report: Report) -> dict[str, object]:
    return {
        "status": report.status,
        "score": report.score,
        "summary": report.summary,
        "plan_items": [asdict(item) for item in report.plan_items],
        "changed_files": [asdict(item) for item in report.changed_files],
        "proof_packets": [asdict(packet) for packet in report.proof_packets],
        "issues": [asdict(issue) for issue in report.issues],
        "evidence": report.evidence,
    }


def render_markdown(report: Report) -> str:
    lines = [
        "# Agent Plan Trace",
        "",
        f"Status: **{report.status}**",
        f"Score: **{report.score}/100**",
        "",
        "## Summary",
        "",
        f"- Plan items: {report.summary['total']}",
        f"- Completed: {report.summary['completed']}",
        f"- Pending: {report.summary['pending']}",
        f"- In progress: {report.summary['in_progress']}",
        f"- Blocked: {report.summary['blocked']}",
        f"- Changed files: {report.summary['changed_files']}",
        f"- Proof packets: {report.summary['proof_packets']}",
        f"- Issues: {report.summary['issues']}",
        "",
        "## Evidence",
        "",
        f"- Diff provided: {yes_no(bool(report.evidence['has_diff']))}",
        f"- Commands provided: {yes_no(bool(report.evidence['has_commands']))}",
        f"- Closeout provided: {yes_no(bool(report.evidence['has_closeout']))}",
        f"- Proof packets provided: {yes_no(bool(report.evidence['has_proof_packets']))}",
        f"- Command success marker: {yes_no(bool(report.evidence['command_success_present']))}",
        f"- Proof packet success marker: {yes_no(bool(report.evidence['proof_packet_success_present']))}",
    ]

    if report.changed_files:
        lines.extend(["", "## Changed Files", ""])
        for changed in report.changed_files:
            lines.append(f"- `{changed.path}` (+{changed.added}/-{changed.removed})")

    if report.proof_packets:
        lines.extend(["", "## Proof Packets", ""])
        for packet in report.proof_packets:
            lines.append(
                f"- `{packet.status}` `{packet.path}`: verdict `{packet.verdict or 'missing'}`, "
                f"{len(packet.changed_files)} files, {len(packet.checks)} checks"
            )

    lines.extend(["", "## Plan Items", ""])
    if report.plan_items:
        for item in report.plan_items:
            line_ref = f" line {item.source_line}" if item.source_line else ""
            lines.append(f"- `{item.status}`{line_ref}: {item.step}")
    else:
        lines.append("- No plan items found.")

    lines.extend(["", "## Issues", ""])
    if report.issues:
        for issue in report.issues:
            suffix = f" Item: {issue.item}" if issue.item else ""
            lines.append(f"- `{issue.severity}` `{issue.code}`: {issue.message}{suffix}")
    else:
        lines.append("- No issues found.")

    return "\n".join(lines) + "\n"


def yes_no(value: bool) -> str:
    return "yes" if value else "no"


def read_optional(path: str | None) -> str:
    if not path:
        return ""
    return Path(path).read_text(encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-plan-trace",
        description="Audit coding-agent plans against diffs, command evidence, and closeouts.",
    )
    parser.add_argument("plan", help="Markdown or JSON plan file.")
    parser.add_argument("--diff", help="Unified diff file.")
    parser.add_argument("--commands", help="Command log or transcript file.")
    parser.add_argument("--closeout", help="Final answer or closeout note file.")
    parser.add_argument(
        "--proof-packet",
        action="append",
        default=[],
        help="agent-proof-packet.v1 JSON file to trace against the plan. May be passed more than once.",
    )
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    parser.add_argument("--write-report", help="Write the rendered report to this path.")
    parser.add_argument("--min-score", type=int, default=80, help="Minimum passing score.")
    parser.add_argument(
        "--fail-on",
        choices=("none", "low", "medium", "high"),
        default="high",
        help="Fail when any issue at this severity or higher appears.",
    )
    return parser


def severity_rank(severity: str) -> int:
    return {"none": 99, "low": 1, "medium": 2, "high": 3}[severity]


def fails_severity_gate(issues: Sequence[Issue], fail_on: str) -> bool:
    if fail_on == "none":
        return False
    threshold = severity_rank(fail_on)
    return any(severity_rank(issue.severity) >= threshold for issue in issues)


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        plan_text = Path(args.plan).read_text(encoding="utf-8")
        diff_text = read_optional(args.diff)
        commands_text = read_optional(args.commands)
        closeout_text = read_optional(args.closeout)
    except OSError as exc:
        print(f"agent-plan-trace: {exc}", file=sys.stderr)
        return 2

    report = audit(
        plan_text,
        diff_text,
        commands_text,
        closeout_text,
        proof_packet_paths=[Path(path) for path in args.proof_packet],
    )
    if args.format == "json":
        output = json.dumps(report_to_dict(report), indent=2, sort_keys=True) + "\n"
    else:
        output = render_markdown(report)

    if args.write_report:
        try:
            Path(args.write_report).write_text(output, encoding="utf-8")
        except OSError as exc:
            print(f"agent-plan-trace: {exc}", file=sys.stderr)
            return 2
    else:
        sys.stdout.write(output)

    failed = report.score < args.min_score or fails_severity_gate(report.issues, args.fail_on)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
