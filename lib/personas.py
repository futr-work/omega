"""Named Identities (Pockets of Self) & Secret-Leak Sentinel for Omega Swarm."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path
from typing import Any

DEFAULT_ROSTER_PATH = Path.home() / ".local" / "state" / "omega" / "roster.json"

DEFAULT_ROSTER: dict[str, Any] = {
    "reviewers": [
        {
            "name": "Mara",
            "focus": "correctness",
            "title": "Correctness & Edge-Case Reviewer",
            "rubric": (
                "Hunt for boundary conditions, off-by-one errors, null/empty inputs, "
                "state corruption, race conditions, unhandled exceptions, and silent regressions."
            ),
        },
        {
            "name": "Kestrel",
            "focus": "security",
            "title": "Security & Safety-Rail Sentinel",
            "rubric": (
                "Hunt for secret leaks, hardcoded credentials, command or SQL injection, "
                "denylist or safety-rail violations (git push, sudo, protected files), "
                "path traversal, and authentication or authorization flaws."
            ),
        },
        {
            "name": "Vance",
            "focus": "tests",
            "title": "Test Quality & Verification Reviewer",
            "rubric": (
                "Hunt for fake or tautological tests that always pass, mocked-out assertions "
                "that never exercise real behavior, missing failure-path coverage, and flaky "
                "time- or order-dependent assertions."
            ),
        },
    ],
    "builders": [
        {"name": "Forge", "role": "Core Systems Builder"},
        {"name": "Bram", "role": "Backend & Reliability Builder"},
        {"name": "Tessa", "role": "API & Integration Builder"},
        {"name": "Soren", "role": "Tooling & Automation Builder"},
        {"name": "Nyx", "role": "Hardening & Refactor Builder"},
        {"name": "Orin", "role": "Verification & Delivery Builder"},
    ],
}

_HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")

_SECRET_TOKEN_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("stripe_live_key", re.compile(r"sk_live_[A-Za-z0-9_-]+")),
    ("stripe_test_key", re.compile(r"sk_test_[A-Za-z0-9_-]+")),
    ("anthropic_api_key", re.compile(r"sk-ant-[A-Za-z0-9_-]+")),
    ("openai_api_key", re.compile(r"(?<![A-Za-z0-9_-])sk-(?:proj-|svcacct-)?[A-Za-z0-9]{20,}")),
    ("github_pat_classic", re.compile(r"ghp_[A-Za-z0-9]{20,}")),
    ("github_pat_fine_grained", re.compile(r"github_pat_[A-Za-z0-9_]+")),
    ("aws_access_key_id", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    (
        "private_key_block",
        re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    ),
    (
        "jwt_token",
        re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    ),
)

_HARDCODED_ASSIGNMENT_RE = re.compile(
    r"""(?i)\b(password|api_token|secret_key|api_key)\s*[:=]\s*(["'])([^"']{8,})\2"""
)

_PLACEHOLDER_MARKERS: tuple[str, ...] = (
    "example",
    "changeme",
    "dummy",
    "test",
    "xxxx",
    "placeholder",
    "redacted",
    "sample",
    "fake",
)


def _is_placeholder(value: str) -> bool:
    lowered = value.strip().lower()
    if not lowered:
        return True
    if any(marker in lowered for marker in _PLACEHOLDER_MARKERS):
        return True
    if set(lowered) <= {"x", "*", ".", "_", "-"}:
        return True
    return False


def _merge_entry_defaults(
    entries: list[Any],
    defaults: list[dict[str, Any]],
    required_key: str = "name",
) -> list[dict[str, Any]]:
    default_by_name = {d["name"].lower(): d for d in defaults}
    merged: list[dict[str, Any]] = []
    for item in entries:
        if not isinstance(item, dict) or not item.get(required_key):
            continue
        name = str(item[required_key])
        base = copy.deepcopy(default_by_name.get(name.lower(), {}))
        base.update(item)
        merged.append(base)
    return merged


def load_roster(roster_path: Path | None = None) -> dict[str, Any]:
    """Load the persona roster from JSON, merging missing sections from DEFAULT_ROSTER."""
    roster = copy.deepcopy(DEFAULT_ROSTER)
    path = Path(roster_path) if roster_path is not None else DEFAULT_ROSTER_PATH
    if not path.is_file():
        return roster

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return roster

    if not isinstance(raw, dict):
        return roster

    for key, value in raw.items():
        if key not in ("reviewers", "builders"):
            roster[key] = copy.deepcopy(value)

    if isinstance(raw.get("reviewers"), list):
        merged_reviewers = _merge_entry_defaults(raw["reviewers"], DEFAULT_ROSTER["reviewers"])
        if merged_reviewers:
            roster["reviewers"] = merged_reviewers

    if isinstance(raw.get("builders"), list):
        merged_builders = _merge_entry_defaults(raw["builders"], DEFAULT_ROSTER["builders"])
        if merged_builders:
            roster["builders"] = merged_builders

    return roster


def assign_builder(project_or_task: str, roster_path: Path | None = None) -> dict[str, Any]:
    """Deterministically assign a named builder via sha256(project_or_task) % len(builders)."""
    roster = load_roster(roster_path)
    builders = roster.get("builders") or DEFAULT_ROSTER["builders"]
    digest_int = int(hashlib.sha256(project_or_task.encode("utf-8")).hexdigest(), 16)
    chosen = copy.deepcopy(builders[digest_int % len(builders)])
    name = str(chosen["name"])
    chosen["trailer"] = f"Co-authored-by: {name} <{name.lower()}@omega.local>"
    return chosen


def select_reviewer(
    iteration: int,
    builder_name: str = "",
    *,
    focus: str | None = None,
    roster_path: Path | None = None,
) -> dict[str, Any]:
    """Select a named reviewer by focus or round-robin, never matching builder_name."""
    roster = load_roster(roster_path)
    reviewers = roster.get("reviewers") or DEFAULT_ROSTER["reviewers"]
    excluded = builder_name.strip().lower()

    eligible = [
        r for r in reviewers if not excluded or str(r.get("name", "")).strip().lower() != excluded
    ]
    if not eligible:
        eligible = [
            r
            for r in DEFAULT_ROSTER["reviewers"]
            if not excluded or str(r.get("name", "")).strip().lower() != excluded
        ]

    if focus:
        target_focus = focus.strip().lower()
        focused = [
            r for r in eligible if str(r.get("focus", "")).strip().lower() == target_focus
        ]
        if focused:
            return copy.deepcopy(focused[iteration % len(focused)])

    return copy.deepcopy(eligible[iteration % len(eligible)])


def render_named_review_prompt(reviewer: dict[str, Any], builder_name: str, diff: str) -> str:
    """Render an adversarial review prompt with distinct reviewer/builder identities."""
    reviewer_name = str(reviewer.get("name", "Reviewer"))
    title = str(reviewer.get("title", "Adversarial Code Reviewer"))
    focus = str(reviewer.get("focus", "general"))
    rubric = str(reviewer.get("rubric", "Inspect the diff ruthlessly for defects and regressions."))
    author = builder_name.strip() or "an autonomous builder"

    schema = json.dumps(
        {
            "verdict": "APPROVED | REJECTED",
            "reviewer": reviewer_name,
            "summary": "concise 1-2 sentence explanation",
            "findings": ["specific issue 1", "..."],
        }
    ).replace('"APPROVED | REJECTED"', '"APPROVED" | "REJECTED"')

    return (
        f"You are **{reviewer_name}** ({title}), an independent adversarial reviewer.\n"
        f"You are reviewing a git diff authored by **{author}**. "
        f"You did NOT write this code and have no loyalty to {author}'s implementation choices.\n\n"
        f"Focus area: `{focus}`\n"
        f"Review rubric:\n{rubric}\n\n"
        f"Be ruthless and concrete. Reject if you find any real defect, leaked secret, "
        f"safety-rail violation, or unverified behavior.\n\n"
        f"Respond with ONLY a single JSON object (no markdown fences) matching this exact schema:\n"
        f"{schema}\n\n"
        f"```diff\n{diff}\n```\n"
    )


def _redact_line(content: str) -> str:
    redacted = content
    for _rule_name, pattern in _SECRET_TOKEN_RULES:
        redacted = pattern.sub("[REDACTED]", redacted)

    def _mask_assignment(match: re.Match[str]) -> str:
        val = match.group(3)
        if _is_placeholder(val):
            return match.group(0)
        quote = match.group(2)
        key_end = match.start(2) - match.start(0)
        return f"{match.group(0)[:key_end]}{quote}[REDACTED]{quote}"

    redacted = _HARDCODED_ASSIGNMENT_RE.sub(_mask_assignment, redacted)
    redacted = redacted.strip()
    if len(redacted) > 160:
        redacted = redacted[:157] + "..."
    return redacted


def scan_diff_for_secrets(diff: str) -> list[dict[str, str]]:
    """Scan ONLY added lines ('+' but not '+++') in a unified git diff for secrets."""
    findings: list[dict[str, str]] = []
    in_hunk = False
    new_line_no = 0

    for diff_idx, raw_line in enumerate(diff.splitlines(), start=1):
        hunk_match = _HUNK_HEADER_RE.match(raw_line)
        if hunk_match:
            new_line_no = int(hunk_match.group(1))
            in_hunk = True
            continue

        if raw_line.startswith(("diff --git ", "+++ ", "--- ")):
            in_hunk = False
            continue

        if raw_line.startswith("+") and not raw_line.startswith("+++"):
            line_no = str(new_line_no) if in_hunk else str(diff_idx)
            if in_hunk:
                new_line_no += 1

            content = raw_line[1:]
            matched_spans: list[tuple[int, int]] = []
            line_rules: list[str] = []

            for rule_name, pattern in _SECRET_TOKEN_RULES:
                for match in pattern.finditer(content):
                    span = match.span()
                    if any(span[0] < s[1] and s[0] < span[1] for s in matched_spans):
                        continue
                    matched_spans.append(span)
                    line_rules.append(rule_name)

            for match in _HARDCODED_ASSIGNMENT_RE.finditer(content):
                val_span = match.span(3)
                if any(val_span[0] < s[1] and s[0] < val_span[1] for s in matched_spans):
                    continue
                if _is_placeholder(match.group(3)):
                    continue
                matched_spans.append(val_span)
                line_rules.append("hardcoded_secret")

            if line_rules:
                snippet = _redact_line(content)
                for rule_name in line_rules:
                    findings.append(
                        {
                            "rule": rule_name,
                            "line_no": line_no,
                            "snippet": snippet,
                        }
                    )
        elif in_hunk and not raw_line.startswith("-"):
            new_line_no += 1

    return findings
