"""Decision Context Lake / Kanister Memory Plane Sync for Omega Swarm."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_SIDECAR_URL = "http://127.0.0.1:17890"
DEFAULT_SIDECAR_ENV = Path.home() / ".codex" / "memory-control-plane" / "sidecar.env"

__all__ = [
    "DEFAULT_SIDECAR_URL",
    "DEFAULT_SIDECAR_ENV",
    "build_outcome_record",
    "emit_iteration_outcome",
    "recall_context_brief",
    "read_context_brief_section",
]


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _load_sidecar_token(env_path: Path | None = None) -> str:
    """Load AW_SIDECAR_TOKEN from os.environ first, then sidecar.env if readable.

    Never prints, logs, or exposes the token value.
    """
    env_val = os.environ.get("AW_SIDECAR_TOKEN", "").strip()
    if env_val:
        return env_val

    path = Path(env_path) if env_path is not None else DEFAULT_SIDECAR_ENV
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        if key.strip() != "AW_SIDECAR_TOKEN":
            continue
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        return val.strip()
    return ""


def _normalize_str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        cleaned = value.strip()
        return [cleaned] if cleaned else []
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if item is not None and str(item).strip()]
    return [str(value)]


def _normalize_answers(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return list(value)
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, dict):
        return [dict(value)]
    if isinstance(value, str):
        cleaned = value.strip()
        return [cleaned] if cleaned else []
    return [value]


def _normalize_iteration(value: Any) -> int | str:
    if value is None or value == "":
        return 0
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    try:
        return int(str(value).strip())
    except (ValueError, TypeError):
        return str(value).strip()


def build_outcome_record(project: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Normalize an iteration outcome payload into a delegation.outcome record."""
    project_name = str(project or "").strip()
    repo_val = str(payload.get("repo") or "")
    branch = str(payload.get("branch") or "")
    commit_sha = str(payload.get("commit_sha") or "")
    goal = str(payload.get("goal") or "")
    gate_status = str(payload.get("gate_status") or "")
    review_verdict = str(payload.get("review_verdict") or "")
    review_findings = _normalize_str_list(payload.get("review_findings"))
    founder_answers_used = _normalize_answers(payload.get("founder_answers_used"))
    iteration = _normalize_iteration(payload.get("iteration"))
    ts = str(payload.get("ts") or _now_iso())

    key_material = f"{project_name}|{branch}|{commit_sha}|{iteration}"
    idempotency_key = hashlib.sha256(key_material.encode("utf-8")).hexdigest()

    return {
        "type": "delegation.outcome",
        "scope": f"project:{project_name}",
        "project": project_name,
        "ts": ts,
        "idempotency_key": idempotency_key,
        "repo": repo_val,
        "branch": branch,
        "commit_sha": commit_sha,
        "goal": goal,
        "gate_status": gate_status,
        "review_verdict": review_verdict,
        "review_findings": review_findings,
        "founder_answers_used": founder_answers_used,
        "iteration": iteration,
    }


def _append_outbox(repo: Path, record: dict[str, Any]) -> bool:
    outbox_path = Path(repo) / "omega" / "kanister-outbox.jsonl"
    try:
        outbox_path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n"
        with outbox_path.open("a", encoding="utf-8") as fh:
            fh.write(line)
        return True
    except OSError:
        return False


