"""Governed operator-plane bridge for Omega Swarm (--governed).

Bridges Omega Swarm with the canonical operator root at /home/hd/.agent-workspace-live:
- bin/aw workspace-path-check
- bin/aw claim (single-writer source claim on GitHub issues)
- Kanister memory plane sidecar health probe (:17890)
- AW_RUNTIME_ROOT evidence emission (never writing evidence into the live operator checkout)
"""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_OPERATOR_ROOT = Path.home() / ".agent-workspace-live"
DEFAULT_SIDECAR_URL = "http://127.0.0.1:17890"


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds")


def resolve_operator_root(override: str | Path | None = None) -> Path:
    raw = str(override or os.environ.get("AW_OPERATOR_ROOT") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return DEFAULT_OPERATOR_ROOT


def resolve_runtime_root(override: str | Path | None = None) -> Path:
    raw = str(override or os.environ.get("AW_RUNTIME_ROOT") or "").strip()
    if raw:
        return Path(raw).expanduser()
    mac_default = Path.home() / "Library" / "Application Support" / "agent-workspace"
    if mac_default.exists():
        return mac_default
    return Path.home() / ".local" / "state" / "agent-workspace"


def _load_workspaces_config(operator_root: Path) -> dict[str, Any]:
    cfg_path = operator_root / "config" / "workspaces.json"
    if not cfg_path.is_file():
        return {}
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def resolve_aw_workspace(
    repo: Path,
    explicit_workspace: str = "",
    *,
    operator_root: Path | None = None,
) -> tuple[str, bool]:
    """Return (workspace_name, is_registered_in_workspaces_json)."""
    op_root = resolve_operator_root(operator_root)
    cfg = _load_workspaces_config(op_root)
    workspaces = cfg.get("workspaces") if isinstance(cfg.get("workspaces"), dict) else cfg

    cleaned = str(explicit_workspace or "").strip()
    if cleaned:
        return cleaned, (isinstance(workspaces, dict) and cleaned in workspaces)

    try:
        repo_resolved = str(Path(repo).expanduser().resolve())
    except OSError:
        repo_resolved = str(repo)

    if isinstance(workspaces, dict):
        for ws_name, entry in workspaces.items():
            if not isinstance(entry, dict):
                continue
            for key in ("path", "root", "repo_path", "local_path"):
                cand = entry.get(key)
                if not cand or not isinstance(cand, str):
                    continue
                try:
                    cand_resolved = str(Path(cand).expanduser().resolve())
                except OSError:
                    cand_resolved = cand
                if cand_resolved == repo_resolved:
                    return str(ws_name), True

    fallback = Path(repo).name
    return fallback, (isinstance(workspaces, dict) and fallback in workspaces)


def run_workspace_path_check(
    workspace: str,
    repo: Path,
    *,
    operator_root: Path | None = None,
    timeout: int = 15,
) -> dict[str, Any]:
    """Run `<operator_root>/bin/aw workspace-path-check <workspace> --path <resolved_repo> --json`."""
    op_root = resolve_operator_root(operator_root)
    aw_bin = op_root / "bin" / "aw"
    resolved_repo = str(Path(repo).expanduser().resolve())

    if not aw_bin.exists():
        return {
            "ok": False,
            "workspace": workspace,
            "path": resolved_repo,
            "exit_code": 127,
            "error": f"operator binary not found: {aw_bin}",
            "raw": {},
        }

    try:
        proc = subprocess.run(
            [str(aw_bin), "workspace-path-check", workspace, "--path", resolved_repo, "--json"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except Exception as exc:
        return {
            "ok": False,
            "workspace": workspace,
            "path": resolved_repo,
            "exit_code": 1,
            "error": str(exc),
            "raw": {},
        }

    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    parsed: dict[str, Any] = {}
    if stdout:
        try:
            obj = json.loads(stdout)
            if isinstance(obj, dict):
                parsed = obj
        except Exception:
            pass

    ok = proc.returncode == 0 and bool(parsed.get("ok", True))
    err = ""
    if not ok:
        err = str(parsed.get("error") or stderr or stdout or f"workspace-path-check exited {proc.returncode}")

    return {
        "ok": ok,
        "workspace": workspace,
        "path": resolved_repo,
        "exit_code": proc.returncode,
        "error": err,
        "raw": parsed,
    }


def resolve_claim_session(project_name: str, explicit_session: str = "") -> str:
    """Resolve a durable session ID for `bin/aw claim` (always non-empty)."""
    cleaned = str(explicit_session or "").strip()
    if cleaned:
        return cleaned
    for env_key in ("AW_SESSION_ID", "AW_ROOT_SESSION_ID", "OMP_ROOT_RUN_ID"):
        val = os.environ.get(env_key, "").strip()
        if val:
            return val
    slug = "".join(c if (c.isalnum() or c in "-_.") else "-" for c in (project_name or "default")).strip(".-") or "default"
    return f"omega:{slug}"


def run_claim(
    ticket: str,
    *,
    surface: str = "omega",
    session: str = "",
    check_only: bool = False,
    release: bool = False,
    operator_root: Path | None = None,
    timeout: int = 20,
) -> dict[str, Any]:
    """Run `<operator_root>/bin/aw claim` for single-writer issue claim discipline."""
    ticket_clean = str(ticket or "").strip()
    if not ticket_clean:
        return {
            "ok": True,
            "skipped": True,
            "ticket": "",
            "session": "",
            "exit_code": 0,
            "held_by_other": False,
            "output": "no ticket configured",
            "error": "",
        }

    op_root = resolve_operator_root(operator_root)
    aw_bin = op_root / "bin" / "aw"
    if not aw_bin.exists():
        return {
            "ok": False,
            "skipped": False,
            "ticket": ticket_clean,
            "session": session,
            "exit_code": 127,
            "held_by_other": False,
            "output": "",
            "error": f"operator binary not found: {aw_bin}",
        }

    cmd = [str(aw_bin), "claim"]
    if check_only:
        cmd.append("--check")
    elif release:
        cmd.append("--release")
    if surface and not check_only and not release:
        cmd.extend(["--surface", surface])
    session_clean = str(session or "").strip()
    if session_clean:
        cmd.extend(["--session", session_clean])
    cmd.append(ticket_clean)

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except Exception as exc:
        return {
            "ok": False,
            "skipped": False,
            "ticket": ticket_clean,
            "session": session_clean,
            "exit_code": 1,
            "held_by_other": False,
            "output": "",
            "error": str(exc),
        }

    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    # aw-claim exits 3 on --check foreign claim, and 1 on acquire foreign claim refusal.
    held_by_other = (proc.returncode == 3) or (not check_only and not release and proc.returncode == 1)
    ok = proc.returncode == 0
    return {
        "ok": ok,
        "skipped": False,
        "ticket": ticket_clean,
        "session": session_clean,
        "exit_code": proc.returncode,
        "held_by_other": held_by_other,
        "output": stdout,
        "error": "" if ok else (stderr or stdout or f"aw claim exited {proc.returncode}"),
    }


def check_kanister_sidecar(
    url: str | None = None,
    *,
    timeout: float = 2.0,
) -> dict[str, Any]:
    """Probe Kanister sidecar /health without exposing any tokens."""
    base = (url or os.environ.get("KANISTER_SIDECAR_URL") or DEFAULT_SIDECAR_URL).rstrip("/")
    health_url = f"{base}/health"
    req = urllib.request.Request(health_url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            body = resp.read(512).decode("utf-8", errors="ignore").strip()
            return {
                "ok": 200 <= status < 300,
                "url": health_url,
                "status": status,
                "detail": body[:200],
            }
    except urllib.error.HTTPError as exc:
        return {
            "ok": False,
            "url": health_url,
            "status": exc.code,
            "detail": f"HTTP {exc.code}",
        }
    except Exception as exc:
        return {
            "ok": False,
            "url": health_url,
            "status": 0,
            "detail": str(exc)[:200],
        }


def write_governed_evidence(
    runtime_root: Path,
    workspace: str,
    project: str,
    iteration: int,
    payload: dict[str, Any],
) -> Path:
    """Atomically write iteration evidence JSON under AW_RUNTIME_ROOT (never inside operator checkout)."""
    ws_slug = "".join(c if (c.isalnum() or c in "-_.") else "-" for c in (workspace or project or "default")).strip(".-") or "default"
    proj_slug = "".join(c if (c.isalnum() or c in "-_.") else "-" for c in (project or "default")).strip(".-") or "default"
    target_dir = Path(runtime_root).expanduser() / "omega" / ws_slug / proj_slug
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"iter-{int(iteration):03d}.json"

    record = {
        "schema": "omega.governed.iteration.v1",
        "recorded_at": _now_iso(),
        "workspace": workspace,
        "project": project,
        "iteration": int(iteration),
        **payload,
    }
    raw = json.dumps(record, indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".omega-ev-", suffix=".tmp", dir=str(target_dir))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return target


def prepare_governed_init(
    repo: Path,
    *,
    project_name: str,
    explicit_workspace: str = "",
    ticket: str = "",
    operator_root: Path | None = None,
    runtime_root: Path | None = None,
) -> dict[str, Any]:
    """Validate operator-plane prerequisites for `omega init --governed`."""
    op_root = resolve_operator_root(operator_root)
    rt_root = resolve_runtime_root(runtime_root)
    warnings: list[str] = []

    if not op_root.exists():
        raise ValueError(f"Governed mode requires operator root at {op_root}, but it does not exist.")

    workspace, registered = resolve_aw_workspace(repo, explicit_workspace, operator_root=op_root)
    path_check = run_workspace_path_check(workspace, repo, operator_root=op_root)

    if not path_check["ok"]:
        if explicit_workspace or registered:
            raise ValueError(f"Governed workspace-path-check failed for '{workspace}': {path_check['error']}")
        warnings.append(
            f"Workspace '{workspace}' is not registered in {op_root}/config/workspaces.json "
            f"(path check skipped: {path_check['error']})."
        )

    sidecar = check_kanister_sidecar()
    if not sidecar["ok"]:
        warnings.append(
            f"Kanister sidecar {sidecar['url']} is unreachable ({sidecar['detail']}); "
            "outcomes will queue in local outbox until sidecar is online."
        )

    return {
        "enabled": True,
        "operator_root": str(op_root),
        "runtime_root": str(rt_root),
        "workspace": workspace,
        "workspace_registered": registered,
        "ticket": str(ticket or "").strip(),
        "path_check": path_check,
        "sidecar": sidecar,
        "warnings": warnings,
        "checked_at": _now_iso(),
    }


def prepare_governed_start(
    repo: Path,
    *,
    project_name: str,
    explicit_workspace: str = "",
    ticket: str = "",
    dry_run: bool = False,
    operator_root: Path | None = None,
    runtime_root: Path | None = None,
) -> dict[str, Any]:
    """Validate operator-plane gates & acquire issue claim for `omega start --governed`."""
    op_root = resolve_operator_root(operator_root)
    rt_root = resolve_runtime_root(runtime_root)
    warnings: list[str] = []

    if not op_root.exists():
        raise ValueError(f"Governed mode requires operator root at {op_root}, but it does not exist.")

    workspace, registered = resolve_aw_workspace(repo, explicit_workspace, operator_root=op_root)
    path_check = run_workspace_path_check(workspace, repo, operator_root=op_root)
    if not path_check["ok"]:
        if explicit_workspace or registered:
            raise ValueError(f"Governed workspace-path-check failed for '{workspace}': {path_check['error']}")
        warnings.append(
            f"Workspace '{workspace}' is not registered in {op_root}/config/workspaces.json "
            f"(path check warning: {path_check['error']})."
        )

    ticket_clean = str(ticket or "").strip()
    claim_session = resolve_claim_session(project_name) if ticket_clean else ""
    claim_check: dict[str, Any] = {"ok": True, "skipped": True, "ticket": ticket_clean, "session": claim_session}
    claim_acquire: dict[str, Any] = {"ok": True, "skipped": True, "ticket": ticket_clean, "session": claim_session}
    if ticket_clean:
        claim_check = run_claim(
            ticket_clean,
            surface="omega",
            session=claim_session,
            check_only=True,
            operator_root=op_root,
        )
        if claim_check.get("held_by_other"):
            raise ValueError(
                f"Governed start refused: {ticket_clean} is claimed by another live session "
                f"({claim_check.get('error') or claim_check.get('output')})."
            )
        if not claim_check["ok"]:
            warnings.append(f"aw claim --check returned exit {claim_check['exit_code']}: {claim_check['error']}")
        if not dry_run:
            claim_acquire = run_claim(
                ticket_clean,
                surface="omega",
                session=claim_session,
                check_only=False,
                operator_root=op_root,
            )
            if not claim_acquire["ok"]:
                raise ValueError(f"Governed aw claim failed for {ticket_clean}: {claim_acquire['error']}")

    sidecar = check_kanister_sidecar()
    if not sidecar["ok"]:
        warnings.append(
            f"Kanister sidecar {sidecar['url']} is unreachable ({sidecar['detail']}); "
            "outcomes will queue in local outbox."
        )

    return {
        "enabled": True,
        "operator_root": str(op_root),
        "runtime_root": str(rt_root),
        "workspace": workspace,
        "workspace_registered": registered,
        "ticket": ticket_clean,
        "claim_session": claim_session,
        "path_check": path_check,
        "claim_check": claim_check,
        "claim_acquire": claim_acquire,
        "sidecar": sidecar,
        "warnings": warnings,
        "checked_at": _now_iso(),
    }
