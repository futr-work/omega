"""Unit tests for Graduated Autonomy Ladders & Calibration Metrics (lib/autonomy.py)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

OMEGA_HOME = Path.home() / ".local" / "share" / "omega-swarm"
sys.path.insert(0, str(OMEGA_HOME))

from lib.autonomy import (
    TIER_DESCRIPTIONS,
    TIERS,
    compute_calibration,
    evaluate_tier_transition,
    get_project_autonomy,
    set_project_autonomy,
)


class TestComputeCalibration(unittest.TestCase):
    def test_empty_state(self) -> None:
        cal = compute_calibration({})
        self.assertEqual(cal["total_iterations"], 0)
        self.assertEqual(cal["review_first_pass_rate"], 0.0)
        self.assertEqual(cal["founder_override_rate"], 0.0)
        self.assertEqual(cal["revert_rate"], 0.0)
        self.assertEqual(cal["mttr_iterations"], 0.0)
        self.assertEqual(cal["consecutive_clean_commits"], 0)

    def test_all_green_approved_and_skipped(self) -> None:
        state = {
            "history": [
                {"iteration": 1, "gate": "GREEN", "review": "APPROVED"},
                {"iteration": 2, "gate": "GREEN", "review": "SKIPPED"},
                {"iteration": 3, "gate": "GREEN", "review": "APPROVED"},
                {"iteration": 4, "gate": "GREEN", "review": "APPROVED"},
            ]
        }
        cal = compute_calibration(state)
        self.assertEqual(cal["total_iterations"], 4)
        self.assertEqual(cal["review_first_pass_rate"], 1.0)
        self.assertEqual(cal["founder_override_rate"], 0.0)
        self.assertEqual(cal["revert_rate"], 0.0)
        self.assertEqual(cal["mttr_iterations"], 0.0)
        self.assertEqual(cal["consecutive_clean_commits"], 4)

    def test_mixed_red_green_mttr_and_rejection_streak(self) -> None:
        state = {
            "history": [
                {"iteration": 1, "gate": "GREEN", "review": "APPROVED"},  # first-pass #1
                {"iteration": 2, "gate": "RED", "review": "REJECTED"},    # red run 1 (len 2), rejection streak starts
                {"iteration": 3, "gate": "RED", "review": "SKIPPED"},
                {"iteration": 4, "gate": "GREEN", "review": "APPROVED"},  # resolves red run 1 & rejection streak (not first-pass)
                {"iteration": 5, "gate": "RED", "review": "SKIPPED"},     # red run 2 (len 1)
                {"iteration": 6, "gate": "GREEN", "review": "APPROVED"},  # resolves red run 2, first-pass #2
                {"iteration": 7, "gate": "GREEN", "review": "SKIPPED"},   # clean trailing #2
            ]
        }
        cal = compute_calibration(state)
        self.assertEqual(cal["total_iterations"], 7)
        # Reviewed entries: iter 1 (APPROVED, first-pass), iter 2 (REJECTED),
        # iter 4 (APPROVED, retry after rejection), iter 6 (APPROVED, first-pass) -> 2/4 = 0.5
        self.assertAlmostEqual(cal["review_first_pass_rate"], 0.5)
        # RED episodes: [2, 1] -> mean 1.5
        self.assertAlmostEqual(cal["mttr_iterations"], 1.5)
        # Trailing clean: iter 6 (GREEN+APPROVED), iter 7 (GREEN+SKIPPED) -> 2
        self.assertEqual(cal["consecutive_clean_commits"], 2)

    def test_founder_overrides_and_reverts(self) -> None:
        state = {
            "history": [
                {"iteration": i, "gate": "GREEN", "review": "APPROVED"}
                for i in range(1, 11)
            ],
            "founder_overrides": 2,
            "reverts": 1,
        }
        cal = compute_calibration(state)
        self.assertEqual(cal["total_iterations"], 10)
        self.assertAlmostEqual(cal["founder_override_rate"], 0.2)
        self.assertAlmostEqual(cal["revert_rate"], 0.1)


class TestEvaluateTierTransition(unittest.TestCase):
    def test_tiers_and_descriptions(self) -> None:
        self.assertEqual(TIERS, ("L0", "L1", "L2", "L3"))
        for tier in TIERS:
            self.assertIn(tier, TIER_DESCRIPTIONS)
            self.assertTrue(TIER_DESCRIPTIONS[tier])

    def test_hold_when_criteria_unmet(self) -> None:
        cal = {
            "consecutive_clean_commits": 2,
            "founder_override_rate": 0.0,
            "revert_rate": 0.0,
            "review_first_pass_rate": 1.0,
        }
        res = evaluate_tier_transition("L0", cal)
        self.assertEqual(res["action"], "hold")
        self.assertEqual(res["current_tier"], "L0")
        self.assertEqual(res["recommended_tier"], "L0")

        res_l3 = evaluate_tier_transition("L3", cal)
        self.assertEqual(res_l3["action"], "hold")
        self.assertEqual(res_l3["recommended_tier"], "L3")

    def test_promote_l0_to_l1(self) -> None:
        cal = {
            "consecutive_clean_commits": 3,
            "founder_override_rate": 0.0,
            "revert_rate": 0.0,
            "review_first_pass_rate": 0.0,
        }
        res = evaluate_tier_transition("L0", cal)
        self.assertEqual(res["action"], "promote")
        self.assertEqual(res["recommended_tier"], "L1")

    def test_promote_l1_to_l2(self) -> None:
        cal = {
            "consecutive_clean_commits": 20,
            "founder_override_rate": 0.0,
            "revert_rate": 0.0,
            "review_first_pass_rate": 0.90,
        }
        res = evaluate_tier_transition("L1", cal)
        self.assertEqual(res["action"], "promote")
        self.assertEqual(res["recommended_tier"], "L2")

        # Blocked by founder override > 0
        cal_override = dict(cal, founder_override_rate=0.05)
        self.assertEqual(evaluate_tier_transition("L1", cal_override)["action"], "hold")

        # Blocked by review_first_pass_rate < 0.90
        cal_low_fp = dict(cal, review_first_pass_rate=0.89)
        self.assertEqual(evaluate_tier_transition("L1", cal_low_fp)["action"], "hold")

    def test_promote_l2_to_l3(self) -> None:
        cal = {
            "consecutive_clean_commits": 40,
            "founder_override_rate": 0.0,
            "revert_rate": 0.01,
            "review_first_pass_rate": 0.95,
        }
        res = evaluate_tier_transition("L2", cal)
        self.assertEqual(res["action"], "promote")
        self.assertEqual(res["recommended_tier"], "L3")

        # Blocked by revert_rate > 0.01
        cal_high_revert = dict(cal, revert_rate=0.02)
        self.assertEqual(evaluate_tier_transition("L2", cal_high_revert)["action"], "hold")

        # Blocked by review_first_pass_rate < 0.95
        cal_low_fp = dict(cal, review_first_pass_rate=0.94)
        self.assertEqual(evaluate_tier_transition("L2", cal_low_fp)["action"], "hold")

    def test_safety_violation_demotes_immediately(self) -> None:
        cal = {
            "consecutive_clean_commits": 50,
            "founder_override_rate": 0.0,
            "revert_rate": 0.0,
            "review_first_pass_rate": 1.0,
        }
        res = evaluate_tier_transition("L2", cal, safety_violation=True)
        self.assertEqual(res["action"], "demote")
        self.assertEqual(res["current_tier"], "L2")
        self.assertEqual(res["recommended_tier"], "L1")

        # Clamps at L0
        res_l0 = evaluate_tier_transition("L0", cal, safety_violation=True)
        self.assertEqual(res_l0["recommended_tier"], "L0")
        self.assertEqual(res_l0["action"], "hold")

    def test_consecutive_reds_demotes(self) -> None:
        cal = {
            "consecutive_clean_commits": 0,
            "founder_override_rate": 0.0,
            "revert_rate": 0.0,
            "review_first_pass_rate": 0.5,
        }
        # 2 consecutive reds does not demote
        res_two = evaluate_tier_transition("L2", cal, consecutive_reds=2)
        self.assertEqual(res_two["action"], "hold")
        self.assertEqual(res_two["recommended_tier"], "L2")

        # 3 consecutive reds demotes one tier
        res_three = evaluate_tier_transition("L2", cal, consecutive_reds=3)
        self.assertEqual(res_three["action"], "demote")
        self.assertEqual(res_three["recommended_tier"], "L1")

        res_l1 = evaluate_tier_transition("L1", cal, consecutive_reds=4)
        self.assertEqual(res_l1["action"], "demote")
        self.assertEqual(res_l1["recommended_tier"], "L0")

    def test_invalid_tier_raises(self) -> None:
        with self.assertRaises(ValueError):
            evaluate_tier_transition("L9", {})


class TestRegistryAutonomy(unittest.TestCase):
    def test_get_default_and_set_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            reg_path = Path(td) / "registry.json"
            # Pre-populate a project without an autonomy block
            reg_path.write_text(
                json.dumps(
                    {
                        "projects": {
                            "demo": {"path": "/tmp/demo", "branch": "omega/demo"}
                        },
                        "squads": {},
                    }
                ),
                encoding="utf-8",
            )

            default_auto = get_project_autonomy("demo", registry_path=reg_path)
            self.assertEqual(default_auto["tier"], "L1")
            self.assertEqual(default_auto["description"], TIER_DESCRIPTIONS["L1"])
            self.assertEqual(default_auto["history"], [])

            # Missing project also defaults to L1
            missing_auto = get_project_autonomy("nonexistent", registry_path=reg_path)
            self.assertEqual(missing_auto["tier"], "L1")

            # Set tier to L2
            updated = set_project_autonomy(
                "demo", "L2", reason="20 clean commits", registry_path=reg_path
            )
            self.assertEqual(updated["tier"], "L2")
            self.assertEqual(updated["reason"], "20 clean commits")
            self.assertEqual(len(updated["history"]), 1)
            self.assertEqual(updated["history"][0]["from"], "L1")
            self.assertEqual(updated["history"][0]["to"], "L2")

            # Verify persisted on disk and existing project fields preserved
            raw = json.loads(reg_path.read_text(encoding="utf-8"))
            self.assertEqual(raw["projects"]["demo"]["path"], "/tmp/demo")
            self.assertEqual(raw["projects"]["demo"]["autonomy"]["tier"], "L2")

            # Re-read via get_project_autonomy
            loaded = get_project_autonomy("demo", registry_path=reg_path)
            self.assertEqual(loaded["tier"], "L2")
            self.assertEqual(loaded["reason"], "20 clean commits")

            # Demote back to L1 and check history appends
            demoted = set_project_autonomy(
                "demo", "L1", reason="3 consecutive reds", registry_path=reg_path
            )
            self.assertEqual(demoted["tier"], "L1")
            self.assertEqual(len(demoted["history"]), 2)
            self.assertEqual(demoted["history"][1]["from"], "L2")
            self.assertEqual(demoted["history"][1]["to"], "L1")

            # Invalid tier raises ValueError
            with self.assertRaises(ValueError):
                set_project_autonomy("demo", "L99", registry_path=reg_path)


if __name__ == "__main__":
    unittest.main()
