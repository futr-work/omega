#!/usr/bin/env python3
"""Omega Swarm live web dashboard & integrated 20-min supervisor for Omarchy (hd-vm)."""

from __future__ import annotations

import argparse
import hmac
import importlib.machinery
import importlib.util
import ipaddress
import json
import os
import socket
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse


def resolve_omega_cli_path() -> Path:
    env_path = os.environ.get("OMEGA_CLI_PATH")
    if env_path:
        return Path(env_path)
    sibling = Path(__file__).resolve().parent.parent / "bin" / "omega"
    if sibling.is_file():
        return sibling
    return Path.home() / ".local" / "share" / "omega-swarm" / "bin" / "omega"


OMEGA_CLI_PATH = resolve_omega_cli_path()
SUPERVISOR_INTERVAL_SEC = 20 * 60


def load_omega_module():
    loader = importlib.machinery.SourceFileLoader("omega_cli", str(OMEGA_CLI_PATH))
    spec = importlib.util.spec_from_loader("omega_cli", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


OMEGA = load_omega_module()
NEXT_SUPERVISOR_TS = time.time() + SUPERVISOR_INTERVAL_SEC


def supervisor_background_loop() -> None:
    global NEXT_SUPERVISOR_TS
    # Run an initial check on startup
    try:
        OMEGA.run_supervisor_check()
    except Exception:
        pass
    while True:
        NEXT_SUPERVISOR_TS = time.time() + SUPERVISOR_INTERVAL_SEC
        time.sleep(SUPERVISOR_INTERVAL_SEC)
        try:
            OMEGA.run_supervisor_check()
        except Exception:
            pass


HTML_PAGE = r"""<!doctype html>
<html lang="en" data-ground="slate">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Ω Omega Swarm — hd-vm</title>
<link rel="preconnect" href="https://fonts.googleapis.com" />
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
<link href="https://fonts.googleapis.com/css2?family=Geist+Mono:wght@400;500&family=Geist:wght@300;400;500;600&display=swap" rel="stylesheet" />
<style>
  @property --rim-a { syntax: '<percentage>'; inherits: false; initial-value: 18%; }
  @property --pool-a { syntax: '<percentage>'; inherits: false; initial-value: 9%; }
  @property --frost { syntax: '<length>'; inherits: false; initial-value: 18px; }
  @property --glint-a { syntax: '<percentage>'; inherits: false; initial-value: 0%; }

  :root {
    --r-deck: 28px;
    --r-bay: 20px;
    --r-well: 14px;
    --r-ctrl: 12px;
    --r-pill: 999px;
    --mono: 'Geist Mono', ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    --sans: 'Geist', Inter, system-ui, -apple-system, sans-serif;
    --ease-spring: linear(
      0, 0.022, 0.078, 0.156, 0.246, 0.34, 0.432, 0.519, 0.599, 0.671,
      0.734, 0.789, 0.836, 0.875, 0.907, 0.933, 0.954, 0.97, 0.982, 0.991,
      0.997, 1.001, 1.004, 1.005, 1.005, 1.005, 1.004, 1.003, 1.002, 1.001, 1
    );
    --ease-snappy: cubic-bezier(0.22, 1, 0.36, 1);
  }

  /* Ground 1: Slate (WCAG AA/AAA verified over worst-case shader L <= 0.022) */
  :root, :root[data-ground='slate'] {
    color-scheme: dark;
    --bg: #111318;
    --panel: rgba(18, 22, 30, 0.64);
    --panel-2: rgba(10, 12, 18, 0.56);
    --panel-hover: rgba(255, 255, 255, 0.075);
    --border: rgba(220, 232, 252, 0.055);
    --border-strong: rgba(230, 240, 255, 0.14);
    --text: #f4f7fc;
    --text-secondary: #b9c4d6;
    --muted: #96a3b8;
    --green: #4ae3a8;
    --red: #fda4af;
    --amber: #fcd34d;
    --cyan: #67d4ff;
    --accent: #c4b5fd;
    --rim-color: #ffffff;
    --rim-cool: rgba(125, 211, 252, 0.22);
    --rim-warm: rgba(196, 181, 253, 0.12);
    --well-top-rim: rgba(255, 255, 255, 0.065);
    --shadow-deck: 0 32px 72px -26px rgba(0, 0, 0, 0.86), 0 12px 28px -18px rgba(0, 0, 0, 0.62), 0 1px 0 0 rgba(255, 255, 255, 0.11) inset;
  }

  /* Ground 2: Obsidian (WCAG AA/AAA verified over worst-case shader L <= 0.012) */
  :root[data-ground='obsidian'] {
    color-scheme: dark;
    --bg: #030406;
    --panel: rgba(11, 14, 20, 0.68);
    --panel-2: rgba(6, 8, 12, 0.66);
    --panel-hover: rgba(255, 255, 255, 0.07);
    --border: rgba(255, 255, 255, 0.05);
    --border-strong: rgba(255, 255, 255, 0.13);
    --text: #f8faff;
    --text-secondary: #b8c3d6;
    --muted: #919eb3;
    --green: #45df9f;
    --red: #fb92a2;
    --amber: #fbbf24;
    --cyan: #5cd0ff;
    --accent: #c0b0fc;
    --rim-color: #ffffff;
    --rim-cool: rgba(56, 189, 248, 0.24);
    --rim-warm: rgba(167, 139, 250, 0.14);
    --well-top-rim: rgba(255, 255, 255, 0.075);
    --shadow-deck: 0 36px 84px -24px rgba(0, 0, 0, 0.96), 0 14px 32px -16px rgba(0, 0, 0, 0.84), 0 1px 0 0 rgba(255, 255, 255, 0.12) inset;
  }

  /* Ground 3: Porcelain (WCAG AA/AAA verified over worst-case shader L >= 0.72) */
  :root[data-ground='porcelain'] {
    color-scheme: light;
    --bg: #e7ebf2;
    --panel: rgba(248, 250, 253, 0.78);
    --panel-2: rgba(238, 242, 249, 0.82);
    --panel-hover: rgba(255, 255, 255, 0.96);
    --border: rgba(15, 23, 42, 0.055);
    --border-strong: rgba(15, 23, 42, 0.14);
    --text: #0d1117;
    --text-secondary: #334155;
    --muted: #475569;
    --green: #046448;
    --red: #b81038;
    --amber: #92400e;
    --cyan: #036094;
    --accent: #6d28d9;
    --rim-color: #ffffff;
    --rim-cool: rgba(3, 105, 161, 0.16);
    --rim-warm: rgba(109, 40, 217, 0.1);
    --well-top-rim: rgba(255, 255, 255, 0.78);
    --shadow-deck: 0 24px 56px -24px rgba(15, 23, 42, 0.2), 0 6px 18px -10px rgba(15, 23, 42, 0.1), 0 1px 0 0 rgba(255, 255, 255, 0.85) inset;
  }

  * { box-sizing: border-box; }
  body {
    margin: 0;
    background: var(--bg);
    color: var(--text);
    font-family: var(--sans);
    font-size: 13.5px;
    line-height: 1.5;
    min-height: 100vh;
    padding: 20px 24px 64px;
    -webkit-font-smoothing: antialiased;
    transition: background 420ms var(--ease-snappy), color 420ms var(--ease-snappy);
  }
  #omega-refraction {
    position: fixed; inset: 0; width: 100vw; height: 100vh;
    z-index: 0; pointer-events: none;
  }
  .wrap { position: relative; z-index: 1; max-width: 1280px; margin: 0 auto; }

  /* Borderless Optical Glass Deck */
  .glass-deck {
    --mx: 50%; --my: 0%;
    position: relative;
    border-radius: var(--r-deck);
    background:
      radial-gradient(460px 260px at var(--mx) var(--my), color-mix(in srgb, var(--rim-color) var(--glint-a), transparent), transparent 68%),
      radial-gradient(110% 72% at 50% -10%, color-mix(in srgb, var(--rim-color) var(--pool-a), transparent), transparent 58%),
      linear-gradient(165deg, color-mix(in srgb, var(--rim-color) 4.5%, transparent) 0%, transparent 42%, color-mix(in srgb, var(--cyan) 2.5%, transparent) 100%),
      var(--panel);
    backdrop-filter: blur(var(--frost)) saturate(175%) contrast(104%);
    -webkit-backdrop-filter: blur(var(--frost)) saturate(175%) contrast(104%);
    border: 1px solid transparent;
    box-shadow: var(--shadow-deck), 0 1px 0 0 color-mix(in srgb, var(--rim-color) var(--rim-a), transparent) inset;
    transition: --rim-a 260ms var(--ease-snappy), --pool-a 260ms var(--ease-snappy), --glint-a 260ms var(--ease-snappy), transform 540ms var(--ease-spring);
  }
  .glass-deck::before {
    content: ''; position: absolute; inset: 0; border-radius: inherit; padding: 1px; pointer-events: none;
    background:
      radial-gradient(280px 150px at var(--mx) var(--my), color-mix(in srgb, var(--rim-color) 32%, transparent), transparent 72%),
      linear-gradient(142deg, color-mix(in srgb, var(--rim-color) var(--rim-a), transparent) 0%, var(--rim-cool) 16%, transparent 38%, transparent 76%, var(--rim-warm) 92%, transparent 100%);
    -webkit-mask: linear-gradient(#000 0 0) content-box, linear-gradient(#000 0 0);
    -webkit-mask-composite: xor;
    mask: linear-gradient(#000 0 0) content-box, linear-gradient(#000 0 0);
    mask-composite: exclude;
    opacity: 0.78;
    transition: opacity 260ms var(--ease-snappy);
  }
  .glass-deck:hover { --rim-a: 30%; --pool-a: 14%; --glint-a: 8%; }
  .glass-deck:hover::before { opacity: 0.95; }

  header {
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: 16px; padding: 14px 20px; border-radius: var(--r-pill); margin-bottom: 20px;
  }
  .brand { display: flex; align-items: center; gap: 12px; }
  .logo {
    width: 34px; height: 34px; border-radius: 11px;
    background: radial-gradient(circle at 30% 25%, color-mix(in srgb, var(--green) 24%, transparent), var(--panel-2));
    border: 1px solid var(--border-strong);
    display: grid; place-items: center;
    font-family: var(--mono); font-size: 18px; font-weight: 500; color: var(--green);
  }
  h1 { margin: 0; font-size: 15px; font-weight: 500; letter-spacing: -0.015em; }
  .sub { color: var(--muted); font-size: 11px; font-family: var(--mono); margin-top: 1px; }
  .header-right { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  .ior-pill {
    appearance: none; display: inline-flex; align-items: center; gap: 6px;
    padding: 5px 11px; border-radius: var(--r-pill);
    border: 1px solid var(--border); background: var(--panel-2);
    color: var(--text-secondary); font-family: var(--mono); font-size: 11px; font-weight: 400;
    cursor: pointer; transition: border-color 160ms, color 160ms;
  }
  .ior-pill:hover { color: var(--text); border-color: var(--border-strong); background: var(--panel-hover); }
  .ior-pill strong { color: var(--green); font-weight: 500; }
  .ground-switcher {
    display: flex; align-items: center; gap: 6px; padding: 5px 8px;
    border-radius: var(--r-pill); background: var(--panel-2); border: 1px solid var(--border);
  }
  .ground-dot {
    width: 15px; height: 15px; border-radius: 50%; padding: 0;
    border: 1.5px solid var(--border-strong); cursor: pointer;
    transition: transform 160ms var(--ease-spring), box-shadow 160ms;
  }
  .ground-dot:hover { transform: scale(1.14); }
  .ground-dot.active { box-shadow: 0 0 0 2px var(--bg), 0 0 0 3.5px var(--cyan); }
  .ground-dot[data-set-ground='obsidian'] { background: #050608; }
  .ground-dot[data-set-ground='slate'] { background: #262a34; }
  .ground-dot[data-set-ground='porcelain'] { background: #f1f3f7; }

  .clock-box {
    display: flex; align-items: center; gap: 12px;
    background: var(--panel-2); border: 1px solid var(--border);
    box-shadow: 0 1px 0 0 var(--well-top-rim) inset;
    border-radius: var(--r-pill); padding: 6px 14px;
  }
  .clock { font-family: var(--mono); font-size: 13.5px; font-weight: 500; color: var(--text); font-variant-numeric: tabular-nums; }
  .sup-meta { font-family: var(--mono); font-size: 10.5px; color: var(--muted); text-align: right; }

  .live-ticker {
    display: flex; flex-direction: column; gap: 10px;
    border-radius: var(--r-deck); padding: 16px 20px; margin-bottom: 18px;
  }
  .live-ticker.idle { opacity: 0.92; }
  .ticker-head {
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
    font-family: var(--mono); font-size: 11.5px; color: var(--text-secondary);
  }
  .pulse-dot {
    display: inline-block; width: 7px; height: 7px; border-radius: 50%;
    background: var(--green); box-shadow: 0 0 10px var(--green);
    animation: omegaPulse 2s ease-in-out infinite;
    margin-right: 7px; vertical-align: middle;
  }
  @keyframes omegaPulse {
    0%, 100% { opacity: 1; transform: scale(1); }
    50% { opacity: 0.4; transform: scale(0.8); }
  }
  .ticker-items { display: flex; flex-direction: column; gap: 6px; }
  .ticker-row {
    display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
    font-family: var(--mono); font-size: 12px;
    background: var(--panel-2); border: 1px solid var(--border);
    box-shadow: 0 1px 0 0 var(--well-top-rim) inset;
    border-radius: var(--r-well); padding: 9px 12px;
  }
  .ticker-proj { color: var(--green); font-weight: 500; }
  .ticker-phase { color: var(--cyan); font-weight: 500; }
  .ticker-task { color: var(--text); flex: 1; min-width: 200px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .ticker-age { color: var(--muted); font-size: 11px; flex-shrink: 0; }
  .live-box {
    background: var(--panel-2); border: 1px solid var(--border);
    box-shadow: 0 1px 0 0 var(--well-top-rim) inset;
    border-radius: var(--r-well); padding: 11px 13px;
    font-family: var(--mono); font-size: 11.5px;
  }
  .live-events {
    margin: 6px 0 0 0; padding: 0; list-style: none;
    display: flex; flex-direction: column; gap: 3px; color: var(--text-secondary);
  }
  .live-events li { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

  .stats {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
    gap: 12px; padding: 16px; border-radius: var(--r-deck); margin-bottom: 18px;
  }
  .stat {
    background: var(--panel-2); border: 1px solid var(--border);
    box-shadow: 0 1px 0 0 var(--well-top-rim) inset, 0 10px 24px -16px rgba(0,0,0,0.45);
    border-radius: var(--r-bay); padding: 16px;
    transition: background 160ms, transform 180ms var(--ease-spring);
  }
  .stat:hover { background: var(--panel-hover); transform: translateY(-1px); }
  .stat-label { font-family: var(--mono); font-size: 11px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.06em; }
  .stat-val { font-family: var(--sans); font-size: 28px; font-weight: 300; letter-spacing: -0.03em; font-variant-numeric: tabular-nums; margin-top: 6px; line-height: 1.1; }
  .stat-val.green { color: var(--green); }
  .stat-val.cyan { color: var(--cyan); }
  .stat-val.amber { color: var(--amber); }
  .stat-val.accent { color: var(--accent); }
  .stat-sub { font-family: var(--mono); font-size: 11px; color: var(--muted); margin-top: 5px; }
  .tokens-bar {
    display: flex; flex-wrap: wrap; gap: 10px; align-items: center;
    font-family: var(--mono); font-size: 11px; color: var(--muted);
    background: var(--panel-2); border: 1px solid var(--border);
    border-radius: var(--r-well); padding: 8px 12px;
  }
  .tokens-bar b { color: var(--text); font-weight: 500; }

  .toolbar {
    display: flex; flex-wrap: wrap; gap: 10px; justify-content: space-between; align-items: center;
    margin-bottom: 18px;
  }
  .rails { display: flex; flex-wrap: wrap; gap: 7px; }
  .rail {
    font-family: var(--mono); font-size: 11px; color: var(--text-secondary);
    background: var(--panel-2); border: 1px solid var(--border);
    padding: 5px 11px; border-radius: var(--r-pill);
  }
  .rail b { color: var(--red); font-weight: 500; margin-right: 4px; }

  button {
    font-family: var(--sans); font-size: 12.5px; font-weight: 500;
    border-radius: var(--r-pill); border: 1px solid var(--border-strong);
    background: var(--panel-2); color: var(--text);
    padding: 7px 14px; cursor: pointer;
    transition: background 160ms, border-color 160ms, transform 160ms var(--ease-spring);
  }
  button:hover { border-color: var(--cyan); background: var(--panel-hover); transform: translateY(-1px); }
  button:active { transform: scale(0.98); }
  button.btn-stop {
    border-color: color-mix(in srgb, var(--red) 40%, transparent);
    color: var(--red);
    background: color-mix(in srgb, var(--red) 10%, var(--panel-2));
  }
  button.btn-stop:hover { background: color-mix(in srgb, var(--red) 18%, var(--panel-2)); border-color: var(--red); }
  button.btn-start {
    border-color: color-mix(in srgb, var(--green) 40%, transparent);
    color: var(--green);
    background: color-mix(in srgb, var(--green) 10%, var(--panel-2));
  }
  button.btn-start:hover { background: color-mix(in srgb, var(--green) 18%, var(--panel-2)); border-color: var(--green); }

  .section-head {
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    margin: 22px 0 12px 0;
  }
  .section-head h2 {
    margin: 0; font-family: var(--mono); font-size: 11.5px; letter-spacing: 0.08em;
    text-transform: uppercase; color: var(--muted); font-weight: 500;
  }
  .hero-stack { display: flex; flex-direction: column; gap: 16px; margin-bottom: 24px; }
  .hero-card {
    border-radius: var(--r-deck); padding: 22px 24px;
    display: flex; flex-direction: column; gap: 16px;
  }
  .hero-card.is-red {
    box-shadow: var(--shadow-deck), 0 0 36px -12px color-mix(in srgb, var(--red) 35%, transparent);
  }
  .progress-wrap { display: flex; flex-direction: column; gap: 6px; }
  .progress-bar { height: 6px; border-radius: var(--r-pill); background: var(--border-strong); overflow: hidden; }
  .progress-fill {
    height: 100%; background: linear-gradient(90deg, var(--cyan), var(--green));
    border-radius: var(--r-pill); transition: width 480ms var(--ease-spring);
  }
  .hero-cols { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 14px; }
  .task-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 6px; font-size: 12.5px; }
  .task-item {
    display: flex; align-items: flex-start; gap: 8px;
    background: var(--panel-2); border: 1px solid var(--border);
    box-shadow: 0 1px 0 0 var(--well-top-rim) inset;
    border-radius: var(--r-well); padding: 9px 12px; line-height: 1.4;
  }
  .task-item.active {
    border-color: color-mix(in srgb, var(--green) 42%, transparent);
    background: color-mix(in srgb, var(--green) 8%, var(--panel-2));
    color: var(--text);
  }
  .task-item.done { color: var(--muted); }
  .task-icon { font-family: var(--mono); font-weight: 500; flex-shrink: 0; margin-top: 1px; }
  .task-item.done .task-icon { color: var(--green); }
  .task-item.active .task-icon { color: var(--cyan); }
  .task-item.pending .task-icon { color: var(--muted); }
  details.adv-drawer {
    background: var(--panel-2); border: 1px solid var(--border);
    border-radius: var(--r-bay); padding: 10px 14px;
  }
  details.adv-drawer > summary {
    cursor: pointer; font-family: var(--mono); font-size: 11px; color: var(--muted);
    list-style: none; display: flex; align-items: center; justify-content: space-between;
  }
  details.adv-drawer > summary::-webkit-details-marker { display: none; }
  .adv-body { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 10px; margin-top: 12px; }
  .archive-list { display: flex; flex-direction: column; gap: 8px; }
  details.archive-row {
    background: var(--panel); border: 1px solid var(--border); border-radius: var(--r-bay);
    overflow: hidden; backdrop-filter: blur(12px); -webkit-backdrop-filter: blur(12px);
  }
  details.archive-row > summary {
    cursor: pointer; list-style: none; padding: 12px 16px;
    display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
    font-size: 13px;
  }
  details.archive-row > summary::-webkit-details-marker { display: none; }
  details.archive-row > summary:hover { background: var(--panel-hover); }
  .archive-meta { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; font-family: var(--mono); font-size: 11px; color: var(--muted); }
  .archive-body { padding: 0 16px 16px 16px; border-top: 1px solid var(--border); }

  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(380px, 1fr)); gap: 16px; }
  .card {
    background: var(--panel-2); border: 1px solid var(--border);
    box-shadow: 0 1px 0 0 var(--well-top-rim) inset, 0 16px 36px -22px rgba(0, 0, 0, 0.55);
    border-radius: var(--r-bay); padding: 18px 20px;
    display: flex; flex-direction: column; gap: 14px;
  }
  .card.is-running { box-shadow: 0 1px 0 0 color-mix(in srgb, var(--green) 35%, transparent) inset, 0 0 28px -10px color-mix(in srgb, var(--green) 30%, transparent); }
  .card-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; }
  .proj-name { font-size: 16px; font-weight: 500; letter-spacing: -0.015em; display: flex; align-items: center; gap: 8px; }
  .branch {
    font-family: var(--mono); font-size: 11px; color: var(--cyan);
    background: color-mix(in srgb, var(--cyan) 10%, transparent);
    border: 1px solid color-mix(in srgb, var(--cyan) 32%, transparent);
    padding: 2px 9px; border-radius: var(--r-pill);
  }
  .pill {
    font-family: var(--mono); font-size: 10.5px; font-weight: 500; letter-spacing: 0.04em;
    padding: 3px 10px; border-radius: var(--r-pill); text-transform: uppercase;
  }
  .pill.running { color: var(--amber); background: color-mix(in srgb, var(--amber) 12%, transparent); border: 1px solid color-mix(in srgb, var(--amber) 36%, transparent); }
  .pill.GREEN, .pill.APPROVED, .pill.AUTO_ANSWER { color: var(--green); background: color-mix(in srgb, var(--green) 12%, transparent); border: 1px solid color-mix(in srgb, var(--green) 36%, transparent); }
  .pill.RED, .pill.halted_red_gate, .pill.REJECTED { color: var(--red); background: color-mix(in srgb, var(--red) 12%, transparent); border: 1px solid color-mix(in srgb, var(--red) 36%, transparent); }
  .pill.ESCALATE { color: var(--amber); background: color-mix(in srgb, var(--amber) 12%, transparent); border: 1px solid color-mix(in srgb, var(--amber) 36%, transparent); }
  .pill.PENDING, .pill.stopped, .pill.initialized, .pill.completed {
    color: var(--muted); background: var(--panel-2); border: 1px solid var(--border);
  }
  .goal { font-size: 13px; color: var(--text-secondary); line-height: 1.45; }

  .timeline { display: flex; gap: 4px; flex-wrap: wrap; align-items: center; }
  .dot { width: 10px; height: 20px; border-radius: 3px; background: var(--border-strong); }
  .dot.GREEN { background: var(--green); }
  .dot.RED { background: var(--red); }

  .section-title { font-family: var(--mono); font-size: 11px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.06em; margin-bottom: 6px; }
  .commits {
    font-family: var(--mono); font-size: 11.5px;
    background: var(--panel-2); border: 1px solid var(--border);
    border-radius: var(--r-well); padding: 10px 12px;
    max-height: 150px; overflow-y: auto;
  }
  .commit-row { display: flex; gap: 8px; padding: 4px 0; border-bottom: 1px solid var(--border); }
  .commit-row:last-child { border-bottom: none; }
  .commit-hash { color: var(--amber); flex-shrink: 0; }
  .commit-msg { color: var(--text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; flex: 1; }
  .commit-when { color: var(--muted); flex-shrink: 0; font-size: 11px; }

  .questions {
    background: color-mix(in srgb, var(--accent) 8%, var(--panel-2));
    border: 1px solid color-mix(in srgb, var(--accent) 26%, transparent);
    border-radius: var(--r-well); padding: 11px 13px; font-size: 12.5px; color: var(--text);
  }
  .questions ul { margin: 4px 0 0 18px; padding: 0; }
  .sub-panel {
    background: var(--panel-2); border: 1px solid var(--border);
    box-shadow: 0 1px 0 0 var(--well-top-rim) inset;
    border-radius: var(--r-well); padding: 11px 13px; font-size: 12.5px;
  }
  .dream-pre {
    margin: 0; font-family: var(--mono); font-size: 11.5px; line-height: 1.5;
    color: var(--text-secondary); white-space: pre-wrap; max-height: 160px; overflow-y: auto;
  }
  .tier-pill { font-family: var(--mono); font-size: 11px; font-weight: 500; padding: 2px 9px; border-radius: var(--r-pill); }
  .tier-L0 { color: var(--muted); background: var(--panel-2); border: 1px solid var(--border); }
  .tier-L1 { color: var(--cyan); background: color-mix(in srgb, var(--cyan) 12%, transparent); border: 1px solid color-mix(in srgb, var(--cyan) 36%, transparent); }
  .tier-L2 { color: var(--accent); background: color-mix(in srgb, var(--accent) 12%, transparent); border: 1px solid color-mix(in srgb, var(--accent) 36%, transparent); }
  .tier-L3 { color: var(--green); background: color-mix(in srgb, var(--green) 12%, transparent); border: 1px solid color-mix(in srgb, var(--green) 36%, transparent); }
  .gov-badge {
    font-family: var(--mono); font-size: 10px; font-weight: 500;
    color: var(--amber); background: color-mix(in srgb, var(--amber) 12%, transparent);
    border: 1px solid color-mix(in srgb, var(--amber) 36%, transparent);
    padding: 2px 8px; border-radius: var(--r-pill);
  }
  .btn-xs { padding: 4px 9px; font-size: 10.5px; border-radius: var(--r-pill); }
  .btn-xs.active { border-color: var(--cyan); color: var(--cyan); background: color-mix(in srgb, var(--cyan) 14%, transparent); }
  .row-between { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }
  .triage-item { border-top: 1px solid var(--border); padding-top: 8px; margin-top: 8px; }
  .triage-item:first-child { border-top: none; padding-top: 0; margin-top: 0; }
  .triage-input { display: flex; gap: 6px; margin-top: 6px; }
  .triage-input input {
    flex: 1; background: var(--panel-2); border: 1px solid var(--border-strong); border-radius: var(--r-ctrl);
    color: var(--text); font-family: var(--mono); font-size: 11.5px; padding: 6px 10px;
  }
  .review-findings { margin: 6px 0 0 16px; padding: 0; font-family: var(--mono); font-size: 11.5px; color: var(--red); }
  .card-actions { display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-top: auto; }
  .empty {
    text-align: center; padding: 48px 20px; background: var(--panel);
    border: 1px solid var(--border); border-radius: var(--r-deck); color: var(--muted);
  }
  code { font-family: var(--mono); color: var(--cyan); }
</style>
</head>
<body>
<canvas id="omega-refraction" aria-hidden="true"></canvas>
<div class="wrap">
  <header class="glass-deck">
    <div class="brand">
      <div class="logo">Ω</div>
      <div>
        <h1>OMEGA SWARM — hd-vm</h1>
        <div class="sub">Omarchy + Antigravity (agy) Autonomous Nightly Factory</div>
      </div>
    </div>
    <div class="header-right">
      <button class="ior-pill" id="btnIor" title="Cycle physical glass Index of Refraction (Snell's Law GLSL)">
        <span id="iorLabel">IOR 1.52 Crown</span>
        <span>·</span>
        <strong>WCAG AA</strong>
      </button>
      <div class="ground-switcher" role="group" aria-label="Surface ground">
        <button class="ground-dot" data-set-ground="obsidian" title="Obsidian ground" aria-label="Obsidian ground"></button>
        <button class="ground-dot active" data-set-ground="slate" title="Slate ground" aria-label="Slate ground"></button>
        <button class="ground-dot" data-set-ground="porcelain" title="Porcelain ground" aria-label="Porcelain ground"></button>
      </div>
      <div class="clock-box">
        <div>
          <div class="clock" id="clock">--:--:--</div>
          <div class="sup-meta" id="supMeta">Supervisor checks: 0</div>
        </div>
      </div>
    </div>
  </header>

  <div id="liveTicker"></div>

  <div class="stats glass-deck">
    <div class="stat"><div class="stat-label">Projects</div><div class="stat-val" id="stProjects">0</div></div>
    <div class="stat"><div class="stat-label">Iterations</div><div class="stat-val cyan" id="stIters">0</div></div>
    <div class="stat"><div class="stat-label">Agents Spawned</div><div class="stat-val green" id="stAgents">0</div></div>
    <div class="stat">
      <div class="stat-label">Total Tokens</div>
      <div class="stat-val accent" id="stTokens">0</div>
      <div class="stat-sub" id="stTokensSub">in 0 · out 0 · cache 0</div>
    </div>
    <div class="stat"><div class="stat-label">Morning Questions</div><div class="stat-val amber" id="stQuestions">0</div></div>
  </div>

  <div class="toolbar">
    <div class="rails">
      <span class="rail"><b>NO</b> push</span>
      <span class="rail"><b>NO</b> reset --hard</span>
      <span class="rail"><b>NO</b> sudo</span>
      <span class="rail"><b>45M</b> timeout</span>
      <span class="rail"><b>STOP</b> kill-switch</span>
    </div>
    <div style="display:flex;gap:8px;">
      <button onclick="runSupervise()">Run Supervisor Check</button>
      <button class="btn-stop" onclick="stopAll()">STOP ALL</button>
    </div>
  </div>

  <div id="projectsContainer"></div>
</div>

<script>
let lastState = null;

function tickClock() {
  const now = new Date();
  document.getElementById('clock').textContent = now.toLocaleTimeString([], {hour:'2-digit', minute:'2-digit', second:'2-digit'});
  if (lastState && lastState.next_supervisor_sec != null) {
    const rem = Math.max(0, Math.floor(lastState.next_supervisor_sec - (Date.now()/1000 - lastState._fetchedAt)));
    const m = Math.floor(rem / 60), s = rem % 60;
    const checks = (lastState.supervisor && lastState.supervisor.checks_run) || 0;
    document.getElementById('supMeta').textContent =
      `Checks: ${checks} · Next: ${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}`;
  }
}
setInterval(tickClock, 1000);

async function fetchState() {
  try {
    const r = await fetch('/api/state');
    const data = await r.json();
    data._fetchedAt = Date.now() / 1000;
    lastState = data;
    render(data);
  } catch (e) {
    console.error(e);
  }
}

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

function fmtTok(n) {
  const v = Number(n || 0);
  if (v >= 1e6) return (v / 1e6).toFixed(2) + 'M';
  if (v >= 1e3) return (v / 1e3).toFixed(1) + 'k';
  return String(v);
}

const draftAnswers = {};
const draftDirectives = {};

function render(data) {
  const activeEl = document.activeElement;
  const activeId = (activeEl && activeEl.tagName === 'INPUT' && activeEl.id && (activeEl.id.startsWith('ans-') || activeEl.id.startsWith('dir-'))) ? activeEl.id : null;
  const selStart = activeId ? activeEl.selectionStart : null;
  const selEnd = activeId ? activeEl.selectionEnd : null;
  document.querySelectorAll('.triage-input input[id^="ans-"]').forEach(el => {
    if (el.dataset.dirty === '1' || el.id === activeId) {
      draftAnswers[el.id] = el.value;
    }
  });
  document.querySelectorAll('.triage-input input[id^="dir-"]').forEach(el => {
    if (el.dataset.dirty === '1' || el.id === activeId) {
      draftDirectives[el.id] = el.value;
    }
  });

  const projects = (data.projects || []).slice().sort((a, b) => {
    const rank = (p) => p.running ? 0 : (p.status === 'halted_red_gate' ? 1 : (p.status === 'initialized' ? 2 : 3));
    return rank(a) - rank(b);
  });

  // Render top live activity ticker so active work is always immediately visible
  const tickerEl = document.getElementById('liveTicker');
  const runningProjects = projects.filter(p => p.running);
  if (runningProjects.length) {
    tickerEl.innerHTML = `<div class="live-ticker">
      <div class="ticker-head">
        <div><span class="pulse-dot"></span><b style="color:var(--green);">LIVE ACTIVITY TICKER</b> · ${runningProjects.length} active swarm${runningProjects.length > 1 ? 's' : ''}</div>
        <span class="sub">Auto-refreshing every 2.5s</span>
      </div>
      <div class="ticker-items">${runningProjects.map(p => {
        const la = p.live_activity || {};
        const age = la.updated_ago_sec != null ? `${la.updated_ago_sec}s ago` : 'just now';
        const stepStr = la.step ? `Step ${la.step}` : `iter ${p.iteration || 1}/${p.max_iterations || 24}`;
        const phase = la.phase || 'Working...';
        const task = la.current_task || p.goal || '';
        return `<div class="ticker-row">
          <span class="ticker-proj">${esc(p.name)}</span>
          <span class="pill running">${esc(stepStr)}</span>
          <span class="ticker-phase">${esc(phase)}</span>
          <span class="ticker-task" title="${esc(task)}">${esc(task)}</span>
          <span class="ticker-age">updated ${esc(age)}</span>
        </div>`;
      }).join('')}</div>
    </div>`;
  } else {
    tickerEl.innerHTML = `<div class="live-ticker idle">
      <div class="ticker-head">
        <span style="color:var(--muted);">● IDLE · No active swarms running</span>
        <span class="sub">Click Start on any project card to launch</span>
      </div>
    </div>`;
  }
  document.getElementById('stProjects').textContent = projects.length;
  document.getElementById('stIters').textContent = projects.reduce((a, p) => a + (p.iteration || 0), 0);
  document.getElementById('stAgents').textContent = projects.reduce((a, p) => a + (p.agents_spawned || 0), 0);
  document.getElementById('stQuestions').textContent = projects.reduce((a, p) => a + (p.questions_for_founder || []).length, 0);
  const totTok = (data.totals && data.totals.tokens) || {
    input_tokens: projects.reduce((a, p) => a + ((p.tokens && p.tokens.input_tokens) || 0), 0),
    output_tokens: projects.reduce((a, p) => a + ((p.tokens && p.tokens.output_tokens) || 0), 0),
    thinking_tokens: projects.reduce((a, p) => a + ((p.tokens && p.tokens.thinking_tokens) || 0), 0),
    cache_read_tokens: projects.reduce((a, p) => a + ((p.tokens && p.tokens.cache_read_tokens) || 0), 0),
    total_tokens: projects.reduce((a, p) => a + ((p.tokens && p.tokens.total_tokens) || 0), 0),
  };
  document.getElementById('stTokens').textContent = fmtTok(totTok.total_tokens);
  document.getElementById('stTokensSub').textContent =
    `in ${fmtTok(totTok.input_tokens)} · out ${fmtTok(totTok.output_tokens)} · think ${fmtTok(totTok.thinking_tokens)} · cache ${fmtTok(totTok.cache_read_tokens)}`;

  const root = document.getElementById('projectsContainer');
  if (!projects.length) {
    root.innerHTML = `<div class="empty">No projects registered yet.<br/><br/>Run <code>omega init /path/to/repo</code> on <code>hd-vm</code> to add one.</div>`;
    return;
  }

  function shortTaskTitle(s) {
    const clean = String(s || '').trim();
    const cut = clean.indexOf(':');
    if (cut > 12 && cut < 110) return clean.slice(0, cut);
    return clean.length > 96 ? clean.slice(0, 96) + '…' : clean;
  }

  function buildAdvancedPanels(p) {
    const auto = p.autonomy || {tier: 'L0', calibration: {}, transition: {}};
    const tier = auto.tier || 'L0';
    const cal = auto.calibration || {};
    const trans = auto.transition || {};
    const tierBtns = ['L0', 'L1', 'L2', 'L3'].map(t =>
      `<button class="btn-xs ${t === tier ? 'active' : ''}" data-action="set-tier" data-project="${esc(p.name)}" data-tier="${t}">${t}</button>`
    ).join('');
    const autoHtml = `<div class="sub-panel">
      <div class="section-title">Autonomy (${esc(tier)})</div>
      <div class="row-between">
        <span class="sub">${esc(auto.description || '')}</span>
        <div style="display:flex;gap:4px;">${tierBtns}</div>
      </div>
      <div class="sub" style="margin-top:6px;">
        Clean streak: <b>${esc(cal.consecutive_clean_commits ?? 0)}</b> ·
        First-pass review: <b>${cal.review_first_pass_rate != null ? Math.round(cal.review_first_pass_rate * 100) + '%' : 'n/a'}</b>
      </div>
    </div>`;

    const nr = p.named_review;
    const nrHtml = `<div class="sub-panel">
      <div class="section-title">Reviewer Verdict</div>
      ${nr ? `<div class="row-between">
          <b>${esc(nr.reviewer || 'Reviewer')}</b>
          <span class="pill ${esc(nr.verdict || 'PENDING')}">${esc(nr.verdict || 'PENDING')}</span>
        </div>
        <div class="sub" style="margin-top:4px;color:var(--text);">${esc(nr.summary || '')}</div>`
        : `<span class="sub">No reviewer verdict yet.</span>`}
    </div>`;

    const pt = p.tokens || {};
    const tokHtml = `<div class="sub-panel">
      <div class="section-title">Token Telemetry</div>
      <div class="sub">Total: <b style="color:var(--text);">${fmtTok(pt.total_tokens || 0)}</b> · in ${fmtTok(pt.input_tokens || 0)} · out ${fmtTok(pt.output_tokens || 0)} · cache ${fmtTok(pt.cache_read_tokens || 0)}</div>
    </div>`;

    return `<div class="adv-body">${autoHtml}${nrHtml}${tokHtml}</div>`;
  }

  function buildRedGateHtml(p) {
    const d = p.red_gate_diag;
    if (!d && p.status !== 'halted_red_gate') return '';
    const diag = d || {};
    const summary = diag.summary || 'Halted after consecutive RED gates.';
    const hint = diag.hint || '';
    const gateLog = diag.gate_log_tail || '';
    const iterLog = diag.iter_log_tail || '';
    const dirId = `dir-${p.name.replace(/[^a-zA-Z0-9_-]/g, '_')}`;
    const draftVal = draftDirectives[dirId] !== undefined ? draftDirectives[dirId] : '';
    return `<div class="sub-panel" style="border-color:color-mix(in srgb, var(--red) 42%, transparent);background:color-mix(in srgb, var(--red) 7%, var(--panel-2));">
      <div class="row-between" style="margin-bottom:8px;">
        <div class="section-title" style="color:var(--red);margin:0;">Red Gate Diagnostics · Iter ${esc(diag.iteration ?? p.iteration ?? 0)} (${esc(diag.consecutive_reds ?? '?')} consecutive RED)</div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;">
          <button class="btn-xs" data-action="reset-red" data-project="${esc(p.name)}" data-resume="false">Clear Red Gate</button>
          <button class="btn-xs btn-start" data-action="reset-red" data-project="${esc(p.name)}" data-resume="true">Reset &amp; Resume (effort=high)</button>
        </div>
      </div>
      <div style="font-family:var(--mono);font-size:12px;color:var(--text);word-break:break-word;margin-bottom:6px;">${esc(summary)}</div>
      ${hint ? `<div class="sub" style="color:var(--amber);margin-bottom:8px;">Fix: ${esc(hint)}</div>` : ''}
      <div class="triage-input" style="margin-top:8px;margin-bottom:8px;">
        <input id="${dirId}" type="text" placeholder="Tell Omega what to do (e.g. 'fix it', 'skip failing test', 'change X')..." value="${esc(draftVal)}" ${draftVal ? 'data-dirty="1"' : ''} data-dir-project="${esc(p.name)}" />
        <button class="btn-xs btn-start" data-action="send-directive" data-project="${esc(p.name)}" data-input-id="${dirId}">Send &amp; Resume</button>
      </div>
      ${(gateLog || iterLog) ? `<details class="adv-drawer" style="margin-top:6px;">
        <summary><span>Inspect Gate &amp; Runner Logs (${esc(diag.log_file || 'latest')})</span><span>▸ Expand</span></summary>
        <div style="display:flex;flex-direction:column;gap:8px;margin-top:8px;">
          ${gateLog ? `<div><div class="section-title">Gate Log</div><pre class="dream-pre">${esc(gateLog)}</pre></div>` : ''}
          ${iterLog ? `<div><div class="section-title">Agent Log</div><pre class="dream-pre">${esc(iterLog)}</pre></div>` : ''}
        </div>
      </details>` : ''}
    </div>`;
  }

  function buildQuestionsHtml(p) {
    const triageItems = p.founder_triage || [];
    if (!triageItems.length) return '';
    return `<div class="questions">
      <div class="row-between" style="margin-bottom:6px;">
        <div class="section-title" style="color:#c8b6ff;margin:0;">Questions Needing Your Input (${triageItems.length})</div>
        <button class="btn-xs" data-action="triage" data-project="${esc(p.name)}">Re-Triage</button>
      </div>
      ${triageItems.map((t, idx) => {
        const act = String(t.action || 'escalate').toUpperCase();
        const inputId = `ans-${p.name.replace(/[^a-zA-Z0-9_-]/g, '_')}-${idx}`;
        return `<div class="triage-item">
          <div class="row-between"><span>${esc(t.question)}</span><span class="pill ${esc(act)}">${esc(act)}</span></div>
          <div class="triage-input">
            <input id="${inputId}" type="text" placeholder="Type decision..." value="${esc(draftAnswers[inputId] !== undefined ? draftAnswers[inputId] : (t.answer || ''))}" ${draftAnswers[inputId] !== undefined ? 'data-dirty="1"' : ''} />
            <button class="btn-xs" data-action="answer" data-project="${esc(p.name)}" data-index="${esc(t.index ?? idx)}" data-input-id="${inputId}" data-question="${esc(t.question)}">Answer</button>
          </div>
        </div>`;
      }).join('')}
    </div>`;
  }

  const activeProjects = projects.filter(p => p.running || p.status === 'halted_red_gate');
  const archivedProjects = projects.filter(p => !p.running && p.status !== 'halted_red_gate');

  const activeHtml = activeProjects.length
    ? `<div class="section-head"><h2>Active Swarms (${activeProjects.length})</h2><span class="sub">Live view — auto-updates every 2.5s</span></div>
       <div class="hero-stack">${activeProjects.map(p => {
         const la = p.live_activity || {};
         const lt = p.live_tasks || {done: [], pending: []};
         const totalTasks = (lt.done.length + lt.pending.length) || 1;
         const pct = Math.min(100, Math.round((lt.done.length / totalTasks) * 100));
         const commitsHtml = (p.commits || []).slice(0, 5).map(c =>
           `<div class="commit-row"><span class="commit-hash">${esc(c.hash)}</span><span class="commit-msg">${esc(c.subject)}</span><span class="commit-when">${esc(c.when)}</span></div>`
         ).join('') || `<div class="sub">No commits yet</div>`;

         const taskRows = [
           ...lt.done.map(t => `<li class="task-item done"><span class="task-icon">✓</span><span>${esc(shortTaskTitle(t))}</span></li>`),
           ...lt.pending.map((t, idx) => `<li class="task-item ${idx === 0 && p.running ? 'active' : 'pending'}"><span class="task-icon">${idx === 0 && p.running ? '⟳' : '○'}</span><span>${esc(shortTaskTitle(t))}</span></li>`),
         ].join('') || `<li class="task-item active"><span class="task-icon">⟳</span><span>${esc(shortTaskTitle(p.goal))}</span></li>`;

         return `<div class="hero-card ${p.running ? '' : 'is-red'}">
           <div class="card-head">
             <div>
               <div class="proj-name">
                 ${p.running ? '<span class="pulse-dot"></span>' : '⚠ '}
                 ${esc(p.name)} <span class="branch">${esc(p.branch)}</span>
               </div>
               <div class="sub" style="margin-top:4px;">Iteration ${esc(p.iteration ?? 0)} of ${esc(p.max_iterations ?? 24)} · Gate: <b style="color:${p.last_gate === 'GREEN' ? 'var(--green)' : (p.last_gate === 'RED' ? 'var(--red)' : 'var(--muted)')};">${esc(p.last_gate)}</b>${la.updated_ago_sec != null ? ` · Last activity ${esc(la.updated_ago_sec)}s ago` : ''}</div>
             </div>
             <div style="display:flex;gap:8px;align-items:center;">
               <span class="pill ${esc(p.status)}">${p.running ? 'RUNNING LIVE' : esc(p.status)}</span>
               ${p.running
                 ? `<button class="btn-stop" data-action="stop" data-project="${esc(p.name)}">STOP</button>`
                 : `<button class="btn-start" data-action="start" data-project="${esc(p.name)}" data-dry-run="false">Resume</button>`}
             </div>
           </div>

           <div class="progress-wrap">
             <div class="row-between sub">
               <span>Task Progress: <b style="color:var(--text);">${lt.done.length} of ${lt.done.length + lt.pending.length} completed</b></span>
               <span>${pct}%</span>
             </div>
             <div class="progress-bar"><div class="progress-fill" style="width:${Math.max(pct, p.running ? 8 : 0)}%;"></div></div>
           </div>

           <div class="hero-cols">
             <div>
               <div class="section-title">Task Checklist</div>
               <ul class="task-list">${taskRows}</ul>
             </div>
             <div style="display:flex;flex-direction:column;gap:12px;">
               <div>
                 <div class="section-title">Live Feed (What It's Doing Right Now)</div>
                 <div class="live-box">
                   <div class="row-between">
                     <span><b style="color:var(--cyan);">${esc(la.phase || (p.running ? 'Working...' : 'Stopped'))}</b>${la.step ? ` · Step ${esc(la.step)}` : ''}</span>
                     <span class="sub">${la.updated_ago_sec != null ? `${esc(la.updated_ago_sec)}s ago` : ''}</span>
                   </div>
                   ${(la.recent_events || []).length
                     ? `<ul class="live-events">${la.recent_events.slice(-6).map(ev => `<li>▸ ${esc(ev)}</li>`).join('')}</ul>`
                     : `<div class="sub" style="margin-top:6px;">Waiting for next tool step...</div>`}
                 </div>
               </div>
               <div>
                 <div class="section-title">Recent Commits</div>
                 <div class="commits">${commitsHtml}</div>
               </div>
             </div>
           </div>

           ${buildRedGateHtml(p)}

           ${buildQuestionsHtml(p)}

           <details class="adv-drawer">
             <summary><span>Advanced Telemetry (Autonomy, Reviewer Verdict, Tokens)</span><span>▸ Expand</span></summary>
             ${buildAdvancedPanels(p)}
           </details>
         </div>`;
       }).join('')}</div>`
    : '';

  const openArchiveNames = new Set(Array.from(document.querySelectorAll('details.archive-row[open]')).map(el => el.dataset.project));
  const archiveHtml = archivedProjects.length
    ? `<div class="section-head"><h2>Completed &amp; Idle Projects (${archivedProjects.length})</h2><span class="sub">Click any row to inspect or restart</span></div>
       <div class="archive-list">${archivedProjects.map(p => {
         const pt = p.tokens || {};
         const commitsHtml = (p.commits || []).slice(0, 5).map(c =>
           `<div class="commit-row"><span class="commit-hash">${esc(c.hash)}</span><span class="commit-msg">${esc(c.subject)}</span><span class="commit-when">${esc(c.when)}</span></div>`
         ).join('') || `<div class="sub">No commits yet</div>`;
         const isOpen = openArchiveNames.has(p.name) ? 'open' : '';
         return `<details class="archive-row" data-project="${esc(p.name)}" ${isOpen}>
           <summary>
             <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
               <b>${esc(p.name)}</b>
               <span class="branch">${esc(p.branch)}</span>
               <span class="pill ${esc(p.status)}">${esc(p.status)}</span>
               <span class="pill ${esc(p.last_gate)}">${esc(p.last_gate)}</span>
             </div>
             <div class="archive-meta">
               <span>iter ${esc(p.iteration ?? 0)}/${esc(p.max_iterations ?? 24)}</span>
               <span>${fmtTok(pt.total_tokens || 0)} tok</span>
               <span>▸</span>
             </div>
           </summary>
           <div class="archive-body">
             <div class="goal" style="margin:10px 0;">${esc(p.goal)}</div>
             <div class="commits" style="margin-bottom:10px;">${commitsHtml}</div>
             ${buildAdvancedPanels(p)}
             <div class="card-actions" style="margin-top:12px;">
               <span class="sub">${esc(p.path)}</span>
               <div style="display:flex;gap:8px;">
                 <button class="btn-start" data-action="start" data-project="${esc(p.name)}" data-dry-run="false">Start</button>
                 <button data-action="start" data-project="${esc(p.name)}" data-dry-run="true">Dry-Run</button>
               </div>
             </div>
           </div>
         </details>`;
       }).join('')}</div>`
    : '';

  // Don't clobber the DOM while the operator is actively typing in a directive or answer box
  if (activeId && document.getElementById(activeId)) {
    return;
  }

  root.innerHTML = activeHtml + archiveHtml;

  if (activeId) {
    const restored = document.getElementById(activeId);
    if (restored) {
      restored.focus();
      try {
        if (selStart != null && selEnd != null) restored.setSelectionRange(selStart, selEnd);
      } catch (_) {}
    }
  }
}

document.getElementById('projectsContainer').addEventListener('input', (ev) => {
  const inp = ev.target.closest('input[id^="ans-"]');
  if (inp) {
    inp.dataset.dirty = '1';
    draftAnswers[inp.id] = inp.value;
    return;
  }
  const dinp = ev.target.closest('input[id^="dir-"]');
  if (dinp) {
    dinp.dataset.dirty = '1';
    draftDirectives[dinp.id] = dinp.value;
  }
});

document.getElementById('projectsContainer').addEventListener('keydown', (ev) => {
  if (ev.key !== 'Enter') return;
  const dinp = ev.target.closest('input[id^="dir-"]');
  if (!dinp) return;
  ev.preventDefault();
  const text = dinp.value.trim();
  const pname = dinp.dataset.dirProject;
  if (text && pname) {
    delete draftDirectives[dinp.id];
    sendDirective(pname, text);
  }
});

document.getElementById('projectsContainer').addEventListener('click', (ev) => {
  const btn = ev.target.closest('button[data-action]');
  if (!btn) return;
  const action = btn.dataset.action;
  const name = btn.dataset.project;
  if (!name) return;
  if (action === 'stop') {
    stopProject(name);
  } else if (action === 'start') {
    startProject(name, btn.dataset.dryRun === 'true');
  } else if (action === 'dream') {
    runDream(name);
  } else if (action === 'triage') {
    runTriage(name);
  } else if (action === 'set-tier') {
    setAutonomyTier(name, btn.dataset.tier);
  } else if (action === 'reset-red') {
    resetRedGate(name, btn.dataset.resume === 'true');
  } else if (action === 'send-directive') {
    const dinp = document.getElementById(btn.dataset.inputId || '');
    const text = (dinp ? dinp.value.trim() : '') || 'Fix the red gate failure and continue.';
    if (dinp) delete draftDirectives[dinp.id];
    sendDirective(name, text);
  } else if (action === 'answer') {
    const inp = document.getElementById(btn.dataset.inputId || '');
    const ans = inp ? inp.value.trim() : '';
    if (ans) {
      delete draftAnswers[btn.dataset.inputId || ''];
      answerQuestion(name, Number(btn.dataset.index || 0), btn.dataset.question || '', ans);
    }
  }
});

async function runDream(name) {
  await fetch(`/api/projects/${encodeURIComponent(name)}/dream`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-Omega-CSRF': '1'},
    body: JSON.stringify({dry_run: true})
  });
  fetchState();
}
async function runTriage(name) {
  await fetch(`/api/projects/${encodeURIComponent(name)}/triage`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-Omega-CSRF': '1'},
    body: JSON.stringify({dry_run: false})
  });
  fetchState();
}
async function setAutonomyTier(name, tier) {
  await fetch(`/api/projects/${encodeURIComponent(name)}/autonomy`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-Omega-CSRF': '1'},
    body: JSON.stringify({tier, reason: 'Dashboard operator update'})
  });
  fetchState();
}
async function answerQuestion(name, index, question, answer) {
  await fetch(`/api/projects/${encodeURIComponent(name)}/answer`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-Omega-CSRF': '1'},
    body: JSON.stringify({index, question, answer})
  });
  fetchState();
}

async function stopProject(name) {
  await fetch(`/api/projects/${encodeURIComponent(name)}/stop`, {
    method:'POST',
    headers:{'X-Omega-CSRF':'1'}
  });
  fetchState();
}
async function stopAll() {
  await fetch('/api/projects/all/stop', {
    method:'POST',
    headers:{'X-Omega-CSRF':'1'}
  });
  fetchState();
}
async function startProject(name, dryRun) {
  await fetch(`/api/projects/${encodeURIComponent(name)}/start`, {
    method:'POST',
    headers:{'Content-Type':'application/json','X-Omega-CSRF':'1'},
    body: JSON.stringify({dry_run: dryRun})
  });
  fetchState();
}
async function resetRedGate(name, resume) {
  await fetch(`/api/projects/${encodeURIComponent(name)}/reset-red`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-Omega-CSRF': '1'},
    body: JSON.stringify({resume: Boolean(resume), safe_effort: true})
  });
  fetchState();
}
async function sendDirective(name, instruction) {
  await fetch(`/api/projects/${encodeURIComponent(name)}/directive`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-Omega-CSRF': '1'},
    body: JSON.stringify({instruction, resume: true, safe_effort: true})
  });
  fetchState();
}
async function runSupervise() {
  await fetch('/api/supervise', {
    method:'POST',
    headers:{'X-Omega-CSRF':'1'}
  });
  fetchState();
}

fetchState();
setInterval(fetchState, 2500);
tickClock();

// ── Snell's Law GLSL Refraction Shader + WCAG AA Luminance Clamp ──
(function initOmegaOptics() {
  const canvas = document.getElementById('omega-refraction');
  const gl = canvas && canvas.getContext('webgl', { alpha: false, antialias: true, powerPreference: 'high-performance' });
  const state = { ior: 1.52, ground: 0, pointer: [window.innerWidth * 0.5, window.innerHeight * 0.2], decks: new Float32Array(24), deckCount: 0 };

  // Ground switcher & IOR presets
  const IOR_PRESETS = [
    { n: 1.52, label: 'IOR 1.52 Crown' },
    { n: 1.62, label: 'IOR 1.62 Flint' },
    { n: 1.333, label: 'IOR 1.33 Water' }
  ];
  let iorIdx = 0;
  const savedGround = localStorage.getItem('omega_ground') || 'slate';
  function applyGround(g) {
    document.documentElement.setAttribute('data-ground', g);
    localStorage.setItem('omega_ground', g);
    state.ground = g === 'obsidian' ? 1 : g === 'porcelain' ? 2 : 0;
    document.querySelectorAll('[data-set-ground]').forEach(b => b.classList.toggle('active', b.dataset.setGround === g));
  }
  applyGround(savedGround);
  document.querySelectorAll('[data-set-ground]').forEach(b => b.addEventListener('click', () => applyGround(b.dataset.setGround)));
  const iorBtn = document.getElementById('btnIor');
  if (iorBtn) iorBtn.addEventListener('click', () => {
    iorIdx = (iorIdx + 1) % IOR_PRESETS.length;
    state.ior = IOR_PRESETS[iorIdx].n;
    document.getElementById('iorLabel').textContent = IOR_PRESETS[iorIdx].label;
  });

  // Pointer-tracking catchlight on glass decks (delegated for dynamic cards)
  document.addEventListener('pointermove', e => {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    state.pointer = [e.clientX * dpr, e.clientY * dpr];
    const deck = e.target && e.target.closest ? e.target.closest('.glass-deck') : null;
    if (deck) {
      const r = deck.getBoundingClientRect();
      deck.style.setProperty('--mx', (((e.clientX - r.left) / r.width) * 100).toFixed(1) + '%');
      deck.style.setProperty('--my', (((e.clientY - r.top) / r.height) * 100).toFixed(1) + '%');
    }
  }, { passive: true });

  // Upgrade dynamically rendered hero cards & ticker to glass-deck
  const obs = new MutationObserver(() => {
    document.querySelectorAll('.hero-card, .live-ticker').forEach(el => el.classList.add('glass-deck'));
    updateDecks();
  });
  obs.observe(document.getElementById('projectsContainer'), { childList: true, subtree: true });
  obs.observe(document.getElementById('liveTicker'), { childList: true, subtree: true });

  if (!gl) return;
  const vs = gl.createShader(gl.VERTEX_SHADER);
  gl.shaderSource(vs, 'attribute vec2 a_pos; void main(){ gl_Position = vec4(a_pos,0.0,1.0); }');
  gl.compileShader(vs);
  const fs = gl.createShader(gl.FRAGMENT_SHADER);
  gl.shaderSource(fs, `
    precision highp float;
    uniform vec2 u_res; uniform float u_time; uniform vec2 u_pointer;
    uniform float u_ior; uniform int u_ground; uniform vec4 u_decks[6]; uniform int u_deck_count;
    float sdRoundBox(vec2 p, vec2 b, float r){ vec2 q = abs(p) - b + vec2(r); return min(max(q.x,q.y),0.0) + length(max(q,0.0)) - r; }
    vec3 field(vec2 uv, float t){
      vec2 p1 = vec2(0.14 + 0.03*sin(t*0.28), 0.12 + 0.02*cos(t*0.22));
      vec2 p2 = vec2(0.86 + 0.025*cos(t*0.24), 0.22 + 0.03*sin(t*0.19));
      vec2 p3 = vec2(0.52 + 0.04*sin(t*0.17), 0.88 + 0.02*cos(t*0.25));
      float d1 = exp(-dot(uv-p1,uv-p1)*4.2), d2 = exp(-dot(uv-p2,uv-p2)*4.8), d3 = exp(-dot(uv-p3,uv-p3)*5.2);
      float caustic = pow(0.5 + 0.5*sin((uv.x*7.0 + uv.y*4.5) + t*0.35), 3.0) * 0.18;
      if (u_ground == 2) return vec3(0.905,0.922,0.950) + vec3(-0.08,0.01,0.07)*d1 + vec3(0.01,-0.05,0.06)*d2 + vec3(-0.05,0.03,0.01)*d3 + vec3(0.02,0.025,0.035)*caustic;
      if (u_ground == 1) return vec3(0.012,0.015,0.022) + vec3(0.04,0.17,0.26)*d1 + vec3(0.12,0.08,0.24)*d2 + vec3(0.03,0.15,0.12)*d3 + vec3(0.02,0.045,0.065)*caustic;
      return vec3(0.055,0.064,0.082) + vec3(0.05,0.17,0.25)*d1 + vec3(0.12,0.09,0.22)*d2 + vec3(0.03,0.14,0.12)*d3 + vec3(0.02,0.04,0.06)*caustic;
    }
    float wcagLum(vec3 s){ vec3 l = mix(s/12.92, pow((s+0.055)/1.055, vec3(2.4)), step(0.04045, s)); return dot(l, vec3(0.2126,0.7152,0.0722)); }
    void main(){
      vec2 fragPx = vec2(gl_FragCoord.x, u_res.y - gl_FragCoord.y);
      vec2 uv = fragPx / u_res;
      float minD = 1e5; vec2 grad = vec2(0.0);
      for (int i = 0; i < 6; i++) {
        if (i >= u_deck_count) break;
        vec2 c = u_decks[i].xy, h = u_decks[i].zw;
        float r = min(28.0, min(h.x, h.y));
        float d = sdRoundBox(fragPx - c, h, r);
        if (d < minD) {
          minD = d;
          float dx = sdRoundBox(fragPx + vec2(2.0,0.0) - c, h, r) - sdRoundBox(fragPx - vec2(2.0,0.0) - c, h, r);
          float dy = sdRoundBox(fragPx + vec2(0.0,2.0) - c, h, r) - sdRoundBox(fragPx - vec2(0.0,2.0) - c, h, r);
          grad = normalize(vec2(dx, dy) + vec2(1e-5));
        }
      }
      float edgeBand = exp(-pow(minD / 16.0, 2.0));
      float innerRim = smoothstep(-28.0, 0.0, minD) * (1.0 - smoothstep(0.0, 4.0, minD));
      vec2 ptrDir = normalize((fragPx - u_pointer) / max(u_res.x, u_res.y) + vec2(1e-4));
      vec3 N = normalize(vec3(grad * (innerRim * 0.78 + edgeBand * 0.22), 1.0));
      vec3 I = normalize(vec3(ptrDir * 0.14, -1.0));
      vec3 V = -I;
      float f0r = (1.0 - u_ior) / (1.0 + u_ior);
      float F0 = f0r * f0r;
      float fresnel = F0 + (1.0 - F0) * pow(1.0 - clamp(dot(N, V), 0.0, 1.0), 4.2);
      float disp = (u_ior - 1.0) * 0.022;
      float s = 0.055 * (edgeBand + innerRim * 1.4);
      vec3 col = vec3(
        field(uv + refract(I, N, 1.0/(u_ior - disp)).xy * s, u_time).r,
        field(uv + refract(I, N, 1.0/u_ior).xy * s, u_time).g,
        field(uv + refract(I, N, 1.0/(u_ior + disp*1.35)).xy * s, u_time).b
      );
      vec3 H = normalize(normalize(vec3(-0.45, -0.65, 0.62)) + V);
      float spec = pow(max(dot(N, H), 0.0), 28.0) * edgeBand;
      float ptrCaustic = exp(-length((fragPx - u_pointer)/min(u_res.x, u_res.y)) * 5.5) * edgeBand * (0.35 + fresnel * 2.2);
      if (u_ground == 2) {
        col += vec3(0.06,0.11,0.18)*fresnel*edgeBand*0.45 + vec3(0.05,0.08,0.12)*(spec*0.35 + ptrCaustic*0.25);
        float lum = wcagLum(col);
        if (lum < 0.72) col = mix(col, vec3(0.91,0.93,0.96), clamp((0.72 - lum)*2.4, 0.0, 1.0));
      } else {
        col += vec3(0.45,0.78,1.0)*(fresnel*1.65*edgeBand) + vec3(0.75,0.68,1.0)*(spec*0.42) + vec3(0.55,0.88,1.0)*(ptrCaustic*0.36);
        float maxLum = (u_ground == 1) ? 0.012 : 0.022;
        float lum = wcagLum(col);
        if (lum > maxLum) col *= sqrt(maxLum / max(lum, 1e-4));
      }
      gl_FragColor = vec4(clamp(col, 0.0, 1.0), 1.0);
    }
  `);
  gl.compileShader(fs);
  const prog = gl.createProgram();
  gl.attachShader(prog, vs); gl.attachShader(prog, fs); gl.linkProgram(prog); gl.useProgram(prog);
  const buf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, buf);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1,-1, 1,-1, -1,1, -1,1, 1,-1, 1,1]), gl.STATIC_DRAW);
  const aPos = gl.getAttribLocation(prog, 'a_pos');
  gl.enableVertexAttribArray(aPos); gl.vertexAttribPointer(aPos, 2, gl.FLOAT, false, 0, 0);
  const loc = {
    res: gl.getUniformLocation(prog, 'u_res'), time: gl.getUniformLocation(prog, 'u_time'),
    pointer: gl.getUniformLocation(prog, 'u_pointer'), ior: gl.getUniformLocation(prog, 'u_ior'),
    ground: gl.getUniformLocation(prog, 'u_ground'), decks: gl.getUniformLocation(prog, 'u_decks'),
    deckCount: gl.getUniformLocation(prog, 'u_deck_count')
  };
  function updateDecks() {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const els = Array.from(document.querySelectorAll('.glass-deck')).filter(el => el.offsetParent !== null).slice(0, 6);
    state.deckCount = els.length;
    for (let i = 0; i < els.length; i++) {
      const r = els[i].getBoundingClientRect();
      state.decks[i*4+0] = (r.left + r.width*0.5)*dpr;
      state.decks[i*4+1] = (r.top + r.height*0.5)*dpr;
      state.decks[i*4+2] = (r.width*0.5)*dpr;
      state.decks[i*4+3] = (r.height*0.5)*dpr;
    }
  }
  function resize() {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.floor(window.innerWidth * dpr);
    canvas.height = Math.floor(window.innerHeight * dpr);
    gl.viewport(0, 0, canvas.width, canvas.height);
    updateDecks();
  }
  window.addEventListener('resize', resize);
  window.addEventListener('scroll', updateDecks, { passive: true });
  resize();
  const t0 = performance.now();
  (function frame(now) {
    gl.uniform2f(loc.res, canvas.width, canvas.height);
    gl.uniform1f(loc.time, (now - t0) * 0.001);
    gl.uniform2f(loc.pointer, state.pointer[0], state.pointer[1]);
    gl.uniform1f(loc.ior, state.ior);
    gl.uniform1i(loc.ground, state.ground);
    gl.uniform4fv(loc.decks, state.decks);
    gl.uniform1i(loc.deckCount, state.deckCount);
    gl.drawArrays(gl.TRIANGLES, 0, 6);
    requestAnimationFrame(frame);
  })(t0);
})();
</script>
</body>
</html>
"""


def _extract_red_gate_diagnostics(project_path: Path, snap: dict) -> dict:
    """Extract actionable root-cause diagnostics for HALTED_RED_GATE projects."""
    omega_dir = project_path / "omega"
    logs_dir = omega_dir / "logs"
    iteration = int(snap.get("iteration") or 0)
    consecutive_reds = int(snap.get("consecutive_reds") or 0)
    summary = ""
    hint = ""
    gate_tail = ""
    iter_tail = ""
    log_file = ""

    try:
        st_file = omega_dir / "state.json"
        if st_file.is_file():
            st_obj = json.loads(st_file.read_text(encoding="utf-8", errors="ignore"))
            consecutive_reds = int(st_obj.get("consecutive_reds") or consecutive_reds)
    except Exception:
        pass

    try:
        gate_logs = sorted(logs_dir.glob("iter-*-gate.log"), key=lambda p: p.stat().st_mtime, reverse=True)
        if gate_logs:
            gate_tail = "\n".join(gate_logs[0].read_text(encoding="utf-8", errors="ignore").splitlines()[-20:]).strip()
            log_file = gate_logs[0].name
        iter_logs = sorted(
            [p for p in logs_dir.glob("iter-*.log") if not p.name.endswith(("-gate.log", "-hooks.log"))],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if iter_logs:
            raw_iter = iter_logs[0].read_text(encoding="utf-8", errors="ignore").strip()
            iter_tail = "\n".join(raw_iter.splitlines()[-20:]).strip()
            if not log_file:
                log_file = iter_logs[0].name
            for line in raw_iter.splitlines():
                ls = line.strip()
                if ls.startswith("error:"):
                    summary = ls
                    break
                if ls.startswith("{"):
                    try:
                        obj = json.loads(ls)
                        err = (obj.get("result") or {}).get("error") or obj.get("error")
                        if err:
                            summary = str(err)
                            break
                    except Exception:
                        pass
    except Exception:
        pass

    if not summary and gate_tail:
        summary = gate_tail.splitlines()[-1]
    if not summary:
        try:
            ev_file = omega_dir / "events.jsonl"
            if ev_file.is_file():
                for line in reversed(ev_file.read_text(encoding="utf-8", errors="ignore").splitlines()[-15:]):
                    try:
                        ev = json.loads(line)
                        if ev.get("gate") == "RED" or ev.get("kind") in ("agent_error", "auto_stop"):
                            summary = str(ev.get("message") or "")
                            if summary:
                                break
                    except Exception:
                        pass
        except Exception:
            pass

    if 'has no "max" effort' in summary or 'effort "max"' in summary:
        hint = 'Omega escalated --effort to "max", which the current model does not support (valid: low/medium/high/xhigh). Click "Reset & Resume (effort=high)" to clear STOP, lock effort=high, and resume.'
    elif "FAIL-CLOSED" in gate_tail:
        hint = "Agent exited non-zero before gate.sh could run. Inspect Agent Log below, then Clear Red Gate or Reset & Resume."
    else:
        hint = "Inspect Gate Log below to see which test/check failed, then Clear Red Gate or Reset & Resume."

    return {
        "iteration": iteration,
        "consecutive_reds": consecutive_reds,
        "summary": summary or "Halted after consecutive RED gates.",
        "hint": hint,
        "gate_log_tail": gate_tail,
        "iter_log_tail": iter_tail,
        "log_file": log_file,
    }


def _extract_live_activity(project_path: Path, snap: dict) -> dict:
    """Parse the tail of the latest iter-*.log stream-json for live ticker updates."""
    out: dict = {
        "step": 0,
        "phase": "Starting...",
        "current_task": "",
        "recent_events": [],
        "updated_ago_sec": None,
    }
    try:
        state_path = project_path / "omega" / "state.json"
        if state_path.is_file():
            st = json.loads(state_path.read_text(encoding="utf-8", errors="ignore"))
            pending = (st.get("tasks") or {}).get("pending") or []
            if pending and isinstance(pending[0], str):
                out["current_task"] = pending[0][:140]
    except Exception:
        pass

    logs_dir = project_path / "omega" / "logs"
    if not logs_dir.is_dir():
        return out

    iter_logs = sorted(
        [f for f in logs_dir.glob("iter-*.log") if not f.name.endswith(("-advisory.log", "-hooks.log"))],
        key=lambda f: f.stat().st_mtime,
        reverse=True,
    )
    if not iter_logs:
        return out

    latest = iter_logs[0]
    try:
        st_stat = latest.stat()
        out["updated_ago_sec"] = max(0, int(time.time() - st_stat.st_mtime))
        size = st_stat.st_size
        with latest.open("rb") as fh:
            if size > 65536:
                fh.seek(size - 65536)
            chunk = fh.read().decode("utf-8", errors="ignore")
    except Exception:
        return out

    events: list[str] = []
    last_phase = "Working..."
    max_step = 0
    seen_tools: set[str] = set()
    for line in chunk.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        su = obj.get("step_update") if isinstance(obj.get("step_update"), dict) else None
        if not su:
            continue
        s_idx = int(su.get("step_index") or 0)
        if s_idx > max_step:
            max_step = s_idx
        s_type = str(su.get("step_type") or "")
        if s_type == "tool":
            ti = su.get("tool_info") or {}
            tname = str(ti.get("name") or "tool")
            params = ti.get("parameters") or {}
            detail = ""
            if isinstance(params, dict):
                p_arg = params.get("Path") or params.get("path") or params.get("toolSummary") or params.get("CommandLine") or ""
                if p_arg:
                    detail = str(p_arg).strip().replace("\n", " ")
                    if "/" in detail and not detail.startswith("cd "):
                        detail = detail.rsplit("/", 1)[-1]
                    detail = detail[:55]
            label = f"{tname}({detail})" if detail else tname
            last_phase = f"Tool: {label}"
            key = f"{s_idx}:{label}"
            if key not in seen_tools:
                seen_tools.add(key)
                events.append(f"#{s_idx} {label}")
        elif s_type == "thought":
            last_phase = "Thinking & planning..."
        elif s_type == "agent_response":
            last_phase = "Writing summary & committing..."

    out["step"] = max_step
    out["phase"] = last_phase
    out["recent_events"] = events[-6:]
    return out


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _send_json(self, payload: dict, status: int = 200) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    @staticmethod
    def _is_allowed_host(host_hdr: str) -> bool:
        """Validate Host header to mitigate DNS rebinding (allow local, Tailscale, LAN, and configured hosts)."""
        raw = (host_hdr or "").strip().lower()
        if not raw or any(ch in raw for ch in ("/", "\\", "@", " ", "\t")):
            return False
        if raw.startswith("["):
            end = raw.find("]")
            if end == -1:
                return False
            hostname = raw[1:end]
        else:
            hostname = raw.split(":", 1)[0]
        if not hostname:
            return False
        local_names = {"localhost", "127.0.0.1", "::1", "hd-vm", socket.gethostname().lower()}
        extra_env = os.environ.get("OMEGA_DASHBOARD_ALLOWED_HOSTS", "")
        for tok in extra_env.split(","):
            t = tok.strip().lower()
            if t:
                local_names.add(t)
        if hostname in local_names or hostname.endswith(".ts.net") or hostname.endswith(".local"):
            return True
        try:
            ip = ipaddress.ip_address(hostname)
            if ip.is_loopback or ip.is_private:
                return True
            # Tailscale CGNAT range 100.64.0.0/10
            if isinstance(ip, ipaddress.IPv4Address) and ip in ipaddress.IPv4Network("100.64.0.0/10"):
                return True
        except ValueError:
            pass
        return False

    def do_GET(self) -> None:
        host_hdr = (self.headers.get("Host") or "").strip().lower()
        if not self._is_allowed_host(host_hdr):
            self._send_json({"ok": False, "error": "invalid Host header"}, 403)
            return
        parsed = urlparse(self.path)
        if parsed.path == "/":
            raw = HTML_PAGE.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        if parsed.path == "/api/state":
            reg = OMEGA.load_registry()
            snaps = []
            for name, info in reg["projects"].items():
                if not isinstance(info, dict) or not info.get("path"):
                    continue
                p = Path(info["path"])
                if p.exists():
                    try:
                        snap = OMEGA.collect_project_snapshot(name, p)
                        try:
                            st_file = p / "omega" / "state.json"
                            if st_file.is_file():
                                st_obj = json.loads(st_file.read_text(encoding="utf-8", errors="ignore"))
                                tasks_obj = st_obj.get("tasks") or {}
                                snap["live_tasks"] = {
                                    "done": [str(x) for x in (tasks_obj.get("done") or [])],
                                    "pending": [str(x) for x in (tasks_obj.get("pending") or [])],
                                }
                        except Exception:
                            pass
                        if snap.get("running"):
                            snap["live_activity"] = _extract_live_activity(p, snap)
                        if snap.get("status") == "halted_red_gate" or snap.get("last_gate") == "RED":
                            snap["red_gate_diag"] = _extract_red_gate_diagnostics(p, snap)
                        snaps.append(snap)
                    except Exception as exc:
                        snaps.append({
                            "name": name,
                            "path": str(p),
                            "branch": "unknown",
                            "goal": "",
                            "status": "corrupt_state",
                            "running": False,
                            "pid": None,
                            "stop_armed": False,
                            "iteration": 0,
                            "max_iterations": 24,
                            "last_gate": "ERROR",
                            "agents_spawned": 0,
                            "tokens": {},
                            "questions_for_founder": [],
                            "history": [],
                            "commits": [],
                            "error": str(exc),
                        })
            loaded_sup = OMEGA.load_json(OMEGA.SUPERVISOR_STATE_PATH, {"checks_run": 0, "alerts": []})
            sup = loaded_sup if isinstance(loaded_sup, dict) else {"checks_run": 0, "alerts": []}
            token_keys = getattr(
                OMEGA,
                "TOKEN_USAGE_KEYS",
                ("input_tokens", "output_tokens", "thinking_tokens", "cache_read_tokens", "total_tokens"),
            )
            safe_int = getattr(OMEGA, "safe_int", lambda v, d=0: int(v or d))
            agg_tokens = {
                k: sum(safe_int((s.get("tokens") or {}).get(k, 0), 0) for s in snaps)
                for k in token_keys
            }
            self._send_json({
                "projects": snaps,
                "totals": {
                    "tokens": agg_tokens,
                },
                "supervisor": sup,
                "next_supervisor_sec": max(0, int(NEXT_SUPERVISOR_TS - time.time())),
                "checked_at": OMEGA.now_iso(),
            })
            return

        self._send_json({"error": "not found"}, 404)

    def _check_csrf_and_auth(self) -> tuple[bool, int, str]:
        expected_token = os.environ.get("OMEGA_DASHBOARD_TOKEN", "").strip()
        if expected_token:
            auth = (self.headers.get("Authorization") or "").strip()
            x_tok = (self.headers.get("X-Omega-Token") or "").strip()
            provided = auth[7:].strip() if auth.lower().startswith("bearer ") else x_tok
            if not provided or not hmac.compare_digest(provided, expected_token):
                return (False, 401, "unauthorized")

        sec_fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sec_fetch_site and sec_fetch_site not in ("same-origin", "none"):
            return (False, 403, f"cross-site request blocked (Sec-Fetch-Site={sec_fetch_site})")

        host_hdr = (self.headers.get("Host") or "").strip().lower()
        if not Handler._is_allowed_host(host_hdr):
            return (False, 403, "invalid Host header")

        csrf_hdr = (self.headers.get("X-Omega-CSRF") or "").strip()
        origin = (self.headers.get("Origin") or "").strip()
        origin_ok = False
        if origin:
            parsed_origin = urlparse(origin)
            origin_scheme = parsed_origin.scheme.lower()
            origin_host = parsed_origin.netloc.lower()
            if (
                not host_hdr
                or origin_scheme not in ("http", "https")
                or not origin_host
                or origin.lower() == "null"
                or origin_host != host_hdr
            ):
                return (False, 403, "cross-origin request blocked")
            origin_ok = True
        else:
            referer = (self.headers.get("Referer") or "").strip()
            if referer:
                parsed_ref = urlparse(referer)
                ref_scheme = parsed_ref.scheme.lower()
                ref_host = parsed_ref.netloc.lower()
                if not host_hdr or ref_scheme not in ("http", "https") or not ref_host or ref_host != host_hdr:
                    return (False, 403, "cross-origin referer blocked")

        if not csrf_hdr and not origin_ok:
            return (False, 403, "missing X-Omega-CSRF header or valid same-host Origin")
        return (True, 200, "")

    @staticmethod
    def _is_valid_registered_name(name: str, reg: dict) -> bool:
        if not name or any(ch in name for ch in ("/", "\\", "\x00")) or ".." in name:
            return False
        return name in reg.get("projects", {})

    def do_POST(self) -> None:
        ok, status_code, err = self._check_csrf_and_auth()
        if not ok:
            self._send_json({"ok": False, "error": err}, status_code)
            return

        parsed = urlparse(self.path)
        parts = [p for p in parsed.path.split("/") if p]
        raw_len = (self.headers.get("Content-Length") or "0").strip()
        try:
            length = int(raw_len)
        except ValueError:
            self._send_json({"ok": False, "error": "invalid Content-Length"}, 400)
            return
        if length < 0 or length > 1024 * 1024:
            self._send_json({"ok": False, "error": "invalid Content-Length"}, 400)
            return
        body = {}
        if length > 0:
            try:
                loaded = json.loads(self.rfile.read(length).decode("utf-8"))
                body = loaded if isinstance(loaded, dict) else {}
            except Exception:
                body = {}

        if parts == ["api", "supervise"]:
            res = OMEGA.run_supervisor_check()
            self._send_json({"ok": True, "result": res})
            return

        if len(parts) == 4 and parts[0] == "api" and parts[1] == "projects":
            name, action = unquote(parts[2]), parts[3]
            reg = OMEGA.load_registry()
            if action == "stop":
                try:
                    if name == "all":
                        for pname, info in reg["projects"].items():
                            if not isinstance(info, dict) or not info.get("path"):
                                continue
                            p = Path(info["path"])
                            if (p / "omega").exists():
                                OMEGA.stop_one(pname, p, force=False)
                    else:
                        if not self._is_valid_registered_name(name, reg):
                            self._send_json({"ok": False, "error": f"Unknown registered project: {name}"}, 404)
                            return
                        repo = Path(reg["projects"][name]["path"])
                        OMEGA.stop_one(name, repo, force=False)
                except (SystemExit, FileNotFoundError, ValueError) as exc:
                    self._send_json({"ok": False, "error": str(exc)}, 404)
                    return
                self._send_json({"ok": True})
                return
            if action == "directive":
                if not self._is_valid_registered_name(name, reg):
                    self._send_json({"ok": False, "error": f"Unknown registered project: {name}"}, 404)
                    return
                instruction = str(body.get("instruction") or "").strip()
                if not instruction:
                    self._send_json({"ok": False, "error": "instruction is required"}, 400)
                    return
                repo = Path(reg["projects"][name]["path"])
                omega_dir = repo / "omega"
                stop_file = omega_dir / "STOP"
                if stop_file.exists():
                    try:
                        stop_file.unlink()
                    except OSError:
                        pass
                ts = OMEGA.now_iso()
                # 1. Persist standalone operator-directive.md
                try:
                    (omega_dir / "operator-directive.md").write_text(
                        f"# Human Operator Directive ({ts})\n\n{instruction}\n",
                        encoding="utf-8",
                    )
                except OSError:
                    pass
                # 2. Inject into orchestrator-prompt.md so loop.sh always passes it to the next iteration
                prompt_file = omega_dir / "orchestrator-prompt.md"
                if prompt_file.is_file():
                    try:
                        raw_p = prompt_file.read_text(encoding="utf-8", errors="ignore")
                        marker_start = "<!-- OMEGA_OPERATOR_DIRECTIVE_START -->"
                        marker_end = "<!-- OMEGA_OPERATOR_DIRECTIVE_END -->"
                        if marker_start in raw_p and marker_end in raw_p:
                            pre = raw_p.split(marker_start, 1)[0].rstrip()
                            post = raw_p.split(marker_end, 1)[1].lstrip()
                            raw_p = (pre + ("\n\n" + post if post else "")).rstrip()
                        block = (
                            f"\n\n{marker_start}\n"
                            f"## Human Operator Directive ({ts})\n"
                            f"Priority instruction from the human operator:\n\n"
                            f"{instruction}\n"
                            f"{marker_end}\n"
                        )
                        prompt_file.write_text(raw_p + block, encoding="utf-8")
                    except OSError:
                        pass
                # 3. Record in events.jsonl & reset red gate state
                try:
                    with (omega_dir / "events.jsonl").open("a", encoding="utf-8") as ef:
                        ef.write(json.dumps({
                            "ts": ts,
                            "kind": "operator_directive",
                            "message": f"Human operator directive: {instruction}",
                            "gate": "",
                            "iteration": 0,
                        }) + "\n")
                except OSError:
                    pass
                st_file = omega_dir / "state.json"
                if st_file.is_file():
                    try:
                        st_obj = json.loads(st_file.read_text(encoding="utf-8", errors="ignore"))
                        st_obj["status"] = "stopped"
                        st_obj["consecutive_reds"] = 0
                        st_obj["last_gate"] = "PENDING"
                        st_obj["last_operator_directive"] = {"ts": ts, "instruction": instruction}
                        if body.get("safe_effort", True):
                            st_obj["effort"] = "high"
                            st_obj["last_effort"] = "high"
                            st_obj["escalate_effort"] = False
                        st_file.write_text(json.dumps(st_obj, indent=2) + "\n", encoding="utf-8")
                    except Exception as exc:
                        self._send_json({"ok": False, "error": f"Failed to update state.json: {exc}"}, 500)
                        return
                if body.get("resume", True):
                    ns = argparse.Namespace(
                        target=name,
                        dry_run=False,
                        max_iters=None,
                        effort="high" if body.get("safe_effort", True) else None,
                        timeout=None,
                        model=None,
                        sleep=None,
                    )
                    try:
                        OMEGA.cmd_start(ns)
                    except (SystemExit, FileNotFoundError, ValueError) as exc:
                        self._send_json({"ok": False, "error": str(exc)}, 400)
                        return
                self._send_json({"ok": True, "resumed": bool(body.get("resume", True))})
                return
            if action == "reset-red":
                if not self._is_valid_registered_name(name, reg):
                    self._send_json({"ok": False, "error": f"Unknown registered project: {name}"}, 404)
                    return
                repo = Path(reg["projects"][name]["path"])
                omega_dir = repo / "omega"
                stop_file = omega_dir / "STOP"
                if stop_file.exists():
                    try:
                        stop_file.unlink()
                    except OSError:
                        pass
                st_file = omega_dir / "state.json"
                if st_file.is_file():
                    try:
                        st_obj = json.loads(st_file.read_text(encoding="utf-8", errors="ignore"))
                        st_obj["status"] = "stopped"
                        st_obj["consecutive_reds"] = 0
                        st_obj["last_gate"] = "PENDING"
                        if body.get("safe_effort", True):
                            st_obj["effort"] = "high"
                            st_obj["last_effort"] = "high"
                            st_obj["escalate_effort"] = False
                        st_file.write_text(json.dumps(st_obj, indent=2) + "\n", encoding="utf-8")
                    except Exception as exc:
                        self._send_json({"ok": False, "error": f"Failed to update state.json: {exc}"}, 500)
                        return
                if body.get("resume"):
                    ns = argparse.Namespace(
                        target=name,
                        dry_run=False,
                        max_iters=None,
                        effort="high" if body.get("safe_effort", True) else None,
                        timeout=None,
                        model=None,
                        sleep=None,
                    )
                    try:
                        OMEGA.cmd_start(ns)
                    except (SystemExit, FileNotFoundError, ValueError) as exc:
                        self._send_json({"ok": False, "error": str(exc)}, 400)
                        return
                self._send_json({"ok": True, "resumed": bool(body.get("resume"))})
                return
            if action == "start":
                ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                if ctype != "application/json":
                    self._send_json(
                        {"ok": False, "error": "Content-Type: application/json required for start"},
                        415,
                    )
                    return
                if not self._is_valid_registered_name(name, reg):
                    self._send_json({"ok": False, "error": f"Unknown registered project: {name}"}, 400)
                    return
                ns = argparse.Namespace(
                    target=name,
                    dry_run=bool(body.get("dry_run", False)),
                    max_iters=None,
                    effort=None,
                    timeout=None,
                    model=None,
                    sleep=None,
                )
                try:
                    OMEGA.cmd_start(ns)
                except (SystemExit, FileNotFoundError, ValueError) as exc:
                    self._send_json({"ok": False, "error": str(exc)}, 400)
                    return
                self._send_json({"ok": True})
                return
            if action == "dream":
                if not self._is_valid_registered_name(name, reg):
                    self._send_json({"ok": False, "error": f"Unknown registered project: {name}"}, 404)
                    return
                try:
                    days_val = int(body.get("days", 7) if body.get("days") not in (None, "") else 7)
                    max_lines_val = int(body.get("max_lines", 40) if body.get("max_lines") not in (None, "") else 40)
                except (TypeError, ValueError):
                    self._send_json({"ok": False, "error": "days and max_lines must be integers"}, 400)
                    return
                if days_val < 1 or max_lines_val < 5:
                    self._send_json({"ok": False, "error": "days must be >= 1 and max_lines must be >= 5"}, 400)
                    return
                repo = Path(reg["projects"][name]["path"])
                OMEGA._ensure_omega_lib_path()
                from lib.dreamer import run_dream

                try:
                    res = run_dream(
                        repo,
                        project=name,
                        days=days_val,
                        dry_run=bool(body.get("dry_run", True)),
                        max_lines=max_lines_val,
                    )
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, 500)
                    return
                self._send_json({"ok": True, "result": res})
                return
            if action == "autonomy":
                if not self._is_valid_registered_name(name, reg):
                    self._send_json({"ok": False, "error": f"Unknown registered project: {name}"}, 404)
                    return
                tier = str(body.get("tier") or "").strip().upper()
                if tier not in ("L0", "L1", "L2", "L3"):
                    self._send_json({"ok": False, "error": f"Invalid autonomy tier: {tier}"}, 400)
                    return
                OMEGA._ensure_omega_lib_path()
                from lib.autonomy import set_project_autonomy

                updated = set_project_autonomy(
                    name,
                    tier,
                    reason=str(body.get("reason") or "Dashboard operator update"),
                )
                self._send_json({"ok": True, "autonomy": updated})
                return
            if action == "triage":
                if not self._is_valid_registered_name(name, reg):
                    self._send_json({"ok": False, "error": f"Unknown registered project: {name}"}, 404)
                    return
                repo = Path(reg["projects"][name]["path"])
                state_path = repo / "omega" / "state.json"
                st = OMEGA.load_json(state_path, {}) if state_path.exists() else {}
                if not isinstance(st, dict):
                    st = {}
                OMEGA._ensure_omega_lib_path()
                from lib.decisions import evaluate_question_with_proxy

                explicit_q = str(body.get("question") or "").strip()
                dry = bool(body.get("dry_run", False))
                if explicit_q:
                    ev = evaluate_question_with_proxy(name, explicit_q, dry_run=dry)
                    self._send_json({"ok": True, "triage": [{"question": explicit_q, **ev}]})
                    return
                q_list = st.get("questions_for_founder") if isinstance(st.get("questions_for_founder"), list) else []
                results = []
                remaining = []
                answers = st.get("founder_answers") if isinstance(st.get("founder_answers"), list) else []
                for q_item in q_list:
                    q_text = q_item.get("question", str(q_item)) if isinstance(q_item, dict) else str(q_item)
                    ev = evaluate_question_with_proxy(name, q_text, dry_run=dry)
                    rec = {"question": q_text, **ev, "ts": OMEGA.now_iso()}
                    results.append(rec)
                    if not dry and ev.get("action") == "auto_answer" and ev.get("answer"):
                        answers.append({
                            "question": q_text,
                            "answer": ev["answer"],
                            "source": "founder_proxy",
                            "confidence": ev.get("confidence", 0.0),
                            "ts": rec["ts"],
                        })
                    else:
                        remaining.append(q_item)
                if state_path.exists():
                    st["last_triage"] = results[-20:]
                    if not dry:
                        st["questions_for_founder"] = remaining
                        st["founder_answers"] = answers[-50:]
                    st["updated_at"] = OMEGA.now_iso()
                    OMEGA.save_json(state_path, st)
                self._send_json({"ok": True, "triage": results})
                return
            if action == "answer":
                if not self._is_valid_registered_name(name, reg):
                    self._send_json({"ok": False, "error": f"Unknown registered project: {name}"}, 404)
                    return
                ans_text = str(body.get("answer") or "").strip()
                if not ans_text:
                    self._send_json({"ok": False, "error": "answer is required"}, 400)
                    return
                repo = Path(reg["projects"][name]["path"])
                state_path = repo / "omega" / "state.json"
                st = OMEGA.load_json(state_path, {}) if state_path.exists() else {}
                if not isinstance(st, dict):
                    st = {}
                try:
                    idx = int(body.get("index", 0) if body.get("index") not in (None, "") else 0)
                except (TypeError, ValueError):
                    self._send_json({"ok": False, "error": "index must be an integer"}, 400)
                    return
                q_list = st.get("questions_for_founder") if isinstance(st.get("questions_for_founder"), list) else []
                explicit_q_text = str(body.get("question") or "").strip()
                q_text = explicit_q_text
                if not q_text and 0 <= idx < len(q_list):
                    item = q_list[idx]
                    q_text = item.get("question", str(item)) if isinstance(item, dict) else str(item)
                if not q_text:
                    q_text = f"Founder answer #{idx} for {name}"
                OMEGA._ensure_omega_lib_path()
                from lib.decisions import record_decision

                sha_res = OMEGA.git_run(repo, ["rev-parse", "HEAD"])
                ctx_sha = sha_res.stdout.strip() if sha_res.returncode == 0 else ""
                rec = record_decision(
                    project=name,
                    question=q_text,
                    answer=ans_text,
                    context_sha=ctx_sha,
                    source="dashboard",
                    auto_proxy=False,
                )
                if state_path.exists():
                    answers = st.setdefault("founder_answers", [])
                    if isinstance(answers, list):
                        answers.append({"question": q_text, "answer": ans_text, "source": "dashboard", "ts": rec["timestamp"]})
                    popped = False
                    if explicit_q_text:
                        for i, item in enumerate(q_list):
                            item_q = (item.get("question", str(item)) if isinstance(item, dict) else str(item)).strip()
                            if item_q == explicit_q_text:
                                q_list.pop(i)
                                popped = True
                                break
                    if not popped and 0 <= idx < len(q_list):
                        q_list.pop(idx)
                    st["questions_for_founder"] = q_list
                    st["updated_at"] = OMEGA.now_iso()
                    OMEGA.save_json(state_path, st)
                self._send_json({"ok": True, "decision": rec})
                return

        self._send_json({"error": "not found"}, 404)


def main() -> None:
    parser = argparse.ArgumentParser(description="Omega Swarm Dashboard Server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=7700)
    args = parser.parse_args()

    t = threading.Thread(target=supervisor_background_loop, daemon=True)
    t.start()

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Omega Swarm Dashboard listening on http://{args.host}:{args.port} (http://hd-vm:{args.port})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
