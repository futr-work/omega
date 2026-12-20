"""Pattern 1 ("Dreaming" — cross-day reflection) for Omega Swarm.

Collects recent events, adversarial review findings, state history, and git
activity to synthesize a concise strategic reflection in ``omega/dream.md``.
Uses Python standard library only.
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any


def _now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _now_iso() -> str:
    return _now_utc().astimezone().isoformat(timespec="seconds")


def _parse_iso_timestamp(raw: Any) -> dt.datetime | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def _load_json_dict(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _read_git_log_stat(repo: Path, limit: int = 20) -> str:
    if not repo.exists():
        return ""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "log", "--stat", "-n", str(limit)],
            text=True,
            capture_output=True,
            timeout=15,
            check=False,
        )
    except Exception:
        return ""
    if proc.returncode != 0:
        return ""
    return proc.stdout.strip()


def _extract_hot_files(git_log: str, limit: int = 5) -> list[tuple[str, int]]:
    """Parse ``git log --stat`` output to find frequently churned files."""
    counts: collections.Counter[str] = collections.Counter()
    stat_line = re.compile(r"^\s+([^|\n]+?)\s+\|\s+\d+")
    for line in git_log.splitlines():
        m = stat_line.match(line)
        if m:
            fname = m.group(1).strip()
            if fname:
                counts[fname] += 1
    return counts.most_common(limit)


def collect_dream_inputs(repo: Path, days: int = 7) -> dict[str, Any]:
    """Collect recent Omega telemetry, review findings, state, and git log."""
    repo = Path(repo)
    omega_dir = repo / "omega"
    cutoff = _now_utc() - dt.timedelta(days=max(0, days))

    # 1. Events from omega/events.jsonl (filtered to last `days` if parseable)
    events: list[dict[str, Any]] = []
    event_counts: collections.Counter[str] = collections.Counter()
    events_path = omega_dir / "events.jsonl"
    if events_path.exists():
        try:
            raw_lines = events_path.read_text(encoding="utf-8", errors="ignore").splitlines()
        except Exception:
            raw_lines = []
        for line in raw_lines:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except Exception:
                continue
            if not isinstance(entry, dict):
                continue
            ts = _parse_iso_timestamp(entry.get("ts") or entry.get("timestamp"))
            if ts is not None and days > 0 and ts < cutoff:
                continue
            events.append(entry)
            kind = str(entry.get("kind") or "unknown")
            event_counts[kind] += 1

    # 2. Adversarial reviews from omega/logs/iter-*-review.json
    reviews: list[dict[str, Any]] = []
    rejected_reviews: list[dict[str, Any]] = []
    findings: list[str] = []
    logs_dir = omega_dir / "logs"
    if logs_dir.exists() and logs_dir.is_dir():
        for review_file in sorted(logs_dir.glob("iter-*-review.json")):
            data = _load_json_dict(review_file)
            if not data:
                continue
            verdict = str(data.get("verdict", "")).upper()
            summary = str(data.get("summary", "")).strip()
            raw_findings = data.get("findings", [])
            item_findings = (
                [str(f).strip() for f in raw_findings if str(f).strip()]
                if isinstance(raw_findings, list)
                else []
            )
            record = {
                "file": review_file.name,
                "verdict": verdict,
                "summary": summary,
                "findings": item_findings,
            }
            reviews.append(record)
            if verdict == "REJECTED":
                rejected_reviews.append(record)
                findings.extend(item_findings)
            else:
                findings.extend(item_findings)

    # 3. State from omega/state.json
    state = _load_json_dict(omega_dir / "state.json")
    raw_history = state.get("history", [])
    history: list[dict[str, Any]] = (
        [h for h in raw_history if isinstance(h, dict)] if isinstance(raw_history, list) else []
    )
    red_history = [h for h in history if str(h.get("gate", "")).upper() == "RED"]

    # 4. Recent git log --stat -n 20
    git_log = _read_git_log_stat(repo, limit=20)
    hot_files = _extract_hot_files(git_log, limit=5)

    return {
        "repo": str(repo),
        "project": str(state.get("project") or repo.name),
        "days": days,
        "goal": str(state.get("goal") or "").strip(),
        "iteration": int(state.get("iteration") or 0),
        "consecutive_reds": int(state.get("consecutive_reds") or 0),
        "last_gate": str(state.get("last_gate") or ""),
        "last_review": str(state.get("last_review") or ""),
        "history": history,
        "red_history_count": len(red_history),
        "events": events,
        "event_counts": dict(event_counts),
        "reviews": reviews,
        "rejected_reviews": rejected_reviews,
        "findings": findings,
        "git_log": git_log,
        "hot_files": hot_files,
    }


def build_dream_prompt(project: str, inputs: dict[str, Any]) -> str:
    """Build a free-association cross-day reflection prompt."""
    days = inputs.get("days", 7)
    goal = inputs.get("goal") or "(no goal recorded)"
    consecutive_reds = inputs.get("consecutive_reds", 0)
    red_count = inputs.get("red_history_count", 0)
    history = inputs.get("history", [])
    events = inputs.get("events", [])
    event_counts = inputs.get("event_counts", {})
    rejected = inputs.get("rejected_reviews", [])
    findings = inputs.get("findings", [])
    hot_files = inputs.get("hot_files", [])
    git_log = str(inputs.get("git_log") or "")
    if len(git_log) > 4000:
        git_log = git_log[:4000] + "\n... (git log truncated)"

    rejected_block = (
        "\n".join(
            f"- {r.get('file')}: {r.get('summary')} | findings: {r.get('findings')}"
            for r in rejected[-10:]
        )
        or "- None"
    )
    findings_block = "\n".join(f"- {f}" for f in findings[-15:]) or "- None"
    red_snippets = [
        f"- iter {h.get('iteration')}: {str(h.get('gate_snippet', '')).strip()[:200]}"
        for h in history
        if str(h.get("gate", "")).upper() == "RED" and h.get("gate_snippet")
    ]
    red_block = "\n".join(red_snippets[-6:]) or "- None"
    hot_block = "\n".join(f"- {fname} ({cnt} commits)" for fname, cnt in hot_files) or "- None"
    recent_events = "\n".join(
        f"- [{e.get('ts', '?')}] {e.get('kind', '?')}: {e.get('message', '')}"
        for e in events[-15:]
    ) or "- None"

    return (
        f"You are performing an overnight **Dream / Cross-Day Reflection** for project `{project}` "
        f"(last {days} days).\n"
        f"Project goal: {goal}\n\n"
        "Reflect freely and strategically on the patterns below. Focus specifically on:\n"
        "1. **Recurring failures & rejections**: Why do RED gates or REJECTED reviews keep happening?\n"
        "2. **Repetitive toil to automate or test**: What manual checks, churned files, or fragile paths "
        "should become automated tests, linters, or helpers?\n"
        "3. **Architectural root causes**: What structural coupling, missing abstractions, or design debt "
        "explains the friction?\n\n"
        "STRICT RULES:\n"
        "- Do NOT list pending tasks, TODO checklists, or repeat the backlog.\n"
        "- Keep the output to concise, high-signal Markdown (under 40 lines).\n\n"
        "## Telemetry Snapshot\n"
        f"- Iterations recorded: {len(history)} (RED gates: {red_count}, consecutive_reds: {consecutive_reds})\n"
        f"- Event counts (last {days}d): {json.dumps(event_counts, sort_keys=True)}\n\n"
        f"## Rejected Reviews\n{rejected_block}\n\n"
        f"## Review Findings\n{findings_block}\n\n"
        f"## Recent RED Gate Snippets\n{red_block}\n\n"
        f"## Most Frequently Touched Files\n{hot_block}\n\n"
        f"## Recent Events\n{recent_events}\n\n"
        f"## Recent Git Log (--stat)\n```\n{git_log or '(no git history available)'}\n```\n"
    )


def _synthesize_deterministic_dream(project: str, inputs: dict[str, Any]) -> str:
    """Produce a concise, deterministic reflection from collected inputs."""
    days = inputs.get("days", 7)
    history = inputs.get("history", [])
    red_count = int(inputs.get("red_history_count") or 0)
    consecutive_reds = int(inputs.get("consecutive_reds") or 0)
    reviews = inputs.get("reviews", [])
    rejected = inputs.get("rejected_reviews", [])
    findings = inputs.get("findings", [])
    hot_files = inputs.get("hot_files", [])
    events = inputs.get("events", [])
    event_counts = inputs.get("event_counts", {})

    lines: list[str] = [
        f"# Dream Reflection — {project} (last {days}d)",
        "",
        "### Recurring Failures & Rejections",
    ]

    if red_count or consecutive_reds or rejected:
        lines.append(
            f"- Observed {red_count} RED gate(s) across {len(history)} recorded iteration(s) "
            f"(consecutive_reds={consecutive_reds}) and {len(rejected)}/{len(reviews)} REJECTED review(s)."
        )
        finding_counts = collections.Counter(findings)
        for text, cnt in finding_counts.most_common(4):
            suffix = f" (x{cnt})" if cnt > 1 else ""
            lines.append(f"- Finding{suffix}: {text[:160]}")
        for rev in rejected[-2:]:
            if rev.get("summary") and not rev.get("findings"):
                lines.append(f"- Rejection ({rev.get('file')}): {str(rev.get('summary'))[:160]}")
    else:
        lines.append(
            f"- No RED gates or REJECTED reviews recorded in the last {days} days "
            f"({len(events)} event(s), {len(history)} iteration(s))."
        )

    lines.append("")
    lines.append("### Repetitive Toil to Automate or Test")
    if hot_files:
        hot_summary = ", ".join(f"`{fname}` ({cnt}x)" for fname, cnt in hot_files[:4])
        lines.append(f"- High-churn files: {hot_summary} — add focused regression tests around these seams.")
    else:
        lines.append("- No repeated file churn detected in recent git history; keep gate checks fast and deterministic.")

    auto_stops = int(event_counts.get("auto_stop", 0))
    if auto_stops:
        lines.append(f"- Auto-stop triggered {auto_stops} time(s); add pre-commit or fast-fail unit checks before full gate.")

    lines.append("")
    lines.append("### Architectural Root Causes")
    if rejected and hot_files:
        top_file = hot_files[0][0]
        lines.append(
            f"- Frequent rejections alongside churn in `{top_file}` suggest tight coupling or unclear invariants; "
            "extract small, testable units with explicit contracts."
        )
    elif red_count >= 2 or consecutive_reds >= 2:
        lines.append(
            "- Repeated RED gates point to brittle integration assumptions or missing boundary validation."
        )
    elif rejected:
        lines.append(
            "- Review rejections highlight edge-case gaps; enforce stricter input/error invariants at module boundaries."
        )
    else:
        lines.append(
            "- Execution is stable; watch for silent drift by keeping invariants explicit and test coverage close to core logic."
        )

    return "\n".join(lines).strip() + "\n"


def _cap_lines(text: str, max_lines: int) -> list[str]:
    if max_lines <= 0:
        return []
    raw_lines = [line.rstrip() for line in text.strip().splitlines()]
    return raw_lines[:max_lines]


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        tmp_path.replace(path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass
        raise


def _append_dream_event(
    events_path: Path,
    *,
    project: str,
    engine: str,
    lines: int,
    dry_run: bool,
    iteration: int,
    summary: str,
) -> None:
    events_path.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "ts": _now_iso(),
        "kind": "dream",
        "message": f"Dream reflection updated for {project} ({lines} lines, engine={engine}): {summary}",
        "gate": "",
        "iteration": iteration,
        "engine": engine,
        "lines": lines,
        "dry_run": dry_run,
    }
    with events_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")


def _extract_summary(lines: list[str]) -> str:
    for line in lines:
        cleaned = line.strip().lstrip("#-* ").strip()
        if cleaned:
            return cleaned[:160]
    return "Dream reflection generated."


def run_dream(
    repo: Path,
    project: str | None = None,
    days: int = 7,
    dry_run: bool = False,
    max_lines: int = 40,
) -> dict[str, Any]:
    """Run cross-day reflection, write ``omega/dream.md``, and log a dream event."""
    repo = Path(repo)
    inputs = collect_dream_inputs(repo, days=days)
    project_name = project or str(inputs.get("project") or repo.resolve().name)

    engine = "dry-run"
    raw_output = ""

    if dry_run:
        raw_output = _synthesize_deterministic_dream(project_name, inputs)
    else:
        prompt = build_dream_prompt(project_name, inputs)
        try:
            proc = subprocess.run(
                [
                    "agy",
                    "-p",
                    prompt,
                    "--effort",
                    "medium",
                    "--sandbox",
                    "--mode",
                    "plan",
                    "--print-timeout",
                    "5m",
                ],
                cwd=str(repo),
                text=True,
                capture_output=True,
                timeout=310,
                check=False,
            )
            candidate = (proc.stdout or "").strip()
            if proc.returncode == 0 and candidate:
                raw_output = candidate
                engine = "agy-plan"
            else:
                raw_output = _synthesize_deterministic_dream(project_name, inputs)
                engine = "deterministic-fallback"
        except Exception:
            raw_output = _synthesize_deterministic_dream(project_name, inputs)
            engine = "deterministic-fallback"

    capped = _cap_lines(raw_output, max_lines)
    content = ("\n".join(capped) + "\n") if capped else ""

    omega_dir = repo / "omega"
    dream_path = omega_dir / "dream.md"
    _atomic_write(dream_path, content)

    summary = _extract_summary(capped)
    _append_dream_event(
        omega_dir / "events.jsonl",
        project=project_name,
        engine=engine,
        lines=len(capped),
        dry_run=bool(dry_run),
        iteration=int(inputs.get("iteration") or 0),
        summary=summary,
    )

    return {
        "project": project_name,
        "dream_path": str(dream_path),
        "lines": len(capped),
        "dry_run": bool(dry_run),
        "engine": engine,
        "summary": summary,
    }


def read_dream_section(repo: Path) -> str:
    """Return formatted dream section for prompt injection, or empty string."""
    dream_path = Path(repo) / "omega" / "dream.md"
    if not dream_path.exists():
        return ""
    try:
        content = dream_path.read_text(encoding="utf-8", errors="ignore").strip()
    except Exception:
        return ""
    if not content:
        return ""
    return "\n## Recent Dream / Strategic Notes\n" + content + "\n"


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run Omega Swarm cross-day dream reflection.")
    parser.add_argument("repo", type=Path, help="Path to the project repository.")
    parser.add_argument("--days", type=int, default=7, help="Lookback window in days (default: 7).")
    parser.add_argument("--dry-run", action="store_true", help="Synthesize reflection locally without invoking agy.")
    parser.add_argument("--project", type=str, default=None, help="Override project name.")
    parser.add_argument("--max-lines", type=int, default=40, help="Maximum lines for omega/dream.md (default: 40).")
    return parser.parse_args(argv)


if __name__ == "__main__":
    args = _parse_args()
    result = run_dream(
        repo=args.repo,
        project=args.project,
        days=args.days,
        dry_run=args.dry_run,
        max_lines=args.max_lines,
    )
    print(json.dumps(result, indent=2))
