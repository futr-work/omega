"""Tests for lib/governed.py — canonical operator-plane bridge (--governed)."""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

OMEGA_ROOT = Path(__file__).resolve().parent.parent
if str(OMEGA_ROOT) not in sys.path:
    sys.path.insert(0, str(OMEGA_ROOT))

from lib import governed


def _make_fake_aw(op_root: Path, script_body: str) -> Path:
    bin_dir = op_root / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    aw = bin_dir / "aw"
    aw.write_text("#!/usr/bin/env bash\nset -euo pipefail\n" + script_body + "\n", encoding="utf-8")
    aw.chmod(aw.stat().st_mode | stat.S_IXUSR)
    return aw


class _HealthHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        if self.path == "/health":
            body = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()


class TestGovernedBridge(unittest.TestCase):
    def test_resolve_aw_workspace_matches_registered_path(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            op_root = root / "op"
            repo = root / "repos" / "my-app"
            repo.mkdir(parents=True)
            cfg_dir = op_root / "config"
            cfg_dir.mkdir(parents=True)
            (cfg_dir / "workspaces.json").write_text(
                json.dumps({"workspaces": {"my-ws": {"path": str(repo)}}}),
                encoding="utf-8",
            )
            ws, registered = governed.resolve_aw_workspace(repo, operator_root=op_root)
            self.assertEqual(ws, "my-ws")
            self.assertTrue(registered)

            ws2, reg2 = governed.resolve_aw_workspace(root / "unregistered", operator_root=op_root)
            self.assertEqual(ws2, "unregistered")
            self.assertFalse(reg2)

    def test_workspace_path_check_pass_and_fail(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            op_root = root / "op"
            repo = root / "repo"
            repo.mkdir()
            _make_fake_aw(
                op_root,
                'if [[ "$1" == "workspace-path-check" && "$2" == "good-ws" ]]; then '
                'echo \'{"ok": true, "workspace": "good-ws"}\'; exit 0; '
                'else echo \'{"ok": false, "error": "bad path"}\'; exit 3; fi',
            )
            ok_res = governed.run_workspace_path_check("good-ws", repo, operator_root=op_root)
            self.assertTrue(ok_res["ok"])
            self.assertEqual(ok_res["exit_code"], 0)

            bad_res = governed.run_workspace_path_check("bad-ws", repo, operator_root=op_root)
            self.assertFalse(bad_res["ok"])
            self.assertEqual(bad_res["exit_code"], 3)
            self.assertIn("bad path", bad_res["error"])

    def test_run_claim_skip_success_and_foreign_claim(self) -> None:
        skip = governed.run_claim("")
        self.assertTrue(skip["ok"])
        self.assertTrue(skip["skipped"])

        with tempfile.TemporaryDirectory() as td:
            op_root = Path(td) / "op"
            _make_fake_aw(
                op_root,
                'if [[ "$*" == *"--check"* && "$*" == *"owner/repo#99"* ]]; then '
                'echo "held by foreign session" >&2; exit 3; '
                'fi; echo "claimed ok"; exit 0',
            )
            foreign = governed.run_claim("owner/repo#99", check_only=True, operator_root=op_root)
            self.assertFalse(foreign["ok"])
            self.assertTrue(foreign["held_by_other"])
            self.assertEqual(foreign["exit_code"], 3)

            acquired = governed.run_claim("owner/repo#42", check_only=False, operator_root=op_root)
            self.assertTrue(acquired["ok"])
            self.assertFalse(acquired["held_by_other"])

    def test_check_kanister_sidecar_online_and_offline(self) -> None:
        srv = HTTPServer(("127.0.0.1", 0), _HealthHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            res = governed.check_kanister_sidecar(url=f"http://127.0.0.1:{port}", timeout=2.0)
            self.assertTrue(res["ok"])
            self.assertEqual(res["status"], 200)
        finally:
            srv.shutdown()
            srv.server_close()

        offline = governed.check_kanister_sidecar(url="http://127.0.0.1:1", timeout=0.5)
        self.assertFalse(offline["ok"])

    def test_write_governed_evidence_atomic(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rt = Path(td) / "runtime"
            out = governed.write_governed_evidence(
                rt,
                "my-ws",
                "my-proj",
                7,
                {"gate_status": "GREEN", "commit_sha": "abc123"},
            )
            self.assertTrue(out.is_file())
            self.assertEqual(out.name, "iter-007.json")
            data = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(data["schema"], "omega.governed.iteration.v1")
            self.assertEqual(data["iteration"], 7)
            self.assertEqual(data["gate_status"], "GREEN")

    def test_prepare_governed_start_refuses_foreign_claim_and_bad_path(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            op_root = root / "op"
            rt_root = root / "runtime"
            repo = root / "repo"
            repo.mkdir()
            (op_root / "config").mkdir(parents=True)
            (op_root / "config" / "workspaces.json").write_text(
                json.dumps({"workspaces": {"demo": {"path": str(repo)}}}),
                encoding="utf-8",
            )
            _make_fake_aw(
                op_root,
                'if [[ "$1" == "workspace-path-check" ]]; then '
                '  if [[ "$2" == "bad" ]]; then echo \'{"ok":false,"error":"not allowed"}\'; exit 3; fi; '
                '  echo \'{"ok":true}\'; exit 0; '
                'elif [[ "$1" == "claim" ]]; then '
                '  if [[ "$*" == *"owner/repo#77"* ]]; then echo "claimed elsewhere" >&2; exit 3; fi; '
                '  echo "ok"; exit 0; '
                'fi',
            )
            with mock.patch.object(governed, "check_kanister_sidecar", return_value={"ok": True, "url": "http://127.0.0.1:17890/health", "status": 200, "detail": "ok"}):
                with self.assertRaises(ValueError) as ctx_path:
                    governed.prepare_governed_init(
                        repo, project_name="demo", explicit_workspace="bad", operator_root=op_root, runtime_root=rt_root
                    )
                self.assertIn("workspace-path-check failed", str(ctx_path.exception))

                with self.assertRaises(ValueError) as ctx_claim:
                    governed.prepare_governed_start(
                        repo, project_name="demo", explicit_workspace="demo", ticket="owner/repo#77", operator_root=op_root, runtime_root=rt_root
                    )
                self.assertIn("claimed by another live session", str(ctx_claim.exception))

                ok_info = governed.prepare_governed_start(
                    repo, project_name="demo", explicit_workspace="demo", ticket="owner/repo#12", operator_root=op_root, runtime_root=rt_root
                )
                self.assertTrue(ok_info["enabled"])
                self.assertEqual(ok_info["workspace"], "demo")
                self.assertEqual(ok_info["claim_session"], "omega:demo")
                self.assertTrue(ok_info["claim_acquire"]["ok"])

    def test_run_claim_passes_session_handles_acquire_exit_1_and_release(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            op_root = Path(td) / "op"
            log_file = Path(td) / "aw.log"
            _make_fake_aw(
                op_root,
                f'echo "$*" >> "{log_file}"\n'
                'if [[ "$*" != *"--session"* ]]; then echo "missing session" >&2; exit 2; fi\n'
                'if [[ "$*" == *"--check"* && "$*" == *"--surface"* ]]; then echo "unexpected surface on check" >&2; exit 64; fi\n'
                'if [[ "$*" == *"owner/repo#55"* && "$*" != *"--check"* && "$*" != *"--release"* ]]; then echo "refused" >&2; exit 1; fi\n'
                'echo "ok"; exit 0',
            )
            sess = governed.resolve_claim_session("my proj!")
            self.assertEqual(sess, "omega:my-proj")

            chk = governed.run_claim("owner/repo#55", session=sess, check_only=True, operator_root=op_root)
            self.assertTrue(chk["ok"])

            refused = governed.run_claim("owner/repo#55", session=sess, check_only=False, operator_root=op_root)
            self.assertFalse(refused["ok"])
            self.assertTrue(refused["held_by_other"])
            self.assertEqual(refused["exit_code"], 1)

            rel = governed.run_claim("owner/repo#55", session=sess, release=True, operator_root=op_root)
            self.assertTrue(rel["ok"])
            logged = log_file.read_text(encoding="utf-8")
            self.assertIn("--release --session omega:my-proj owner/repo#55", logged)


if __name__ == "__main__":
    unittest.main()
