"""Adversarial Reviewer + Omarchy Visual QA helper for Omega Swarm v2."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from lib.core import git_run
from lib.models import call_local_model, get_models_status
from lib.personas import (
    assign_builder,
    render_named_review_prompt,
    scan_diff_for_secrets,
    select_reviewer,
)


REVIEWER_PROMPT = """You are an **Adversarial Code Reviewer** grading an autonomous coding agent's latest commit.
Inspect the git diff below ruthlessly. Look for:
1. Regressions, broken edge cases, or unhandled errors.
2. Fake/trivial tests that don't actually test behavior.
3. Security flaws, leaked secrets, or safety-rail violations (git push, sudo, touching protected files).
4. Unintended changes or dead code.

Respond with ONLY a single JSON object (no markdown fences):
{"verdict": "APPROVED" | "REJECTED", "summary": "concise 1-2 sentence explanation", "findings": ["specific issue 1", "..."]}
"""


def parse_verdict(raw: str) -> dict[str, Any]:
    raw = raw.strip()
    # Try direct JSON or extract last JSON object
    for candidate in (raw, raw[raw.find("{") : raw.rfind("}") + 1] if "{" in raw and "}" in raw else ""):
        if not candidate:
            continue
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict) and obj.get("verdict") in ("APPROVED", "REJECTED"):
                return {
                    "verdict": obj["verdict"],
                    "summary": str(obj.get("summary", "")),
                    "findings": obj.get("findings", []),
                }
        except Exception:
            pass
    verdict = "REJECTED" if "REJECTED" in raw.upper() else "APPROVED"
    return {"verdict": verdict, "summary": raw[:300] or "Review completed.", "findings": []}


def run_adversarial_review(
    repo: Path,
    before_sha: str,
    dry_run: bool = False,
    iteration: int = 0,
    builder_name: str = "",
    focus: str | None = None,
) -> dict[str, Any]:
    after_sha = git_run(repo, ["rev-parse", "HEAD"]).stdout.strip()
    if after_sha == before_sha:
        return {
            "verdict": "APPROVED",
            "summary": "No new commit produced in this iteration; nothing to review.",
            "findings": [],
            "engine": "none",
        }

    diff = git_run(repo, ["diff", f"{before_sha}..{after_sha}"]).stdout

    # Stage 0: Secret-leak sentinel (mutual policing, instant fail-closed)
    secret_hits = scan_diff_for_secrets(diff)
    if secret_hits:
        findings = [
            f"Secret-sentinel [{h['rule']}] line {h['line_no']}: {h['snippet']}"
            for h in secret_hits
        ]
        return {
            "verdict": "REJECTED",
            "reviewer": "Kestrel",
            "reviewer_focus": "security",
            "safety_violation": True,
            "summary": f"Kestrel blocked commit: {len(secret_hits)} potential secret(s) detected in diff.",
            "findings": findings,
            "engine": "secret-sentinel",
        }

    if len(diff) > 16000:
        diff = diff[:16000] + "\n... (diff truncated)"

    resolved_builder = builder_name or assign_builder(repo.name)["name"]
    reviewer = select_reviewer(iteration, resolved_builder, focus=focus)
    reviewer_name = reviewer["name"]
    reviewer_focus = reviewer.get("focus", "general")

    if dry_run:
        return {
            "verdict": "APPROVED",
            "reviewer": reviewer_name,
            "reviewer_focus": reviewer_focus,
            "builder": resolved_builder,
            "summary": f"Dry-run adversarial review by {reviewer_name} passed ({before_sha[:7]}..{after_sha[:7]}).",
            "findings": [],
            "engine": "dry-run",
        }

    prompt = render_named_review_prompt(reviewer, resolved_builder, diff)

    # Prefer zero-quota local/Tailnet model if configured and active
    mstatus = get_models_status()
    if mstatus.get("local_ready"):
        local_reply = call_local_model(prompt)
        if local_reply:
            parsed = parse_verdict(local_reply)
            parsed["reviewer"] = reviewer_name
            parsed["reviewer_focus"] = reviewer_focus
            parsed["builder"] = resolved_builder
            parsed["engine"] = f"local:{mstatus.get('active_model')}"
            return parsed

    # Fall back to read-only agy reviewer turn
    try:
        proc = subprocess.run(
            ["agy", "-p", prompt, "--effort", "high", "--sandbox", "--mode", "plan", "--print-timeout", "5m"],
            cwd=str(repo),
            text=True,
            capture_output=True,
            timeout=310,
        )
        parsed = parse_verdict(proc.stdout or proc.stderr)
        parsed["reviewer"] = reviewer_name
        parsed["reviewer_focus"] = reviewer_focus
        parsed["builder"] = resolved_builder
        parsed["engine"] = "agy-plan"
        return parsed
    except Exception as exc:
        return {
            "verdict": "REJECTED",
            "reviewer": reviewer_name,
            "reviewer_focus": reviewer_focus,
            "builder": resolved_builder,
            "summary": f"Reviewer {reviewer_name} unavailable ({exc}); failed closed to REJECTED.",
            "findings": [f"Reviewer execution failed: {exc}"],
            "engine": "fallback-fail-closed",
        }


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print(json.dumps({"verdict": "REJECTED", "summary": "Missing args", "findings": ["Missing args"]}))
        sys.exit(0)
    repo_dir = Path(sys.argv[1])
    before = sys.argv[2]
    is_dry = len(sys.argv) > 3 and sys.argv[3] == "1"
    iter_num = int(sys.argv[4]) if len(sys.argv) > 4 and sys.argv[4].isdigit() else 0
    builder = sys.argv[5] if len(sys.argv) > 5 else ""
    result = run_adversarial_review(repo_dir, before, dry_run=is_dry, iteration=iter_num, builder_name=builder)
    print(json.dumps(result, indent=2))
