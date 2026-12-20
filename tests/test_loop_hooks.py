"""Tests for lib/loop_hooks.py and bin/omega loop integration."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

OMEGA_ROOT = Path(__file__).resolve().parent.parent
if str(OMEGA_ROOT) not in sys.path:
    sys.path.insert(0, str(OMEGA_ROOT))

from lib import autonomy, loop_hooks


def _init_git_repo(repo: Path) -> str:
    subprocess.run(["git", "init", "-b", "omega/test"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text("# test\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=repo, check=True, capture_output=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, text=True, capture_output=True).stdout.strip()


def _load_omega_cli():
    loader = importlib.machinery.SourceFileLoader("omega_cli_test", str(OMEGA_ROOT / "bin" / "omega"))
    spec = importlib.util.spec_from_loader("omega_cli_test", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class TestLoopHooks(unittest.TestCase):
    def test_pre_iter_injects_dream_persona_brief_and_triages(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "demo"
            repo.mkdir()
            _init_git_repo(repo)
            omega_dir = repo / "omega"
            omega_dir.mkdir()
            (omega_dir / "dream.md").write_text("# Dream\n- Keep handlers small\n", encoding="utf-8")
            (omega_dir / "state.json").write_text(
                json.dumps({
                    "project": "demo",
                    "branch": "omega/test",
                    "questions_for_founder": ["Should we rotate production credentials?"],
                }),
                encoding="utf-8",
            )
            addendum_path = omega_dir / "addendum.md"
            res = loop_hooks.run_pre_iter(
                repo,
                "demo",
                iteration=1,
                dry_run=True,
                addendum_out=addendum_path,
            )
            self.assertTrue(res["ok"])
            self.assertTrue(res["has_dream"])
            self.assertTrue(res["builder"])
            self.assertIn("Co-authored-by:", res["builder_trailer"])
            self.assertTrue(addendum_path.is_file())
            txt = addendum_path.read_text(encoding="utf-8")
            self.assertIn("Keep handlers small", txt)
            self.assertIn(res["builder"], txt)
            self.assertIn(res["builder_trailer"], txt)

            # Hard boundary question must stay escalated in state.json
            st = json.loads((omega_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(len(st["questions_for_founder"]), 1)
            self.assertEqual(st["last_triage"][0]["action"], "escalate")
            self.assertTrue(st["builder_persona"]["role"])
            self.assertEqual(st["builder_persona"]["git_trailer"], res["builder_trailer"])

    def test_post_gate_secret_sentinel_blocks_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "demo"
            repo.mkdir()
            before = _init_git_repo(repo)
            omega_dir = repo / "omega"
            omega_dir.mkdir()
            (omega_dir / "state.json").write_text(json.dumps({"project": "demo"}), encoding="utf-8")

            # Commit a synthetic OpenAI-style key (constructed at runtime so this test file stays clean)
            fake_secret = "sk-" + "proj-" + ("A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6")
            (repo / "leak.py").write_text(f'TOKEN = "{fake_secret}"\n', encoding="utf-8")
            subprocess.run(["git", "add", "leak.py"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "add leak"], cwd=repo, check=True, capture_output=True)

            res = loop_hooks.run_post_gate(repo, repo, "demo", before, iteration=1, dry_run=True)
            self.assertEqual(res["verdict"], "REJECTED")
            self.assertEqual(res["reviewer"], "Kestrel")
            self.assertTrue(res["safety_violation"])
            self.assertTrue(res["blocked"])

            st = json.loads((omega_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(st["last_named_review"]["verdict"], "REJECTED")

    def test_post_gate_clean_dry_run_approves_with_named_reviewer(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "demo"
            repo.mkdir()
            before = _init_git_repo(repo)
            omega_dir = repo / "omega"
            omega_dir.mkdir()
            (omega_dir / "state.json").write_text(json.dumps({"project": "demo"}), encoding="utf-8")

            (repo / "clean.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
            subprocess.run(["git", "add", "clean.py"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "add clean helper"], cwd=repo, check=True, capture_output=True)

            res = loop_hooks.run_post_gate(repo, repo, "demo", before, iteration=2, dry_run=True)
            self.assertEqual(res["verdict"], "APPROVED")
            self.assertFalse(res["blocked"])
            self.assertFalse(res["safety_violation"])
            self.assertTrue(res["reviewer"])
            self.assertNotEqual(res["reviewer"], res["builder"])

    def test_post_iter_syncs_calibrates_auto_demotes_and_writes_governed_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "demo"
            repo.mkdir()
            _init_git_repo(repo)
            omega_dir = repo / "omega"
            omega_dir.mkdir()
            (omega_dir / "state.json").write_text(
                json.dumps({
                    "project": "demo",
                    "branch": "omega/test",
                    "goal": "ship",
                    "consecutive_reds": 0,
                    "history": [{"iteration": 1, "gate": "GREEN"}],
                }),
                encoding="utf-8",
            )
            fake_reg = root / "registry.json"
            rt_root = root / "runtime"
            autonomy.set_project_autonomy("demo", "L2", reason="test seed", registry_path=fake_reg)

            with mock.patch.object(loop_hooks, "get_project_autonomy", side_effect=lambda p: autonomy.get_project_autonomy(p, registry_path=fake_reg)), \
                 mock.patch.object(loop_hooks, "set_project_autonomy", side_effect=lambda p, t, reason="": autonomy.set_project_autonomy(p, t, reason=reason, registry_path=fake_reg)):
                res = loop_hooks.run_post_iter(
                    repo,
                    "demo",
                    iteration=1,
                    gate_status="RED",
                    dry_run=False,
                    safety_violation=True,
                    governed=True,
                    aw_workspace="demo-ws",
                    aw_ticket="hdiesel323/omega#1",
                    runtime_root=str(rt_root),
                )
            self.assertTrue(res["ok"])
            self.assertEqual(res["autonomy"]["tier"], "L1")
            self.assertTrue(Path(res["evidence_path"]).is_file())
            ev = json.loads(Path(res["evidence_path"]).read_text(encoding="utf-8"))
            self.assertEqual(ev["ticket"], "hdiesel323/omega#1")

            st_after = json.loads((omega_dir / "state.json").read_text(encoding="utf-8"))
            self.assertTrue(st_after["last_kanister_sync"]["ok"])
            self.assertIn(st_after["last_kanister_sync"]["mode"], ("synced", "queued_offline", "dry_run"))

    def test_rendered_loop_script_valid_bash_and_wires_hooks(self) -> None:
        omega = _load_omega_cli()
        script = omega.render_loop_script()
        self.assertIn("lib/loop_hooks.py", script)
        self.assertIn("pre-iter", script)
        self.assertIn("post-gate", script)
        self.assertIn("post-iter", script)
        self.assertIn('HOOKS_LOG="$LOGS_DIR/$ITER_TAG-hooks.log"', script)
        # Ensure VERIFIER_FAIL_REASON="" is initialized BEFORE post-gate sets "secret_sentinel"
        self.assertLess(script.index('VERIFIER_FAIL_REASON=""'), script.index('VERIFIER_FAIL_REASON="secret_sentinel"'))
        proc = subprocess.run(["bash", "-n"], input=script, text=True, capture_output=True)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)


if __name__ == "__main__":
    unittest.main()
