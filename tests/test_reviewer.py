"""Unit tests for lib.reviewer including second-opinion cross-family integration."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

WORKTREE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKTREE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKTREE_ROOT))

from lib.reviewer import parse_second_opinion_verdict, run_adversarial_review


def _init_git_repo_with_commit(root: Path, filename: str = "app.py", content: str = "x = 1\n") -> str:
    subprocess.run(["git", "init", "-b", "feat/test"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=root, check=True)
    (root / filename).write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=root, check=True, capture_output=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, text=True, capture_output=True, check=True).stdout.strip()


def _commit_change(root: Path, filename: str, content: str, msg: str = "update") -> str:
    (root / filename).write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(["git", "commit", "-m", msg], cwd=root, check=True, capture_output=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, text=True, capture_output=True, check=True).stdout.strip()


class TestParseSecondOpinionVerdict(unittest.TestCase):
    def test_accept_with_none_blockers(self) -> None:
        raw = (
            "# Second-Opinion Review (2026-12-21T07:00:00Z)\n\n"
            "## Reviewer: `claude` (exit=0)\n\n"
            "OPERATOR_VERDICT: ACCEPT\n\n"
            "### Blockers (Must Fix Before Merge/Deploy)\n"
            "- None.\n\n"
            "### Risks & Blind Spots\n"
            "- Minor timeout risk.\n"
        )
        out = parse_second_opinion_verdict(raw)
        self.assertEqual(out["verdict"], "APPROVED")
        self.assertEqual(out["operator_verdicts"], ["ACCEPT"])
        self.assertEqual(out["findings"], [])

    def test_reject_extracts_blocker_bullets_only(self) -> None:
        raw = (
            "## Reviewer: `claude` (exit=0)\n\n"
            "OPERATOR_VERDICT: REJECT\n\n"
            "### Blockers (Must Fix Before Merge/Deploy)\n"
            "- SQL injection in query builder\n"
            "- Missing null check on auth token\n\n"
            "### Risks & Blind Spots\n"
            "- Not a blocker item\n"
        )
        out = parse_second_opinion_verdict(raw)
        self.assertEqual(out["verdict"], "REJECTED")
        self.assertEqual(out["operator_verdicts"], ["REJECT"])
        self.assertEqual(
            out["findings"],
            ["SQL injection in query builder", "Missing null check on auth token"],
        )

    def test_revise_maps_to_rejected(self) -> None:
        raw = "OPERATOR_VERDICT: REVISE\n\n### Blockers\n- Add regression test\n"
        out = parse_second_opinion_verdict(raw)
        self.assertEqual(out["verdict"], "REJECTED")
        self.assertEqual(out["findings"], ["Add regression test"])

    def test_multi_provider_mixed_verdict_fails_closed(self) -> None:
        raw = (
            "## Reviewer: `claude` (exit=0)\n\n"
            "OPERATOR_VERDICT: ACCEPT\n\n"
            "### Blockers\n- None.\n\n"
            "## Reviewer: `codex` (exit=0)\n\n"
            "OPERATOR_VERDICT: REVISE\n\n"
            "### Blockers\n- Race condition in lock acquisition\n"
        )
        out = parse_second_opinion_verdict(raw)
        self.assertEqual(out["verdict"], "REJECTED")
        self.assertEqual(out["operator_verdicts"], ["ACCEPT", "REVISE"])
        self.assertEqual(out["findings"], ["Race condition in lock acquisition"])

    def test_missing_verdict_fails_closed(self) -> None:
        out = parse_second_opinion_verdict("Random unformatted error output")
        self.assertEqual(out["verdict"], "REJECTED")
        self.assertEqual(out["operator_verdicts"], [])
        self.assertTrue(len(out["findings"]) >= 1)

    def test_empty_output_fails_closed(self) -> None:
        out = parse_second_opinion_verdict("")
        self.assertEqual(out["verdict"], "REJECTED")
        self.assertEqual(out["operator_verdicts"], [])

    def test_markdown_formatted_verdicts_and_blockers(self) -> None:
        # Bold value + bold None
        out1 = parse_second_opinion_verdict("OPERATOR_VERDICT: **ACCEPT**\n\n### Blockers\n- **None.**\n")
        self.assertEqual(out1["verdict"], "APPROVED")
        self.assertEqual(out1["operator_verdicts"], ["ACCEPT"])
        self.assertEqual(out1["findings"], [])

        # Backtick value + H2 Blockers + multi-line bullet
        out2 = parse_second_opinion_verdict(
            "OPERATOR_VERDICT: `REJECT`\n\n## Blockers\n- SQL injection in `query()`\n  when raw input is passed.\n"
        )
        self.assertEqual(out2["verdict"], "REJECTED")
        self.assertEqual(out2["operator_verdicts"], ["REJECT"])
        self.assertEqual(out2["findings"], ["SQL injection in `query()` when raw input is passed."])

        # Heading verdict + numbered blockers
        out3 = parse_second_opinion_verdict(
            "### OPERATOR_VERDICT: REVISE\n\n### Blockers\n1. First blocker\n2. Second blocker\n"
        )
        self.assertEqual(out3["verdict"], "REJECTED")
        self.assertEqual(out3["operator_verdicts"], ["REVISE"])
        self.assertEqual(out3["findings"], ["First blocker", "Second blocker"])

    def test_both_providers_one_skipped_other_accept_fails_closed(self) -> None:
        raw = (
            "## Reviewer: `claude` (exit=0)\n\n"
            "OPERATOR_VERDICT: ACCEPT\n\n"
            "### Blockers\n- None.\n\n"
            "## Reviewer: `codex` (exit=2)\n\n"
            "[SKIPPED] codex CLI is not signed in\n"
        )
        out = parse_second_opinion_verdict(raw, require_all_reviewers=True)
        self.assertEqual(out["verdict"], "REJECTED")
        self.assertEqual(out["failed_reviewers"], ["codex (exit=2)"])
        self.assertTrue(any("codex (exit=2)" in f for f in out["findings"]))


class TestRunAdversarialReviewSecondOpinion(unittest.TestCase):
    def test_second_opinion_accept_and_saves_receipt(self) -> None:
        real_run = subprocess.run
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / "omega").mkdir()
            before = _init_git_repo_with_commit(repo)
            after = _commit_change(repo, "app.py", "x = 2\n")

            so_stdout = (
                "# Second-Opinion Review\n"
                "## Reviewer: `claude` (exit=0)\n\n"
                "OPERATOR_VERDICT: ACCEPT\n\n"
                "### Blockers\n- None.\n"
            )
            so_calls = []

            def fake_run(cmd, **kwargs):
                if cmd and cmd[0] == "git":
                    return real_run(cmd, **kwargs)
                so_calls.append(cmd)
                if "--save" in cmd:
                    save_path = Path(cmd[cmd.index("--save") + 1])
                    save_path.parent.mkdir(parents=True, exist_ok=True)
                    save_path.write_text(so_stdout, encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0, stdout=so_stdout, stderr="")

            with mock.patch("lib.reviewer.get_models_status", return_value={"local_ready": False}), \
                 mock.patch("lib.reviewer.shutil.which", return_value="/home/hd/.local/bin/second-opinion"), \
                 mock.patch("lib.reviewer.subprocess.run", side_effect=fake_run), \
                 mock.patch.dict(os.environ, {"OMEGA_SECOND_OPINION": "1", "OMEGA_REVIEWER_ENGINE": "auto"}):
                res = run_adversarial_review(repo, before, iteration=3, builder_name="Atlas")

            self.assertEqual(res["verdict"], "APPROVED")
            self.assertEqual(res["engine"], "second-opinion:auto")
            self.assertIn("receipt_path", res)
            self.assertTrue(Path(res["receipt_path"]).is_file())
            self.assertTrue(res["receipt_path"].endswith(f"omega/logs/reviews/iter-03-{after[:7]}.md"))
            self.assertEqual(len(so_calls), 1)

    def test_second_opinion_partial_nonzero_with_verdict_still_honored(self) -> None:
        real_run = subprocess.run
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            before = _init_git_repo_with_commit(repo)
            _commit_change(repo, "app.py", "x = 3\n")

            so_stdout = (
                "## Reviewer: `claude` (exit=0)\n\n"
                "OPERATOR_VERDICT: REJECT\n\n"
                "### Blockers\n- Broken invariant\n\n"
                "## Reviewer: `codex` (exit=2)\n\n"
                "[SKIPPED] codex CLI is not signed in\n"
            )

            def fake_run(cmd, **kwargs):
                if cmd and cmd[0] == "git":
                    return real_run(cmd, **kwargs)
                return subprocess.CompletedProcess(cmd, 1, stdout=so_stdout, stderr="")

            with mock.patch("lib.reviewer.get_models_status", return_value={"local_ready": False}), \
                 mock.patch("lib.reviewer.shutil.which", return_value="/home/hd/.local/bin/second-opinion"), \
                 mock.patch("lib.reviewer.subprocess.run", side_effect=fake_run), \
                 mock.patch.dict(os.environ, {"OMEGA_SECOND_OPINION": "1", "OMEGA_SECOND_OPINION_PROVIDER": "both"}):
                res = run_adversarial_review(repo, before, iteration=1)

            self.assertEqual(res["verdict"], "REJECTED")
            self.assertEqual(res["engine"], "second-opinion:both")
            self.assertIn("Broken invariant", res["findings"])
            self.assertEqual(res["failed_reviewers"], ["codex (exit=2)"])

    def test_second_opinion_disabled_falls_back_to_agy(self) -> None:
        real_run = subprocess.run
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            before = _init_git_repo_with_commit(repo)
            _commit_change(repo, "app.py", "x = 4\n")

            agy_out = '{"verdict": "APPROVED", "summary": "Looks solid", "findings": []}'
            non_git_calls = []

            def fake_run(cmd, **kwargs):
                if cmd and cmd[0] == "git":
                    return real_run(cmd, **kwargs)
                non_git_calls.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, stdout=agy_out, stderr="")

            with mock.patch("lib.reviewer.get_models_status", return_value={"local_ready": False}), \
                 mock.patch("lib.reviewer.subprocess.run", side_effect=fake_run), \
                 mock.patch.dict(os.environ, {"OMEGA_SECOND_OPINION": "0", "OMEGA_REVIEWER_ENGINE": "auto"}):
                res = run_adversarial_review(repo, before, iteration=1)

            self.assertEqual(res["verdict"], "APPROVED")
            self.assertEqual(res["engine"], "agy-plan")
            self.assertEqual(len(non_git_calls), 1)
            self.assertEqual(non_git_calls[0][0], "agy")

    def test_forced_second_opinion_fails_closed_when_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            before = _init_git_repo_with_commit(repo)
            _commit_change(repo, "app.py", "x = 5\n")

            with mock.patch("lib.reviewer.get_models_status", return_value={"local_ready": False}), \
                 mock.patch("lib.reviewer._resolve_second_opinion_bin", return_value=None), \
                 mock.patch.dict(os.environ, {"OMEGA_REVIEWER_ENGINE": "second-opinion"}):
                res = run_adversarial_review(repo, before, iteration=1)

            self.assertEqual(res["verdict"], "REJECTED")
            self.assertEqual(res["engine"], "second-opinion-fail-closed")

    def test_loop_hooks_forwards_receipt_path_and_verdicts(self) -> None:
        from lib.loop_hooks import run_post_gate

        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / "omega").mkdir()
            before = _init_git_repo_with_commit(repo)
            _commit_change(repo, "app.py", "x = 9\n")

            fake_review = {
                "verdict": "APPROVED",
                "reviewer": "Kestrel",
                "reviewer_focus": "security",
                "builder": "Atlas",
                "summary": "Cross-family second-opinion passed (OPERATOR_VERDICT: ACCEPT).",
                "findings": [],
                "engine": "second-opinion:auto",
                "receipt_path": str(repo / "omega/logs/reviews/iter-01-abc1234.md"),
                "operator_verdicts": ["ACCEPT"],
            }
            with mock.patch("lib.loop_hooks.run_adversarial_review", return_value=fake_review):
                res = run_post_gate(repo, repo, "demo", before, iteration=1, builder_name="Atlas")

            self.assertEqual(res["verdict"], "APPROVED")
            self.assertEqual(res.get("receipt_path"), fake_review["receipt_path"])
            self.assertEqual(res.get("operator_verdicts"), ["ACCEPT"])

    def test_secret_sentinel_blocks_before_second_opinion(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            before = _init_git_repo_with_commit(repo)
            _commit_change(repo, "secret.txt", "TOKEN = 'ghp_1234567890abcdef1234567890abcdef1234'\n")

            with mock.patch("lib.reviewer._run_second_opinion_review") as m_so:
                res = run_adversarial_review(repo, before, iteration=1)

            self.assertEqual(res["verdict"], "REJECTED")
            self.assertEqual(res["engine"], "secret-sentinel")
            self.assertTrue(res.get("safety_violation"))
            m_so.assert_not_called()


if __name__ == "__main__":
    unittest.main()
