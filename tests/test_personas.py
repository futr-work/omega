"""Unit tests for Pattern 3: Named Identities & Secret-Leak Sentinel."""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

OMEGA_HOME = Path.home() / ".local" / "share" / "omega-swarm"
sys.path.insert(0, str(OMEGA_HOME))

from lib.personas import (
    DEFAULT_ROSTER,
    DEFAULT_ROSTER_PATH,
    assign_builder,
    load_roster,
    render_named_review_prompt,
    scan_diff_for_secrets,
    select_reviewer,
)


class TestLoadRoster(unittest.TestCase):
    def test_default_roster_when_missing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "does-not-exist.json"
            roster = load_roster(missing)
            self.assertEqual(
                [r["name"] for r in roster["reviewers"]],
                ["Mara", "Kestrel", "Vance"],
            )
            self.assertEqual(
                [b["name"] for b in roster["builders"]],
                ["Forge", "Bram", "Tessa", "Soren", "Nyx", "Orin"],
            )
            # Mutating returned roster must not mutate DEFAULT_ROSTER
            roster["reviewers"].clear()
            self.assertEqual(len(DEFAULT_ROSTER["reviewers"]), 3)

    def test_merges_missing_defaults_from_partial_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "roster.json"
            path.write_text(
                json.dumps(
                    {
                        "builders": [{"name": "Rook", "role": "Custom Builder"}],
                        "team": "night-shift",
                    }
                ),
                encoding="utf-8",
            )
            roster = load_roster(path)
            self.assertEqual([b["name"] for b in roster["builders"]], ["Rook"])
            self.assertEqual(
                [r["name"] for r in roster["reviewers"]],
                ["Mara", "Kestrel", "Vance"],
            )
            self.assertEqual(roster["team"], "night-shift")

    def test_malformed_json_falls_back_to_default(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "bad.json"
            path.write_text("{not valid json", encoding="utf-8")
            roster = load_roster(path)
            self.assertEqual(roster, DEFAULT_ROSTER)

    def test_default_roster_path_location(self) -> None:
        self.assertEqual(
            DEFAULT_ROSTER_PATH,
            Path.home() / ".local" / "state" / "omega" / "roster.json",
        )


class TestAssignBuilder(unittest.TestCase):
    def test_deterministic_sha256_assignment_and_trailer(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "none.json"
            task = "omega-ticket-42: harden auth middleware"
            first = assign_builder(task, roster_path=missing)
            second = assign_builder(task, roster_path=missing)
            self.assertEqual(first, second)

            expected_idx = (
                int(hashlib.sha256(task.encode("utf-8")).hexdigest(), 16)
                % len(DEFAULT_ROSTER["builders"])
            )
            expected_name = DEFAULT_ROSTER["builders"][expected_idx]["name"]
            self.assertEqual(first["name"], expected_name)
            self.assertEqual(
                first["trailer"],
                f"Co-authored-by: {expected_name} <{expected_name.lower()}@omega.local>",
            )
            self.assertTrue(first["role"])

    def test_custom_roster_builder_assignment(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "roster.json"
            path.write_text(
                json.dumps({"builders": [{"name": "Atlas", "role": "Solo Builder"}]}),
                encoding="utf-8",
            )
            assigned = assign_builder("any-task", roster_path=path)
            self.assertEqual(assigned["name"], "Atlas")
            self.assertEqual(
                assigned["trailer"],
                "Co-authored-by: Atlas <atlas@omega.local>",
            )


class TestSelectReviewer(unittest.TestCase):
    def test_round_robin_rotation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "none.json"
            names = [select_reviewer(i, "Forge", roster_path=missing)["name"] for i in range(6)]
            self.assertEqual(names, ["Mara", "Kestrel", "Vance", "Mara", "Kestrel", "Vance"])

    def test_select_by_focus(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "none.json"
            self.assertEqual(
                select_reviewer(0, "Forge", focus="correctness", roster_path=missing)["name"],
                "Mara",
            )
            self.assertEqual(
                select_reviewer(0, "Forge", focus="SECURITY", roster_path=missing)["name"],
                "Kestrel",
            )
            self.assertEqual(
                select_reviewer(0, "Forge", focus="tests", roster_path=missing)["name"],
                "Vance",
            )

    def test_excludes_builder_name(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "none.json"
            # Exclude Mara across all iterations
            for i in range(6):
                rev = select_reviewer(i, "Mara", roster_path=missing)
                self.assertNotEqual(rev["name"].lower(), "mara")

            # Even if focus matches the excluded builder name, must pick someone else
            rev_focus = select_reviewer(0, "Kestrel", focus="security", roster_path=missing)
            self.assertNotEqual(rev_focus["name"].lower(), "kestrel")

    def test_excludes_builder_even_with_single_matching_custom_reviewer(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "roster.json"
            path.write_text(
                json.dumps(
                    {
                        "reviewers": [
                            {
                                "name": "Mara",
                                "focus": "correctness",
                                "title": "Solo",
                                "rubric": "Check everything",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            rev = select_reviewer(0, "Mara", roster_path=path)
            self.assertNotEqual(rev["name"].lower(), "mara")


class TestRenderNamedReviewPrompt(unittest.TestCase):
    def test_prompt_contains_identity_rubric_schema_and_diff(self) -> None:
        reviewer = DEFAULT_ROSTER["reviewers"][1]  # Kestrel
        diff = "@@ -1,1 +1,2 @@\n+print('hello')\n"
        prompt = render_named_review_prompt(reviewer, "Tessa", diff)

        self.assertIn("Kestrel", prompt)
        self.assertIn("Security & Safety-Rail Sentinel", prompt)
        self.assertIn("Tessa", prompt)
        self.assertIn(reviewer["rubric"], prompt)
        self.assertIn('"verdict": "APPROVED" | "REJECTED"', prompt)
        self.assertIn('"reviewer": "Kestrel"', prompt)
        self.assertIn('"summary"', prompt)
        self.assertIn('"findings"', prompt)
        self.assertIn(diff, prompt)


class TestScanDiffForSecrets(unittest.TestCase):
    def test_detects_all_secret_types_and_redacts_values(self) -> None:
        stripe_live = "sk_live_99aBcDeFgHiJkLmNoPqR"
        stripe_test = "sk_test_11zYxWvUtSrQpOnMlKjI"
        anthropic = "sk-ant-api03-secretTokenValue987654321"
        openai = "sk-AbCdEfGhIjKlMnOpQrStUvWxYz1234"
        ghp = "ghp_1234567890abcdefghijKLMNOPQRST"
        gh_pat = "github_pat_11ABCDEFG_0123456789abcdef"
        aws = "AKIAIOSFODNN7EXAMPLE"
        priv_key = "-----BEGIN OPENSSH PRIVATE KEY-----"
        jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
        hardcoded_pw = "Tr0ub4dor&RealProd99"
        hardcoded_tok = "prod_internal_bearer_998877"

        diff = "\n".join(
            [
                "diff --git a/config.py b/config.py",
                "--- a/config.py",
                "+++ b/config.py",
                "@@ -10,2 +10,13 @@",
                " context_line = True",
                f'+STRIPE_LIVE = "{stripe_live}"',
                f'+STRIPE_TEST = "{stripe_test}"',
                f'+ANTHROPIC = "{anthropic}"',
                f'+OPENAI = "{openai}"',
                f'+GH_CLASSIC = "{ghp}"',
                f'+GH_FINE = "{gh_pat}"',
                f'+AWS_ID = "{aws}"',
                f"+{priv_key}",
                f'+JWT = "{jwt}"',
                f'+password = "{hardcoded_pw}"',
                f"+api_token: '{hardcoded_tok}'",
            ]
        )

        findings = scan_diff_for_secrets(diff)
        rules = [f["rule"] for f in findings]
        self.assertEqual(
            rules,
            [
                "stripe_live_key",
                "stripe_test_key",
                "anthropic_api_key",
                "openai_api_key",
                "github_pat_classic",
                "github_pat_fine_grained",
                "aws_access_key_id",
                "private_key_block",
                "jwt_token",
                "hardcoded_secret",
                "hardcoded_secret",
            ],
        )

        # Verify line numbers tracked from @@ +10 @@ (context is 10, first '+' is 11)
        self.assertEqual([f["line_no"] for f in findings], [str(n) for n in range(11, 22)])

        # Verify NO raw secret value leaks into any snippet
        raw_secrets = [
            stripe_live,
            stripe_test,
            anthropic,
            openai,
            ghp,
            gh_pat,
            aws,
            priv_key,
            jwt,
            hardcoded_pw,
            hardcoded_tok,
        ]
        for finding in findings:
            self.assertIn("[REDACTED]", finding["snippet"])
            for secret in raw_secrets:
                self.assertNotIn(secret, finding["snippet"])

    def test_ignores_removed_context_headers_and_placeholders(self) -> None:
        diff = "\n".join(
            [
                "diff --git a/app.py b/app.py",
                "--- a/app.py",
                "+++ b/sk_live_in_filename.py",
                "@@ -1,6 +1,8 @@",
                '-OLD_STRIPE = "sk_live_removedKey1234567890"',
                '-OLD_AWS = "AKIAIOSFODNN7EXAMPLE"',
                ' CONTEXT_KEY = "ghp_1234567890abcdefghijKLMNOPQRST"',
                '+password = "example_password_123"',
                '+api_token = "changeme_right_now"',
                '+secret_key = "dummy_secret_value"',
                "+api_key = 'test_key_value_99'",
                '+password = "xxxxxxxxxxxx"',
                '+normal_var = "hello world"',
            ]
        )
        self.assertEqual(scan_diff_for_secrets(diff), [])


if __name__ == "__main__":
    unittest.main()
