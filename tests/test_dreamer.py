"""Unit tests for Pattern 1 ("Dreaming" — cross-day reflection) in lib/dreamer.py."""

from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

OMEGA_HOME = Path.home() / ".local" / "share" / "omega-swarm"
sys.path.insert(0, str(OMEGA_HOME))

from lib.dreamer import (
    build_dream_prompt,
    collect_dream_inputs,
    read_dream_section,
    run_dream,
)


def _init_git_repo(repo: Path) -> None:
    subprocess.run(["git", "init", "-b", "omega/test"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t.local"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "initial commit"], cwd=repo, check=True, capture_output=True)
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "update app"], cwd=repo, check=True, capture_output=True)


def _seed_omega_artifacts(repo: Path) -> None:
    omega_dir = repo / "omega"
    logs_dir = omega_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)

    now = dt.datetime.now(dt.timezone.utc)
    recent_ts = (now - dt.timedelta(days=1)).isoformat(timespec="seconds")
    old_ts = (now - dt.timedelta(days=30)).isoformat(timespec="seconds")

    events = [
        {"ts": old_ts, "kind": "iter_end", "message": "stale event", "gate": "GREEN", "iteration": 1},
        {"ts": recent_ts, "kind": "iter_end", "message": "recent red", "gate": "RED", "iteration": 2},
        {"ts": recent_ts, "kind": "auto_stop", "message": "3 reds", "gate": "RED", "iteration": 3},
        {"kind": "note", "message": "no timestamp event"},
    ]
    (omega_dir / "events.jsonl").write_text(
        "\n".join(json.dumps(e) for e in events) + "\nnot-valid-json\n",
        encoding="utf-8",
    )

    (logs_dir / "iter-01-review.json").write_text(
        json.dumps(
            {
                "verdict": "APPROVED",
                "summary": "Clean change",
                "findings": [],
            }
        ),
        encoding="utf-8",
    )
    (logs_dir / "iter-02-review.json").write_text(
        json.dumps(
            {
                "verdict": "REJECTED",
                "summary": "Missing null check in parser",
                "findings": ["Unhandled None in parse_config", "No unit test for empty input"],
            }
        ),
        encoding="utf-8",
    )

    (omega_dir / "state.json").write_text(
        json.dumps(
            {
                "project": "demo-proj",
                "goal": "Stabilize parser and improve test reliability",
                "iteration": 3,
                "consecutive_reds": 2,
                "last_gate": "RED",
                "last_review": "REJECTED",
                "history": [
                    {"iteration": 1, "gate": "GREEN", "review": "APPROVED"},
                    {
                        "iteration": 2,
                        "gate": "RED",
                        "review": "REJECTED",
                        "gate_snippet": "AssertionError: expected 200 got 500",
                    },
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )


class TestDreamer(unittest.TestCase):
    def test_collect_dream_inputs_full(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            _init_git_repo(repo)
            _seed_omega_artifacts(repo)

            inputs = collect_dream_inputs(repo, days=7)
            self.assertEqual(inputs["project"], "demo-proj")
            self.assertEqual(inputs["goal"], "Stabilize parser and improve test reliability")
            self.assertEqual(inputs["consecutive_reds"], 2)
            self.assertEqual(len(inputs["history"]), 2)
            self.assertEqual(inputs["red_history_count"], 1)

            # Stale 30d event filtered out; 2 recent + 1 untimestamped kept
            self.assertEqual(len(inputs["events"]), 3)
            self.assertEqual(inputs["event_counts"].get("auto_stop"), 1)

            # Reviews & findings
            self.assertEqual(len(inputs["reviews"]), 2)
            self.assertEqual(len(inputs["rejected_reviews"]), 1)
            self.assertIn("Unhandled None in parse_config", inputs["findings"])

            # Git log & hot files
            self.assertIn("update app", inputs["git_log"])
            self.assertTrue(any(fname == "app.py" for fname, _ in inputs["hot_files"]))

    def test_collect_dream_inputs_non_git_and_missing_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            inputs = collect_dream_inputs(repo, days=7)
            self.assertEqual(inputs["events"], [])
            self.assertEqual(inputs["reviews"], [])
            self.assertEqual(inputs["rejected_reviews"], [])
            self.assertEqual(inputs["history"], [])
            self.assertEqual(inputs["consecutive_reds"], 0)
            self.assertEqual(inputs["git_log"], "")

    def test_build_dream_prompt_focus_and_constraints(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            _seed_omega_artifacts(repo)
            inputs = collect_dream_inputs(repo, days=7)
            prompt = build_dream_prompt("demo-proj", inputs)

            self.assertIn("demo-proj", prompt)
            self.assertIn("Do NOT list pending tasks", prompt)
            self.assertIn("Recurring failures", prompt)
            self.assertIn("Repetitive toil", prompt)
            self.assertIn("Architectural root causes", prompt)
            self.assertIn("Unhandled None in parse_config", prompt)

    def test_run_dream_dry_run_creates_dream_event_and_enforces_line_cap(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            _init_git_repo(repo)
            _seed_omega_artifacts(repo)

            res = run_dream(repo, days=7, dry_run=True, max_lines=6)
            self.assertEqual(res["project"], "demo-proj")
            self.assertTrue(res["dry_run"])
            self.assertEqual(res["engine"], "dry-run")
            self.assertLessEqual(res["lines"], 6)
            self.assertGreater(res["lines"], 0)
            self.assertTrue(res["summary"])

            dream_path = Path(res["dream_path"])
            self.assertEqual(dream_path, repo / "omega" / "dream.md")
            self.assertTrue(dream_path.exists())
            dream_lines = dream_path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(dream_lines), res["lines"])
            self.assertLessEqual(len(dream_lines), 6)

            events_lines = [
                line for line in (repo / "omega" / "events.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()
            ]
            last_event = json.loads(events_lines[-1])
            self.assertEqual(last_event["kind"], "dream")
            self.assertEqual(last_event["lines"], res["lines"])
            self.assertTrue(last_event["dry_run"])

    def test_run_dream_fallback_when_agy_missing_and_agy_success_capped(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            with mock.patch("lib.dreamer.subprocess.run", side_effect=FileNotFoundError("agy not found")):
                res = run_dream(repo, project="offline-proj", days=7, dry_run=False, max_lines=40)
            self.assertEqual(res["engine"], "deterministic-fallback")
            self.assertFalse(res["dry_run"])
            self.assertTrue((repo / "omega" / "dream.md").exists())

            fake_proc = subprocess.CompletedProcess(
                args=["agy"],
                returncode=0,
                stdout="\n".join(f"- insight {i}" for i in range(60)),
                stderr="",
            )
            with mock.patch("lib.dreamer.subprocess.run", return_value=fake_proc):
                res2 = run_dream(repo, project="online-proj", days=7, dry_run=False, max_lines=12)
            self.assertEqual(res2["engine"], "agy-plan")
            self.assertEqual(res2["lines"], 12)
            self.assertEqual(len((repo / "omega" / "dream.md").read_text(encoding="utf-8").splitlines()), 12)

    def test_read_dream_section(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            self.assertEqual(read_dream_section(repo), "")

            dream_path = repo / "omega" / "dream.md"
            dream_path.parent.mkdir(parents=True, exist_ok=True)
            dream_path.write_text("   \n\n  ", encoding="utf-8")
            self.assertEqual(read_dream_section(repo), "")

            dream_path.write_text("# Reflection\n- Fix boundary checks\n", encoding="utf-8")
            section = read_dream_section(repo)
            self.assertEqual(
                section,
                "\n## Recent Dream / Strategic Notes\n# Reflection\n- Fix boundary checks\n",
            )

    def test_cli_entrypoint_outputs_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            proc = subprocess.run(
                [sys.executable, str(OMEGA_HOME / "lib" / "dreamer.py"), str(repo), "--days", "5", "--dry-run"],
                text=True,
                capture_output=True,
                check=True,
            )
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["dream_path"], str(repo / "omega" / "dream.md"))
            self.assertTrue(payload["dry_run"])
            self.assertIn("lines", payload)
            self.assertIn("summary", payload)


if __name__ == "__main__":
    unittest.main()
