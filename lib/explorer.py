"""Pattern 6: Scheduled 'Sunday 20% Time' Bounded Explorer for Omega Swarm."""

from __future__ import annotations

import datetime as dt
import json
import math
import subprocess
from pathlib import Path
from typing import Any

MAX_EXPLORE_HOURS = 4.0


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds")


def _utc_date_str(date_str: str | None = None) -> str:
    if date_str is None:
        return dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d")
    cleaned = date_str.strip()
    if not cleaned or any(ch.isspace() for ch in cleaned) or ".." in cleaned or "/" in cleaned:
        raise ValueError(f"Invalid date_str for explore branch: {date_str!r}")
    return cleaned


def _git(repo: Path, args: list[str], check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        text=True,
        capture_output=True,
        check=check,
    )


def _append_explore_event(
    events_path: Path,
    *,
    project: str,
    branch: str,
    status: str,
    dry_run: bool,
    max_hours: float,
    max_tokens: int,
    message: str,
) -> None:
    events_path.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "ts": _now_iso(),
        "kind": "explore",
        "message": message,
        "gate": "",
        "iteration": 0,
        "project": project,
        "branch": branch,
        "status": status,
        "dry_run": dry_run,
        "max_hours": max_hours,
        "max_tokens": max_tokens,
    }
    with events_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")


def build_explore_prompt(
    project: str,
    branch: str,
    *,
    dream_text: str = "",
    context_brief: str = "",
    max_hours: float = 1.0,
    max_tokens: int = 120000,
) -> str:
    """Build the bounded Sunday 20% Time exploration prompt."""
    dream_section = (
        dream_text.strip()
        if dream_text.strip()
        else "(No omega/dream.md provided — infer high-leverage opportunities from the repository.)"
    )
    context_section = (
        context_brief.strip()
        if context_brief.strip()
        else "(No omega/context-brief.md provided — inspect the repo layout and recent commits.)"
    )

    return f"""# Omega Swarm — Bounded Explorer ("Sunday 20% Time")

- **Project**: `{project}`
- **Exploration Branch**: `{branch}`
- **Time Budget**: `{max_hours}h`
- **Token Budget**: `{max_tokens}` tokens

## Mission

Pick **ONE** small, high-leverage, verifiable improvement — such as performance, developer experience (DX), observability, test coverage, or UX polish — inspired by the dream document and context brief below.

1. Prototype the improvement cleanly on branch `{branch}`.
2. Include a **runnable benchmark, test, or demo** that proves the improvement works and shows measurable or observable impact.
3. Commit your prototype locally on `{branch}` with a clear commit message.
4. Write a concise summary of what you built, why it matters, how to run the benchmark/test/demo, and whether it is worth promoting to a PR in `omega/explore-summary.md`.

## Hard Safety Rails

- **NEVER** run `git push` or push any branch/tag to a remote.
- **NEVER** merge into `main` or `master`, rebase `main`/`master`, or alter `main`/`master` history.
- **NEVER** modify system files outside this repository (no `/etc`, `/usr`, `~/.config`, etc.).
- Strictly stay within the `{max_hours}h` wall-clock budget and `{max_tokens}` token budget. If time or token budget runs low, stop cleanly, keep tests green, and write `omega/explore-summary.md`.

## Dream Document (`omega/dream.md`)

{dream_section}

## Context Brief (`omega/context-brief.md`)

{context_section}
"""


def prepare_explore_branch(repo: Path, date_str: str | None = None) -> str:
    """Verify `repo` is a git repo and check out/create `omega/explore-YYYYMMDD`."""
    repo_path = Path(repo)
    if not repo_path.exists():
        raise ValueError(f"Repository path does not exist: {repo_path}")

    probe = _git(repo_path, ["rev-parse", "--is-inside-work-tree"])
    if probe.returncode != 0 or probe.stdout.strip() != "true":
        raise ValueError(f"Not a git repository: {repo_path}")

    resolved_date = _utc_date_str(date_str)
    branch = f"omega/explore-{resolved_date}"

    exists = _git(repo_path, ["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"])
    if exists.returncode == 0:
        res = _git(repo_path, ["checkout", branch])
    else:
        res = _git(repo_path, ["checkout", "-b", branch])

    if res.returncode != 0:
        raise RuntimeError(f"Failed to prepare explore branch {branch}: {res.stderr.strip()}")

    return branch


