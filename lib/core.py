"""Core state, registry, telemetry, alerts, and harness generation for Omega Swarm v2."""

from __future__ import annotations

import datetime as dt
import json
import os
import shlex
import signal
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

OMEGA_HOME = Path.home() / ".local" / "share" / "omega-swarm"
STATE_DIR = Path.home() / ".local" / "state" / "omega"
REGISTRY_PATH = STATE_DIR / "registry.json"
CONFIG_PATH = STATE_DIR / "config.json"
SUMMARY_PATH = STATE_DIR / "morning-summary.md"
SUPERVISOR_STATE_PATH = STATE_DIR / "supervisor.json"

DEFAULT_CONFIG: dict[str, Any] = {
    "alerts": {
        "ntfy_url": "",
        "discord_webhook": "",
        "slack_webhook": "",
        "telegram_bot_token": "",
        "telegram_chat_id": "",
        "desktop_notify": True,
    },
    "models": {
        "worker_tier": "auto",  # auto | local | flash
        "local_endpoint": "",
        "local_model": "",
        "orchestrator_effort": "max",
        "reviewer_enabled": True,
    },
    "tickets": {
        "default_label": "omega-ready",
        "auto_draft_pr": False,
    },
}


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds")


def ensure_state_dir() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)


def load_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config() -> dict[str, Any]:
    ensure_state_dir()
    raw = load_json(CONFIG_PATH, {})
    if not isinstance(raw, dict):
        raw = {}
    return deep_merge(DEFAULT_CONFIG, raw)


def save_config(cfg: dict[str, Any]) -> None:
    ensure_state_dir()
    save_json(CONFIG_PATH, cfg)


def load_registry() -> dict[str, Any]:
    ensure_state_dir()
    data = load_json(REGISTRY_PATH, {"projects": {}, "squads": {}})
    if not isinstance(data, dict):
        data = {"projects": {}, "squads": {}}
    data.setdefault("projects", {})
    data.setdefault("squads", {})
    return data


def save_registry(reg: dict[str, Any]) -> None:
    save_json(REGISTRY_PATH, reg)


def pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def git_run(repo: Path, args: list[str], check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        text=True,
        capture_output=True,
        check=check,
    )


def resolve_project(target: str) -> tuple[str, Path]:
    reg = load_registry()
    if target in reg["projects"]:
        return target, Path(reg["projects"][target]["path"])
    p = Path(target).expanduser().resolve()
    if p.exists():
        for name, info in reg["projects"].items():
            if Path(info["path"]).resolve() == p:
                return name, p
        return p.name, p
    raise SystemExit(f"Unknown project or path: {target}")


def detect_gate_command(repo: Path) -> str:
    if (repo / "package.json").exists():
        pkg = load_json(repo / "package.json", {})
        scripts = pkg.get("scripts", {}) if isinstance(pkg, dict) else {}
        if "test" in scripts:
            return "npm test"
        if "build" in scripts:
            return "npm run build"
    if (repo / "pyproject.toml").exists() or (repo / "pytest.ini").exists():
        return "pytest"
    if (repo / "Cargo.toml").exists():
        return "cargo test"
    if (repo / "go.mod").exists():
        return "go test ./..."
    if (repo / "Makefile").exists():
        makefile = (repo / "Makefile").read_text(encoding="utf-8", errors="ignore")
        if "test:" in makefile:
            return "make test"
    return 'git status --short && echo "Gate check passed (customize omega/gate.sh for real tests)"'


def parse_stream_json_telemetry(log_path: Path) -> dict[str, int]:
    """Parse agy --output-format stream-json log for tool calls, subagents, and tokens."""
    stats = {"subagents": 0, "tool_calls": 0, "input_tokens": 0, "output_tokens": 0}
    if not log_path.exists():
        return stats
    try:
        for line in log_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line:
                continue
            if "invoke_subagent" in line:
                stats["subagents"] += 1
            if not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            ev_type = str(obj.get("type", "")).lower()
            if "tool" in ev_type or obj.get("tool_name") or obj.get("name"):
                stats["tool_calls"] += 1
            usage = obj.get("usage")
            if isinstance(usage, dict):
                stats["input_tokens"] += int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
                stats["output_tokens"] += int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
    except Exception:
        pass
    return stats


def read_omarchy_usage() -> dict[str, Any]:
    """Read Omarchy agent usage state if present."""
    usage_dir = Path.home() / ".local" / "state" / "omarchy" / "agents"
    out: dict[str, Any] = {"available": False, "agents": {}}
    if not usage_dir.exists():
        return out
    for f in sorted(usage_dir.glob("*.json")):
        data = load_json(f, None)
        if isinstance(data, dict):
            out["available"] = True
            out["agents"][f.stem] = data
    return out


