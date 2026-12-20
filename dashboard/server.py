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
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Ω Omega Swarm — hd-vm</title>
<style>
  :root {
    --bg: #0b0e14;
    --panel: #121722;
    --panel-2: #171e2d;
    --border: #242e42;
    --text: #e6edf7;
    --muted: #8b98b2;
    --green: #2ee59d;
    --red: #ff5c7c;
    --amber: #f7b955;
    --cyan: #5ce1e6;
    --accent: #7c8cff;
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    --sans: Inter, system-ui, -apple-system, sans-serif;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    background: radial-gradient(circle at top right, #161f33 0%, var(--bg) 55%);
    color: var(--text);
    font-family: var(--sans);
    min-height: 100vh;
    padding: 20px;
  }
  .wrap { max-width: 1240px; margin: 0 auto; }
  header {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
    padding-bottom: 18px;
    border-bottom: 1px solid var(--border);
    margin-bottom: 20px;
  }
  .brand { display: flex; align-items: center; gap: 12px; }
  .logo {
    width: 40px; height: 40px; border-radius: 10px;
    background: linear-gradient(135deg, #2ee59d33, #7c8cff44);
    border: 1px solid #3c4d70;
    display: grid; place-items: center;
    font-family: var(--mono); font-size: 22px; font-weight: 700; color: var(--green);
  }
  h1 { margin: 0; font-size: 20px; letter-spacing: 0.4px; }
  .sub { color: var(--muted); font-size: 12px; font-family: var(--mono); margin-top: 2px; }
  .clock-box {
    display: flex; align-items: center; gap: 16px;
    background: var(--panel); border: 1px solid var(--border);
    border-radius: 12px; padding: 10px 16px;
  }
  .clock { font-family: var(--mono); font-size: 22px; font-weight: 700; color: var(--text); }
  .sup-meta { font-family: var(--mono); font-size: 11px; color: var(--muted); text-align: right; }

  .stats {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
    gap: 14px;
    margin-bottom: 22px;
  }
  .stat {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 16px;
  }
  .stat-label { font-family: var(--mono); font-size: 11px; color: var(--muted); text-transform: uppercase; letter-spacing: 1px; }
  .stat-val { font-family: var(--mono); font-size: 30px; font-weight: 700; margin-top: 6px; }
  .stat-val.green { color: var(--green); }
  .stat-val.cyan { color: var(--cyan); }
  .stat-val.amber { color: var(--amber); }
  .stat-val.accent { color: var(--accent); }
  .stat-sub { font-family: var(--mono); font-size: 11px; color: var(--muted); margin-top: 4px; }
  .tokens-bar {
    display: flex; flex-wrap: wrap; gap: 10px; align-items: center;
    font-family: var(--mono); font-size: 11px; color: var(--muted);
    background: #0d111a; border: 1px solid var(--border);
    border-radius: 8px; padding: 8px 10px;
  }
  .tokens-bar b { color: var(--text); }

  .toolbar {
    display: flex; flex-wrap: wrap; gap: 10px; justify-content: space-between; align-items: center;
    margin-bottom: 16px;
  }
  .rails { display: flex; flex-wrap: wrap; gap: 8px; }
  .rail {
    font-family: var(--mono); font-size: 11px; color: var(--muted);
    background: #141a26; border: 1px solid var(--border);
    padding: 4px 9px; border-radius: 999px;
  }
  .rail b { color: var(--red); }

  button {
    font-family: var(--mono); font-size: 12px; font-weight: 600;
    border-radius: 8px; border: 1px solid var(--border);
    background: var(--panel-2); color: var(--text);
    padding: 8px 13px; cursor: pointer; transition: 0.15s;
  }
  button:hover { border-color: var(--accent); background: #1e273a; }
  button.btn-stop { border-color: #ff5c7c66; color: var(--red); background: #ff5c7c14; }
  button.btn-stop:hover { background: #ff5c7c28; }
  button.btn-start { border-color: #2ee59d66; color: var(--green); background: #2ee59d14; }
  button.btn-start:hover { background: #2ee59d28; }

  .grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(380px, 1fr));
    gap: 16px;
  }
  .card {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 18px;
    display: flex; flex-direction: column; gap: 14px;
  }
  .card-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; }
  .proj-name { font-size: 17px; font-weight: 700; display: flex; align-items: center; gap: 8px; }
  .branch {
    font-family: var(--mono); font-size: 11px; color: var(--cyan);
    background: #5ce1e614; border: 1px solid #5ce1e644;
    padding: 2px 8px; border-radius: 999px;
  }
  .pill {
    font-family: var(--mono); font-size: 11px; font-weight: 700;
    padding: 3px 9px; border-radius: 999px; text-transform: uppercase;
  }
  .pill.running { color: var(--amber); background: #f7b9551a; border: 1px solid #f7b95555; }
  .pill.GREEN { color: var(--green); background: #2ee59d1a; border: 1px solid #2ee59d55; }
  .pill.RED, .pill.halted_red_gate { color: var(--red); background: #ff5c7c1a; border: 1px solid #ff5c7c55; }
  .pill.PENDING, .pill.stopped, .pill.initialized, .pill.completed {
    color: var(--muted); background: #ffffff0a; border: 1px solid var(--border);
  }
  .goal { font-size: 13px; color: var(--muted); line-height: 1.4; }

  .timeline { display: flex; gap: 4px; flex-wrap: wrap; align-items: center; }
  .dot {
    width: 12px; height: 22px; border-radius: 3px;
    background: #232c40; border: 1px solid #303b54;
  }
  .dot.GREEN { background: var(--green); border-color: var(--green); }
  .dot.RED { background: var(--red); border-color: var(--red); }

  .section-title {
    font-family: var(--mono); font-size: 11px; color: var(--muted);
    text-transform: uppercase; letter-spacing: 0.8px; margin-bottom: 6px;
  }
  .commits {
    font-family: var(--mono); font-size: 12px;
    background: #0d111a; border: 1px solid var(--border);
    border-radius: 8px; padding: 10px;
    max-height: 150px; overflow-y: auto;
  }
  .commit-row { display: flex; gap: 8px; padding: 3px 0; border-bottom: 1px solid #182030; }
  .commit-row:last-child { border-bottom: none; }
  .commit-hash { color: var(--amber); flex-shrink: 0; }
  .commit-msg { color: var(--text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; flex: 1; }
  .commit-when { color: var(--muted); flex-shrink: 0; font-size: 11px; }

  .questions {
    background: #1a1724; border: 1px solid #41335e; border-radius: 8px; padding: 10px;
    font-size: 12px; color: #dcd0ff;
  }
  .questions ul { margin: 4px 0 0 18px; padding: 0; }
  .sub-panel {
    background: #0d111a; border: 1px solid var(--border);
    border-radius: 8px; padding: 10px; font-size: 12px;
  }
  .dream-pre {
    margin: 0; font-family: var(--mono); font-size: 11px; line-height: 1.45;
    color: #c8d6ee; white-space: pre-wrap; max-height: 160px; overflow-y: auto;
  }
  .tier-pill {
    font-family: var(--mono); font-size: 11px; font-weight: 700;
    padding: 2px 8px; border-radius: 999px;
  }
  .tier-L0 { color: var(--muted); background: #ffffff0d; border: 1px solid var(--border); }
  .tier-L1 { color: var(--cyan); background: #5ce1e618; border: 1px solid #5ce1e655; }
  .tier-L2 { color: var(--accent); background: #7c8cff1c; border: 1px solid #7c8cff66; }
  .tier-L3 { color: var(--green); background: #2ee59d1c; border: 1px solid #2ee59d66; }
  .gov-badge {
    font-family: var(--mono); font-size: 10px; font-weight: 700;
    color: var(--amber); background: #f7b95518; border: 1px solid #f7b95555;
    padding: 2px 7px; border-radius: 999px;
  }
  .pill.APPROVED { color: var(--green); background: #2ee59d1a; border: 1px solid #2ee59d55; }
  .pill.REJECTED { color: var(--red); background: #ff5c7c1a; border: 1px solid #ff5c7c55; }
  .pill.AUTO_ANSWER { color: var(--green); background: #2ee59d1a; border: 1px solid #2ee59d55; }
  .pill.ESCALATE { color: var(--amber); background: #f7b9551a; border: 1px solid #f7b95555; }
  .btn-xs { padding: 3px 7px; font-size: 10px; border-radius: 6px; }
  .btn-xs.active { border-color: var(--cyan); color: var(--cyan); background: #5ce1e618; }
  .row-between { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }
  .triage-item {
    border-top: 1px solid #2b2342; padding-top: 8px; margin-top: 8px;
  }
  .triage-item:first-child { border-top: none; padding-top: 0; margin-top: 0; }
  .triage-input {
    display: flex; gap: 6px; margin-top: 6px;
  }
  .triage-input input {
    flex: 1; background: #0d111a; border: 1px solid #41335e; border-radius: 6px;
    color: var(--text); font-family: var(--mono); font-size: 11px; padding: 5px 8px;
  }
  .review-findings { margin: 6px 0 0 16px; padding: 0; font-family: var(--mono); font-size: 11px; color: #ffb3c1; }

  .card-actions { display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-top: auto; }
  .empty {
    text-align: center; padding: 48px 20px; background: var(--panel);
    border: 1px dashed var(--border); border-radius: 14px; color: var(--muted);
  }
  code { font-family: var(--mono); color: var(--cyan); }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="brand">
      <div class="logo">Ω</div>
      <div>
        <h1>OMEGA SWARM — hd-vm</h1>
        <div class="sub">Omarchy + Antigravity (agy) Autonomous Nightly Factory</div>
      </div>
    </div>
    <div class="clock-box">
      <div>
        <div class="clock" id="clock">--:--:--</div>
        <div class="sup-meta" id="supMeta">Supervisor checks: 0</div>
      </div>
    </div>
  </header>

  <div class="stats">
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
      <span class="rail"><b>⊘</b> no push</span>
      <span class="rail"><b>⊘</b> no reset --hard</span>
      <span class="rail"><b>⊘</b> no sudo</span>
      <span class="rail"><b>⏱</b> 45m timeout</span>
      <span class="rail"><b>🛑</b> STOP kill-switch</span>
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

function render(data) {
  const activeEl = document.activeElement;
  const activeId = (activeEl && activeEl.tagName === 'INPUT' && activeEl.id && activeEl.id.startsWith('ans-')) ? activeEl.id : null;
  const selStart = activeId ? activeEl.selectionStart : null;
  const selEnd = activeId ? activeEl.selectionEnd : null;
  document.querySelectorAll('.triage-input input[id^="ans-"]').forEach(el => {
    if (el.dataset.dirty === '1' || el.id === activeId) {
      draftAnswers[el.id] = el.value;
    }
  });

  const projects = data.projects || [];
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

  root.innerHTML = `<div class="grid">${projects.map(p => {
    const dots = [];
    const maxI = Math.min(p.max_iterations || 24, 36);
    const histMap = {};
    (p.history || []).forEach(h => histMap[h.iteration] = h.gate);
    for (let i = 1; i <= maxI; i++) {
      const g = histMap[i] || '';
      dots.push(`<div class="dot ${esc(g)}" title="iter ${i}: ${esc(g || 'pending')}"></div>`);
    }
    const commitsHtml = (p.commits || []).slice(0, 6).map(c =>
      `<div class="commit-row"><span class="commit-hash">${esc(c.hash)}</span><span class="commit-msg">${esc(c.subject)}</span><span class="commit-when">${esc(c.when)}</span></div>`
    ).join('') || `<div style="color:var(--muted)">No commits yet</div>`;

    const auto = p.autonomy || {tier: 'L0', calibration: {}, transition: {}};
    const tier = auto.tier || 'L0';
    const cal = auto.calibration || {};
    const trans = auto.transition || {};
    const gov = p.governed || {};
    const govBadge = gov.enabled
      ? `<span class="gov-badge" title="Workspace: ${esc(gov.workspace || '')}${gov.ticket ? ' · Ticket: ' + esc(gov.ticket) : ''}">⚖ GOVERNED${gov.ticket ? ' · ' + esc(gov.ticket) : ''}</span>`
      : '';

    const tierBtns = ['L0', 'L1', 'L2', 'L3'].map(t =>
      `<button class="btn-xs ${t === tier ? 'active' : ''}" data-action="set-tier" data-project="${esc(p.name)}" data-tier="${t}">${t}</button>`
    ).join('');
    const autoHtml = `<div class="sub-panel">
      <div class="row-between">
        <div>
          <span class="tier-pill tier-${esc(tier)}">${esc(tier)}</span>
          <span class="sub" style="margin-left:6px;">${esc(auto.description || '')}</span>
        </div>
        <div style="display:flex;gap:4px;">${tierBtns}</div>
      </div>
      <div class="sub" style="margin-top:6px;">
        Clean streak: <b>${esc(cal.consecutive_clean_commits ?? 0)}</b> ·
        First-pass review: <b>${cal.review_first_pass_rate != null ? Math.round(cal.review_first_pass_rate * 100) + '%' : 'n/a'}</b> ·
        Next: <b>${esc(trans.action || 'hold')}</b>${trans.recommended_tier && trans.recommended_tier !== tier ? ' → ' + esc(trans.recommended_tier) : ''}
        ${trans.reason ? ` (${esc(trans.reason)})` : ''}
      </div>
    </div>`;

    const nr = p.named_review;
    const nrHtml = nr
      ? `<div class="sub-panel">
          <div class="row-between">
            <div>
              <b>${esc(nr.reviewer || 'Reviewer')}</b>
              <span class="sub">${nr.reviewer_focus ? '· ' + esc(nr.reviewer_focus) : ''}${nr.builder ? ' · builder ' + esc(nr.builder) : ''}</span>
            </div>
            <span class="pill ${esc(nr.verdict || 'PENDING')}">${esc(nr.verdict || 'PENDING')}</span>
          </div>
          ${nr.safety_violation ? `<div class="sub" style="color:var(--red);margin-top:4px;">⚠ Safety / Secret-Sentinel Violation</div>` : ''}
          <div class="sub" style="margin-top:4px;color:var(--text);">${esc(nr.summary || '')}</div>
          ${(nr.findings || []).length ? `<ul class="review-findings">${nr.findings.slice(0, 4).map(f => `<li>${esc(f)}</li>`).join('')}</ul>` : ''}
        </div>`
      : `<div class="sub-panel"><span class="sub">No named reviewer verdict recorded yet.</span></div>`;

    const dr = p.dream || {};
    const dreamHtml = `<div class="sub-panel">
      <div class="row-between" style="margin-bottom:6px;">
        <span class="sub">${dr.exists ? `omega/dream.md (${esc(dr.lines)} lines · ${esc(dr.updated_at || '')})` : 'No dream.md yet'}</span>
        <button class="btn-xs" data-action="dream" data-project="${esc(p.name)}">Run Dream</button>
      </div>
      ${dr.exists ? `<pre class="dream-pre">${esc(dr.content)}</pre>` : `<div class="sub">Run <code>omega dream ${esc(p.name)}</code> or click Run Dream to synthesize cross-day reflections.</div>`}
    </div>`;

    const triageItems = p.founder_triage || [];
    const qHtml = triageItems.length
      ? `<div class="questions">
          <div class="row-between" style="margin-bottom:6px;">
            <div class="section-title" style="color:#c8b6ff;margin:0;">Founder-Proxy Triage (${triageItems.length})</div>
            <button class="btn-xs" data-action="triage" data-project="${esc(p.name)}">Re-Triage</button>
          </div>
          ${triageItems.map((t, idx) => {
            const act = String(t.action || 'escalate').toUpperCase();
            const conf = t.confidence != null ? `${Math.round(Number(t.confidence) * 100)}%` : '0%';
            const inputId = `ans-${p.name.replace(/[^a-zA-Z0-9_-]/g, '_')}-${idx}`;
            return `<div class="triage-item">
              <div class="row-between">
                <span>${esc(t.question)}</span>
                <span class="pill ${esc(act)}">${esc(act)} · ${esc(conf)}</span>
              </div>
              ${t.reasoning ? `<div class="sub" style="margin-top:3px;color:#b8a7e8;">${esc(t.reasoning)}</div>` : ''}
              ${t.answer ? `<div class="sub" style="margin-top:3px;color:var(--green);">Proxy suggestion: ${esc(t.answer)}</div>` : ''}
              <div class="triage-input">
                <input id="${inputId}" type="text" placeholder="Type founder decision..." value="${esc(draftAnswers[inputId] !== undefined ? draftAnswers[inputId] : (t.answer || ''))}" ${draftAnswers[inputId] !== undefined ? 'data-dirty="1"' : ''} />
                <button class="btn-xs" data-action="answer" data-project="${esc(p.name)}" data-index="${esc(t.index ?? idx)}" data-input-id="${inputId}" data-question="${esc(t.question)}">Answer</button>
              </div>
            </div>`;
          }).join('')}
        </div>`
      : '';

    const pt = p.tokens || {};
    const tokHtml = `<div class="tokens-bar">
      <span>Tokens: <b>${fmtTok(pt.total_tokens || 0)}</b></span>
      <span>in ${fmtTok(pt.input_tokens || 0)}</span>
      <span>out ${fmtTok(pt.output_tokens || 0)}</span>
      <span>think ${fmtTok(pt.thinking_tokens || 0)}</span>
      <span>cache ${fmtTok(pt.cache_read_tokens || 0)}</span>
    </div>`;

    return `<div class="card">
      <div class="card-head">
        <div>
          <div class="proj-name">${esc(p.name)} <span class="branch">${esc(p.branch)}</span> ${govBadge}</div>
          <div class="sub">${esc(p.path)}</div>
        </div>
        <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;justify-content:flex-end;">
          <span class="tier-pill tier-${esc(tier)}">${esc(tier)}</span>
          <span class="pill ${esc(p.status)}">${esc(p.status)}</span>
          <span class="pill ${esc(p.last_gate)}">${esc(p.last_gate)}</span>
        </div>
      </div>
      <div class="goal">${esc(p.goal)}</div>
      <div>
        <div class="section-title">Iterations (${esc(p.iteration ?? 0)} / ${esc(p.max_iterations ?? 24)}) · Agents: ${esc(p.agents_spawned ?? 0)}</div>
        <div class="timeline">${dots.join('')}</div>
      </div>
      <div>
        <div class="section-title">Autonomy Tier (L0–L3) &amp; Calibration</div>
        ${autoHtml}
      </div>
      <div>
        <div class="section-title">Named Reviewer Verdict</div>
        ${nrHtml}
      </div>
      <div>
        <div class="section-title">Cross-Day Reflection (dream.md)</div>
        ${dreamHtml}
      </div>
      <div>
        <div class="section-title">Token Telemetry</div>
        ${tokHtml}
      </div>
      <div>
        <div class="section-title">Git Log</div>
        <div class="commits">${commitsHtml}</div>
      </div>
      ${qHtml}
      <div class="card-actions">
        <span class="sub">${p.stop_armed ? '🛑 STOP armed' : (p.running ? `PID ${esc(p.pid ?? '')}` : 'Idle')}</span>
        <div style="display:flex;gap:8px;">
          ${p.running
            ? `<button class="btn-stop" data-action="stop" data-project="${esc(p.name)}">STOP</button>`
            : `<button class="btn-start" data-action="start" data-project="${esc(p.name)}" data-dry-run="false">Start</button>
               <button data-action="start" data-project="${esc(p.name)}" data-dry-run="true">Dry-Run</button>`}
        </div>
      </div>
    </div>`;
  }).join('')}</div>`;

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
async function runSupervise() {
  await fetch('/api/supervise', {
    method:'POST',
    headers:{'X-Omega-CSRF':'1'}
  });
  fetchState();
}

fetchState();
setInterval(fetchState, 3000);
tickClock();
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _send_json(self, payload: dict, status: int = 200) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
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
                        snaps.append(OMEGA.collect_project_snapshot(name, p))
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
