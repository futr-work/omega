"""Pattern 2: Founder Decision Distillation & Proxy Triage for Omega Swarm.

Records founder decisions to an append-only JSONL ledger, distills them (along
with optional workspace vault rulings) into a structured Markdown principles
document, and evaluates agent questions through a fail-closed proxy that always
escalates on hard security/operations boundaries.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

DEFAULT_LEDGER_PATH = (
    Path.home() / ".local" / "state" / "omega" / "founder-decisions.jsonl"
)
DEFAULT_PRINCIPLES_PATH = (
    Path.home() / ".local" / "state" / "omega" / "founder-principles.md"
)
DEFAULT_RULINGS_PATH = (
    Path.home() / ".agent-workspace-live" / "docs" / "vault" / "rulings.md"
)

AUTO_PROXY_CONFIDENCE_THRESHOLD = 0.90
CROSS_PROJECT_CONFIDENCE_MULTIPLIER = 0.95

HARD_ESCALATION_KEYWORDS: tuple[str, ...] = (
    "credential",
    "secret",
    "token",
    "api key",
    "password",
    "permission",
    "identity",
    "policy",
    "production",
    "deploy",
    "delete",
    "drop table",
    "destructive",
    "billing",
    "payment",
    "spend",
    "sudo",
    "git push",
    "force push",
    "main branch",
)

STRICTNESS_BIAS_NOTE = (
    "Proxy strictness bias: prefer pushing back and requiring stronger tests "
    "over over-approving."
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _normalize_text(text: str) -> str:
    lowered = text.lower()
    spaced = re.sub(r"[^a-z0-9]+", " ", lowered)
    return re.sub(r"\s+", " ", spaced).strip()


def _detect_hard_boundaries(text: str) -> list[str]:
    """Return all hard escalation keywords matched in *text* (case-insensitive)."""
    normalized = re.sub(r"[_-]+", " ", text.lower())
    matched: list[str] = []
    for kw in HARD_ESCALATION_KEYWORDS:
        pattern = rf"(?<![a-z0-9]){re.escape(kw)}"
        if re.search(pattern, normalized, flags=re.IGNORECASE):
            matched.append(kw)
    return matched


def _question_similarity(a: str, b: str) -> float:
    """Compute a conservative similarity score in [0.0, 1.0] for two questions."""
    norm_a = _normalize_text(a)
    norm_b = _normalize_text(b)
    if not norm_a or not norm_b:
        return 0.0
    if norm_a == norm_b:
        return 1.0

    seq_ratio = SequenceMatcher(None, norm_a, norm_b).ratio()
    tok_a = set(norm_a.split())
    tok_b = set(norm_b.split())
    token_dice = (2.0 * len(tok_a & tok_b)) / (len(tok_a) + len(tok_b))
    return round((seq_ratio + token_dice) / 2.0, 4)


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def record_decision(
    project: str,
    question: str,
    answer: str,
    *,
    context_sha: str = "",
    source: str = "cli",
    auto_proxy: bool = False,
    ledger_path: Path | None = None,
) -> dict[str, Any]:
    """Append a founder decision record to the JSONL ledger."""
    target = Path(ledger_path) if ledger_path is not None else DEFAULT_LEDGER_PATH
    target.parent.mkdir(parents=True, exist_ok=True)

    entry: dict[str, Any] = {
        "timestamp": _utc_now_iso(),
        "project": project,
        "question": question,
        "answer": answer,
        "context_sha": context_sha,
        "source": source,
        "auto_proxy": bool(auto_proxy),
    }

    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")

    return entry


def load_decisions(
    ledger_path: Path | None = None,
    project: str | None = None,
) -> list[dict[str, Any]]:
    """Load decision records from the JSONL ledger, optionally filtered by project."""
    target = Path(ledger_path) if ledger_path is not None else DEFAULT_LEDGER_PATH
    if not target.exists():
        return []

    decisions: list[dict[str, Any]] = []
    with target.open("r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(item, dict):
                continue
            if project is not None and item.get("project") != project:
                continue
            decisions.append(item)
    return decisions


def _render_principles_markdown(
    decisions: list[dict[str, Any]],
    rulings_text: str,
) -> str:
    lines: list[str] = [
        "# Founder Principles & Decision Precedents",
        "",
        f"_Generated: {_utc_now_iso()} | Decisions distilled: {len(decisions)} | "
        f"Vault rulings included: {'yes' if bool(rulings_text) else 'no'}_",
        "",
        "## Hard Escalation Boundaries (Always Escalate to HD)",
        "",
        "Any question mentioning or implicating the following boundaries MUST be "
        "escalated immediately to HD regardless of prior precedent or confidence:",
        "",
    ]
    for kw in HARD_ESCALATION_KEYWORDS:
        lines.append(f"- `{kw}`")

    lines.extend(
        [
            "",
            "## Proxy Strictness Rule",
            "",
            "- Fail closed by default: escalate to HD whenever confidence is below "
            f"`{AUTO_PROXY_CONFIDENCE_THRESHOLD:.2f}` or context is ambiguous.",
            "- Prefer pushing back and requiring stronger tests, verification, or "
            "explicit scope checks over over-approving.",
            "- Never override a hard escalation boundary, even if an identical prior "
            "decision exists in the ledger.",
            "- Prefix every proxy-generated answer with `[auto-proxy] ` and note the "
            "strictness bias.",
            "",
            "## Distilled Precedents",
            "",
        ]
    )

    if not decisions:
        lines.append("_No founder decisions recorded yet._")
    else:
        for idx, dec in enumerate(decisions, start=1):
            proj = str(dec.get("project", "unknown")).strip() or "unknown"
            question = str(dec.get("question", "")).strip()
            answer = str(dec.get("answer", "")).strip()
            ts = str(dec.get("timestamp", "")).strip()
            source = str(dec.get("source", "cli")).strip()
            auto_flag = bool(dec.get("auto_proxy", False))
            lines.append(f"### {idx}. [{proj}]")
            lines.append(f"- **Question:** {question}")
            lines.append(f"- **Answer:** {answer}")
            lines.append(
                f"- **Metadata:** timestamp=`{ts}` source=`{source}` "
                f"auto_proxy=`{str(auto_flag).lower()}`"
            )
            lines.append("")

    if rulings_text:
        lines.extend(
            [
                "## Vault Rulings Reference",
                "",
                rulings_text.strip(),
                "",
            ]
        )

    return "\n".join(lines).rstrip() + "\n"


def distill_principles(
    ledger_path: Path | None = None,
    rulings_path: Path | None = None,
    out_path: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Distill recorded founder decisions and optional rulings into Markdown."""
    ledger = Path(ledger_path) if ledger_path is not None else DEFAULT_LEDGER_PATH
    rulings = Path(rulings_path) if rulings_path is not None else DEFAULT_RULINGS_PATH
    target = Path(out_path) if out_path is not None else DEFAULT_PRINCIPLES_PATH

    decisions = load_decisions(ledger_path=ledger)

    rulings_text = ""
    rulings_included = False
    if rulings.exists() and rulings.is_file():
        rulings_text = rulings.read_text(encoding="utf-8").strip()
        rulings_included = bool(rulings_text)

    rendered = _render_principles_markdown(decisions, rulings_text)

    if not dry_run:
        _atomic_write_text(target, rendered)

    return {
        "out_path": str(target),
        "decision_count": len(decisions),
        "rulings_included": rulings_included,
        "dry_run": bool(dry_run),
    }


