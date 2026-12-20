"""Unit tests for Pattern 6: Scheduled 'Sunday 20% Time' Bounded Explorer."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

OMEGA_HOME = Path.home() / ".local" / "share" / "omega-swarm"
sys.path.insert(0, str(OMEGA_HOME))

from lib.explorer import build_explore_prompt, prepare_explore_branch, run_explore


def _init_temp_repo(path: Path) -> str:
    """Create a git repo with an initial commit on `main` and return its HEAD sha."""
    subprocess.run(["git", "init", "-b", "main"], cwd=path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "explorer@test.local"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.name", "Explorer Test"], cwd=path, check=True)
    (path / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=path, check=True)
    subprocess.run(["git", "commit", "-m", "initial commit"], cwd=path, check=True, capture_output=True)
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=path, check=True, text=True, capture_output=True
    ).stdout.strip()


def _current_branch(path: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=path, check=True, text=True, capture_output=True
    ).stdout.strip()


class TestExplorer(unittest.TestCase):
    def test_build_explore_prompt_contents_and_safety_rails(self) -> None:
        prompt = build_explore_prompt(
            "demo-app",
            "omega/explore-20261220",
            dream_text="Make startup 2x faster.",
            context_brief="Python CLI with slow imports.",
            max_hours=1.5,
            max_tokens=90000,
        )
        self.assertIn("demo-app", prompt)
        self.assertIn("omega/explore-20261220", prompt)
        self.assertIn("Make startup 2x faster.", prompt)
        self.assertIn("Python CLI with slow imports.", prompt)
        self.assertIn("omega/explore-summary.md", prompt)
        self.assertIn("1.5h", prompt)
        self.assertIn("90000", prompt)
        # Hard safety rails
        self.assertIn("git push", prompt)
        self.assertIn("main", prompt)
        self.assertIn("master", prompt)
        self.assertIn("system files", prompt)

    def test_prepare_explore_branch_creates_and_reuses_branch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            main_sha = _init_temp_repo(repo)

            branch = prepare_explore_branch(repo, date_str="20261220")
            self.assertEqual(branch, "omega/explore-20261220")
            self.assertEqual(_current_branch(repo), "omega/explore-20261220")

            # Make a commit on explore branch and ensure main is untouched
            (repo / "proto.txt").write_text("prototype\n", encoding="utf-8")
            subprocess.run(["git", "add", "proto.txt"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-m", "proto"], cwd=repo, check=True, capture_output=True)

            after_main_sha = subprocess.run(
                ["git", "rev-parse", "main"], cwd=repo, check=True, text=True, capture_output=True
            ).stdout.strip()
            self.assertEqual(after_main_sha, main_sha)

            # Switch back to main, then call prepare_explore_branch again (reuses existing branch)
            subprocess.run(["git", "checkout", "main"], cwd=repo, check=True, capture_output=True)
            branch_again = prepare_explore_branch(repo, date_str="20261220")
            self.assertEqual(branch_again, "omega/explore-20261220")
            self.assertEqual(_current_branch(repo), "omega/explore-20261220")
            self.assertTrue((repo / "proto.txt").is_file())

    def test_prepare_explore_branch_rejects_non_git_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(ValueError):
                prepare_explore_branch(Path(td), date_str="20261220")

    def test_run_explore_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            _init_temp_repo(repo)

            omega_dir = repo / "omega"
            omega_dir.mkdir(parents=True, exist_ok=True)
            (omega_dir / "dream.md").write_text("Add flamegraph profiling.\n", encoding="utf-8")
            (omega_dir / "context-brief.md").write_text("Monorepo with FastAPI backend.\n", encoding="utf-8")

            result = run_explore(
                repo,
                project="my-service",
                max_hours=1.0,
                max_tokens=100000,
                dry_run=True,
                date_str="20261220",
            )

            self.assertEqual(result["project"], "my-service")
            self.assertEqual(result["branch"], "omega/explore-20261220")
            self.assertEqual(result["max_hours"], 1.0)
            self.assertEqual(result["max_tokens"], 100000)
            self.assertTrue(result["dry_run"])
            self.assertEqual(result["status"], "ok")

            # Verify branch switched
            self.assertEqual(_current_branch(repo), "omega/explore-20261220")

            # Verify prompt written with dream + context brief
            prompt_path = Path(result["prompt_path"])
            self.assertTrue(prompt_path.is_file())
            prompt_text = prompt_path.read_text(encoding="utf-8")
            self.assertIn("Add flamegraph profiling.", prompt_text)
            self.assertIn("Monorepo with FastAPI backend.", prompt_text)

            # Verify explore-summary.md created
            summary_path = Path(result["summary_path"])
            self.assertTrue(summary_path.is_file())
            self.assertIn("omega/explore-20261220", summary_path.read_text(encoding="utf-8"))

            # Verify events.jsonl logged an explore event
            events_path = omega_dir / "events.jsonl"
            self.assertTrue(events_path.is_file())
            events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["kind"], "explore")
            self.assertEqual(events[0]["branch"], "omega/explore-20261220")
            self.assertEqual(events[0]["project"], "my-service")
            self.assertEqual(events[0]["status"], "ok")
            self.assertTrue(events[0]["dry_run"])

    def test_run_explore_safety_caps(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            _init_temp_repo(repo)

            with self.assertRaises(ValueError):
                run_explore(repo, max_hours=4.1, dry_run=True, date_str="20261220")
            with self.assertRaises(ValueError):
                run_explore(repo, max_hours=0.0, dry_run=True, date_str="20261220")
            with self.assertRaises(ValueError):
                run_explore(repo, max_hours=-1.0, dry_run=True, date_str="20261220")
            with self.assertRaises(ValueError):
                run_explore(repo, max_tokens=0, dry_run=True, date_str="20261220")
            with self.assertRaises(ValueError):
                run_explore(repo, max_tokens=-500, dry_run=True, date_str="20261220")


if __name__ == "__main__":
    unittest.main()
