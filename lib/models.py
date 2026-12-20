"""Zero-Quota Local & Tailnet Model Tiering via Omarchy Models."""

from __future__ import annotations

import json
import subprocess
import urllib.request
from typing import Any

from lib.core import load_config


def _run_json_cmd(cmd: list[str]) -> dict[str, Any]:
    try:
        res = subprocess.run(cmd, text=True, capture_output=True, timeout=6)
        if res.returncode == 0 and res.stdout.strip():
            return json.loads(res.stdout)
    except Exception:
        pass
    return {}


def get_models_status() -> dict[str, Any]:
    cfg = load_config().get("models", {})
    local = _run_json_cmd(["omarchy", "models", "status", "--json"])
    network = _run_json_cmd(["omarchy", "models", "network", "--json"])

    local_models = local.get("models", {}) if isinstance(local, dict) else {}
    net_models = network.get("models", {}) if isinstance(network, dict) else {}

    active_model = cfg.get("local_model") or local.get("last") or next(iter(local_models.keys()), None)
    endpoint = (cfg.get("local_endpoint") or "").strip()
    local_ready = bool(active_model and (endpoint or local_models))

    return {
        "worker_tier": cfg.get("worker_tier", "auto"),
        "orchestrator_effort": cfg.get("orchestrator_effort", "max"),
        "reviewer_enabled": cfg.get("reviewer_enabled", True),
        "ram_total_gib": local.get("ram_total_gib"),
        "tailnet_ready": bool(network.get("tailnet")),
        "local_models": list(local_models.keys()),
        "tailnet_models": list(net_models.keys()),
        "active_model": active_model,
        "local_endpoint": endpoint,
        "local_ready": local_ready,
    }


def call_local_model(prompt: str, max_tokens: int = 800) -> str | None:
    """Query an OpenAI-compatible local/Tailnet model endpoint if configured."""
    status = get_models_status()
    endpoint = status.get("local_endpoint")
    model = status.get("active_model")
    if not endpoint or not model:
        return None
    url = endpoint.rstrip("/")
    if not url.endswith("/v1/chat/completions"):
        url = f"{url}/v1/chat/completions"
    payload = json.dumps(
        {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "temperature": 0.2,
        }
    ).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data["choices"][0]["message"]["content"]
    except Exception:
        return None