def run_explore(
    repo: Path,
    project: str | None = None,
    *,
    max_hours: float = 1.0,
    max_tokens: int = 120000,
    dry_run: bool = False,
    date_str: str | None = None,
) -> dict[str, Any]:
    """Run a bounded exploration session on `omega/explore-<date>`."""
    if not isinstance(max_hours, (int, float)) or isinstance(max_hours, bool) or not math.isfinite(max_hours):
        raise ValueError("max_hours must be a finite number")
    if max_hours <= 0 or max_hours > MAX_EXPLORE_HOURS:
        raise ValueError(f"max_hours must be > 0 and <= {MAX_EXPLORE_HOURS}, got {max_hours}")

    if not isinstance(max_tokens, int) or isinstance(max_tokens, bool) or max_tokens <= 0:
        raise ValueError(f"max_tokens must be a positive integer, got {max_tokens}")

    repo_path = Path(repo)
    resolved_date = _utc_date_str(date_str)
    project_name = project or repo_path.resolve().name
    branch = prepare_explore_branch(repo_path, date_str=resolved_date)

    omega_dir = repo_path / "omega"
    omega_dir.mkdir(parents=True, exist_ok=True)

    dream_path = omega_dir / "dream.md"
    context_path = omega_dir / "context-brief.md"
    dream_text = dream_path.read_text(encoding="utf-8") if dream_path.is_file() else ""
    context_brief = context_path.read_text(encoding="utf-8") if context_path.is_file() else ""

    prompt = build_explore_prompt(
        project_name,
        branch,
        dream_text=dream_text,
        context_brief=context_brief,
        max_hours=max_hours,
        max_tokens=max_tokens,
    )
    prompt_path = omega_dir / "explore-prompt.md"
    prompt_path.write_text(prompt, encoding="utf-8")

    summary_path = omega_dir / "explore-summary.md"
    events_path = omega_dir / "events.jsonl"

    if dry_run:
        summary_path.write_text(
            f"# Explore Summary (Dry Run)\n\n"
            f"- **Project**: `{project_name}`\n"
            f"- **Branch**: `{branch}`\n"
            f"- **Budget**: `{max_hours}h` / `{max_tokens}` tokens\n"
            f"- **Status**: Simulated dry run — no external agent invoked.\n",
            encoding="utf-8",
        )
        _append_explore_event(
            events_path,
            project=project_name,
            branch=branch,
            status="ok",
            dry_run=True,
            max_hours=max_hours,
            max_tokens=max_tokens,
            message=f"Dry-run explore completed on {branch}",
        )
        return {
            "project": project_name,
            "branch": branch,
            "summary_path": str(summary_path),
            "prompt_path": str(prompt_path),
            "max_hours": max_hours,
            "max_tokens": max_tokens,
            "dry_run": True,
            "status": "ok",
        }

    logs_dir = omega_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / f"explore-{resolved_date}.log"

    timeout_seconds = max(1, int(max_hours * 3600))
    print_timeout_minutes = max(1, int(round(max_hours * 60)))
    cmd = [
        "agy",
        "-p",
        prompt,
        "--effort",
        "medium",
        "--sandbox",
        "--mode",
        "auto",
        "--print-timeout",
        f"{print_timeout_minutes}m",
    ]

    status = "ok"
    log_chunks: list[str] = []
    event_msg = f"Explore completed on {branch}"

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(repo_path),
            text=True,
            capture_output=True,
            timeout=timeout_seconds,
        )
        if proc.stdout:
            log_chunks.append(proc.stdout)
        if proc.stderr:
            log_chunks.append(f"\n[stderr]\n{proc.stderr}")
        if proc.returncode != 0:
            status = "error"
            event_msg = f"Explore exited with code {proc.returncode} on {branch}"
    except subprocess.TimeoutExpired as exc:
        status = "error"
        event_msg = f"Explore timed out after {timeout_seconds}s on {branch}"
        if exc.stdout:
            out_text = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else exc.stdout
            log_chunks.append(out_text)
        if exc.stderr:
            err_text = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else exc.stderr
            log_chunks.append(f"\n[stderr]\n{err_text}")
        log_chunks.append(f"\n[timeout] Exceeded {timeout_seconds}s\n")
    except OSError as exc:
        status = "error"
        event_msg = f"Explore failed to launch agy on {branch}: {exc}"
        log_chunks.append(f"[error] {exc}\n")

    log_path.write_text("".join(log_chunks), encoding="utf-8")

    if not summary_path.is_file():
        summary_path.write_text(
            f"# Explore Summary\n\n"
            f"- **Project**: `{project_name}`\n"
            f"- **Branch**: `{branch}`\n"
            f"- **Status**: `{status}`\n"
            f"- **Note**: {event_msg}. See `{log_path}` for full output.\n",
            encoding="utf-8",
        )

    _append_explore_event(
        events_path,
        project=project_name,
        branch=branch,
        status=status,
        dry_run=False,
        max_hours=max_hours,
        max_tokens=max_tokens,
        message=event_msg,
    )

    return {
        "project": project_name,
        "branch": branch,
        "summary_path": str(summary_path),
        "prompt_path": str(prompt_path),
        "max_hours": max_hours,
        "max_tokens": max_tokens,
        "dry_run": False,
        "status": status,
    }
