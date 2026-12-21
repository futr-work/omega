"""Adversarial Reviewer + Omarchy Visual QA helper for Omega Swarm v2."""

from __future__ import annotations

import json
import os
import re
import shutil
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

_VERDICT_RE = re.compile(
    r"^\s*(?:#{1,4}\s+|[-*]\s+)?(?:\*{1,2}|_{1,2}|`)?OPERATOR_VERDICT(?:\*{1,2}|_{1,2}|`)?\s*:\s*(?:\*{1,2}|_{1,2}|`)?([A-Za-z]+)(?:\*{1,2}|_{1,2}|`)?\b",
    re.MULTILINE | re.IGNORECASE,
)
_REVIEWER_HDR_RE = re.compile(r"^##\s+Reviewer:\s+`([^`]+)`\s+\(exit=(\d+)\)", re.MULTILINE)
_NONE_BULLET_RE = re.compile(r"^(?:none|n/?a|no blockers?)\.?$", re.IGNORECASE)
_VALID_SO_PROVIDERS = {"auto", "claude", "codex", "both"}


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


def parse_second_opinion_verdict(raw: str, *, require_all_reviewers: bool = False) -> dict[str, Any]:
    """Parse markdown output from `second-opinion` into Omega's reviewer verdict schema.

    Fails closed to REJECTED if no OPERATOR_VERDICT is found, if any reviewer section
    returns anything other than ACCEPT (e.g., REVISE or REJECT), or if
    `require_all_reviewers=True` and any reviewer section exited non-zero.
    """
    text = (raw or "").strip()
    verdicts = [m.group(1).upper() for m in _VERDICT_RE.finditer(text)]
    failed_reviewers = [
        f"{m.group(1)} (exit={m.group(2)})"
        for m in _REVIEWER_HDR_RE.finditer(text)
        if int(m.group(2)) != 0
    ]

    # Extract concrete blocker bullets (unordered, ordered, or multi-line) under any Blockers heading.
    findings: list[str] = []
    in_blockers = False
    for line in text.splitlines():
        stripped = line.strip()
        if re.match(r"^#{2,4}\s+", stripped):
            in_blockers = bool(re.match(r"^#{2,4}\s+Blockers\b", stripped, re.IGNORECASE))
            continue
        if not in_blockers or not stripped:
            continue
        bullet_m = re.match(r"^(?:[-*+]|\d+[.)])\s+(.*)$", stripped)
        if bullet_m:
            item = bullet_m.group(1).strip()
            cleaned = re.sub(r"[*_`]", "", item).strip("() ")
            if item and not _NONE_BULLET_RE.match(cleaned):
                findings.append(item)
        elif findings and (line.startswith("  ") or line.startswith("\t")):
            findings[-1] = f"{findings[-1]} {stripped}"

    if not verdicts:
        return {
            "verdict": "REJECTED",
            "operator_verdicts": [],
            "failed_reviewers": failed_reviewers,
            "summary": "second-opinion returned no OPERATOR_VERDICT; failed closed to REJECTED.",
            "findings": findings or [text[:300] or "Empty second-opinion output"],
        }

    all_accept = all(v == "ACCEPT" for v in verdicts)
    if require_all_reviewers and failed_reviewers:
        all_accept = False
        findings.append(f"Required reviewer(s) did not complete cleanly: {', '.join(failed_reviewers)}")

    verdict = "APPROVED" if all_accept else "REJECTED"
    verdict_label = ", ".join(verdicts)
    if all_accept:
        summary = f"Cross-family second-opinion passed (OPERATOR_VERDICT: {verdict_label})."
    elif findings:
        summary = f"Cross-family second-opinion blocked (OPERATOR_VERDICT: {verdict_label}): {findings[0][:220]}"
    else:
        summary = f"Cross-family second-opinion blocked (OPERATOR_VERDICT: {verdict_label})."

    return {
        "verdict": verdict,
        "operator_verdicts": verdicts,
        "failed_reviewers": failed_reviewers,
        "summary": summary,
        "findings": findings,
    }


def _second_opinion_enabled() -> bool:
    flag = os.environ.get("OMEGA_SECOND_OPINION", "1").strip().lower()
    return flag not in ("0", "false", "no", "off")


