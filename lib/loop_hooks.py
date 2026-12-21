"""Unified runtime hooks bridging bin/omega's live start loop with the 6 lib/ modules.

Invoked by the trusted loop runner at three lifecycle points:
  - pre-iter:  assign builder persona, refresh Kanister context-brief, triage
               founder questions with Founder-Proxy, inject dream.md + brief
               + persona + autonomy tier into the next builder prompt.
  - post-gate: run Kestrel secret-sentinel (fail-closed) and named adversarial
               reviewer; persist verdict into omega/state.json.
  - post-iter: emit iteration outcome to Kanister sidecar (:17890 / outbox),
               compute autonomy calibration & tier transition (auto-demote on
               safety violation / >=3 consecutive REDs), and write governed
               evidence under AW_RUNTIME_ROOT when --governed is active.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

# Ensure omega-swarm root is importable when invoked as a script.
_OMEGA_ROOT = Path(__file__).resolve().parent.parent
if str(_OMEGA_ROOT) not in sys.path:
    sys.path.insert(0, str(_OMEGA_ROOT))

from lib.autonomy import (
    compute_calibration,
    evaluate_tier_transition,
    get_project_autonomy,
    set_project_autonomy,
)
from lib.decisions import evaluate_question_with_proxy
from lib.dreamer import read_dream_section
from lib.governed import resolve_runtime_root, write_governed_evidence
from lib.kanister_sync import (
    emit_iteration_outcome,
    read_context_brief_section,
    recall_context_brief,
)
from lib.personas import assign_builder, scan_diff_for_secrets
from lib.reviewer import run_adversarial_review


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds")


def _load_state(state_path: Path) -> dict[str, Any]:
    if not state_path.is_file():
        return {}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _atomic_save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(data, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _git_output(repo: Path, args: list[str]) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        return proc.stdout if proc.returncode == 0 else ""
    except Exception:
        return ""


def run_pre_iter(
    repo: Path,
    project: str,
    *,
    iteration: int = 1,
    dry_run: bool = False,
    addendum_out: Path | None = None,
) -> dict[str, Any]:
    state_path = repo / "omega" / "state.json"
    state = _load_state(state_path)

    # 1. Deterministic named builder persona
    builder = assign_builder(project)
    builder_name = builder["name"]
    builder_role = str(builder.get("role") or builder.get("specialty") or "general")
    builder_trailer = str(builder.get("trailer") or builder.get("git_trailer") or "")

    # 2. Refresh Kanister context brief (best-effort, offline-safe)
    brief_info: dict[str, Any] = {"ok": False}
    try:
        brief_info = recall_context_brief(repo, project, dry_run=dry_run)
    except Exception as exc:
        brief_info = {"ok": False, "error": str(exc)}

    # 3. Current autonomy tier
    autonomy = get_project_autonomy(project)
    tier = autonomy.get("tier", "L0")

    # 4. Founder-Proxy triage on any pending questions_for_founder
    raw_questions = state.get("questions_for_founder")
    questions: list[Any] = raw_questions if isinstance(raw_questions, list) else []
    remaining_questions: list[Any] = []
    triage_results: list[dict[str, Any]] = []
    auto_answered_notes: list[str] = []
    answers_list = state.get("founder_answers")
    if not isinstance(answers_list, list):
        answers_list = []

    for q_item in questions:
        q_text = q_item.get("question", str(q_item)) if isinstance(q_item, dict) else str(q_item)
        q_text = q_text.strip()
        if not q_text:
            continue
        try:
            verdict = evaluate_question_with_proxy(project, q_text, dry_run=dry_run)
        except Exception as exc:
            verdict = {
                "action": "escalate",
                "confidence": 0.0,
                "answer": None,
                "reasoning": f"Founder-Proxy error ({exc}); failed closed to escalate.",
                "matched_precedents": [],
                "hard_boundary_hits": [],
            }
        rec = {
            "question": q_text,
            "action": verdict.get("action", "escalate"),
            "confidence": verdict.get("confidence", 0.0),
            "answer": verdict.get("answer"),
            "reasoning": verdict.get("reasoning", ""),
            "hard_boundary_hits": verdict.get("hard_boundary_hits", []),
            "ts": _now_iso(),
        }
        triage_results.append(rec)
        if rec["action"] == "auto_answer" and rec["answer"]:
            answers_list.append(
                {
                    "question": q_text,
                    "answer": rec["answer"],
                    "source": "founder_proxy",
                    "confidence": rec["confidence"],
                    "ts": rec["ts"],
                }
            )
            auto_answered_notes.append(f"- Q: {q_text}\n  A (Founder-Proxy, {rec['confidence']:.0%}): {rec['answer']}")
        else:
            remaining_questions.append(q_item)

    # 5. Read dream.md and context-brief.md sections
    dream_section = read_dream_section(repo)
    brief_section = read_context_brief_section(repo)

    # 6. Build prompt addendum
    sections: list[str] = []
    persona_block = (
        f"## Assigned Builder Persona & Autonomy Tier\n"
        f"- Builder: **{builder_name}** ({builder_role})\n"
        f"- Autonomy Tier: **{tier}** — {autonomy.get('description', '')}\n"
    )
    if builder_trailer:
        persona_block += f"- Include git commit trailer when committing: `{builder_trailer}`\n"
    sections.append(persona_block.strip())

    if dream_section:
        sections.append(dream_section.strip())
    if brief_section:
        sections.append(brief_section.strip())
    if auto_answered_notes:
        sections.append("## Founder-Proxy Auto-Resolved Decisions\n" + "\n".join(auto_answered_notes))

    prompt_addendum = "\n\n---\n" + "\n\n".join(sections) + "\n"

    if addendum_out is not None:
        addendum_out.parent.mkdir(parents=True, exist_ok=True)
        addendum_out.write_text(prompt_addendum, encoding="utf-8")

    # Persist updated persona / triage state
    if state_path.is_file():
        state["builder_persona"] = {
            "name": builder_name,
            "role": builder_role,
            "specialty": builder_role,
            "git_trailer": builder_trailer,
        }
        state["autonomy_tier"] = tier
        if triage_results:
            state["questions_for_founder"] = remaining_questions
            state["founder_answers"] = answers_list[-50:]
            state["last_triage"] = triage_results[-20:]
        state["updated_at"] = _now_iso()
        _atomic_save_json(state_path, state)

    return {
        "ok": True,
        "iteration": iteration,
        "builder": builder_name,
        "builder_trailer": builder_trailer,
        "autonomy_tier": tier,
        "has_dream": bool(dream_section),
        "has_context_brief": bool(brief_section),
        "brief_source": brief_info.get("source", ""),
        "triage_count": len(triage_results),
        "auto_answered": len(auto_answered_notes),
        "prompt_addendum": prompt_addendum,
    }


def run_post_gate(
    repo: Path,
    work_dir: Path,
    project: str,
    before_head: str,
    *,
    iteration: int = 1,
    dry_run: bool = False,
    builder_name: str = "",
    named_review_enabled: bool = True,
    strict: bool = False,
) -> dict[str, Any]:
    state_path = repo / "omega" / "state.json"
    state = _load_state(state_path)
    resolved_builder = builder_name or (state.get("builder_persona") or {}).get("name") or assign_builder(project)["name"]

    after_head = _git_output(work_dir, ["rev-parse", "HEAD"]).strip()
    diff = _git_output(work_dir, ["diff", f"{before_head}..{after_head}"]) if (before_head and after_head and before_head != after_head) else ""

    # Stage 0: Secret-leak sentinel ALWAYS runs on any non-empty diff (fail-closed)
    secret_hits = scan_diff_for_secrets(diff) if diff else []
    if secret_hits:
        findings = [
            f"Secret-sentinel [{h['rule']}] line {h['line_no']}: {h['snippet']}"
            for h in secret_hits
        ]
        result: dict[str, Any] = {
            "verdict": "REJECTED",
            "reviewer": "Kestrel",
            "reviewer_focus": "security",
            "builder": resolved_builder,
            "safety_violation": True,
            "summary": f"Kestrel blocked commit: {len(secret_hits)} potential secret(s) detected in diff.",
            "findings": findings,
            "engine": "secret-sentinel",
            "iteration": iteration,
            "before_sha": before_head,
            "after_sha": after_head,
            "blocked": True,
            "ts": _now_iso(),
        }
    elif not named_review_enabled:
        result = {
            "verdict": "SKIPPED",
            "reviewer": "",
            "reviewer_focus": "",
            "builder": resolved_builder,
            "safety_violation": False,
            "summary": "Named reviewer disabled for this run.",
            "findings": [],
            "engine": "disabled",
            "iteration": iteration,
            "before_sha": before_head,
            "after_sha": after_head,
            "blocked": False,
            "ts": _now_iso(),
        }
    else:
        review = run_adversarial_review(
            work_dir,
            before_head,
            dry_run=dry_run,
            iteration=iteration,
            builder_name=resolved_builder,
        )
        safety_violation = bool(review.get("safety_violation", False))
        verdict = str(review.get("verdict", "APPROVED")).upper()
        blocked = safety_violation or (strict and verdict == "REJECTED")
        result = {
            "verdict": verdict,
            "reviewer": review.get("reviewer", ""),
            "reviewer_focus": review.get("reviewer_focus", ""),
            "builder": review.get("builder", resolved_builder),
            "safety_violation": safety_violation,
            "summary": str(review.get("summary", "")),
            "findings": review.get("findings", []) if isinstance(review.get("findings"), list) else [],
            "engine": review.get("engine", "unknown"),
            "iteration": iteration,
            "before_sha": before_head,
            "after_sha": after_head,
            "blocked": blocked,
            "ts": _now_iso(),
        }
        if review.get("receipt_path"):
            result["receipt_path"] = str(review["receipt_path"])
        if review.get("operator_verdicts"):
            result["operator_verdicts"] = list(review["operator_verdicts"])

    if state_path.is_file():
        state["last_named_review"] = result
        state["last_review"] = result["verdict"]
        state["last_review_notes"] = result["summary"]
        reviews_hist = state.get("named_reviews")
        if not isinstance(reviews_hist, list):
            reviews_hist = []
        reviews_hist.append(result)
        state["named_reviews"] = reviews_hist[-20:]
        state["updated_at"] = _now_iso()
        _atomic_save_json(state_path, state)

    return result


def run_post_iter(
    repo: Path,
    project: str,
    *,
    iteration: int = 1,
    gate_status: str = "UNKNOWN",
    dry_run: bool = False,
    safety_violation: bool = False,
    governed: bool = False,
    aw_workspace: str = "",
    aw_ticket: str = "",
    runtime_root: str = "",
) -> dict[str, Any]:
    state_path = repo / "omega" / "state.json"
    state = _load_state(state_path)

    sha = _git_output(repo, ["rev-parse", "HEAD"]).strip()
    last_named = state.get("last_named_review") if isinstance(state.get("last_named_review"), dict) else {}
    review_verdict = str(last_named.get("verdict") or state.get("last_review") or "UNKNOWN")
    review_findings = last_named.get("findings") if isinstance(last_named.get("findings"), list) else []
    had_safety_violation = bool(safety_violation or last_named.get("safety_violation", False))

    # 1. Emit iteration outcome to Kanister sidecar (:17890 / local outbox fallback)
    try:
        sync_res = emit_iteration_outcome(
            project,
            {
                "repo": str(repo),
                "branch": str(state.get("branch") or ""),
                "commit_sha": sha,
                "goal": str(state.get("goal") or ""),
                "gate_status": gate_status,
                "review_verdict": review_verdict,
                "review_findings": review_findings,
                "founder_answers_used": state.get("founder_answers", []) if isinstance(state.get("founder_answers"), list) else [],
                "iteration": iteration,
            },
            repo=repo,
            dry_run=dry_run,
        )
    except Exception as exc:
        sync_res = {"ok": False, "mode": "error", "error": str(exc)}

    # 2. Autonomy calibration + fail-closed demotion
    current_autonomy = get_project_autonomy(project)
    cal = compute_calibration(state)
    consec_reds = int(state.get("consecutive_reds", 0)) if isinstance(state.get("consecutive_reds"), int) else 0
    transition = evaluate_tier_transition(
        current_autonomy["tier"],
        cal,
        safety_violation=had_safety_violation,
        consecutive_reds=consec_reds,
    )
    effective_autonomy = current_autonomy
    if transition.get("action") == "demote" and not dry_run:
        target_tier = transition.get("recommended_tier") or transition.get("to_tier")
        if target_tier:
            try:
                effective_autonomy = set_project_autonomy(
                    project,
                    target_tier,
                    reason=f"Auto-demote on iter {iteration}: {transition.get('reason', 'safety/red threshold')}",
                )
            except Exception:
                pass

    autonomy_snapshot = {
        "tier": effective_autonomy.get("tier", "L0"),
        "description": effective_autonomy.get("description", ""),
        "calibration": cal,
        "transition": transition,
        "updated_at": _now_iso(),
    }

    # 3. Governed evidence receipt under AW_RUNTIME_ROOT
    evidence_path = ""
    if governed:
        rt_root = resolve_runtime_root(runtime_root or None)
        ws = aw_workspace or (state.get("governed") or {}).get("workspace") or project
        ev_file = write_governed_evidence(
            rt_root,
            ws,
            project,
            iteration,
            {
                "repo": str(repo),
                "branch": str(state.get("branch") or ""),
                "commit_sha": sha,
                "ticket": aw_ticket or (state.get("governed") or {}).get("ticket") or "",
                "gate_status": gate_status,
                "named_review": last_named,
                "kanister_sync": sync_res,
                "autonomy": autonomy_snapshot,
                "dry_run": dry_run,
            },
        )
        evidence_path = str(ev_file)

    if state_path.is_file():
        sync_status = str(sync_res.get("status") or sync_res.get("mode") or "")
        sync_ok = sync_status in ("synced", "queued_offline", "dry_run") or bool(sync_res.get("ok"))
        state["last_kanister_sync"] = {
            "ok": sync_ok,
            "mode": sync_status,
            "status": sync_status,
            "outbox_written": bool(sync_res.get("outbox_written", False)),
            "idempotency_key": sync_res.get("idempotency_key", ""),
            "iteration": iteration,
            "ts": _now_iso(),
        }
        state["autonomy"] = autonomy_snapshot
        state["autonomy_tier"] = autonomy_snapshot["tier"]
        if evidence_path:
            gov = state.get("governed")
            if not isinstance(gov, dict):
                gov = {"enabled": True}
            gov["last_evidence_path"] = evidence_path
            state["governed"] = gov
        state["updated_at"] = _now_iso()
        _atomic_save_json(state_path, state)

    return {
        "ok": True,
        "iteration": iteration,
        "kanister_sync": sync_res,
        "autonomy": autonomy_snapshot,
        "evidence_path": evidence_path,
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Omega live loop lifecycle hooks")
    sub = parser.add_subparsers(dest="hook", required=True)

    p_pre = sub.add_parser("pre-iter")
    p_pre.add_argument("--repo", required=True)
    p_pre.add_argument("--project", required=True)
    p_pre.add_argument("--iteration", type=int, default=1)
    p_pre.add_argument("--dry-run", action="store_true")
    p_pre.add_argument("--addendum-out", default="")

    p_gate = sub.add_parser("post-gate")
    p_gate.add_argument("--repo", required=True)
    p_gate.add_argument("--work-dir", required=True)
    p_gate.add_argument("--project", required=True)
    p_gate.add_argument("--before-head", default="")
    p_gate.add_argument("--iteration", type=int, default=1)
    p_gate.add_argument("--dry-run", action="store_true")
    p_gate.add_argument("--builder", default="")
    p_gate.add_argument("--disable-named-review", action="store_true")
    p_gate.add_argument("--strict", action="store_true")

    p_post = sub.add_parser("post-iter")
    p_post.add_argument("--repo", required=True)
    p_post.add_argument("--project", required=True)
    p_post.add_argument("--iteration", type=int, default=1)
    p_post.add_argument("--gate-status", default="UNKNOWN")
    p_post.add_argument("--dry-run", action="store_true")
    p_post.add_argument("--safety-violation", action="store_true")
    p_post.add_argument("--governed", action="store_true")
    p_post.add_argument("--aw-workspace", default="")
    p_post.add_argument("--aw-ticket", default="")
    p_post.add_argument("--runtime-root", default="")

    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.hook == "pre-iter":
        res = run_pre_iter(
            Path(args.repo),
            args.project,
            iteration=args.iteration,
            dry_run=args.dry_run,
            addendum_out=Path(args.addendum_out) if args.addendum_out else None,
        )
    elif args.hook == "post-gate":
        res = run_post_gate(
            Path(args.repo),
            Path(args.work_dir),
            args.project,
            args.before_head,
            iteration=args.iteration,
            dry_run=args.dry_run,
            builder_name=args.builder,
            named_review_enabled=not args.disable_named_review,
            strict=args.strict,
        )
    else:
        res = run_post_iter(
            Path(args.repo),
            args.project,
            iteration=args.iteration,
            gate_status=args.gate_status,
            dry_run=args.dry_run,
            safety_violation=args.safety_violation,
            governed=args.governed,
            aw_workspace=args.aw_workspace,
            aw_ticket=args.aw_ticket,
            runtime_root=args.runtime_root,
        )
    print(json.dumps(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