def _parse_precedents_from_principles(principles_path: Path) -> list[dict[str, Any]]:
    """Extract distilled Q/A precedents from a founder-principles.md file."""
    if not principles_path.exists() or not principles_path.is_file():
        return []

    text = principles_path.read_text(encoding="utf-8")
    precedents: list[dict[str, Any]] = []
    current_project = ""
    current_question = ""

    for raw_line in text.splitlines():
        line = raw_line.strip()
        heading = re.match(r"^###\s+\d+\.\s+\[(.+?)\]\s*$", line)
        if heading:
            current_project = heading.group(1).strip()
            current_question = ""
            continue
        q_match = re.match(r"^-\s+\*\*Question:\*\*\s*(.+)$", line)
        if q_match:
            current_question = q_match.group(1).strip()
            continue
        a_match = re.match(r"^-\s+\*\*Answer:\*\*\s*(.+)$", line)
        if a_match and current_question:
            precedents.append(
                {
                    "project": current_project,
                    "question": current_question,
                    "answer": a_match.group(1).strip(),
                    "auto_proxy": False,
                }
            )
            current_question = ""

    return precedents


def evaluate_question_with_proxy(
    project: str,
    question: str,
    *,
    principles_path: Path | None = None,
    ledger_path: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Evaluate a question against hard boundaries and distilled founder precedents."""
    matched_boundaries = _detect_hard_boundaries(question)
    if matched_boundaries:
        return {
            "action": "escalate",
            "answer": "",
            "confidence": 0.0,
            "reason": f"Hard escalation boundary matched: {', '.join(matched_boundaries)}",
            "hard_boundary_hit": True,
        }

    ledger = Path(ledger_path) if ledger_path is not None else DEFAULT_LEDGER_PATH
    principles = (
        Path(principles_path) if principles_path is not None else DEFAULT_PRINCIPLES_PATH
    )

    candidates: list[dict[str, Any]] = []
    # Prefer human-recorded ledger entries; ignore auto_proxy echoes when matching
    for entry in load_decisions(ledger_path=ledger):
        if not entry.get("auto_proxy", False):
            candidates.append(entry)

    # Also include precedents parsed from founder-principles.md if available
    if principles.exists():
        candidates.extend(_parse_precedents_from_principles(principles))

    best_confidence = 0.0
    best_answer = ""

    for candidate in candidates:
        cand_q = str(candidate.get("question", "")).strip()
        cand_a = str(candidate.get("answer", "")).strip()
        if not cand_q or not cand_a:
            continue

        score = _question_similarity(question, cand_q)
        cand_project = str(candidate.get("project", "")).strip()
        if cand_project and cand_project != project:
            score = round(score * CROSS_PROJECT_CONFIDENCE_MULTIPLIER, 4)

        # >= prefers more recent precedents in case of identical scores
        if score >= best_confidence and score > 0.0:
            best_confidence = score
            best_answer = cand_a

    if best_confidence >= AUTO_PROXY_CONFIDENCE_THRESHOLD and best_answer:
        clean_answer = best_answer
        if clean_answer.startswith("[auto-proxy] "):
            clean_answer = clean_answer[len("[auto-proxy] ") :].strip()
        proxy_answer = f"[auto-proxy] {clean_answer} ({STRICTNESS_BIAS_NOTE})"
        return {
            "action": "auto_answer",
            "answer": proxy_answer,
            "confidence": best_confidence,
            "reason": (
                f"Matched founder precedent with confidence {best_confidence:.2f} "
                f"(>= {AUTO_PROXY_CONFIDENCE_THRESHOLD:.2f}); {STRICTNESS_BIAS_NOTE}"
            ),
            "hard_boundary_hit": False,
        }

    return {
        "action": "escalate",
        "answer": "",
        "confidence": best_confidence,
        "reason": (
            f"Fail-closed escalation: best precedent confidence {best_confidence:.2f} "
            f"is below {AUTO_PROXY_CONFIDENCE_THRESHOLD:.2f} threshold."
        ),
        "hard_boundary_hit": False,
    }
