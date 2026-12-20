"""Unit tests for Pattern 5: Decision Context Lake / Kanister Memory Plane Sync."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

OMEGA_HOME = Path.home() / ".local" / "share" / "omega-swarm"
sys.path.insert(0, str(OMEGA_HOME))

from lib import kanister_sync
from lib.kanister_sync import (
    DEFAULT_SIDECAR_ENV,
    DEFAULT_SIDECAR_URL,
    _load_sidecar_token,
    build_outcome_record,
    emit_iteration_outcome,
    read_context_brief_section,
    recall_context_brief,
)


class _FakeResponse:
    def __init__(self, body: bytes = b'{"ok": true}', status: int = 200) -> None:
        self._body = body
        self.status = status

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


class TestKanisterSync(unittest.TestCase):
    def _sample_payload(self, **overrides):
        base = {
            "repo": "/tmp/demo-repo",
            "branch": "omega/feature-x",
            "commit_sha": "abc123def456",
            "goal": "Implement Kanister sync",
            "gate_status": "pass",
            "review_verdict": "APPROVED",
            "review_findings": ["Clean stdlib implementation"],
            "founder_answers_used": ["Use offline outbox"],
            "iteration": 3,
        }
        base.update(overrides)
        return base

    def test_defaults(self) -> None:
        self.assertEqual(DEFAULT_SIDECAR_URL, "http://127.0.0.1:17890")
        self.assertEqual(
            DEFAULT_SIDECAR_ENV,
            Path.home() / ".codex" / "memory-control-plane" / "sidecar.env",
        )

    def test_build_outcome_record_normalization_and_determinism(self) -> None:
        rec1 = build_outcome_record("demo", self._sample_payload(ts="2026-12-20T01:00:00+00:00"))
        rec2 = build_outcome_record(
            "demo",
            self._sample_payload(ts="2026-12-20T02:00:00+00:00", goal="Different goal text"),
        )
        rec_diff_iter = build_outcome_record("demo", self._sample_payload(iteration=4))
        rec_diff_branch = build_outcome_record("demo", self._sample_payload(branch="omega/other"))

        self.assertEqual(rec1["type"], "delegation.outcome")
        self.assertEqual(rec1["scope"], "project:demo")
        self.assertTrue(rec1["ts"])
        self.assertEqual(len(rec1["idempotency_key"]), 64)
        self.assertEqual(rec1["idempotency_key"], rec2["idempotency_key"])
        self.assertNotEqual(rec1["idempotency_key"], rec_diff_iter["idempotency_key"])
        self.assertNotEqual(rec1["idempotency_key"], rec_diff_branch["idempotency_key"])
        self.assertEqual(rec1["review_findings"], ["Clean stdlib implementation"])
        self.assertEqual(rec1["founder_answers_used"], ["Use offline outbox"])
        self.assertEqual(rec1["iteration"], 3)

    def test_load_sidecar_token_env_and_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env_file = Path(td) / "sidecar.env"
            env_file.write_text(
                '# comment\nexport AW_SIDECAR_TOKEN="file-secret-123"\nOTHER=1\n',
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("AW_SIDECAR_TOKEN", None)
                self.assertEqual(_load_sidecar_token(env_file), "file-secret-123")

            with mock.patch.dict(os.environ, {"AW_SIDECAR_TOKEN": "env-secret-999"}, clear=False):
                self.assertEqual(_load_sidecar_token(env_file), "env-secret-999")

            missing = Path(td) / "missing.env"
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("AW_SIDECAR_TOKEN", None)
                self.assertEqual(_load_sidecar_token(missing), "")

    def test_emit_iteration_outcome_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            with mock.patch("urllib.request.urlopen") as mock_open:
                res = emit_iteration_outcome(
                    "demo",
                    self._sample_payload(),
                    repo=repo,
                    dry_run=True,
                )
            mock_open.assert_not_called()
            self.assertEqual(res["status"], "dry_run")
            self.assertTrue(res["outbox_written"])
            self.assertEqual(len(res["idempotency_key"]), 64)

            outbox = repo / "omega" / "kanister-outbox.jsonl"
            self.assertTrue(outbox.is_file())
            lines = outbox.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            stored = json.loads(lines[0])
            self.assertEqual(stored["type"], "delegation.outcome")
            self.assertEqual(stored["idempotency_key"], res["idempotency_key"])

    def test_emit_iteration_outcome_offline_no_token(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            missing_env = repo / "no-such.env"
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("AW_SIDECAR_TOKEN", None)
                res = emit_iteration_outcome(
                    "demo",
                    self._sample_payload(),
                    repo=repo,
                    dry_run=False,
                    env_path=missing_env,
                )
            self.assertEqual(res["status"], "queued_offline")
            self.assertTrue(res["outbox_written"])
            self.assertEqual(res["reason"], "no_sidecar_token")

    def test_emit_iteration_outcome_offline_http_and_network_errors_never_leak_token(self) -> None:
        secret_token = "super-secret-sidecar-token-xyz"
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            env_file = repo / "sidecar.env"
            env_file.write_text(f"AW_SIDECAR_TOKEN={secret_token}\n", encoding="utf-8")

            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("AW_SIDECAR_TOKEN", None)

                # 1. HTTP 401 error
                http_err = urllib.error.HTTPError(
                    url=f"{DEFAULT_SIDECAR_URL}/v1/outcomes",
                    code=401,
                    msg=f"Unauthorized token {secret_token}",
                    hdrs=None,
                    fp=io.BytesIO(b"unauthorized"),
                )
                with mock.patch("urllib.request.urlopen", side_effect=http_err):
                    res_401 = emit_iteration_outcome(
                        "demo",
                        self._sample_payload(),
                        repo=repo,
                        env_path=env_file,
                    )
                self.assertEqual(res_401["status"], "queued_offline")
                self.assertTrue(res_401["outbox_written"])
                self.assertEqual(res_401["reason"], "http_401")
                self.assertNotIn(secret_token, json.dumps(res_401))

                # 2. HTTP 503 error
                http_503 = urllib.error.HTTPError(
                    url=f"{DEFAULT_SIDECAR_URL}/v1/outcomes",
                    code=503,
                    msg="Service Unavailable",
                    hdrs=None,
                    fp=io.BytesIO(b"unavailable"),
                )
                with mock.patch("urllib.request.urlopen", side_effect=http_503):
                    res_503 = emit_iteration_outcome(
                        "demo",
                        self._sample_payload(iteration=4),
                        repo=repo,
                        env_path=env_file,
                    )
                self.assertEqual(res_503["status"], "queued_offline")
                self.assertEqual(res_503["reason"], "http_503")
                self.assertNotIn(secret_token, json.dumps(res_503))

                # 3. Unreachable sidecar (URLError containing secret in reason)
                url_err = urllib.error.URLError(f"connection refused with {secret_token}")
                with mock.patch("urllib.request.urlopen", side_effect=url_err):
                    res_down = emit_iteration_outcome(
                        "demo",
                        self._sample_payload(iteration=5),
                        repo=repo,
                        env_path=env_file,
                    )
                self.assertEqual(res_down["status"], "queued_offline")
                self.assertEqual(res_down["reason"], "sidecar_unreachable")
                self.assertNotIn(secret_token, json.dumps(res_down))

            outbox_text = (repo / "omega" / "kanister-outbox.jsonl").read_text(encoding="utf-8")
            self.assertNotIn(secret_token, outbox_text)

    def test_emit_iteration_outcome_online_success(self) -> None:
        secret_token = "live-token-abc"
        captured_req = {}

        def _fake_urlopen(req, timeout=5):
            captured_req["url"] = req.full_url
            captured_req["auth"] = req.get_header("Authorization")
            captured_req["timeout"] = timeout
            return _FakeResponse(status=201)

        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            with mock.patch.dict(os.environ, {"AW_SIDECAR_TOKEN": secret_token}, clear=False):
                with mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen):
                    res = emit_iteration_outcome(
                        "demo",
                        self._sample_payload(),
                        repo=repo,
                    )
            self.assertEqual(res["status"], "synced")
            self.assertTrue(res["outbox_written"])
            self.assertEqual(captured_req["url"], f"{DEFAULT_SIDECAR_URL}/v1/outcomes")
            self.assertEqual(captured_req["auth"], f"Bearer {secret_token}")
            self.assertEqual(captured_req["timeout"], 5)
            self.assertNotIn(secret_token, json.dumps(res))

    def test_recall_context_brief_from_local_outbox_and_read_section(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)

            # Empty before any records
            empty_res = recall_context_brief(repo, "demo", dry_run=True)
            self.assertEqual(empty_res["items_count"], 0)
            self.assertEqual(empty_res["source"], "empty")
            self.assertEqual(read_context_brief_section(repo), "")

            # Emit two distinct iterations + one duplicate
            emit_iteration_outcome("demo", self._sample_payload(iteration=1, goal="First goal"), repo=repo, dry_run=True)
            emit_iteration_outcome("demo", self._sample_payload(iteration=2, goal="Second goal"), repo=repo, dry_run=True)
            emit_iteration_outcome("demo", self._sample_payload(iteration=2, goal="Second goal"), repo=repo, dry_run=True)
            # Emit a record for another project (should be filtered out)
            emit_iteration_outcome("other-proj", self._sample_payload(iteration=9, goal="Other"), repo=repo, dry_run=True)

            res = recall_context_brief(repo, "demo", dry_run=True, max_items=12)
            self.assertEqual(res["source"], "local")
            self.assertEqual(res["items_count"], 2)
            brief_path = Path(res["brief_path"])
            self.assertEqual(brief_path, repo / "omega" / "context-brief.md")
            self.assertTrue(brief_path.is_file())

            brief_text = brief_path.read_text(encoding="utf-8")
            self.assertIn("First goal", brief_text)
            self.assertIn("Second goal", brief_text)
            self.assertNotIn("Other", brief_text)

            section = read_context_brief_section(repo)
            self.assertTrue(section.startswith("\n## Context Lake Brief\n"))
            self.assertTrue(section.endswith("\n"))
            self.assertIn("Second goal", section)

    def test_recall_context_brief_sidecar_plus_local(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            emit_iteration_outcome("demo", self._sample_payload(iteration=1, goal="Local item"), repo=repo, dry_run=True)

            sidecar_record = build_outcome_record("demo", self._sample_payload(iteration=2, goal="Sidecar item"))
            body = json.dumps({"items": [sidecar_record]}).encode("utf-8")

            with mock.patch.dict(os.environ, {"AW_SIDECAR_TOKEN": "tok-1"}, clear=False):
                with mock.patch("urllib.request.urlopen", return_value=_FakeResponse(body=body, status=200)):
                    res = recall_context_brief(repo, "demo", dry_run=False, max_items=12)

            self.assertEqual(res["source"], "sidecar+local")
            self.assertEqual(res["items_count"], 2)
            section = read_context_brief_section(repo)
            self.assertIn("Sidecar item", section)
            self.assertIn("Local item", section)

    def test_read_context_brief_section_missing_and_whitespace(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            self.assertEqual(read_context_brief_section(repo), "")

            brief = repo / "omega" / "context-brief.md"
            brief.parent.mkdir(parents=True, exist_ok=True)
            brief.write_text("   \n\t\n", encoding="utf-8")
            self.assertEqual(read_context_brief_section(repo), "")

            brief.write_text("  - Item A  \n", encoding="utf-8")
            self.assertEqual(
                read_context_brief_section(repo),
                "\n## Context Lake Brief\n- Item A\n",
            )


if __name__ == "__main__":
    unittest.main()