def _resolve_second_opinion_bin() -> str | None:
    so_bin = shutil.which("second-opinion")
    if so_bin:
        return so_bin
    fallback = Path.home() / ".local" / "bin" / "second-opinion"
    if fallback.is_file() and os.access(fallback, os.X_OK):
        return str(fallback)
    return None


def _run_second_opinion_review(
    repo: Path,
    before_sha: str,
    after_sha: str,
    diff: str,
    *,
    iteration: int,
    reviewer_name: str,
    reviewer_focus: str,
    builder_name: str,
) -> dict[str, Any] | None:
    """Run clean-context cross-family review via `second-opinion` CLI if available.

    Returns a parsed verdict dict, or None when `second-opinion` is unavailable or
    produced no usable verdict (allowing caller to fall through unless strict).
    """
    so_bin = _resolve_second_opinion_bin()
    if not so_bin:
        return None

    provider = os.environ.get("OMEGA_SECOND_OPINION_PROVIDER", "auto").strip().lower()
    if provider not in _VALID_SO_PROVIDERS:
        provider = "auto"

    try:
        timeout_s = int(os.environ.get("OMEGA_SECOND_OPINION_TIMEOUT", "180"))
    except ValueError:
        timeout_s = 180
    timeout_s = max(30, min(600, timeout_s))

    focus = (
        f"Persona={reviewer_name} ({reviewer_focus}); builder={builder_name}; "
        f"commit={before_sha[:7]}..{after_sha[:7]}; check regressions, fake tests, security flaws, safety rails."
    )
    payload = (
        f"# Omega Adversarial Diff Review ({repo.name}: {before_sha[:7]}..{after_sha[:7]})\n\n"
        f"```diff\n{diff}\n```\n"
    )

    cmd = [
        so_bin,
        "--stdin",
        "--provider",
        provider,
        "--focus",
        focus,
        "--timeout",
        str(timeout_s),
    ]

    receipt_path: Path | None = None
    omega_dir = repo / "omega"
    if omega_dir.is_dir():
        reviews_dir = omega_dir / "logs" / "reviews"
        reviews_dir.mkdir(parents=True, exist_ok=True)
        receipt_path = reviews_dir / f"iter-{iteration:02d}-{after_sha[:7]}.md"
        cmd.extend(["--save", str(receipt_path)])

    try:
        proc = subprocess.run(
            cmd,
            input=payload,
            cwd=str(repo),
            text=True,
            capture_output=True,
            timeout=timeout_s + 20,
        )
    except Exception:
        return None

    stdout = proc.stdout or ""
    if proc.returncode != 0 and not _VERDICT_RE.search(stdout):
        return None

    parsed = parse_second_opinion_verdict(stdout, require_all_reviewers=(provider == "both"))
    parsed["reviewer"] = reviewer_name
    parsed["reviewer_focus"] = reviewer_focus
    parsed["builder"] = builder_name
    parsed["engine"] = f"second-opinion:{provider}"
    if receipt_path is not None and receipt_path.is_file():
        parsed["receipt_path"] = str(receipt_path)
    return parsed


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

    engine_pref = os.environ.get("OMEGA_REVIEWER_ENGINE", "auto").strip().lower()
    prompt = render_named_review_prompt(reviewer, resolved_builder, diff)

    # Stage 1: Prefer zero-quota local/Tailnet model if configured and active
    if engine_pref in ("auto", "local"):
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

    # Stage 2: Clean-context cross-family review via `second-opinion` (Claude/Codex CLI)
    if engine_pref == "second-opinion" or (engine_pref == "auto" and _second_opinion_enabled()):
        so_result = _run_second_opinion_review(
            repo,
            before_sha,
            after_sha,
            diff,
            iteration=iteration,
            reviewer_name=reviewer_name,
            reviewer_focus=reviewer_focus,
            builder_name=resolved_builder,
        )
        if so_result is not None:
            return so_result
        if engine_pref == "second-opinion":
            return {
                "verdict": "REJECTED",
                "reviewer": reviewer_name,
                "reviewer_focus": reviewer_focus,
                "builder": resolved_builder,
                "summary": f"Forced second-opinion reviewer unavailable for {reviewer_name}; failed closed to REJECTED.",
                "findings": ["second-opinion CLI unavailable or returned no usable verdict."],
                "engine": "second-opinion-fail-closed",
            }

    # Stage 3: Fall back to read-only agy reviewer turn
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
