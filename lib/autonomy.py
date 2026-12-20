"""Graduated Autonomy Ladders & Calibration Metrics (Pattern 4) for Omega Swarm."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from lib.core import REGISTRY_PATH, load_json, now_iso, save_json

TIERS: tuple[str, ...] = ("L0", "L1", "L2", "L3")

DEFAULT_TIER: str = "L1"

TIER_DESCRIPTIONS: dict[str, str] = {
    "L0": "Dry-run only (no real edits or commits)",
    "L1": "Local branch + draft PR (human merges)",
    "L2": "Auto-merge squad branches when gate + named reviewer pass",
    "L3": "Auto-open PRs for labeled omega-ready tickets",
}


def compute_calibration(state: dict[str, Any]) -> dict[str, Any]:
    """Compute calibration metrics from an omega project's state dictionary."""
    raw_history = state.get("history", [])
    history: list[dict[str, Any]] = (
        [entry for entry in raw_history if isinstance(entry, dict)]
        if isinstance(raw_history, list)
        else []
    )

    total_iterations = len(history)
    founder_overrides = int(state.get("founder_overrides", 0) or 0)
    reverts = int(state.get("reverts", 0) or 0)

    # Review first-pass rate: fraction of reviewed iterations where
    # review == "APPROVED" and gate == "GREEN" without prior rejection on the
    # same iteration/streak.
    reviewed = 0
    first_pass = 0
    in_rejection_streak = False
    last_rejected_iteration: Any = None

    # MTTR: mean iterations spent in RED before returning to GREEN.
    red_episodes: list[int] = []
    current_red_run = 0

    for entry in history:
        gate = str(entry.get("gate") or "").upper()
        review = str(entry.get("review") or "").upper()
        iteration = entry.get("iteration")

        if gate == "RED":
            current_red_run += 1
        elif gate == "GREEN":
            if current_red_run > 0:
                red_episodes.append(current_red_run)
                current_red_run = 0

        if review and review != "SKIPPED":
            reviewed += 1
            if review == "REJECTED":
                in_rejection_streak = True
                last_rejected_iteration = iteration
            elif review == "APPROVED":
                same_iter_retry = (
                    iteration is not None and iteration == last_rejected_iteration
                )
                if gate == "GREEN" and not in_rejection_streak and not same_iter_retry:
                    first_pass += 1
                if gate == "GREEN":
                    in_rejection_streak = False
                    last_rejected_iteration = None

    review_first_pass_rate = (first_pass / reviewed) if reviewed > 0 else 0.0
    founder_override_rate = founder_overrides / max(1, total_iterations)
    revert_rate = reverts / max(1, total_iterations)
    mttr_iterations = (
        (sum(red_episodes) / len(red_episodes)) if red_episodes else 0.0
    )

    # Trailing streak of GREEN + (APPROVED or SKIPPED) in history.
    consecutive_clean_commits = 0
    for entry in reversed(history):
        gate = str(entry.get("gate") or "").upper()
        review = str(entry.get("review") or "").upper()
        if gate == "GREEN" and review in ("APPROVED", "SKIPPED"):
            consecutive_clean_commits += 1
        else:
            break

    return {
        "total_iterations": total_iterations,
        "review_first_pass_rate": review_first_pass_rate,
        "founder_override_rate": founder_override_rate,
        "revert_rate": revert_rate,
        "mttr_iterations": mttr_iterations,
        "consecutive_clean_commits": consecutive_clean_commits,
    }