def emit_iteration_outcome(
    project: str,
    payload: dict[str, Any],
    *,
    repo: Path | None = None,
    dry_run: bool = False,
    sidecar_url: str = DEFAULT_SIDECAR_URL,
    env_path: Path | None = None,
) -> dict[str, Any]:
    """Append outcome to local outbox and POST to Kanister sidecar if online."""
    record = build_outcome_record(project, payload)
    idempotency_key = record["idempotency_key"]
    outbox_written = _append_outbox(repo, record) if repo is not None else False

    if dry_run:
        return {
            "status": "dry_run",
            "idempotency_key": idempotency_key,
            "outbox_written": outbox_written,
        }

    token = _load_sidecar_token(env_path)
    if not token:
        return {
            "status": "queued_offline",
            "idempotency_key": idempotency_key,
            "outbox_written": outbox_written,
            "reason": "no_sidecar_token",
        }

    url = f"{sidecar_url.rstrip('/')}/v1/outcomes"
    body = json.dumps(record, sort_keys=True, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            status_code = getattr(resp, "status", 200)
            if 200 <= status_code < 300:
                return {
                    "status": "synced",
                    "idempotency_key": idempotency_key,
                    "outbox_written": outbox_written,
                    "http_status": status_code,
                }
            return {
                "status": "queued_offline",
                "idempotency_key": idempotency_key,
                "outbox_written": outbox_written,
                "reason": f"http_{status_code}",
            }
    except urllib.error.HTTPError as exc:
        return {
            "status": "queued_offline",
            "idempotency_key": idempotency_key,
            "outbox_written": outbox_written,
            "reason": f"http_{exc.code}",
        }
    except (urllib.error.URLError, TimeoutError, OSError):
        return {
            "status": "queued_offline",
            "idempotency_key": idempotency_key,
            "outbox_written": outbox_written,
            "reason": "sidecar_unreachable",
        }
    except Exception as exc:
        return {
            "status": "queued_offline",
            "idempotency_key": idempotency_key,
            "outbox_written": outbox_written,
            "reason": f"error_{type(exc).__name__}",
        }


def _fetch_sidecar_recall(
    project: str,
    *,
    sidecar_url: str,
    env_path: Path | None,
    max_items: int,
) -> list[dict[str, Any]]:
    token = _load_sidecar_token(env_path)
    if not token:
        return []

    url = f"{sidecar_url.rstrip('/')}/v1/recall"
    body = json.dumps(
        {"scope": f"project:{str(project or '').strip()}", "limit": max_items},
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        parsed = json.loads(raw)
    except Exception:
        return []

    if isinstance(parsed, list):
        return [item for item in parsed if isinstance(item, dict)]
    if isinstance(parsed, dict):
        for key in ("items", "records", "results", "memories"):
            val = parsed.get(key)
            if isinstance(val, list):
                return [item for item in val if isinstance(item, dict)]
    return []


def _read_local_outbox(repo: Path, project: str) -> list[dict[str, Any]]:
    outbox_path = Path(repo) / "omega" / "kanister-outbox.jsonl"
    if not outbox_path.is_file():
        return []
    expected_scope = f"project:{str(project or '').strip()}"
    records: list[dict[str, Any]] = []
    try:
        lines = outbox_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        scope = obj.get("scope")
        if scope and scope != expected_scope:
            continue
        records.append(obj)
    return records


def _dedupe_and_limit(
    sidecar_items: list[dict[str, Any]],
    local_items: list[dict[str, Any]],
    max_items: int,
) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()

    # Combine with newest/sidecar items prioritized, then take up to max_items.
    combined = list(sidecar_items) + list(reversed(local_items))
    for item in combined:
        dedupe_key = str(item.get("idempotency_key") or "")
        if not dedupe_key:
            dedupe_key = hashlib.sha256(
                json.dumps(item, sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest()
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        merged.append(item)
        if len(merged) >= max_items:
            break

    return merged


def _format_brief_markdown(project: str, items: list[dict[str, Any]], source: str) -> str:
    if not items:
        return ""

    lines = [
        f"Scope: `project:{str(project or '').strip()}` | Source: `{source}` | Items: {len(items)}",
        "",
    ]
    for item in items:
        ts = str(item.get("ts") or "").strip()
        branch = str(item.get("branch") or "").strip()
        commit_sha = str(item.get("commit_sha") or "").strip()[:12]
        iteration = item.get("iteration")
        gate_status = str(item.get("gate_status") or "").strip()
        review_verdict = str(item.get("review_verdict") or "").strip()
        goal = str(item.get("goal") or "").strip()
        summary = str(item.get("summary") or item.get("content") or item.get("text") or "").strip()

        parts: list[str] = []
        if iteration not in (None, ""):
            parts.append(f"iter={iteration}")
        if branch:
            parts.append(f"branch=`{branch}`")
        if commit_sha:
            parts.append(f"sha=`{commit_sha}`")
        if gate_status:
            parts.append(f"gate={gate_status}")
        if review_verdict:
            parts.append(f"review={review_verdict}")
        if ts:
            parts.append(f"ts={ts}")

        header = " | ".join(parts) if parts else "record"
        detail = goal or summary
        bullet = f"- **{header}**"
        if detail:
            bullet += f": {detail}"
        lines.append(bullet)

        findings = item.get("review_findings")
        if isinstance(findings, list) and findings:
            joined = "; ".join(str(f).strip() for f in findings[:3] if str(f).strip())
            if joined:
                lines.append(f"  - Findings: {joined}")

        answers = item.get("founder_answers_used")
        if isinstance(answers, list) and answers:
            joined = "; ".join(str(a).strip() for a in answers[:3] if str(a).strip())
            if joined:
                lines.append(f"  - Founder answers: {joined}")

    return "\n".join(lines).rstrip() + "\n"


def _write_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(path)


def recall_context_brief(
    repo: Path,
    project: str,
    *,
    dry_run: bool = False,
    sidecar_url: str = DEFAULT_SIDECAR_URL,
    env_path: Path | None = None,
    max_items: int = 12,
) -> dict[str, Any]:
    """Recall context from sidecar and local outbox, writing omega/context-brief.md atomically."""
    repo_path = Path(repo)
    limit = max(1, int(max_items))

    sidecar_items: list[dict[str, Any]] = []
    if not dry_run:
        sidecar_items = _fetch_sidecar_recall(
            project,
            sidecar_url=sidecar_url,
            env_path=env_path,
            max_items=limit,
        )

    local_items = _read_local_outbox(repo_path, project)
    merged = _dedupe_and_limit(sidecar_items, local_items, limit)

    if not merged:
        source = "empty"
    elif sidecar_items:
        source = "sidecar+local"
    else:
        source = "local"

    brief_path = repo_path / "omega" / "context-brief.md"
    content = _format_brief_markdown(project, merged, source)
    _write_atomic(brief_path, content)

    return {
        "brief_path": str(brief_path),
        "items_count": len(merged),
        "source": source,
    }


def read_context_brief_section(repo: Path) -> str:
    """Return formatted Context Lake Brief markdown section if non-empty, else empty string."""
    brief_path = Path(repo) / "omega" / "context-brief.md"
    try:
        content = brief_path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    if not content:
        return ""
    return "\n## Context Lake Brief\n" + content + "\n"
