"""Ticket-to-Draft-PR Pipeline for Omega Swarm v2."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from lib.core import collect_project_snapshot, git_run, init_project, load_config, resolve_project
from lib.squad import slugify


def fetch_github_issues(repo: Path, label: str, limit: int = 5) -> list[dict[str, Any]]:
    res = subprocess.run(
        ["gh", "issue", "list", "--label", label, "--limit", str(limit), "--json", "number,title,body,url"],
        cwd=str(repo),
        text=True,
        capture_output=True,
    )
    if res.returncode != 0:
        raise SystemExit(f"gh issue list failed: {(res.stderr or res.stdout).strip()}")
    return json.loads(res.stdout or "[]")


def fetch_file_tickets(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise SystemExit("Tickets JSON file must be a list of {number, title, body} objects.")
    return data


def sync_tickets(
    repo: Path,
    label: str | None = None,
    from_file: Path | None = None,
    limit: int = 3,
    gate: str | None = None,
    max_iters: int = 12,
) -> list[dict[str, Any]]:
    repo = repo.expanduser().resolve()
    if not (repo / ".git").exists():
        raise SystemExit(f"Not a git repository: {repo}")

    cfg = load_config().get("tickets", {})
    use_label = label or cfg.get("default_label", "omega-ready")
    issues = fetch_file_tickets(from_file) if from_file else fetch_github_issues(repo, use_label, limit=limit)
    issues = issues[:limit]

    base = git_run(repo, ["rev-parse", "--abbrev-ref", "HEAD"], check=True).stdout.strip()
    wt_root = repo.parent / f".omega-worktrees-{repo.name}" / "tickets"
    wt_root.mkdir(parents=True, exist_ok=True)

    created: list[dict[str, Any]] = []
    for issue in issues:
        num = issue.get("number", 0)
        title = str(issue.get("title", "Untitled"))
        body = str(issue.get("body", "")).strip()
        url = str(issue.get("url", ""))
        slug = f"issue-{num}-{slugify(title)}"
        branch = f"omega/{slug}"
        wt_path = wt_root / slug
        proj_name = f"{repo.name}-issue-{num}"

        if not wt_path.exists():
            existing = git_run(repo, ["rev-parse", "--verify", branch])
            if existing.returncode == 0:
                git_run(repo, ["worktree", "add", str(wt_path), branch], check=True)
            else:
                git_run(repo, ["worktree", "add", "-b", branch, str(wt_path), base], check=True)

        goal = f"Resolve Ticket #{num}: {title}"
        if body:
            goal += f"\n\nDetails:\n{body[:1200]}"

        info = init_project(
            repo=wt_path,
            branch=branch,
            goal=goal,
            gate=gate,
            name=proj_name,
            max_iters=max_iters,
            force=True,
            ticket_meta={"number": num, "title": title, "url": url, "label": use_label},
        )
        created.append({"project": proj_name, "branch": branch, "path": str(wt_path), "issue": num, "title": title, "gate": info["gate"]})
    return created


def create_draft_pr(target: str, dry_run: bool = False) -> dict[str, Any]:
    """Explicitly push the isolated omega/* branch and open a Draft PR (never merges or pushes to main)."""
    name, repo = resolve_project(target)
    snap = collect_project_snapshot(name, repo)
    branch = snap["branch"]
    if branch in ("main", "master"):
        raise SystemExit("Safety rail: refusing to open PR from main/master.")
    if snap["last_gate"] != "GREEN":
        raise SystemExit(f"Safety rail: project '{name}' gate is {snap['last_gate']} (must be GREEN before opening Draft PR).")

    ticket = snap.get("ticket") or {}
    title = f"[Omega] #{ticket['number']}: {ticket['title']}" if ticket.get("number") else f"[Omega] {name} ({branch})"
    body_lines = [
        "## Autonomous Omega Swarm Draft PR",
        "",
        f"- **Project**: `{name}`",
        f"- **Branch**: `{branch}`",
        f"- **Iterations**: `{snap['iteration']}`",
        f"- **Gate**: `{snap['last_gate']}` | **Adversarial Review**: `{snap['last_review']}`",
        "",
        "### Recent Commits",
    ]
    for c in snap.get("commits", [])[:10]:
        body_lines.append(f"- `{c['hash']}` {c['subject']}")
    if ticket.get("number"):
        body_lines.append(f"\nCloses #{ticket['number']}")
    body = "\n".join(body_lines)

    if dry_run:
        return {"dry_run": True, "branch": branch, "title": title, "body": body}

    git_run(repo, ["push", "-u", "origin", branch], check=True)
    res = subprocess.run(
        ["gh", "pr", "create", "--draft", "--head", branch, "--title", title, "--body", body],
        cwd=str(repo),
        text=True,
        capture_output=True,
        check=True,
    )
    return {"created": True, "branch": branch, "pr_url": res.stdout.strip()}