def evaluate_tier_transition(
    current_tier: str,
    calibration: dict[str, Any],
    *,
    safety_violation: bool = False,
    consecutive_reds: int = 0,
) -> dict[str, Any]:
    """Evaluate whether a project should promote, demote, or hold its autonomy tier."""
    if current_tier not in TIERS:
        raise ValueError(f"Unknown autonomy tier: {current_tier!r}. Expected one of {TIERS}")

    idx = TIERS.index(current_tier)

    # Immediate auto-demotion check (highest priority).
    if safety_violation or consecutive_reds >= 3:
        reasons: list[str] = []
        if safety_violation:
            reasons.append("safety violation detected")
        if consecutive_reds >= 3:
            reasons.append(f"{consecutive_reds} consecutive RED iterations (>= 3)")
        reason_text = "; ".join(reasons)

        target_idx = max(0, idx - 1)
        recommended_tier = TIERS[target_idx]
        if target_idx < idx:
            return {
                "current_tier": current_tier,
                "recommended_tier": recommended_tier,
                "action": "demote",
                "reason": f"Auto-demote {current_tier} -> {recommended_tier}: {reason_text}",
            }
        return {
            "current_tier": current_tier,
            "recommended_tier": current_tier,
            "action": "hold",
            "reason": f"Already at minimum tier {current_tier} ({reason_text})",
        }

    clean = int(calibration.get("consecutive_clean_commits", 0) or 0)
    override_rate = float(calibration.get("founder_override_rate", 0.0) or 0.0)
    revert_rate = float(calibration.get("revert_rate", 0.0) or 0.0)
    first_pass = float(calibration.get("review_first_pass_rate", 0.0) or 0.0)

    if current_tier == "L0":
        if clean >= 3:
            return {
                "current_tier": "L0",
                "recommended_tier": "L1",
                "action": "promote",
                "reason": f"Met L0 -> L1 criteria: {clean} consecutive clean commits (>= 3)",
            }
        return {
            "current_tier": "L0",
            "recommended_tier": "L0",
            "action": "hold",
            "reason": f"Need >= 3 consecutive clean commits for L1 (currently {clean})",
        }

    if current_tier == "L1":
        if clean >= 20 and override_rate == 0.0 and first_pass >= 0.90:
            return {
                "current_tier": "L1",
                "recommended_tier": "L2",
                "action": "promote",
                "reason": (
                    f"Met L1 -> L2 criteria: {clean} clean commits (>= 20), "
                    f"override_rate={override_rate:.2f}, first_pass={first_pass:.2f}"
                ),
            }
        return {
            "current_tier": "L1",
            "recommended_tier": "L1",
            "action": "hold",
            "reason": (
                f"Criteria for L2 not yet met (clean={clean}/20, "
                f"override_rate={override_rate:.2f}, first_pass={first_pass:.2f}/0.90)"
            ),
        }

    if current_tier == "L2":
        if (
            clean >= 40
            and override_rate == 0.0
            and revert_rate <= 0.01
            and first_pass >= 0.95
        ):
            return {
                "current_tier": "L2",
                "recommended_tier": "L3",
                "action": "promote",
                "reason": (
                    f"Met L2 -> L3 criteria: {clean} clean commits (>= 40), "
                    f"override_rate={override_rate:.2f}, revert_rate={revert_rate:.3f}, "
                    f"first_pass={first_pass:.2f}"
                ),
            }
        return {
            "current_tier": "L2",
            "recommended_tier": "L2",
            "action": "hold",
            "reason": (
                f"Criteria for L3 not yet met (clean={clean}/40, "
                f"override_rate={override_rate:.2f}, revert_rate={revert_rate:.3f}/0.010, "
                f"first_pass={first_pass:.2f}/0.95)"
            ),
        }

    return {
        "current_tier": current_tier,
        "recommended_tier": current_tier,
        "action": "hold",
        "reason": f"Already at maximum tier {current_tier}",
    }


def _load_registry_at(path: Path) -> dict[str, Any]:
    data = load_json(path, {"projects": {}, "squads": {}})
    if not isinstance(data, dict):
        data = {"projects": {}, "squads": {}}
    if not isinstance(data.get("projects"), dict):
        data["projects"] = {}
    if not isinstance(data.get("squads"), dict):
        data["squads"] = {}
    return data


def get_project_autonomy(
    project: str, registry_path: Path | None = None
) -> dict[str, Any]:
    """Read the autonomy block for a project from the registry (defaulting to L1)."""
    path = Path(registry_path) if registry_path is not None else REGISTRY_PATH
    reg = _load_registry_at(path)
    proj = reg["projects"].get(project)
    raw = proj.get("autonomy") if isinstance(proj, dict) else None

    tier = DEFAULT_TIER
    reason = ""
    updated_at: str | None = None
    history: list[dict[str, Any]] = []

    if isinstance(raw, dict):
        raw_tier = raw.get("tier")
        if isinstance(raw_tier, str) and raw_tier in TIERS:
            tier = raw_tier
        reason = str(raw.get("reason") or "")
        updated_at = raw.get("updated_at")
        if isinstance(raw.get("history"), list):
            history = list(raw["history"])

    return {
        "tier": tier,
        "description": TIER_DESCRIPTIONS[tier],
        "reason": reason,
        "updated_at": updated_at,
        "history": history,
    }


def set_project_autonomy(
    project: str,
    tier: str,
    reason: str = "",
    registry_path: Path | None = None,
) -> dict[str, Any]:
    """Atomically update the autonomy block on registry['projects'][project]."""
    if tier not in TIERS:
        raise ValueError(f"Unknown autonomy tier: {tier!r}. Expected one of {TIERS}")

    path = Path(registry_path) if registry_path is not None else REGISTRY_PATH
    reg = _load_registry_at(path)
    proj = reg["projects"].get(project)
    if not isinstance(proj, dict):
        proj = {}
        reg["projects"][project] = proj

    prev = proj.get("autonomy") if isinstance(proj.get("autonomy"), dict) else {}
    prev_tier = prev.get("tier") if prev.get("tier") in TIERS else DEFAULT_TIER
    prev_history = list(prev.get("history", [])) if isinstance(prev.get("history"), list) else []

    ts = now_iso()
    prev_history.append(
        {
            "ts": ts,
            "from": prev_tier,
            "to": tier,
            "reason": reason,
        }
    )

    autonomy_block: dict[str, Any] = {
        "tier": tier,
        "description": TIER_DESCRIPTIONS[tier],
        "reason": reason,
        "updated_at": ts,
        "history": prev_history[-50:],
    }
    proj["autonomy"] = autonomy_block
    save_json(path, reg)
    return autonomy_block
