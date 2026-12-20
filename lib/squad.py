"""Parallel Squads via Git Worktrees + Automated Merger for Omega Swarm v2."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from lib.core import (
    collect_project_snapshot,
    git_run,
    init_project,
    load_registry,
    now_iso,
    save_registry,
    start_project,
    stop_one,
)


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:32] or "worker"


def init_squad(
    repo: Path,
    squad_name: str,
    tasks: list[str],
    base_branch: str | None = None,
    gate: str | None = None,
    visual_url: str = "",
    max_iters: int = 12,
    effort: str = "max",
) -> dict[str, Any]:
    repo = repo.expanduser().resolve()
    if not (repo / ".git").exists():
        raise SystemExit(f"Not a git repository: {repo}")

    base = base_branch or git_run(repo, ["rev-parse", "--abbrev-ref", "HEAD"], check=True).stdout.strip()
    worktrees_root = repo.parent / f".omega-worktrees-{repo.name}" / squad_name
    worktrees_root.mkdir(parents=True, exist_ok=True)

    members: list[dict[str, Any]] = []
    for idx, task in enumerate(tasks, start=1):
        slug = f"{idx:02d}-{slugify(task)}"
        branch = f"omega/{squad_name}/{slug}"
        wt_path = worktrees_root / slug
        proj_name = f"{squad_name}-{slug}"

        if not wt_path.exists():
            existing = git_run(repo, ["rev-parse", "--verify", branch])
            if existing.returncode == 0:
                git_run(repo, ["worktree", "add", str(wt_path), branch], check=True)
            else:
                git_run(repo, ["worktree", "add", "-b", branch, str(wt_path), base], check=True)

        info = init_project(
            repo=wt_path,
            branch=branch,
            goal=task,
            gate=gate,
            visual_url=visual_url,
            name=proj_name,
            max_iters=max_iters,
            effort=effort,
            force=True,
            squad=squad_name,
        )
        members.append(
            {
                "name": proj_name,
                "branch": branch,
                "path": str(wt_path),
                "task": task,
                "gate": info["gate"],
            }
        )

    reg = load_registry()
    reg["squads"][squad_name] = {
        "name": squad_name,
        "repo": str(repo),
        "base_branch": base,
        "staging_branch": f"omega/{squad_name}-staging",
        "worktrees_root": str(worktrees_root),
        "members": [m["name"] for m in members],
        "created_at": now_iso(),
        "last_merge": None,
    }
    save_registry(reg)
    return reg["squads"][squad_name]


def start_squad(squad_name: str, dry_run: bool = False, max_iters: int | None = None, sleep: int | None = None) -> list[dict[str, Any]]:
    reg = load_registry()
    sq = reg["squads"].get(squad_name)
    if not sq:
        raise SystemExit(f"Unknown squad: {squad_name}")
    out = []
    for member in sq["members"]:
        out.append(start_project(member, dry_run=dry_run, max_iters=max_iters, sleep=sleep))
    return out


def stop_squad(squad_name: str, force: bool = False) -> list[dict[str, Any]]:
    reg = load_registry()
    sq = reg["squads"].get(squad_name)
    if not sq:
        raise SystemExit(f"Unknown squad: {squad_name}")
    out = []
    for member in sq["members"]:
        info = reg["projects"].get(member)
        if info:
            out.append(stop_one(member, Path(info["path"]), force=force))
    return out


def _ai_resolve_conflict(merge_wt: Path, branch: str, goal: str, gate_script: Path | None) -> bool:
    """Invoke agy inside the isolated _merger worktree to resolve merge conflicts and verify gate.sh."""
    prompt = (
        f"You are the Omega Swarm Merger resolving a git merge conflict while integrating branch `{branch}` "
        f"(goal: {goal}) into the staging worktree.\n"
        "1. Run `git status` and inspect all conflicted files.\n"
        "2. Resolve every conflict marker cleanly, preserving the intent of both sides.\n"
        "3. Stage resolved files (`git add`) and complete the merge commit (`git commit --no-edit`).\n"
        "4. NEVER run `git push`, `git reset --hard`, or `sudo`.\n"
    )
    try:
        subprocess.run(
            ["agy", "-p", prompt, "--effort", "high", "--sandbox", "--mode", "auto", "--print-timeout", "10m"],
            cwd=str(merge_wt),
            text=True,
            capture_output=True,
            timeout=620,
        )
    except Exception:
        return False

    unmerged = git_run(merge_wt, ["diff", "--name-only", "--diff-filter=U"]).stdout.strip()
    if unmerged:
        return False
    if gate_script and gate_script.exists():
        g = subprocess.run(["bash", str(gate_script)], cwd=str(merge_wt), text=True, capture_output=True)
        if g.returncode != 0:
            return False
    return True


def merge_squad(
    squad_name: str,
    allow_unreviewed: bool = False,
    dry_run: bool = False,
    ai_resolve: bool = True,
) -> dict[str, Any]:
    """Merge all GREEN (and APPROVED) squad member branches into an isolated staging branch."""
    reg = load_registry()
    sq = reg["squads"].get(squad_name)
    if not sq:
        raise SystemExit(f"Unknown squad: {squad_name}")

    repo = Path(sq["repo"])
    base = sq["base_branch"]
    staging = sq["staging_branch"]
    merge_wt = Path(sq["worktrees_root"]) / "_merger"

    if not merge_wt.exists():
        existing = git_run(repo, ["rev-parse", "--verify", staging])
        if existing.returncode == 0:
            git_run(repo, ["worktree", "add", str(merge_wt), staging], check=True)
        else:
            git_run(repo, ["worktree", "add", "-b", staging, str(merge_wt), base], check=True)

    merged: list[str] = []
    ai_resolved: list[str] = []
    skipped: list[dict[str, str]] = []
    conflicts: list[dict[str, str]] = []

    first_member = reg["projects"].get(sq["members"][0]) if sq["members"] else None
    gate_script = Path(first_member["path"]) / "omega" / "gate.sh" if first_member else None

    for member in sq["members"]:
        info = reg["projects"].get(member)
        if not info:
            continue
        snap = collect_project_snapshot(member, Path(info["path"]))
        if snap["last_gate"] != "GREEN":
            skipped.append({"member": member, "reason": f"gate={snap['last_gate']}"})
            continue
        if not allow_unreviewed and snap["last_review"] not in ("APPROVED", "SKIPPED"):
            skipped.append({"member": member, "reason": f"review={snap['last_review']}"})
            continue

        branch = snap["branch"]
        res = git_run(merge_wt, ["merge", "--no-ff", "-m", f"omega-merger: integrate {branch}", branch])
        if res.returncode == 0:
            merged.append(branch)
        elif ai_resolve and not dry_run and _ai_resolve_conflict(merge_wt, branch, snap.get("goal", ""), gate_script):
            merged.append(branch)
            ai_resolved.append(branch)
        else:
            git_run(merge_wt, ["merge", "--abort"])
            conflicts.append({"member": member, "branch": branch, "error": (res.stderr or res.stdout).strip()[:400]})

    # Run gate.sh on merged staging worktree
    staging_gate = "PENDING"
    if merged:
        if gate_script and gate_script.exists():
            g = subprocess.run(["bash", str(gate_script)], cwd=str(merge_wt), text=True, capture_output=True)
            staging_gate = "GREEN" if g.returncode == 0 else "RED"
        else:
            staging_gate = "GREEN"

    report = {
        "squad": squad_name,
        "staging_branch": staging,
        "staging_path": str(merge_wt),
        "merged": merged,
        "ai_resolved": ai_resolved,
        "skipped": skipped,
        "conflicts": conflicts,
        "staging_gate": staging_gate,
        "merged_at": now_iso(),
    }
    reg["squads"][squad_name]["last_merge"] = report
    save_registry(reg)
    return report


def clean_squad(squad_name: str) -> dict[str, Any]:
    reg = load_registry()
    sq = reg["squads"].get(squad_name)
    if not sq:
        raise SystemExit(f"Unknown squad: {squad_name}")
    stop_squad(squad_name, force=True)
    repo = Path(sq["repo"])
    for member in sq["members"]:
        info = reg["projects"].pop(member, None)
        if info:
            git_run(repo, ["worktree", "remove", "--force", info["path"]])
    merge_wt = Path(sq["worktrees_root"]) / "_merger"
    if merge_wt.exists():
        git_run(repo, ["worktree", "remove", "--force", str(merge_wt)])
    shutil.rmtree(sq["worktrees_root"], ignore_errors=True)
    reg["squads"].pop(squad_name, None)
    save_registry(reg)
    return {"cleaned": squad_name}
