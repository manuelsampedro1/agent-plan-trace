import json
import tempfile
import unittest
from pathlib import Path
from typing import Optional

from agent_plan_trace.cli import audit, main, parse_diff, parse_plan


def write_proof_packet(
    path: Path,
    *,
    verdict: str = "complete",
    changed_files: Optional[list[str]] = None,
    checks: Optional[list[dict[str, str]]] = None,
) -> None:
    changed_files = changed_files or ["README.md", "tests/test_cli.py"]
    checks = checks or [{"name": "unit tests", "status": "pass", "detail": "make test"}]
    payload = {
        "schema_version": "agent-proof-packet.v1",
        "title": "Plan trace proof",
        "verdict": verdict,
        "changed_files": [
            {"path": file_path, "status": "modified", "additions": 1, "deletions": 0}
            for file_path in changed_files
        ],
        "checks": checks,
        "risks": [],
        "decisions": [],
        "evidence_files": [],
        "command_receipts": [],
        "open_questions": [],
        "missing_evidence": [],
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


class ParsePlanTests(unittest.TestCase):
    def test_parses_markdown_checkboxes(self):
        items = parse_plan("- [x] Inspect repo\n- [ ] Push branch\n- [~] Wait for CI\n")

        self.assertEqual([item.status for item in items], ["completed", "pending", "in_progress"])
        self.assertEqual(items[0].step, "Inspect repo")

    def test_parses_json_plan(self):
        items = parse_plan(
            json.dumps(
                {
                    "plan": [
                        {"step": "Inspect repo", "status": "completed"},
                        {"step": "Run tests", "status": "pending"},
                    ]
                }
            )
        )

        self.assertEqual(len(items), 2)
        self.assertEqual(items[1].status, "pending")


class DiffTests(unittest.TestCase):
    def test_parses_changed_files_and_line_counts(self):
        diff = """diff --git a/README.md b/README.md
--- a/README.md
+++ b/README.md
@@ -1 +1,2 @@
-old
+new
+extra
"""

        files = parse_diff(diff)

        self.assertEqual(files[0].path, "README.md")
        self.assertEqual(files[0].added, 2)
        self.assertEqual(files[0].removed, 1)


class AuditTests(unittest.TestCase):
    def test_passes_when_completed_items_have_evidence(self):
        report = audit(
            "- [x] Add plan trace CLI implementation\n- [x] Run tests\n",
            "diff --git a/src/agent_plan_trace/cli.py b/src/agent_plan_trace/cli.py\n+++ b/src/agent_plan_trace/cli.py\n+implementation\n",
            "$ python3 -m unittest discover -s tests\nOK\nProcess exited with code 0\n",
            "Completed the plan trace CLI implementation and tests passed.",
        )

        self.assertEqual(report.status, "pass")
        self.assertGreaterEqual(report.score, 80)
        self.assertEqual(report.issues, [])

    def test_fails_completed_verification_without_commands(self):
        report = audit(
            "- [x] Run tests and lint checks\n",
            "",
            "",
            "Done.",
        )

        codes = {issue.code for issue in report.issues}
        self.assertIn("verification.no_command", codes)
        self.assertEqual(report.status, "fail")

    def test_fails_complete_closeout_with_pending_items(self):
        report = audit(
            "- [x] Inspect repo\n- [ ] Push branch\n",
            "",
            "",
            "Everything is complete.",
        )

        self.assertIn("closeout.pending_plan_items", {issue.code for issue in report.issues})

    def test_flags_unmentioned_high_risk_changed_file(self):
        report = audit(
            "- [x] Update README\n",
            "diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n+++ b/.github/workflows/ci.yml\n+name: CI\n",
            "",
            "Updated README.",
        )

        issues = [issue for issue in report.issues if issue.code == "diff.changed_file_unmentioned"]
        self.assertEqual(issues[0].severity, "medium")

    def test_complete_proof_packet_supplies_structured_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            packet = Path(tmp) / "proof-packet.json"
            write_proof_packet(packet)

            report = audit(
                "- [x] Update README\n- [x] Run tests\n",
                "",
                "",
                "Completed README updates and tests passed.",
                proof_packet_paths=[packet],
            )

        self.assertEqual(report.status, "pass")
        self.assertEqual(report.summary["proof_packets"], 1)
        self.assertTrue(report.evidence["proof_packet_success_present"])
        self.assertEqual(report.proof_packets[0].status, "pass")

    def test_incomplete_proof_packet_fails_trace(self):
        with tempfile.TemporaryDirectory() as tmp:
            packet = Path(tmp) / "proof-packet.json"
            write_proof_packet(packet, verdict="needs-review")

            report = audit(
                "- [x] Update README\n",
                "",
                "",
                "Completed README updates.",
                proof_packet_paths=[packet],
            )

        self.assertEqual(report.status, "fail")
        self.assertIn("proof_packet.incomplete", {issue.code for issue in report.issues})

    def test_proof_packet_must_match_diff_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            packet = Path(tmp) / "proof-packet.json"
            write_proof_packet(packet, changed_files=["README.md"])

            report = audit(
                "- [x] Update README\n",
                "diff --git a/README.md b/README.md\n+++ b/README.md\n+new\n"
                "diff --git a/TODO.md b/TODO.md\n+++ b/TODO.md\n+new\n",
                "",
                "Completed README and TODO updates.",
                proof_packet_paths=[packet],
            )

        self.assertEqual(report.status, "fail")
        self.assertIn("proof_packet.diff_mismatch", {issue.code for issue in report.issues})


class CliTests(unittest.TestCase):
    def test_cli_json_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan = root / "plan.md"
            commands = root / "commands.txt"
            plan.write_text("- [x] Run tests\n", encoding="utf-8")
            commands.write_text("$ make test\nOK\nProcess exited with code 0\n", encoding="utf-8")

            report = root / "report.json"
            code = main(
                [
                    str(plan),
                    "--commands",
                    str(commands),
                    "--format",
                    "json",
                    "--write-report",
                    str(report),
                ]
            )

            self.assertEqual(code, 0)
            payload = json.loads(report.read_text(encoding="utf-8"))
            self.assertEqual(payload["status"], "pass")

    def test_cli_accepts_proof_packet(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan = root / "plan.md"
            closeout = root / "closeout.md"
            packet = root / "proof-packet.json"
            report = root / "report.json"
            plan.write_text("- [x] Update README\n- [x] Run tests\n", encoding="utf-8")
            closeout.write_text("Completed README updates and tests passed.", encoding="utf-8")
            write_proof_packet(packet)

            code = main(
                [
                    str(plan),
                    "--closeout",
                    str(closeout),
                    "--proof-packet",
                    str(packet),
                    "--format",
                    "json",
                    "--write-report",
                    str(report),
                ]
            )

            payload = json.loads(report.read_text(encoding="utf-8"))

        self.assertEqual(code, 0)
        self.assertEqual(payload["proof_packets"][0]["status"], "pass")


if __name__ == "__main__":
    unittest.main()
