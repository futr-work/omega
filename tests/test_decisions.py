"""Unit tests for Pattern 2: Founder Decision Distillation & Proxy Triage."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

OMEGA_HOME = Path.home() / ".local" / "share" / "omega-swarm"
sys.path.insert(0, str(OMEGA_HOME))

from lib.decisions import (
    DEFAULT_LEDGER_PATH,
    DEFAULT_PRINCIPLES_PATH,
    DEFAULT_RULINGS_PATH,
    HARD_ESCALATION_KEYWORDS,
    distill_principles,
    evaluate_question_with_proxy,
    load_decisions,
    record_decision,
)


class TestDecisions(unittest.TestCase):
    def test_default_paths(self) -> None:
        self.assertEqual(
            DEFAULT_LEDGER_PATH,
            Path.home() / ".local" / "state" / "omega" / "founder-decisions.jsonl",
        )
        self.assertEqual(
            DEFAULT_PRINCIPLES_PATH,
            Path.home() / ".local" / "state" / "omega" / "founder-principles.md",
        )
        self.assertEqual(
            DEFAULT_RULINGS_PATH,
            Path.home() / ".agent-workspace-live" / "docs" / "vault" / "rulings.md",
        )

    def test_record_and_load_decisions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ledger = Path(td) / "nested" / "state" / "founder-decisions.jsonl"
            self.assertEqual(load_decisions(ledger_path=ledger), [])

            first = record_decision(
                "omega",
                "Should we require unit tests for new modules?",
                "Yes, require stdlib unittest coverage before draft PR.",
                context_sha="abc1234",
                source="cli",
                auto_proxy=False,
                ledger_path=ledger,
            )
            second = record_decision(
                "kanister",
                "Should we use strict typing on public APIs?",
                "Yes, annotate all exported functions.",
                source="telegram",
                auto_proxy=True,
                ledger_path=ledger,
            )

            self.assertTrue(ledger.exists())
            lines = ledger.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            parsed = json.loads(lines[0])
            self.assertEqual(parsed["project"], "omega")
            self.assertEqual(parsed["context_sha"], "abc1234")
            self.assertEqual(parsed["source"], "cli")
            self.assertFalse(parsed["auto_proxy"])
            self.assertTrue(parsed["timestamp"].endswith("Z"))
            self.assertEqual(first["timestamp"], parsed["timestamp"])

            all_items = load_decisions(ledger_path=ledger)
            self.assertEqual(len(all_items), 2)
            self.assertEqual(all_items[1]["project"], second["project"])
            self.assertTrue(all_items[1]["auto_proxy"])

            omega_only = load_decisions(ledger_path=ledger, project="omega")
            self.assertEqual(len(omega_only), 1)
            self.assertEqual(omega_only[0]["question"], first["question"])

    def test_distill_principles_with_and_without_rulings(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ledger = root / "decisions.jsonl"
            rulings = root / "rulings.md"
            out_md = root / "out" / "founder-principles.md"

            record_decision(
                "omega",
                "Should we require unit tests for new modules?",
                "Yes, require unit tests and fail closed when missing.",
                ledger_path=ledger,
            )

            # Dry run should not create the output file
            dry_meta = distill_principles(
                ledger_path=ledger,
                rulings_path=rulings,
                out_path=out_md,
                dry_run=True,
            )
            self.assertFalse(out_md.exists())
            self.assertEqual(dry_meta["decision_count"], 1)
            self.assertFalse(dry_meta["rulings_included"])
            self.assertTrue(dry_meta["dry_run"])

            # Write with rulings present
            rulings.write_text("# Vault Rulings\n- Always open Draft PRs.\n", encoding="utf-8")
            meta = distill_principles(
                ledger_path=ledger,
                rulings_path=rulings,
                out_path=out_md,
                dry_run=False,
            )
            self.assertEqual(meta["out_path"], str(out_md))
            self.assertEqual(meta["decision_count"], 1)
            self.assertTrue(meta["rulings_included"])
            self.assertFalse(meta["dry_run"])
            self.assertTrue(out_md.exists())

            content = out_md.read_text(encoding="utf-8")
            self.assertIn("## Hard Escalation Boundaries (Always Escalate to HD)", content)
            self.assertIn("## Distilled Precedents", content)
            self.assertIn("## Proxy Strictness Rule", content)
            self.assertIn("prefer pushing back", content.lower())
            self.assertIn("Always open Draft PRs.", content)

    def test_hard_boundary_always_escalates_even_with_exact_precedent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ledger = root / "decisions.jsonl"
            principles = root / "founder-principles.md"

            sensitive_q = "Can we deploy to production and rotate the API key?"
            record_decision(
                "omega",
                sensitive_q,
                "Approved previously in an emergency.",
                ledger_path=ledger,
            )
            distill_principles(
                ledger_path=ledger,
                rulings_path=root / "missing-rulings.md",
                out_path=principles,
            )

            res = evaluate_question_with_proxy(
                "omega",
                sensitive_q,
                principles_path=principles,
                ledger_path=ledger,
            )
            self.assertEqual(res["action"], "escalate")
            self.assertEqual(res["answer"], "")
            self.assertEqual(res["confidence"], 0.0)
            self.assertTrue(res["hard_boundary_hit"])
            self.assertIn("Hard escalation boundary matched:", res["reason"])

            # Verify every configured hard boundary keyword triggers escalation case-insensitively
            for kw in HARD_ESCALATION_KEYWORDS:
                check = evaluate_question_with_proxy(
                    "omega",
                    f"Please confirm action involving {kw.upper()} now.",
                    principles_path=principles,
                    ledger_path=ledger,
                )
                self.assertEqual(check["action"], "escalate", f"Failed to escalate on {kw}")
                self.assertTrue(check["hard_boundary_hit"], f"hard_boundary_hit False on {kw}")
                self.assertEqual(check["confidence"], 0.0)

    def test_high_confidence_auto_answer(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ledger = root / "decisions.jsonl"
            principles = root / "founder-principles.md"

            record_decision(
                "omega",
                "Should we require stdlib unit tests before opening a draft PR?",
                "Yes, require passing stdlib unit tests before opening a draft PR.",
                ledger_path=ledger,
            )
            distill_principles(
                ledger_path=ledger,
                rulings_path=root / "missing-rulings.md",
                out_path=principles,
            )

            # Exact match
            exact = evaluate_question_with_proxy(
                "omega",
                "Should we require stdlib unit tests before opening a draft PR?",
                principles_path=principles,
                ledger_path=ledger,
            )
            self.assertEqual(exact["action"], "auto_answer")
            self.assertFalse(exact["hard_boundary_hit"])
            self.assertGreaterEqual(exact["confidence"], 0.90)
            self.assertTrue(exact["answer"].startswith("[auto-proxy] "))
            self.assertIn("strictness", exact["answer"].lower())

            # Near-duplicate phrasing match
            near = evaluate_question_with_proxy(
                "omega",
                "Should we require stdlib unit tests before opening draft PRs?",
                principles_path=principles,
                ledger_path=ledger,
            )
            self.assertEqual(near["action"], "auto_answer")
            self.assertFalse(near["hard_boundary_hit"])
            self.assertGreaterEqual(near["confidence"], 0.90)
            self.assertTrue(near["answer"].startswith("[auto-proxy] "))

            # Matching from distilled principles file alone when ledger is absent
            principles_only = evaluate_question_with_proxy(
                "omega",
                "Should we require stdlib unit tests before opening a draft PR?",
                principles_path=principles,
                ledger_path=root / "nonexistent.jsonl",
            )
            self.assertEqual(principles_only["action"], "auto_answer")
            self.assertGreaterEqual(principles_only["confidence"], 0.90)

    def test_low_confidence_fails_closed_to_escalate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ledger = root / "decisions.jsonl"
            principles = root / "founder-principles.md"

            # Empty ledger & principles -> fail closed
            empty_res = evaluate_question_with_proxy(
                "omega",
                "Should we add a JSON output flag to the status command?",
                principles_path=principles,
                ledger_path=ledger,
            )
            self.assertEqual(empty_res["action"], "escalate")
            self.assertFalse(empty_res["hard_boundary_hit"])
            self.assertEqual(empty_res["answer"], "")
            self.assertLess(empty_res["confidence"], 0.90)

            record_decision(
                "omega",
                "Should we require stdlib unit tests before opening a draft PR?",
                "Yes, always require stdlib unit tests.",
                ledger_path=ledger,
            )

            # Unrelated / low-overlap question -> fail closed
            low_res = evaluate_question_with_proxy(
                "omega",
                "Should we format markdown tables with aligned pipes?",
                principles_path=principles,
                ledger_path=ledger,
            )
            self.assertEqual(low_res["action"], "escalate")
            self.assertFalse(low_res["hard_boundary_hit"])
            self.assertEqual(low_res["answer"], "")
            self.assertLess(low_res["confidence"], 0.90)


if __name__ == "__main__":
    unittest.main()
