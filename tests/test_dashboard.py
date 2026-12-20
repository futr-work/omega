"""Tests for dashboard/server.py — dream.md, named reviews, autonomy L0-L3, founder-proxy triage."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

OMEGA_ROOT = Path(__file__).resolve().parent.parent
if str(OMEGA_ROOT) not in sys.path:
    sys.path.insert(0, str(OMEGA_ROOT))

from lib import autonomy, decisions


def _load_dashboard_module():
    loader = importlib.machinery.SourceFileLoader("omega_dashboard_test", str(OMEGA_ROOT / "dashboard" / "server.py"))
    spec = importlib.util.spec_from_loader("omega_dashboard_test", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _init_repo(repo: Path) -> None:
    subprocess.run(["git", "init", "-b", "omega/auto"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
    (repo / "app.py").write_text("print('hi')\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


class TestDashboardAPI(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.repo = self.root / "demo"
        self.repo.mkdir()
        _init_repo(self.repo)
        omega_dir = self.repo / "omega"
        omega_dir.mkdir()
        (omega_dir / "dream.md").write_text("# Dream Reflection\n- Prefer pure functions\n", encoding="utf-8")
        (omega_dir / "state.json").write_text(
            json.dumps({
                "project": "demo",
                "path": str(self.repo),
                "branch": "omega/auto",
                "goal": "Ship v2",
                "status": "stopped",
                "last_gate": "GREEN",
                "iteration": 2,
                "max_iterations": 12,
                "questions_for_founder": ["Should we drop the legacy auth table?"],
                "last_named_review": {
                    "reviewer": "Kestrel",
                    "reviewer_focus": "security",
                    "builder": "Vex",
                    "verdict": "APPROVED",
                    "summary": "Diff looks clean.",
                    "findings": [],
                    "safety_violation": False,
                },
                "governed": {"enabled": True, "workspace": "demo", "ticket": "hdiesel323/omega#5"},
                "history": [{"iteration": 1, "gate": "GREEN"}, {"iteration": 2, "gate": "GREEN"}],
            }),
            encoding="utf-8",
        )
        self.reg_path = self.root / "registry.json"
        self.reg_path.write_text(
            json.dumps({
                "projects": {
                    "demo": {"name": "demo", "path": str(self.repo), "branch": "omega/auto"}
                }
            }),
            encoding="utf-8",
        )
        self.ledger_path = self.root / "founder-decisions.jsonl"

        self.dash = _load_dashboard_module()
        self.orig_reg = self.dash.OMEGA.REGISTRY_PATH
        self.orig_sup = self.dash.OMEGA.SUPERVISOR_STATE_PATH
        self.dash.OMEGA.REGISTRY_PATH = self.reg_path
        self.dash.OMEGA.SUPERVISOR_STATE_PATH = self.root / "supervisor.json"

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), self.dash.Handler)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self.dash.OMEGA.REGISTRY_PATH = self.orig_reg
        self.dash.OMEGA.SUPERVISOR_STATE_PATH = self.orig_sup
        self.td.cleanup()

    def _req(self, path: str, method: str = "GET", body: dict | None = None, csrf: bool = True):
        url = f"http://127.0.0.1:{self.port}{path}"
        headers = {"Host": f"127.0.0.1:{self.port}"}
        data = None
        if method == "POST":
            headers["Content-Type"] = "application/json"
            if csrf:
                headers["X-Omega-CSRF"] = "1"
            data = json.dumps(body or {}).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, exc.read().decode("utf-8")
            finally:
                exc.close()

    def test_html_and_api_state_surface_new_panels(self) -> None:
        status, html = self._req("/")
        self.assertEqual(status, 200)
        self.assertIn("Autonomy Tier (L0–L3)", html)
        self.assertIn("Named Reviewer Verdict", html)
        self.assertIn("Cross-Day Reflection (dream.md)", html)
        self.assertIn("Founder-Proxy Triage", html)
        self.assertIn("draftAnswers", html)

        status, raw = self._req("/api/state")
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertEqual(len(payload["projects"]), 1)
        proj = payload["projects"][0]
        self.assertTrue(proj["dream"]["exists"])
        self.assertIn("Prefer pure functions", proj["dream"]["content"])
        self.assertEqual(proj["named_review"]["reviewer"], "Kestrel")
        self.assertIn(proj["autonomy"]["tier"], ("L0", "L1", "L2", "L3"))
        self.assertEqual(len(proj["founder_triage"]), 1)
        self.assertEqual(proj["founder_triage"][0]["action"], "escalate")
        self.assertTrue(proj["governed"]["enabled"])

    def test_post_endpoints_csrf_and_actions(self) -> None:
        # Missing CSRF header -> 403
        st_no_csrf, _ = self._req("/api/projects/demo/dream", method="POST", body={"dry_run": True}, csrf=False)
        self.assertEqual(st_no_csrf, 403)

        # Invalid numeric params return 400 (never 500)
        st_bad_days, _ = self._req("/api/projects/demo/dream", method="POST", body={"days": "not-an-int"})
        self.assertEqual(st_bad_days, 400)
        st_bad_idx, _ = self._req("/api/projects/demo/answer", method="POST", body={"index": "nope", "answer": "yes"})
        self.assertEqual(st_bad_idx, 400)

        # Dream endpoint
        st_dream, raw_dream = self._req("/api/projects/demo/dream", method="POST", body={"dry_run": True})
        self.assertEqual(st_dream, 200)
        self.assertTrue(json.loads(raw_dream)["ok"])

        # Autonomy endpoint (invalid tier -> 400, valid tier -> 200)
        st_bad, _ = self._req("/api/projects/demo/autonomy", method="POST", body={"tier": "L9"})
        self.assertEqual(st_bad, 400)

        with mock.patch.object(autonomy, "DEFAULT_REGISTRY_PATH", self.reg_path, create=True):
            # Patch set_project_autonomy default registry path by wrapping
            orig_set = autonomy.set_project_autonomy
            with mock.patch("lib.autonomy.set_project_autonomy", side_effect=lambda p, t, reason="": orig_set(p, t, reason=reason, registry_path=self.reg_path)):
                st_auto, raw_auto = self._req("/api/projects/demo/autonomy", method="POST", body={"tier": "L2"})
                self.assertEqual(st_auto, 200)
                self.assertEqual(json.loads(raw_auto)["autonomy"]["tier"], "L2")

        # Triage endpoint
        st_tr, raw_tr = self._req("/api/projects/demo/triage", method="POST", body={"dry_run": True})
        self.assertEqual(st_tr, 200)
        self.assertEqual(len(json.loads(raw_tr)["triage"]), 1)

        # Answer endpoint (isolated ledger) — verify question-text matching beats stale index
        st_path = self.repo / "omega" / "state.json"
        st_two = json.loads(st_path.read_text(encoding="utf-8"))
        st_two["questions_for_founder"] = ["First unrelated question?", "Should we drop the legacy auth table?"]
        st_path.write_text(json.dumps(st_two), encoding="utf-8")

        orig_rec = decisions.record_decision
        with mock.patch("lib.decisions.record_decision", side_effect=lambda **kw: orig_rec(**kw, ledger_path=self.ledger_path)):
            st_ans, raw_ans = self._req(
                "/api/projects/demo/answer",
                method="POST",
                body={
                    "index": 0,  # stale index pointing at "First unrelated question?"
                    "question": "Should we drop the legacy auth table?",
                    "answer": "Keep the legacy auth table for 30 days.",
                },
            )
            self.assertEqual(st_ans, 200)
            self.assertTrue(json.loads(raw_ans)["ok"])

        st_after = json.loads(st_path.read_text(encoding="utf-8"))
        self.assertEqual(st_after["questions_for_founder"], ["First unrelated question?"])
        self.assertEqual(len(st_after["founder_answers"]), 1)


if __name__ == "__main__":
    unittest.main()
