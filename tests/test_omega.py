"""Automated regression test suite for Omega Swarm v3."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

OMEGA_HOME = Path.home() / ".local" / "share" / "omega-swarm"
sys.path.insert(0, str(OMEGA_HOME))

from lib.core import init_project, parse_stream_json_telemetry
from lib.reviewer import parse_verdict
from lib.squad import slugify


class TestOmegaSwarm(unittest.TestCase):
    def test_slugify(self) -> None:
        self.assertEqual(slugify("Add Auth & Tests!!"), "add-auth-tests")

    def test_parse_verdict_json(self) -> None:
        raw = '{"verdict":"REJECTED","summary":"Missing error check","findings":["line 42"]}'
        out = parse_verdict(raw)
        self.assertEqual(out["verdict"], "REJECTED")
        self.assertEqual(out["findings"], ["line 42"])

    def test_parse_verdict_fallback(self) -> None:
        self.assertEqual(parse_verdict("Looks good. APPROVED.")["verdict"], "APPROVED")
        self.assertEqual(parse_verdict("REJECTED due to regression")["verdict"], "REJECTED")

    def test_stream_json_telemetry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            log = Path(td) / "iter-01.log"
            log.write_text(
                '{"type":"tool_use","tool_name":"invoke_subagent","usage":{"input_tokens":100,"output_tokens":50}}\n'
                '{"type":"tool_use","tool_name":"read_file","usage":{"input_tokens":200,"output_tokens":25}}\n',
                encoding="utf-8",
            )
            stats = parse_stream_json_telemetry(log)
            self.assertEqual(stats["subagents"], 1)
            self.assertEqual(stats["tool_calls"], 2)
            self.assertEqual(stats["input_tokens"], 300)
            self.assertEqual(stats["output_tokens"], 75)

    def test_refuses_main_branch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "t@t.local"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
            (repo / "README.md").write_text("hi\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
            with self.assertRaises(SystemExit):
                init_project(repo=repo, branch="main")


if __name__ == "__main__":
    unittest.main()