def send_alert(title: str, message: str, level: str = "info") -> dict[str, Any]:
    """Send push alerts to configured channels (ntfy, Discord, Slack, Telegram, desktop)."""
    cfg = load_config().get("alerts", {})
    results: dict[str, Any] = {}

    def post(url: str, data: bytes, headers: dict[str, str]) -> str:
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                return f"ok ({resp.status})"
        except Exception as exc:
            return f"error: {exc}"

    ntfy = (cfg.get("ntfy_url") or "").strip()
    if ntfy:
        prio = "high" if level in ("error", "alert") else "default"
        results["ntfy"] = post(
            ntfy,
            message.encode("utf-8"),
            {"Title": title, "Priority": prio, "Content-Type": "text/plain; charset=utf-8"},
        )

    discord = (cfg.get("discord_webhook") or "").strip()
    if discord:
        payload = json.dumps({"content": f"**{title}**\n{message}"}).encode("utf-8")
        results["discord"] = post(discord, payload, {"Content-Type": "application/json"})

    slack = (cfg.get("slack_webhook") or "").strip()
    if slack:
        payload = json.dumps({"text": f"*{title}*\n{message}"}).encode("utf-8")
        results["slack"] = post(slack, payload, {"Content-Type": "application/json"})

    tg_token = (cfg.get("telegram_bot_token") or "").strip()
    tg_chat = (cfg.get("telegram_chat_id") or "").strip()
    if tg_token and tg_chat:
        url = f"https://api.telegram.org/bot{tg_token}/sendMessage"
        payload = json.dumps({"chat_id": tg_chat, "text": f"{title}\n\n{message}"}).encode("utf-8")
        results["telegram"] = post(url, payload, {"Content-Type": "application/json"})

    if cfg.get("desktop_notify", True):
        try:
            subprocess.run(
                ["notify-send", f"Ω {title}", message],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            results["desktop"] = "sent"
        except Exception:
            results["desktop"] = "unavailable"

    return results


def render_orchestrator_prompt(project: str, branch: str, goal: str, repo: Path | None = None) -> str:
    extra_sections = ""
    if repo is not None:
        try:
            from lib.dreamer import read_dream_section
            extra_sections += read_dream_section(repo)
        except Exception:
            pass
        try:
            from lib.kanister_sync import read_context_brief_section
            extra_sections += read_context_brief_section(repo)
        except Exception:
            pass
    return f"""# Omega Orchestrator Rules — {project}

You are the autonomous overnight **Orchestrator** for `{project}` on branch `{branch}`.

## Mission
{goal}
{extra_sections}
## Per-Iteration Procedure
1. Read `omega/state.json` first. Check:
   - `founder_answers` (any answers the founder replied with from the dashboard — incorporate them immediately!)
   - `last_gate` (`GREEN` or `RED`)
   - `last_review` (`APPROVED`, `REJECTED`, or `PENDING`) and `last_review_notes`
   - `tasks.pending`
2. **Priority Order**:
   - If `last_gate` is `RED`, diagnose and fix the failing gate first.
   - If `last_review` is `REJECTED`, address every finding in `last_review_notes` before starting new features.
   - Otherwise, pick the single highest-priority pending task in `omega/state.json`.
3. **Tiered Subagent Fan-Out**:
   - Use `invoke_subagent` with `Model: "flash"` or `Model: "flash_lite"` for parallel exploration, test drafting, and independent file edits so cloud quota burn stays tiny.
   - Review and integrate subagent work carefully before committing.
4. Run `./omega/gate.sh` locally to verify tests/builds/visual checks pass before finishing.
5. Make a clean, atomic git commit on `{branch}` (e.g. `iter 03: add parser edge-case tests`).
6. Update `omega/state.json`:
   - Move completed tasks to `tasks.done` and queue logical follow-ups in `tasks.pending`.
   - Record ambiguous product/business decisions in `questions_for_founder` (and keep working on unambiguous tasks).

## Hard Safety Rails (NEVER VIOLATE)
- **NEVER** run `git push` or push to any remote.
- **NEVER** run `git reset --hard`, `git checkout -- .`, or destructive history rewrites.
- **NEVER** run `sudo` or modify system files outside this repository.
- **NEVER** switch to or commit directly to `main` or `master`.
- If `omega/STOP` exists, stop immediately without making further edits.
"""


def render_gate_script(gate_cmd: str, visual_url: str = "") -> str:
    visual_block = ""
    if visual_url:
        visual_block = f"""
echo "[omega-gate] Running Omarchy Visual QA on {visual_url}"
mkdir -p omega/logs
if command -v omarchy >/dev/null 2>&1; then
  omarchy agent look page {shlex.quote(visual_url)} --out omega/logs/latest-look.png
fi
"""
    return f"""#!/usr/bin/env bash
set -euo pipefail

# Omega Verification Gate (Exit 0 = GREEN, non-zero = RED)
printf '[omega-gate] Running: %s\\n' {shlex.quote(gate_cmd)}
{gate_cmd}
{visual_block}"""


def render_loop_script() -> str:
    return r"""#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OMEGA_DIR="$REPO_DIR/omega"
STATE_FILE="$OMEGA_DIR/state.json"
PROMPT_FILE="$OMEGA_DIR/orchestrator-prompt.md"
GATE_SCRIPT="$OMEGA_DIR/gate.sh"
STOP_FILE="$OMEGA_DIR/STOP"
LOGS_DIR="$OMEGA_DIR/logs"
EVENTS_FILE="$OMEGA_DIR/events.jsonl"
PID_FILE="$OMEGA_DIR/runner.pid"
OMEGA_LIB="$HOME/.local/share/omega-swarm/lib"

DRY_RUN="${OMEGA_DRY_RUN:-0}"
EFFORT="${OMEGA_EFFORT:-max}"
TIMEOUT="${OMEGA_TIMEOUT:-45m}"
MODEL="${OMEGA_MODEL:-}"
SLEEP_BETWEEN="${OMEGA_SLEEP_BETWEEN:-5}"
REVIEW_ENABLED="${OMEGA_REVIEW:-1}"
MAX_HOURS="${OMEGA_MAX_HOURS:-0}"
MAX_TOKENS="${OMEGA_MAX_TOKENS:-0}"
LOOP_START_EPOCH="$(date +%s)"

mkdir -p "$LOGS_DIR"
echo $$ > "$PID_FILE"

cleanup() {
  rm -f "$PID_FILE"
  python3 - "$STATE_FILE" <<'PY'
import json, sys, datetime
p = sys.argv[1]
try:
    data = json.load(open(p))
    if data.get("status") == "running":
        data["status"] = "stopped"
    data["updated_at"] = datetime.datetime.now(datetime.timezone.utc).astimezone().isoformat(timespec="seconds")
    json.dump(data, open(p, "w"), indent=2)
except Exception:
    pass
PY
}
trap cleanup EXIT

cd "$REPO_DIR"

CURRENT_BRANCH="$(git rev-parse --abbrev-ref HEAD)"
if [[ "$CURRENT_BRANCH" == "main" || "$CURRENT_BRANCH" == "master" ]]; then
  echo "[omega] REFUSING to run on protected branch: $CURRENT_BRANCH" >&2
  exit 1
fi

log_event() {
  local kind="$1" msg="$2" gate="${3:-}" iter="${4:-0}"
  python3 - "$EVENTS_FILE" "$kind" "$msg" "$gate" "$iter" <<'PY'
import json, sys, datetime
path, kind, msg, gate, iter_num = sys.argv[1:6]
entry = {
    "ts": datetime.datetime.now(datetime.timezone.utc).astimezone().isoformat(timespec="seconds"),
    "kind": kind,
    "message": msg,
    "gate": gate,
    "iteration": int(iter_num),
}
with open(path, "a", encoding="utf-8") as f:
    f.write(json.dumps(entry) + "\n")
PY
}

update_state_field() {
  python3 - "$STATE_FILE" "$@" <<'PY'
import json, sys, datetime
p = sys.argv[1]
data = json.load(open(p))
for kv in sys.argv[2:]:
    k, v = kv.split("=", 1)
    if v in ("true", "false"):
        data[k] = (v == "true")
    elif v.isdigit():
        data[k] = int(v)
    else:
        data[k] = v
data["updated_at"] = datetime.datetime.now(datetime.timezone.utc).astimezone().isoformat(timespec="seconds")
json.dump(data, open(p, "w"), indent=2)
PY
}

update_state_field "status=running" "branch=$CURRENT_BRANCH"
log_event "start" "Omega v2 loop started on $CURRENT_BRANCH (dry_run=$DRY_RUN, review=$REVIEW_ENABLED)" "" 0

while true; do
  if [[ -f "$STOP_FILE" ]]; then
    echo "[omega] STOP file detected. Exiting cleanly."
    update_state_field "status=stopped"
    log_event "stop" "STOP file detected; halted cleanly" "" "$(jq -r '.iteration // 0' "$STATE_FILE")"
    break
  fi

  ITER="$(jq -r '.iteration // 0' "$STATE_FILE")"
  MAX_ITERS="$(jq -r '.max_iterations // 24' "$STATE_FILE")"
  if (( ITER >= MAX_ITERS )); then
    echo "[omega] Reached max_iterations ($MAX_ITERS). Completed."
    update_state_field "status=completed"
    log_event "complete" "Reached max_iterations ($MAX_ITERS)" "" "$ITER"
    break
  fi

  # Wall-clock cap guard
  if [[ "$MAX_HOURS" != "0" ]]; then
    ELAPSED_SEC=$(( $(date +%s) - LOOP_START_EPOCH ))
    MAX_SEC="$(python3 -c "print(int(float('$MAX_HOURS') * 3600))")"
    if (( ELAPSED_SEC >= MAX_SEC )); then
      echo "[omega] Reached wall-clock cap (${MAX_HOURS}h). Completed cleanly."
      update_state_field "status=completed"
      log_event "complete" "Reached wall-clock cap (${MAX_HOURS}h)" "" "$ITER"
      break
    fi
  fi

  # Token budget guard
  if (( MAX_TOKENS > 0 )); then
    USED_TOKENS="$(jq -r '(.input_tokens // 0) + (.output_tokens // 0)' "$STATE_FILE")"
    if (( USED_TOKENS >= MAX_TOKENS )); then
      echo "[omega] Reached token budget ($USED_TOKENS >= $MAX_TOKENS). Completed cleanly."
      update_state_field "status=completed"
      log_event "complete" "Reached token budget ($USED_TOKENS / $MAX_TOKENS)" "" "$ITER"
      break
    fi
  fi

  NEXT_ITER=$((ITER + 1))
  ITER_TAG="$(printf 'iter-%02d' "$NEXT_ITER")"
  ITER_LOG="$LOGS_DIR/$ITER_TAG.log"
  GATE_LOG="$LOGS_DIR/$ITER_TAG-gate.log"
  REVIEW_LOG="$LOGS_DIR/$ITER_TAG-review.json"
  BEFORE_SHA="$(git rev-parse HEAD)"

  echo "[omega] === Starting $ITER_TAG / $MAX_ITERS ==="
  update_state_field "iteration=$NEXT_ITER" "status=running"
  log_event "iter_start" "Starting $ITER_TAG" "" "$NEXT_ITER"

  START_TS="$(date +%s)"

  if [[ "$DRY_RUN" == "1" ]]; then
    echo '{"type":"tool_use","tool_name":"invoke_subagent","usage":{"input_tokens":420,"output_tokens":180}}' > "$ITER_LOG"
    echo '{"type":"tool_use","tool_name":"invoke_subagent","usage":{"input_tokens":310,"output_tokens":140}}' >> "$ITER_LOG"
    sleep 1
    echo "iter $NEXT_ITER simulated at $(date -Iseconds)" >> "$OMEGA_DIR/.dry-run-heartbeat"
    git add "$OMEGA_DIR/.dry-run-heartbeat" >/dev/null 2>&1 || true
    git commit -m "omega($ITER_TAG): dry-run verification heartbeat" >/dev/null 2>&1 || true
  else
    AGY_CMD=(agy -p "$(cat "$PROMPT_FILE")" --effort "$EFFORT" --sandbox --mode auto --print-timeout "$TIMEOUT" --output-format stream-json)
    if [[ -n "$MODEL" ]]; then
      AGY_CMD+=(--model "$MODEL")
    fi
    set +e
    "${AGY_CMD[@]}" > "$ITER_LOG" 2>&1
    AGY_EXIT=$?
    set -e
    if [[ "$AGY_EXIT" -ne 0 ]]; then
      echo "[omega] agy exited with code $AGY_EXIT (see $ITER_LOG)"
      log_event "agent_error" "agy exited with code $AGY_EXIT" "" "$NEXT_ITER"
    fi
  fi

  # Stage 2: Gate verification
  set +e
  bash "$GATE_SCRIPT" > "$GATE_LOG" 2>&1
  GATE_EXIT=$?
  set -e

  if [[ "$GATE_EXIT" -eq 0 ]]; then
    GATE_STATUS="GREEN"
  else
    GATE_STATUS="RED"
  fi

  # Stage 3: Adversarial Reviewer (runs when gate is GREEN and review enabled)
  REVIEW_VERDICT="SKIPPED"
  REVIEW_NOTES=""
  if [[ "$GATE_STATUS" == "GREEN" && "$REVIEW_ENABLED" == "1" ]]; then
    set +e
    PYTHONPATH="$OMEGA_LIB/.." python3 -m lib.reviewer "$REPO_DIR" "$BEFORE_SHA" "$DRY_RUN" "$NEXT_ITER" > "$REVIEW_LOG" 2>&1
    REV_EXIT=$?
    set -e
    if [[ -s "$REVIEW_LOG" ]]; then
      REVIEW_VERDICT="$(jq -r '.verdict // "APPROVED"' "$REVIEW_LOG" 2>/dev/null || echo "APPROVED")"
      REVIEW_NOTES="$(jq -r '.summary // ""' "$REVIEW_LOG" 2>/dev/null || echo "")"
    fi
    if [[ "$REVIEW_VERDICT" == "REJECTED" ]]; then
      GATE_STATUS="RED"
      log_event "review_reject" "Adversarial reviewer rejected $ITER_TAG: $REVIEW_NOTES" "RED" "$NEXT_ITER"
    else
      log_event "review_approve" "Adversarial reviewer approved $ITER_TAG" "GREEN" "$NEXT_ITER"
    fi
  fi

  END_TS="$(date +%s)"
  DURATION=$((END_TS - START_TS))

  # Record history + telemetry in state.json
  PYTHONPATH="$OMEGA_LIB/.." python3 - "$STATE_FILE" "$NEXT_ITER" "$GATE_STATUS" "$GATE_EXIT" "$DURATION" "$ITER_LOG" "$GATE_LOG" "$REVIEW_VERDICT" "$REVIEW_NOTES" <<'PY'
import json, sys, datetime
from pathlib import Path
from lib.core import parse_stream_json_telemetry

state_path, iter_s, gate_status, gate_exit, dur, iter_log, gate_log, rev_verdict, rev_notes = sys.argv[1:10]
data = json.load(open(state_path))
now = datetime.datetime.now(datetime.timezone.utc).astimezone().isoformat(timespec="seconds")
tel = parse_stream_json_telemetry(Path(iter_log))
spawned_delta = max(1, tel["subagents"] + 1)

data["iteration"] = int(iter_s)
data["last_gate"] = gate_status
data["last_review"] = rev_verdict
data["last_review_notes"] = rev_notes
data["agents_spawned"] = int(data.get("agents_spawned", 0)) + spawned_delta
data["tool_calls"] = int(data.get("tool_calls", 0)) + tel["tool_calls"]
data["input_tokens"] = int(data.get("input_tokens", 0)) + tel["input_tokens"]
data["output_tokens"] = int(data.get("output_tokens", 0)) + tel["output_tokens"]
data["consecutive_reds"] = 0 if gate_status == "GREEN" else int(data.get("consecutive_reds", 0)) + 1

snippet = ""
try:
    lines = open(gate_log, encoding="utf-8", errors="ignore").read().strip().splitlines()
    snippet = "\n".join(lines[-8:])
except Exception:
    pass

hist = data.get("history", [])
hist.append({
    "iteration": int(iter_s),
    "ts": now,
    "gate": gate_status,
    "review": rev_verdict,
    "gate_exit": int(gate_exit),
    "duration_sec": int(dur),
    "agents_spawned": spawned_delta,
    "tool_calls": tel["tool_calls"],
    "input_tokens": tel["input_tokens"],
    "output_tokens": tel["output_tokens"],
    "gate_snippet": snippet,
})
data["history"] = hist[-100:]
try:
    from lib.autonomy import compute_calibration
    data["calibration"] = compute_calibration(data)
except Exception:
    pass
data["updated_at"] = now
json.dump(data, open(state_path, "w"), indent=2)
PY

  # Best-effort Kanister outcome sync (non-blocking, offline-safe)
  PYTHONPATH="$OMEGA_LIB/.." python3 - "$REPO_DIR" "$STATE_FILE" "$NEXT_ITER" "$GATE_STATUS" "$REVIEW_VERDICT" "$REVIEW_NOTES" "$DRY_RUN" <<'PY' || true
import json, subprocess, sys
from pathlib import Path
from lib.kanister_sync import emit_iteration_outcome

repo = Path(sys.argv[1])
state = json.load(open(sys.argv[2]))
iter_n = int(sys.argv[3])
gate_st, rev_v, rev_n, dry = sys.argv[4], sys.argv[5], sys.argv[6], sys.argv[7] == "1"
sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True, capture_output=True).stdout.strip()
emit_iteration_outcome(
    state.get("project", repo.name),
    {
        "repo": str(repo),
        "branch": state.get("branch", ""),
        "commit_sha": sha,
        "goal": state.get("goal", ""),
        "gate_status": gate_st,
        "review_verdict": rev_v,
        "review_findings": [rev_n] if rev_n else [],
        "founder_answers_used": state.get("founder_answers", []),
        "iteration": iter_n,
    },
    repo=repo,
    dry_run=dry,
)
PY

  log_event "iter_end" "Finished $ITER_TAG in ${DURATION}s (gate=$GATE_STATUS, review=$REVIEW_VERDICT)" "$GATE_STATUS" "$NEXT_ITER"

  CONSEC_REDS="$(jq -r '.consecutive_reds // 0' "$STATE_FILE")"
  if (( CONSEC_REDS >= 3 )); then
    echo "[omega] 3 consecutive RED gates — engaging auto-STOP safety rail."
    touch "$STOP_FILE"
    update_state_field "status=halted_red_gate"
    log_event "auto_stop" "Auto-stopped after 3 consecutive RED gates" "RED" "$NEXT_ITER"
    PYTHONPATH="$OMEGA_LIB/.." python3 -c "from lib.core import send_alert; send_alert('Auto-STOP Engaged', '$(basename "$REPO_DIR") halted after 3 consecutive RED gates.', 'alert')" || true
    break
  fi

  sleep "$SLEEP_BETWEEN"
done
"""


def init_project(
    repo: Path,
    branch: str = "omega/auto",
    goal: str = "Improve tests, fix bugs, and ship the next priority feature cleanly.",
    gate: str | None = None,
    visual_url: str = "",
    name: str | None = None,
    max_iters: int = 24,
    effort: str = "max",
    timeout: str = "45m",
    force: bool = False,
    squad: str | None = None,
    ticket_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    repo = repo.expanduser().resolve()
    if not (repo / ".git").exists():
        raise SystemExit(f"Not a git repository: {repo}")

    head = git_run(repo, ["rev-parse", "--verify", "HEAD"])
    if head.returncode != 0:
        raise SystemExit(f"Repository {repo} has no commits yet.")

    if branch in ("main", "master"):
        raise SystemExit("Safety rail: branch cannot be main or master.")

    current = git_run(repo, ["rev-parse", "--abbrev-ref", "HEAD"]).stdout.strip()
    if current != branch:
        existing = git_run(repo, ["rev-parse", "--verify", branch])
        if existing.returncode == 0:
            git_run(repo, ["checkout", branch], check=True)
        else:
            git_run(repo, ["checkout", "-b", branch], check=True)

    omega_dir = repo / "omega"
    (omega_dir / "logs").mkdir(parents=True, exist_ok=True)

    gate_cmd = gate or detect_gate_command(repo)
    project_name = name or repo.name

    prompt_path = omega_dir / "orchestrator-prompt.md"
    if not prompt_path.exists() or force:
        prompt_path.write_text(
            render_orchestrator_prompt(project_name, branch, goal, repo=repo),
            encoding="utf-8",
        )

    gate_path = omega_dir / "gate.sh"
    if not gate_path.exists() or force:
        gate_path.write_text(render_gate_script(gate_cmd, visual_url=visual_url), encoding="utf-8")
        gate_path.chmod(0o755)

    loop_path = omega_dir / "loop.sh"
    loop_path.write_text(render_loop_script(), encoding="utf-8")
    loop_path.chmod(0o755)

    state_path = omega_dir / "state.json"
    if not state_path.exists() or force:
        state: dict[str, Any] = {
            "project": project_name,
            "path": str(repo),
            "branch": branch,
            "goal": goal,
            "squad": squad,
            "ticket": ticket_meta,
            "iteration": 0,
            "max_iterations": max_iters,
            "effort": effort,
            "timeout": timeout,
            "status": "initialized",
            "last_gate": "PENDING",
            "last_review": "PENDING",
            "last_review_notes": "",
            "consecutive_reds": 0,
            "agents_spawned": 0,
            "tool_calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "tasks": {"pending": [goal], "done": []},
            "questions_for_founder": [],
            "founder_answers": [],
            "history": [],
            "created_at": now_iso(),
            "updated_at": now_iso(),
        }
        save_json(state_path, state)

    (omega_dir / ".gitignore").write_text(
        "logs/\nrunner.pid\nSTOP\nevents.jsonl\n.dry-run-heartbeat\n",
        encoding="utf-8",
    )

    reg = load_registry()
    reg["projects"][project_name] = {
        "name": project_name,
        "path": str(repo),
        "branch": branch,
        "squad": squad,
        "registered_at": now_iso(),
    }
    save_registry(reg)
    return {"name": project_name, "path": str(repo), "branch": branch, "gate": gate_cmd}


def start_project(
    target: str,
    dry_run: bool = False,
    max_iters: int | None = None,
    effort: str | None = None,
    timeout: str | None = None,
    model: str | None = None,
    sleep: int | None = None,
    review: bool | None = None,
    max_hours: float | None = None,
    max_tokens: int | None = None,
) -> dict[str, Any]:
    name, repo = resolve_project(target)
    omega_dir = repo / "omega"
    loop_path = omega_dir / "loop.sh"
    if not loop_path.exists():
        raise SystemExit(f"Not initialized: run 'omega init {repo}' first.")

    pid_file = omega_dir / "runner.pid"
    if pid_file.exists():
        try:
            old_pid = int(pid_file.read_text().strip())
            if pid_alive(old_pid):
                return {"name": name, "pid": old_pid, "already_running": True}
        except ValueError:
            pass

    stop_file = omega_dir / "STOP"
    if stop_file.exists():
        stop_file.unlink()

    state_path = omega_dir / "state.json"
    state = load_json(state_path, {})
    if max_iters:
        state["max_iterations"] = max_iters
        save_json(state_path, state)

    cfg = load_config()
    env = os.environ.copy()
    env["OMEGA_DRY_RUN"] = "1" if dry_run else "0"
    env["OMEGA_EFFORT"] = effort or state.get("effort", cfg["models"]["orchestrator_effort"])
    env["OMEGA_TIMEOUT"] = timeout or state.get("timeout", "45m")
    rev = cfg["models"]["reviewer_enabled"] if review is None else review
    env["OMEGA_REVIEW"] = "1" if rev else "0"
    if model:
        env["OMEGA_MODEL"] = model
    if sleep is not None:
        env["OMEGA_SLEEP_BETWEEN"] = str(sleep)
    if max_hours is not None:
        env["OMEGA_MAX_HOURS"] = str(max_hours)
    if max_tokens is not None:
        env["OMEGA_MAX_TOKENS"] = str(max_tokens)

    runner_log = omega_dir / "logs" / "runner.log"
    runner_log.parent.mkdir(parents=True, exist_ok=True)
    log_f = open(runner_log, "a", encoding="utf-8")

    proc = subprocess.Popen(
        ["bash", str(loop_path)],
        cwd=str(repo),
        env=env,
        stdout=log_f,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    return {"name": name, "pid": proc.pid, "dry_run": dry_run, "log": str(runner_log)}


def stop_one(name: str, repo: Path, force: bool = False) -> dict[str, Any]:
    omega_dir = repo / "omega"
    omega_dir.mkdir(parents=True, exist_ok=True)
    (omega_dir / "STOP").write_text(f"Stopped at {now_iso()}\n", encoding="utf-8")
    pid_file = omega_dir / "runner.pid"
    killed = False
    if force and pid_file.exists():
        try:
            pid = int(pid_file.read_text().strip())
            if pid_alive(pid):
                os.killpg(os.getpgid(pid), signal.SIGTERM)
                killed = True
        except Exception:
            pass
    return {"name": name, "stopped": True, "killed": killed}


def answer_question(target: str, question_index: int, answer: str) -> dict[str, Any]:
    name, repo = resolve_project(target)
    state_path = repo / "omega" / "state.json"
    state = load_json(state_path, {})
    qs = list(state.get("questions_for_founder", []))
    answers = list(state.get("founder_answers", []))
    if 0 <= question_index < len(qs):
        q_text = qs.pop(question_index)
    else:
        q_text = "General guidance"
    answers.append({"question": q_text, "answer": answer.strip(), "ts": now_iso()})
    state["questions_for_founder"] = qs
    state["founder_answers"] = answers[-30:]
    state["updated_at"] = now_iso()
    save_json(state_path, state)
    return {"name": name, "answered": q_text, "remaining": len(qs)}


def add_pending_task(target: str, task_text: str) -> dict[str, Any]:
    name, repo = resolve_project(target)
    state_path = repo / "omega" / "state.json"
    state = load_json(state_path, {})
    tasks = state.get("tasks") if isinstance(state.get("tasks"), dict) else {"pending": [], "done": []}
    pending = list(tasks.get("pending", []))
    cleaned = task_text.strip()
    if cleaned:
        pending.append(cleaned)
    tasks["pending"] = pending
    state["tasks"] = tasks
    state["updated_at"] = now_iso()
    save_json(state_path, state)
    return {"name": name, "pending": pending}


def remove_pending_task(target: str, index: int) -> dict[str, Any]:
    name, repo = resolve_project(target)
    state_path = repo / "omega" / "state.json"
    state = load_json(state_path, {})
    tasks = state.get("tasks") if isinstance(state.get("tasks"), dict) else {"pending": [], "done": []}
    pending = list(tasks.get("pending", []))
    if 0 <= index < len(pending):
        pending.pop(index)
    tasks["pending"] = pending
    state["tasks"] = tasks
    state["updated_at"] = now_iso()
    save_json(state_path, state)
    return {"name": name, "pending": pending}


def archive_project(target: str) -> dict[str, Any]:
    reg = load_registry()
    name, repo = resolve_project(target)
    stop_one(name, repo, force=False)
    reg["projects"].pop(name, None)
    for sq in reg.get("squads", {}).values():
        if isinstance(sq.get("members"), list) and name in sq["members"]:
            sq["members"] = [m for m in sq["members"] if m != name]
    save_registry(reg)
    return {"archived": name}


def inspect_project(target: str) -> dict[str, Any]:
    name, repo = resolve_project(target)
    omega_dir = repo / "omega"
    state = load_json(omega_dir / "state.json", {})
    diff_res = git_run(repo, ["diff", "HEAD~1..HEAD", "--stat", "-p"])
    diff_text = diff_res.stdout if diff_res.returncode == 0 else git_run(repo, ["show", "--stat", "HEAD"]).stdout
    if len(diff_text) > 20000:
        diff_text = diff_text[:20000] + "\n... (truncated)"

    logs_dir = omega_dir / "logs"
    runner_log = ""
    if (logs_dir / "runner.log").exists():
        runner_log = "\n".join((logs_dir / "runner.log").read_text(encoding="utf-8", errors="ignore").splitlines()[-80:])

    latest_gate_log = ""
    gate_logs = sorted(logs_dir.glob("iter-*-gate.log")) if logs_dir.exists() else []
    if gate_logs:
        latest_gate_log = gate_logs[-1].read_text(encoding="utf-8", errors="ignore")[-6000:]

    has_screenshot = (logs_dir / "latest-look.png").exists()
    return {
        "name": name,
        "branch": state.get("branch", ""),
        "diff": diff_text,
        "runner_log": runner_log,
        "latest_gate_log": latest_gate_log,
        "last_review": state.get("last_review", "PENDING"),
        "last_review_notes": state.get("last_review_notes", ""),
        "has_screenshot": has_screenshot,
    }


def collect_project_snapshot(name: str, repo: Path) -> dict[str, Any]:
    omega_dir = repo / "omega"
    state = load_json(omega_dir / "state.json", {})
    pid_file = omega_dir / "runner.pid"
    pid = None
    running = False
    if pid_file.exists():
        try:
            pid = int(pid_file.read_text().strip())
            running = pid_alive(pid)
        except ValueError:
            pass

    stop_armed = (omega_dir / "STOP").exists()
    commits: list[dict[str, str]] = []
    if (repo / ".git").exists():
        res = git_run(repo, ["log", "-n", "12", "--pretty=format:%h|%s|%cr"])
        if res.returncode == 0 and res.stdout.strip():
            for line in res.stdout.strip().splitlines():
                parts = line.split("|", 2)
                if len(parts) == 3:
                    commits.append({"hash": parts[0], "subject": parts[1], "when": parts[2]})

    events: list[dict[str, Any]] = []
    events_path = omega_dir / "events.jsonl"
    if events_path.exists():
        for line in events_path.read_text(encoding="utf-8", errors="ignore").splitlines()[-25:]:
            try:
                events.append(json.loads(line))
            except Exception:
                pass

    return {
        "name": name,
        "path": str(repo),
        "branch": state.get("branch", "unknown"),
        "squad": state.get("squad"),
        "ticket": state.get("ticket"),
        "goal": state.get("goal", ""),
        "status": "running" if running else state.get("status", "stopped"),
        "running": running,
        "pid": pid if running else None,
        "stop_armed": stop_armed,
        "iteration": state.get("iteration", 0),
        "max_iterations": state.get("max_iterations", 24),
        "last_gate": state.get("last_gate", "PENDING"),
        "last_review": state.get("last_review", "PENDING"),
        "last_review_notes": state.get("last_review_notes", ""),
        "consecutive_reds": state.get("consecutive_reds", 0),
        "agents_spawned": state.get("agents_spawned", 0),
        "tool_calls": state.get("tool_calls", 0),
        "input_tokens": state.get("input_tokens", 0),
        "output_tokens": state.get("output_tokens", 0),
        "tasks": state.get("tasks", {"pending": [], "done": []}),
        "questions_for_founder": state.get("questions_for_founder", []),
        "founder_answers": state.get("founder_answers", []),
        "has_screenshot": (omega_dir / "logs" / "latest-look.png").exists(),
        "history": state.get("history", []),
        "commits": commits,
        "events": events,
        "updated_at": state.get("updated_at"),
    }


def run_supervisor_check() -> dict[str, Any]:
    reg = load_registry()
    sup = load_json(SUPERVISOR_STATE_PATH, {"checks_run": 0, "alerts": []})
    checks_run = int(sup.get("checks_run", 0)) + 1
    alerts: list[str] = []
    snaps: list[dict[str, Any]] = []

    for name, info in reg["projects"].items():
        repo = Path(info["path"])
        if not repo.exists():
            continue
        snap = collect_project_snapshot(name, repo)
        snaps.append(snap)

        if snap["running"] and snap.get("updated_at"):
            try:
                updated = dt.datetime.fromisoformat(snap["updated_at"])
                age_min = (dt.datetime.now(updated.tzinfo) - updated).total_seconds() / 60.0
                if age_min > 50:
                    alerts.append(f"{name}: runner appears stalled ({int(age_min)}m since last update)")
            except Exception:
                pass

        if snap["consecutive_reds"] >= 3 and snap["running"]:
            stop_one(name, repo, force=False)
            alerts.append(f"{name}: auto-armed STOP after {snap['consecutive_reds']} consecutive RED gates")

    lines = [
        "# Omega Swarm Morning Summary",
        "",
        f"Updated: `{now_iso()}` | Supervisor checks: `{checks_run}`",
        "",
    ]
    if not snaps:
        lines.append("_No projects registered yet._")
    else:
        total_iters = sum(s["iteration"] for s in snaps)
        total_agents = sum(s["agents_spawned"] for s in snaps)
        total_tokens = sum(s["input_tokens"] + s["output_tokens"] for s in snaps)
        total_q = sum(len(s["questions_for_founder"]) for s in snaps)
        lines.append(
            f"**Totals**: {len(snaps)} project(s) · {total_iters} iteration(s) · "
            f"{total_agents} agent(s) spawned · {total_tokens:,} tokens · {total_q} question(s) for you"
        )
        lines.append("")
        for s in snaps:
            lines.append(
                f"## {s['name']} (`{s['branch']}`) — {s['status']} | Gate: **{s['last_gate']}** "
                f"| Review: **{s['last_review']}** | Iter `{s['iteration']}/{s['max_iterations']}`"
            )
            if s["commits"]:
                lines.append("Recent commits:")
                for c in s["commits"][:5]:
                    lines.append(f"- `{c['hash']}` {c['subject']} ({c['when']})")
            if s["questions_for_founder"]:
                lines.append("Questions for you:")
                for q in s["questions_for_founder"]:
                    lines.append(f"- {q}")
            lines.append("")

    if alerts:
        lines.append("## Supervisor Alerts")
        for a in alerts:
            lines.append(f"- {a}")
        lines.append("")
        send_alert("Supervisor Alert", "\n".join(alerts), level="alert")

    SUMMARY_PATH.write_text("\n".join(lines), encoding="utf-8")

    result = {
        "checks_run": checks_run,
        "last_check": now_iso(),
        "alerts": alerts,
        "project_count": len(snaps),
    }
    save_json(SUPERVISOR_STATE_PATH, result)
    return result
