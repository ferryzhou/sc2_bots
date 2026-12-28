"""Interactive Self-Contained HTML Game Coach Viewer (`analysis/coach_viewer.py`).

Generates a zero-dependency interactive HTML coaching report from one or more
`.SC2Replay` files (or pre-computed `game_coach.coach_replay()` report dicts):
  - Multi-game selector tabs (with Matchup, Result, THROW badge, Peak V5)
  - Scrubbable SVG Win-Probability chart (v5 Omniscient vs FoW Live + Turning Point + Missed Lever pins)
  - Live Snapshot Inspector (workers, army, bases, bank, scout_age_sec, Layer 1 & Layer 2 recs)
  - Layer 1 Army Style timeline (Ours vs Opponent + Comp Mismatch pills)
  - Top-3 Actionable Coaching Takeaways + clickable filterable event log

Usage:
    python analysis/coach_viewer.py replay1.SC2Replay [replay2.SC2Replay ...] \
        --out-html /tmp/game_coach_viewer.html
    python analysis/coach_viewer.py --replay-dir /tmp/bench_replays/aa --limit 5 \
        --out-html /tmp/game_coach_viewer.html
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

_ANALYSIS_DIR = str(Path(__file__).resolve().parent)
if _ANALYSIS_DIR not in sys.path:
    sys.path.insert(0, _ANALYSIS_DIR)

import game_coach as gc


_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>SC2 Unified Game Coach — Interactive Viewer</title>
<style>
  :root {
    --bg: #0f172a; --panel: #1e293b; --panel2: #162032; --border: #334155;
    --text: #e2e8f0; --muted: #94a3b8; --accent: #38bdf8;
    --green: #34d399; --amber: #fbbf24; --red: #f87171; --purple: #a78bfa; --orange: #fb923c;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: var(--bg); color: var(--text); line-height: 1.45; }
  header { padding: 16px 24px; border-bottom: 1px solid var(--border); display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; background: #0b1220; }
  header h1 { margin: 0; font-size: 18px; letter-spacing: 0.2px; }
  header .sub { font-size: 12.5px; color: var(--muted); }
  .tabs { display: flex; flex-wrap: wrap; gap: 8px; padding: 12px 24px; background: var(--panel2); border-bottom: 1px solid var(--border); }
  .tab { background: var(--panel); border: 1px solid var(--border); color: var(--text); padding: 7px 12px; border-radius: 8px; cursor: pointer; font-size: 12.5px; display: flex; align-items: center; gap: 7px; transition: all 0.15s; }
  .tab:hover { border-color: var(--accent); }
  .tab.active { background: #1d4ed8; border-color: #60a5fa; color: #fff; font-weight: 600; }
  .badge { font-size: 10.5px; padding: 1px 6px; border-radius: 999px; font-weight: 700; }
  .badge.throw { background: rgba(248,113,113,0.22); color: #fca5a5; border: 1px solid rgba(248,113,113,0.5); }
  .badge.outmacro { background: rgba(251,191,36,0.20); color: #fde68a; border: 1px solid rgba(251,191,36,0.5); }
  .badge.win { background: rgba(52,211,153,0.2); color: #6ee7b7; }
  .badge.loss { background: rgba(148,163,184,0.2); color: #cbd5e1; }
  main { padding: 18px 24px 32px; max-width: 1380px; margin: 0 auto; display: flex; flex-direction: column; gap: 16px; }
  .kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; }
  .kpi { background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 12px 14px; }
  .kpi .lbl { font-size: 11.5px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.5px; }
  .kpi .val { font-size: 21px; font-weight: 700; margin-top: 3px; }
  .kpi .hint { font-size: 11.5px; color: var(--muted); margin-top: 2px; }
  .card { background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 16px 18px; }
  .card h2 { margin: 0 0 10px; font-size: 14.5px; color: #f8fafc; display: flex; align-items: center; justify-content: space-between; }
  .chart-wrap { position: relative; width: 100%; }
  svg.chart { width: 100%; height: auto; display: block; cursor: crosshair; }
  .inspector { margin-top: 12px; background: var(--panel2); border: 1px solid var(--border); border-radius: 10px; padding: 12px 14px; display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 10px; font-size: 12.5px; }
  .ins-item .k { color: var(--muted); font-size: 11px; text-transform: uppercase; }
  .ins-item .v { font-weight: 600; margin-top: 2px; }
  .pill { display: inline-block; padding: 2px 7px; border-radius: 6px; font-size: 11px; font-weight: 600; margin: 2px 3px 2px 0; }
  .pill.EXPAND { background: rgba(52,211,153,0.18); color: #6ee7b7; border: 1px solid rgba(52,211,153,0.4); }
  .pill.HARASS { background: rgba(251,146,60,0.2); color: #fdba74; border: 1px solid rgba(251,146,60,0.45); }
  .pill.FULL_ATTACK { background: rgba(248,113,113,0.22); color: #fca5a5; border: 1px solid rgba(248,113,113,0.45); }
  .pill.SCOUT { background: rgba(167,139,250,0.2); color: #c4b5fd; border: 1px solid rgba(167,139,250,0.45); }
  .pill.UPGRADE { background: rgba(56,189,248,0.2); color: #7dd3fc; border: 1px solid rgba(56,189,248,0.45); }
  .pill.COMP { background: rgba(251,191,36,0.18); color: #fde68a; border: 1px solid rgba(251,191,36,0.45); }
  .style-track { display: flex; height: 28px; border-radius: 6px; overflow: hidden; margin: 6px 0; border: 1px solid var(--border); }
  .style-seg { display: flex; align-items: center; justify-content: center; font-size: 10.5px; font-weight: 700; color: #fff; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; padding: 0 4px; border-right: 1px solid rgba(15,23,42,0.4); cursor: pointer; }
  .grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
  .macro-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
  .macro-box { background: var(--panel2); border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; }
  .macro-hdr { display: flex; align-items: center; justify-content: space-between; font-size: 12px; font-weight: 600; margin-bottom: 6px; color: #f8fafc; gap: 6px; flex-wrap: wrap; }
  .macro-hdr .mini-leg { font-size: 10.5px; color: var(--muted); font-weight: 400; }
  @media (max-width: 900px) { .grid2, .macro-grid { grid-template-columns: 1fr; } }
  .takeaway { background: var(--panel2); border-left: 3px solid var(--accent); padding: 10px 12px; border-radius: 6px; margin-bottom: 9px; font-size: 13px; }
  .takeaway .cat { font-size: 10.5px; font-weight: 700; color: var(--accent); letter-spacing: 0.4px; }
  .bar-row { display: flex; align-items: center; gap: 10px; margin: 7px 0; font-size: 12.5px; }
  .bar-lbl { width: 105px; font-weight: 600; }
  .bar-bg { flex: 1; background: var(--panel2); height: 14px; border-radius: 7px; overflow: hidden; }
  .bar-fill { height: 100%; border-radius: 7px; }
  .filters { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 10px; }
  .fbtn { background: var(--panel2); border: 1px solid var(--border); color: var(--muted); padding: 4px 10px; border-radius: 6px; font-size: 11.5px; cursor: pointer; }
  .fbtn.active { background: #0284c7; border-color: #38bdf8; color: #fff; font-weight: 600; }
  .ev-list { max-height: 290px; overflow-y: auto; display: flex; flex-direction: column; gap: 6px; }
  .ev-row { background: var(--panel2); border: 1px solid var(--border); border-radius: 7px; padding: 7px 10px; font-size: 12px; cursor: pointer; display: flex; justify-content: space-between; align-items: center; gap: 8px; }
  .ev-row:hover { border-color: var(--accent); }
  .fight-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 10px; }
  .fight-card { background: var(--panel2); border: 1px solid var(--border); border-left: 4px solid var(--muted); border-radius: 8px; padding: 9px 11px; font-size: 12px; cursor: pointer; transition: border-color 0.15s; }
  .fight-card:hover { border-color: var(--accent); }
  .fight-card.DISASTER { border-left-color: var(--red); }
  .fight-card.BAD_TRADE { border-left-color: var(--orange); }
  .fight-card.WON_FIGHT { border-left-color: var(--green); }
  .fight-top { display: flex; justify-content: space-between; align-items: center; gap: 6px; margin-bottom: 4px; }
  .zone { font-size: 10px; padding: 1px 6px; border-radius: 5px; font-weight: 700; background: #0f172a; border: 1px solid var(--border); color: var(--muted); }
  .zone.HOME { color: #fca5a5; border-color: rgba(248,113,113,0.45); }
  .zone.ENEMY { color: #6ee7b7; border-color: rgba(52,211,153,0.45); }
  .legend { display: flex; flex-wrap: wrap; gap: 12px; font-size: 11.5px; color: var(--muted); }
  .leg-dot { display: inline-block; width: 10px; height: 10px; border-radius: 50%; margin-right: 4px; vertical-align: middle; }
  .hdr-actions { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; justify-content: flex-end; }
  .hdr-btn { display: inline-flex; align-items: center; gap: 4px; padding: 4px 9px; border-radius: 6px; font-size: 11px; font-weight: 600; text-decoration: none; border: 1px solid var(--border); background: var(--bg); color: var(--accent); }
  .hdr-btn:hover { border-color: var(--accent); background: rgba(56,189,248,0.12); }
  .hdr-btn.primary { background: rgba(56,189,248,0.15); border-color: rgba(56,189,248,0.5); color: #7dd3fc; }
  .mm-wrap { display: grid; grid-template-columns: 360px 1fr; gap: 16px; align-items: start; }
  @media (max-width: 820px) { .mm-wrap { grid-template-columns: 1fr; } }
  .mm-canvas { width: 100%; max-width: 360px; height: auto; display: block; background: #070d1a; border: 1px solid var(--border); border-radius: 10px; }
  .mm-ctrl { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 10px; }
  .mm-btn { background: rgba(56,189,248,0.16); color: #7dd3fc; border: 1px solid rgba(56,189,248,0.45); border-radius: 6px; padding: 5px 12px; font-size: 12px; font-weight: 700; cursor: pointer; }
  .mm-btn:hover { background: rgba(56,189,248,0.28); }
  .mm-slider { flex: 1; min-width: 140px; accent-color: #38bdf8; cursor: pointer; }
  .mm-feed { background: var(--bg); border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; font-size: 12px; line-height: 1.5; max-height: 220px; overflow-y: auto; }
</style>
</head>
<body>
<header>
  <div>
    <h1>SC2 Unified Post-Game Coach</h1>
    <div class="sub">v5 Omniscient + FoW Win-Prob · Combat P(win) · Live 2D Minimap · Macro Telemetry</div>
  </div>
  <div style="text-align:right;">
    <div class="sub" id="headerMeta"></div>
    <div class="hdr-actions" id="headerActions"></div>
  </div>
</header>
<div class="tabs" id="gameTabs"></div>
<main>
  <div class="kpis" id="kpiStrip"></div>

  <div class="card">
    <h2>
      <span>1. Win-Probability Trajectory &amp; Missed High-EV Levers <span style="font-weight:400;color:var(--muted);font-size:12px;">(hover/tap any chart to scrub all charts + 2D minimap together)</span></span>
      <div class="legend">
        <span><span class="leg-dot" style="background:#38bdf8"></span>v5 Omniscient</span>
        <span><span class="leg-dot" style="background:#93c5fd"></span>FoW Live</span>
        <span><span class="leg-dot" style="background:#f59e0b"></span>Combat P(win)</span>
        <span><span class="leg-dot" style="background:#f87171"></span>Turning Point</span>
        <span><span class="leg-dot" style="background:#34d399"></span>EXPAND</span>
        <span><span class="leg-dot" style="background:#fb923c"></span>HARASS</span>
        <span><span class="leg-dot" style="background:#ef4444"></span>FULL_ATTACK</span>
        <span><span class="leg-dot" style="background:#a78bfa"></span>SCOUT</span>
      </div>
    </h2>
    <div class="chart-wrap">
      <svg id="wpChart" class="chart" viewBox="0 0 1100 300"></svg>
    </div>
    <div class="inspector" id="snapshotInspector"></div>
  </div>

  <div class="card">
    <h2>
      <span>2. Built-In 2D Tactical Minimap &amp; Combat Zoom-In <span style="font-weight:400;color:var(--muted);font-size:12px;">(click any Fight Card below to zoom in &amp; inspect participating armies)</span></span>
      <div class="legend">
        <span><span class="leg-dot" style="background:#38bdf8"></span>Ours</span>
        <span><span class="leg-dot" style="background:#f472b6"></span>Opponent</span>
        <span><span class="leg-dot" style="background:#fbbf24"></span>Worker</span>
      </div>
    </h2>
    <div class="mm-wrap">
      <div>
        <canvas id="minimapCanvas" class="mm-canvas" width="360" height="320"></canvas>
        <div style="font-size:10.5px;color:var(--muted);margin-top:6px;line-height:1.4;">
          Shapes: <strong>●</strong> Core · <strong>◆</strong> Heavy/Tech · <strong>▲</strong> Air · <strong>★</strong> Caster · <strong>×</strong> Worker &nbsp;|&nbsp; Solid = Alive · Ring = Killed
        </div>
      </div>
      <div>
        <div class="mm-ctrl">
          <button class="mm-btn" id="mmPlayBtn" onclick="toggleMinimapPlay()">▶ Play</button>
          <button class="mm-btn" id="mmZoomBtn" onclick="toggleCombatZoom()" style="background:rgba(251,191,36,0.16);color:#fcd34d;border-color:rgba(251,191,36,0.45);">🔍 Zoom Combat</button>
          <select id="mmSpeed" onchange="setMinimapSpeed(this.value)" style="background:var(--bg);color:var(--text);border:1px solid var(--border);border-radius:6px;padding:4px 7px;font-size:12px;">
            <option value="1">1x</option>
            <option value="2">2x</option>
            <option value="4" selected>4x</option>
            <option value="8">8x</option>
            <option value="16">16x</option>
          </select>
          <input type="range" id="mmSlider" class="mm-slider" min="0" max="600" value="180" oninput="onMinimapSlide(this.value)" />
          <strong id="mmTimeLbl" style="color:var(--amber);font-size:13px;min-width:84px;text-align:right;">3:00</strong>
          <label style="font-size:11.5px;color:var(--muted);display:flex;align-items:center;gap:4px;cursor:pointer;">
            <input type="checkbox" id="mmHeatmap" onchange="renderMinimap(REPORTS[curGameIdx])" /> Heatmap
          </label>
        </div>
        <div class="mm-feed" id="mmFeed"></div>
      </div>
    </div>
  </div>

  <div class="card">
    <h2>
      <span>2. Synchronized Macro Telemetry (Ours vs Opponent)</span>
      <div class="legend">
        <span><span class="leg-dot" style="background:#38bdf8"></span>Ours (solid)</span>
        <span><span class="leg-dot" style="background:#f472b6"></span>Opponent (dashed)</span>
        <span><span class="leg-dot" style="background:#f87171"></span>Turning Point</span>
      </div>
    </h2>
    <div class="macro-grid">
      <div class="macro-box">
        <div class="macro-hdr"><span>Army Value (min + gas)</span><span class="mini-leg" id="armyValReadout"></span></div>
        <svg id="armyChart" class="chart" viewBox="0 0 540 175"></svg>
      </div>
      <div class="macro-box">
        <div class="macro-hdr"><span>Workers</span><span class="mini-leg" id="workersReadout"></span></div>
        <svg id="workersChart" class="chart" viewBox="0 0 540 175"></svg>
      </div>
      <div class="macro-box">
        <div class="macro-hdr"><span>Economy (Income / min)</span><span class="mini-leg" id="incomeReadout"></span></div>
        <svg id="incomeChart" class="chart" viewBox="0 0 540 175"></svg>
      </div>
      <div class="macro-box">
        <div class="macro-hdr">
          <div class="filters" style="margin:0;" id="extraMetricTabs"></div>
          <span class="mini-leg" id="extraReadout"></span>
        </div>
        <svg id="extraChart" class="chart" viewBox="0 0 540 175"></svg>
      </div>
    </div>
  </div>

  <div class="card">
    <h2>3. Layer 1 Army Style Timeline &amp; Recommended Counter-Transitions</h2>
    <div id="styleTimeline"></div>
  </div>

  <div class="card">
    <h2>4. Fight-by-Fight Combat Breakdown &amp; Win/Loss Reasons <span style="font-weight:400;color:var(--muted);font-size:12px;">(click any fight to jump charts to that timestamp)</span></h2>
    <div id="combatInsights" style="margin-bottom:10px;display:flex;flex-direction:column;gap:4px;"></div>
    <div class="fight-grid" id="combatGrid"></div>
  </div>

  <div class="grid2">
    <div class="card">
      <h2>4a. Top-3 Actionable Coaching Takeaways &amp; Missed Impact</h2>
      <div id="takeawaysBox"></div>
      <div style="margin-top:14px;" id="missedBars"></div>
    </div>
    <div class="card">
      <h2>4b. Coaching Event Log <span style="font-weight:400;color:var(--muted);font-size:12px;">(click row to jump)</span></h2>
      <div class="filters" id="eventFilters"></div>
      <div class="ev-list" id="eventList"></div>
    </div>
  </div>
</main>

<script>
const REPORTS = __REPORTS_JSON__;
const LV_COLORS = { EXPAND: "#34d399", HARASS: "#fb923c", FULL_ATTACK: "#ef4444", SCOUT: "#a78bfa", UPGRADE: "#38bdf8" };
const STYLE_PALETTE = ["#2563eb", "#059669", "#7c3aed", "#d97706", "#dc2626", "#0891b2", "#be185d", "#4f46e5"];

let curGameIdx = 0;
let curSnapIdx = 0;
let curFilter = "ALL";
let curPlaySec = 180;
let mmPlaying = false;
let mmSpeed = 4;
let mmTimer = null;
let zoomFightIdx = null;

function fmtRes(won) { return won === true ? "WIN" : (won === false ? "LOSS" : "GAME"); }
function fmtSec(s) { const m = Math.floor(s / 60), r = Math.floor(s % 60); return `${m}:${r < 10 ? '0' : ''}${r}`; }

function stopMinimapPlay() {
  mmPlaying = false;
  if (mmTimer) { clearInterval(mmTimer); mmTimer = null; }
  const btn = document.getElementById("mmPlayBtn");
  if (btn) btn.textContent = "▶ Play";
}

function renderTabs() {
  const wrap = document.getElementById("gameTabs");
  wrap.innerHTML = "";
  REPORTS.forEach((rep, i) => {
    const btn = document.createElement("button");
    btn.className = "tab" + (i === curGameIdx ? " active" : "");
    const cp = rep.coached_player;
    const res = fmtRes(cp.won);
    const taBadge = rep.throw_analysis || {};
    const throwBadge = rep.summary.was_throw
      ? `<span class="badge throw">THROW</span>`
      : (taBadge.throw_type === "OUTMACROED" ? `<span class="badge outmacro">OUTMACRO'D</span>` : "");
    const resBadge = `<span class="badge ${cp.won === true ? 'win' : 'loss'}">${res}</span>`;
    btn.innerHTML = `<span>${cp.name} (${rep.matchup}) · ${rep.duration_str}</span>${resBadge}${throwBadge}`;
    btn.onclick = () => {
      stopMinimapPlay();
      curGameIdx = i;
      curSnapIdx = 0;
      curFilter = "ALL";
      zoomFightIdx = null;
      const tpT = rep.turning_point ? rep.turning_point.t_start : (rep.timeline[0]?.t || 180);
      curPlaySec = tpT;
      renderAll();
    };
    wrap.appendChild(btn);
  });
}

function renderKPIs(rep) {
  const sm = rep.summary, tp = rep.turning_point, cp = rep.coached_player, opp = rep.opponent;
  document.getElementById("headerMeta").textContent = `${rep.replay} · ${cp.name} (${cp.race}) vs ${opp.name} (${opp.race})`;
  const actBox = document.getElementById("headerActions");
  if (actBox) {
    const playerUrl = rep.replay_player_url || "https://ferryzhou.github.io/web-apps/sc2-replay-player/";
    const gzPlayerUrl = rep.replay_player_gz_url || (rep.frames_gz_url ? `${playerUrl}?gz=${encodeURIComponent(rep.frames_gz_url)}` : null);
    let btns = gzPlayerUrl
      ? `<a class="hdr-btn primary" href="${gzPlayerUrl}" target="_blank" rel="noopener">⚡ Watch HD Replay ↗</a>`
      : `<a class="hdr-btn primary" href="${playerUrl}" target="_blank" rel="noopener">2D Mini Replay Player ↗</a>`;
    if (rep.frames_gz_url) {
      btns += `<a class="hdr-btn" href="${rep.frames_gz_url}" target="_blank" rel="noopener">Download .gz ⬇</a>`;
    }
    if (rep.match_url) {
      btns += `<a class="hdr-btn" href="${rep.match_url}" target="_blank" rel="noopener">AI Arena Match #${rep.match_id || ''} ↗</a>`;
    }
    if (rep.replay_url) {
      btns += `<a class="hdr-btn" href="${rep.replay_url}" target="_blank" rel="noopener">Download .SC2Replay ⬇</a>`;
    }
    actBox.innerHTML = btns;
  }
  const ta = rep.throw_analysis || {};
  const peakLbl = sm.win_prob_domain === "bot" ? "Peak Win Prob (v5-bot)" : "Peak Win Prob (v5)";
  const sustTxt = (typeof sm.sustained_peak_v5 === "number")
    ? ` (sust ${(sm.sustained_peak_v5 * 100).toFixed(0)}%)`
    : "";
  const throwHint = ta.is_throw
    ? `${ta.throw_type === "MODEL_BLINDSPOT" ? "Blind-Spot" : "Real Throw"}: ${ta.throw_reason}${sustTxt}`
    : (ta.throw_type === "OUTMACROED"
      ? `Out-macro'd: ${ta.throw_reason}${sustTxt}`
      : (ta.paper_tiger_lead
        ? `Paper-Tiger: combat P(win) ${Math.round((ta.p_fight_at_peak || 0) * 100)}%${sustTxt}`
        : `at ${sm.peak_time}${sustTxt} -> final ${(sm.final_v5 * 100).toFixed(1)}%`));
  const peakColor = sm.was_throw
    ? (ta.throw_type === "MODEL_BLINDSPOT" ? "var(--amber)" : "var(--red)")
    : (ta.throw_type === "OUTMACROED" ? "var(--amber)" : "var(--accent)");
  const items = [
    { lbl: peakLbl, val: `${(sm.peak_v5 * 100).toFixed(1)}%`, hint: throwHint, color: peakColor },
    { lbl: "Turning Point Swing", val: `${tp.delta_v5_pp > 0 ? '+' : ''}${tp.delta_v5_pp.toFixed(1)} pp`, hint: `${tp.window_str} (bank ${Math.round(tp.bank_at_end)})`, color: tp.delta_v5_pp <= -15 ? "var(--red)" : "var(--text)" },
    { lbl: "Comp Mismatches", val: sm.n_comp_mismatches, hint: "Layer 1 style transition alerts", color: sm.n_comp_mismatches > 0 ? "var(--amber)" : "var(--green)" },
    { lbl: "Missed High-EV Levers", val: sm.n_missed_levers, hint: "Layer 2 positive-lift windows", color: sm.n_missed_levers > 0 ? "var(--orange)" : "var(--green)" },
    { lbl: "Unforced Gate Errors", val: sm.n_unforced_errors, hint: `Stale intel (>=90s): ${sm.n_stale_intel_windows}x`, color: sm.n_unforced_errors > 0 ? "var(--red)" : "var(--green)" },
  ];
  document.getElementById("kpiStrip").innerHTML = items.map(it => `
    <div class="kpi"><div class="lbl">${it.lbl}</div><div class="val" style="color:${it.color}">${it.val}</div><div class="hint">${it.hint}</div></div>
  `).join("");
}

function renderChart(rep) {
  const svg = document.getElementById("wpChart");
  const tl = rep.timeline;
  const W = 1100, H = 310, padL = 52, padR = 24, padT = 18, padB = 34;
  const tMin = tl[0].t, tMax = Math.max(tl[tl.length - 1].t, tMin + 60);
  const xOf = t => padL + ((t - tMin) / (tMax - tMin)) * (W - padL - padR);
  const yOf = p => padT + (1 - p) * (H - padT - padB);

  let html = "";
  // Grid lines
  for (let pct = 0; pct <= 100; pct += 25) {
    const y = yOf(pct / 100);
    html += `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="${pct === 50 ? '#64748b' : '#1e293b'}" stroke-dasharray="${pct === 50 ? '4,4' : ''}" stroke-width="1"/>`;
    html += `<text x="${padL - 8}" y="${y + 4}" fill="#94a3b8" font-size="11" text-anchor="end">${pct}%</text>`;
  }
  const stepMin = (tMax - tMin) > 720 ? 120 : 60;
  for (let sec = Math.ceil(tMin / 60) * 60; sec <= tMax; sec += stepMin) {
    const x = xOf(sec);
    html += `<line x1="${x}" y1="${padT}" x2="${x}" y2="${H - padB}" stroke="#1e293b" stroke-width="1"/>`;
    html += `<text x="${x}" y="${H - 12}" fill="#94a3b8" font-size="11" text-anchor="middle">${Math.floor(sec/60)}:00</text>`;
  }

  // Turning point band
  const tp = rep.turning_point;
  const x1 = xOf(tp.t_start), x2 = xOf(tp.t_end);
  html += `<rect x="${x1}" y="${padT}" width="${Math.max(4, x2 - x1)}" height="${H - padT - padB}" fill="rgba(248,113,113,0.18)" stroke="rgba(248,113,113,0.45)" stroke-width="1"/>`;

  // Lines
  const ptsV5 = tl.map(r => `${xOf(r.t).toFixed(1)},${yOf(r.v5).toFixed(1)}`).join(" ");
  const ptsFoW = tl.map(r => `${xOf(r.t).toFixed(1)},${yOf(r.v_fow).toFixed(1)}`).join(" ");
  const hasCombat = tl.some(r => r.p_combat !== undefined && r.p_combat !== null);
  if (hasCombat) {
    const ptsCmb = tl.map(r => `${xOf(r.t).toFixed(1)},${yOf(r.p_combat ?? 0.5).toFixed(1)}`).join(" ");
    html += `<polyline points="${ptsCmb}" fill="none" stroke="#f59e0b" stroke-width="2.2" opacity="0.92"/>`;
  }
  html += `<polyline points="${ptsFoW}" fill="none" stroke="#93c5fd" stroke-width="2" stroke-dasharray="6,4" opacity="0.85"/>`;
  html += `<polyline points="${ptsV5}" fill="none" stroke="#38bdf8" stroke-width="3"/>`;

  // Missed lever pins
  const byT = {};
  tl.forEach((r, idx) => byT[r.t] = { r, idx });
  rep.missed_levers.forEach(m => {
    const hit = byT[m.t];
    if (!hit) return;
    const cx = xOf(m.t), cy = yOf(hit.r.v5);
    const col = LV_COLORS[m.lever] || "#cbd5e1";
    html += `<circle cx="${cx}" cy="${cy}" r="5.5" fill="${col}" stroke="#0f172a" stroke-width="1.5"><title>${m.time_str}: Missed ${m.lever} (+${m.lift_pp} pp)</title></circle>`;
  });

  // Scrubber cursor
  const cur = tl[curSnapIdx] || tl[0];
  const sx = xOf(cur.t);
  html += `<line id="scrubLine" x1="${sx}" y1="${padT}" x2="${sx}" y2="${H - padB}" stroke="#fbbf24" stroke-width="1.5" stroke-dasharray="3,3"/>`;
  if (hasCombat && cur.p_combat !== undefined && cur.p_combat !== null) {
    html += `<circle cx="${sx}" cy="${yOf(cur.p_combat)}" r="4.5" fill="#f59e0b" stroke="#0f172a" stroke-width="1.5"/>`;
  }
  html += `<circle cx="${sx}" cy="${yOf(cur.v5)}" r="6" fill="#fbbf24" stroke="#0f172a" stroke-width="2"/>`;

  svg.innerHTML = html;
  bindScrub(svg, W, padL, padR, tl, xOf);
}

let curExtraMetric = "bases";

function bindScrub(svg, W, padL, padR, tl, xOf) {
  const scrub = (clientX) => {
    const rect = svg.getBoundingClientRect();
    const mx = ((clientX - rect.left) / rect.width) * W;
    let bestI = 0, bestD = 1e9;
    tl.forEach((r, idx) => {
      const d = Math.abs(xOf(r.t) - mx);
      if (d < bestD) { bestD = d; bestI = idx; }
    });
    if (bestI !== curSnapIdx) {
      curSnapIdx = bestI;
      const rep = REPORTS[curGameIdx];
      curPlaySec = tl[bestI].t;
      renderChart(rep);
      renderMacroCharts(rep);
      renderInspector(rep);
      renderMinimap(rep);
    }
  };
  svg.onmousemove = svg.onclick = (e) => scrub(e.clientX);
  svg.ontouchmove = svg.ontouchstart = (e) => { if (e.touches[0]) scrub(e.touches[0].clientX); };
}

function renderDualChart(svgId, rep, ourKey, oppKey, ourColor, opts = {}) {
  const svg = document.getElementById(svgId);
  if (!svg) return;
  const tl = rep.timeline;
  const W = 540, H = 175, padL = 46, padR = 14, padT = 12, padB = 26;
  const tMin = tl[0].t, tMax = Math.max(tl[tl.length - 1].t, tMin + 60);
  const xOf = t => padL + ((t - tMin) / (tMax - tMin)) * (W - padL - padR);

  const vals = tl.flatMap(r => [Number(r[ourKey] || 0), Number(r[oppKey] || 0)]);
  const rawMax = Math.max(...vals, opts.minMax || 1);
  const yMax = opts.step ? Math.ceil(rawMax) : Math.ceil(rawMax * 1.12);
  const yOf = v => padT + (1 - v / Math.max(yMax, 1e-6)) * (H - padT - padB);

  let html = "";
  const nTicks = opts.step ? Math.min(yMax, 6) : 4;
  for (let k = 0; k <= nTicks; k++) {
    const val = (yMax * k) / Math.max(nTicks, 1);
    const y = yOf(val);
    const lbl = val >= 1000 ? `${(val / 1000).toFixed(1)}k` : `${Math.round(val)}`;
    html += `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="#1e293b" stroke-width="1"/>`;
    html += `<text x="${padL - 6}" y="${y + 3.5}" fill="#94a3b8" font-size="10" text-anchor="end">${lbl}</text>`;
  }
  const stepMin = (tMax - tMin) > 720 ? 180 : 120;
  for (let sec = Math.ceil(tMin / 60) * 60; sec <= tMax; sec += stepMin) {
    const x = xOf(sec);
    html += `<line x1="${x}" y1="${padT}" x2="${x}" y2="${H - padB}" stroke="#1e293b" stroke-width="1"/>`;
    html += `<text x="${x}" y="${H - 8}" fill="#94a3b8" font-size="10" text-anchor="middle">${Math.floor(sec/60)}m</text>`;
  }

  const tp = rep.turning_point;
  const x1 = xOf(tp.t_start), x2 = xOf(tp.t_end);
  html += `<rect x="${x1}" y="${padT}" width="${Math.max(3, x2 - x1)}" height="${H - padT - padB}" fill="rgba(248,113,113,0.16)" stroke="rgba(248,113,113,0.38)" stroke-width="1"/>`;

  const ptsOpp = tl.map(r => `${xOf(r.t).toFixed(1)},${yOf(Number(r[oppKey] || 0)).toFixed(1)}`).join(" ");
  const ptsOur = tl.map(r => `${xOf(r.t).toFixed(1)},${yOf(Number(r[ourKey] || 0)).toFixed(1)}`).join(" ");
  html += `<polyline points="${ptsOpp}" fill="none" stroke="#f472b6" stroke-width="2" stroke-dasharray="5,3" opacity="0.85"/>`;
  html += `<polyline points="${ptsOur}" fill="none" stroke="${ourColor}" stroke-width="2.5"/>`;

  const cur = tl[curSnapIdx] || tl[0];
  const sx = xOf(cur.t);
  html += `<line x1="${sx}" y1="${padT}" x2="${sx}" y2="${H - padB}" stroke="#fbbf24" stroke-width="1.3" stroke-dasharray="3,3"/>`;
  html += `<circle cx="${sx}" cy="${yOf(Number(cur[ourKey] || 0))}" r="4.5" fill="${ourColor}" stroke="#0f172a" stroke-width="1.5"/>`;
  html += `<circle cx="${sx}" cy="${yOf(Number(cur[oppKey] || 0))}" r="4" fill="#f472b6" stroke="#0f172a" stroke-width="1.5"/>`;

  svg.innerHTML = html;
  bindScrub(svg, W, padL, padR, tl, xOf);
}

function renderMacroCharts(rep) {
  const cur = rep.timeline[curSnapIdx] || rep.timeline[0];
  renderDualChart("armyChart", rep, "army_val", "opp_army_val", "#38bdf8", { minMax: 500 });
  document.getElementById("armyValReadout").textContent = `${Math.round(cur.army_val || 0)} vs ${Math.round(cur.opp_army_val || 0)}`;

  renderDualChart("workersChart", rep, "workers", "opp_workers", "#34d399", { minMax: 20 });
  document.getElementById("workersReadout").textContent = `${cur.workers || 0} vs ${cur.opp_workers || 0}`;

  renderDualChart("incomeChart", rep, "income", "opp_income", "#fbbf24", { minMax: 500 });
  document.getElementById("incomeReadout").textContent = `${Math.round(cur.income || 0)} vs ${Math.round(cur.opp_income || 0)}`;

  const extraOpts = [
    { id: "bases", label: "Bases", our: "bases", opp: "opp_bases", col: "#a78bfa", step: true, minMax: 4 },
    { id: "bank", label: "Bank", our: "bank", opp: "opp_bank", col: "#fb923c", step: false, minMax: 500 },
    { id: "tech", label: "Tech Val", our: "tech_val", opp: "opp_tech_val", col: "#60a5fa", step: false, minMax: 500 },
  ];
  document.getElementById("extraMetricTabs").innerHTML = extraOpts.map(o =>
    `<button class="fbtn ${curExtraMetric === o.id ? 'active' : ''}" onclick="setExtraMetric('${o.id}')">${o.label}</button>`
  ).join("");
  const active = extraOpts.find(o => o.id === curExtraMetric) || extraOpts[0];
  renderDualChart("extraChart", rep, active.our, active.opp, active.col, { step: active.step, minMax: active.minMax });
  document.getElementById("extraReadout").textContent = `${Math.round(cur[active.our] || 0)} vs ${Math.round(cur[active.opp] || 0)}`;
}

function setExtraMetric(id) {
  curExtraMetric = id;
  renderMacroCharts(REPORTS[curGameIdx]);
}

function renderInspector(rep) {
  const r = rep.timeline[curSnapIdx] || rep.timeline[0];
  const recPills = (r.rec_levers || []).map(lv => `<span class="pill ${lv}">${lv}</span>`).join("") || `<span style="color:var(--muted)">BUILD_ARMY only</span>`;
  const obsList = r.obs_levers ? Object.entries(r.obs_levers).filter(([,v]) => v === 1).map(([k]) => `<span class="pill ${k}">${k}</span>`).join("") : "";
  const obsHtml = obsList || `<span style="color:var(--muted)">None</span>`;
  document.getElementById("snapshotInspector").innerHTML = `
    <div class="ins-item"><div class="k">Timestamp</div><div class="v" style="color:var(--amber);font-size:15px;">${r.time_str}</div></div>
    <div class="ins-item"><div class="k">Win Prob (v5 / FoW / Combat)</div><div class="v">${(r.v5*100).toFixed(1)}% / ${(r.v_fow*100).toFixed(1)}% / <span style="color:#f59e0b">${r.p_combat !== undefined && r.p_combat !== null ? (r.p_combat*100).toFixed(1)+'%' : 'n/a'}</span></div></div>
    <div class="ins-item"><div class="k">Workers / Bases</div><div class="v">${r.workers} vs ${r.opp_workers} (${r.bases}b vs ${r.opp_bases ?? '?'}b)</div></div>
    <div class="ins-item"><div class="k">Income (Ours / Opp)</div><div class="v">${Math.round(r.income || 0)} / ${Math.round(r.opp_income || 0)}</div></div>
    <div class="ins-item"><div class="k">Army Val (Ours / Opp)</div><div class="v">${Math.round(r.army_val)} / ${Math.round(r.opp_army_val)}</div></div>
    <div class="ins-item"><div class="k">Tech Val (Ours / Opp)</div><div class="v">${Math.round(r.tech_val || 0)} / ${Math.round(r.opp_tech_val || 0)}</div></div>
    <div class="ins-item"><div class="k">Bank / SQ / SB%</div><div class="v">${Math.round(r.bank)} / ${Math.round(r.sq || 0)} / ${(r.supply_block_frac*100).toFixed(0)}%</div></div>
    <div class="ins-item"><div class="k">Scout Age</div><div class="v" style="color:${r.scout_age_sec >= 90 ? 'var(--red)' : 'var(--text)'}">${r.scout_age_sec}s</div></div>
    <div class="ins-item"><div class="k">Layer 1 Style (Rec)</div><div class="v">${r.our_style} ${r.rec_style !== r.our_style ? `-> <span style="color:var(--amber)">${r.rec_style} (+${r.comp_gap_pp}pp)</span>` : '<span style="color:var(--green)">(aligned)</span>'}</div></div>
    <div class="ins-item"><div class="k">Layer 2 Recommended</div><div class="v">${recPills}</div></div>
    <div class="ins-item"><div class="k">Actual Actions (30s)</div><div class="v">${obsHtml}</div></div>
  `;
}

function renderStyleTimeline(rep) {
  const tl = rep.timeline;
  const allStyles = [...new Set(tl.flatMap(r => [r.our_style, r.opp_style]))].sort();
  const colorOf = st => STYLE_PALETTE[allStyles.indexOf(st) % STYLE_PALETTE.length];

  function buildTrack(label, key) {
    const segs = [];
    tl.forEach((r, idx) => {
      if (!segs.length || segs[segs.length - 1].style !== r[key]) {
        segs.push({ style: r[key], count: 1, startIdx: idx, startStr: r.time_str });
      } else {
        segs[segs.length - 1].count++;
      }
    });
    const inner = segs.map(s => {
      const pct = (s.count / tl.length) * 100;
      return `<div class="style-seg" style="width:${pct}%;background:${colorOf(s.style)}" title="${label}: ${s.style} (from ${s.startStr})" onclick="jumpTo(${s.startIdx})">${pct > 9 ? s.style : ''}</div>`;
    }).join("");
    return `<div style="font-size:12px;color:var(--muted);margin-top:6px;">${label}</div><div class="style-track">${inner}</div>`;
  }

  const pills = rep.comp_mismatches.length
    ? rep.comp_mismatches.map(cm => `<span class="pill COMP" style="cursor:pointer" onclick="jumpToTime(${cm.t})">${cm.time_str}: ${cm.our_style} -> ${cm.recommended_style} (+${cm.expected_gain_pp} pp vs ${cm.opp_style})</span>`).join("")
    : `<span style="color:var(--green);font-size:12.5px;">No major composition mismatches detected.</span>`;

  document.getElementById("styleTimeline").innerHTML =
    buildTrack(`Ours (${rep.coached_player.race})`, "our_style") +
    buildTrack(`Opponent (${rep.opponent.race})`, "opp_style") +
    `<div style="margin-top:10px;"><span style="font-size:11.5px;color:var(--muted);margin-right:6px;">Recommended Transitions:</span>${pills}</div>`;
}

function renderTakeawaysAndBars(rep) {
  document.getElementById("takeawaysBox").innerHTML = rep.top_takeaways.length
    ? rep.top_takeaways.map((tk, i) => `<div class="takeaway"><div class="cat">${i+1}. ${tk.category}</div><div>${tk.headline}</div></div>`).join("")
    : `<div class="takeaway">Clean macro game — no major errors flagged.</div>`;

  const ms = rep.missed_lever_summary || {};
  const entries = Object.entries(ms);
  if (!entries.length) {
    document.getElementById("missedBars").innerHTML = `<div style="color:var(--muted);font-size:12.5px;">No missed high-EV lever windows.</div>`;
    return;
  }
  const maxTot = Math.max(...entries.map(([, v]) => v.total_lift_pp), 1);
  document.getElementById("missedBars").innerHTML = `<div style="font-size:12px;color:var(--muted);margin-bottom:6px;">Cumulative Missed Expected Lift by Lever:</div>` +
    entries.map(([lv, info]) => `
      <div class="bar-row">
        <div class="bar-lbl">${lv}</div>
        <div class="bar-bg"><div class="bar-fill" style="width:${(info.total_lift_pp / maxTot) * 100}%;background:${LV_COLORS[lv] || '#38bdf8'}"></div></div>
        <div style="width:92px;text-align:right;font-weight:600;">+${info.total_lift_pp} pp (${info.count}x)</div>
      </div>
    `).join("");
}

function renderEvents(rep) {
  const filters = ["ALL", "MISSED_LEVER", "COMP", "UNFORCED"];
  const labels = { ALL: "All", MISSED_LEVER: "Missed Levers", COMP: "Comp Mismatches", UNFORCED: "Unforced Errors" };
  document.getElementById("eventFilters").innerHTML = filters.map(f =>
    `<button class="fbtn ${curFilter === f ? 'active' : ''}" onclick="setFilter('${f}')">${labels[f]}</button>`
  ).join("");

  const events = [];
  rep.missed_levers.forEach(m => events.push({ t: m.t, time_str: m.time_str, kind: "MISSED_LEVER", badge: m.lever, text: `Missed ${m.lever} (+${m.lift_pp} pp, army ${m.army_val}, V_fow ${(m.v_fow*100).toFixed(0)}%)` }));
  rep.comp_mismatches.forEach(c => events.push({ t: c.t, time_str: c.time_str, kind: "COMP", badge: "COMP", text: `${c.our_style} -> ${c.recommended_style} vs ${c.opp_style} (+${c.expected_gain_pp} pp)` }));
  rep.unforced_errors.forEach(u => events.push({ t: u.t, time_str: u.time_str, kind: "UNFORCED", badge: u.lever, text: u.reason }));
  events.sort((a, b) => a.t - b.t);

  const shown = curFilter === "ALL" ? events : events.filter(e => e.kind === curFilter);
  document.getElementById("eventList").innerHTML = shown.length
    ? shown.map(ev => `<div class="ev-row" onclick="jumpToTime(${ev.t})"><div><span class="pill ${ev.badge}">${ev.badge}</span> ${ev.text}</div><strong style="color:var(--amber)">${ev.time_str}</strong></div>`).join("")
    : `<div style="color:var(--muted);font-size:12.5px;padding:8px;">No events in this category.</div>`;
}

function setFilter(f) { curFilter = f; renderEvents(REPORTS[curGameIdx]); }
function jumpTo(idx) {
  curSnapIdx = idx;
  const rep = REPORTS[curGameIdx];
  curPlaySec = rep.timeline[idx]?.t || curPlaySec;
  renderChart(rep);
  renderMacroCharts(rep);
  renderInspector(rep);
  renderMinimap(rep);
}
function jumpToTime(t) {
  const rep = REPORTS[curGameIdx];
  const tl = rep.timeline;
  let bestI = 0, bestD = 1e9;
  tl.forEach((r, idx) => { const d = Math.abs(r.t - t); if (d < bestD) { bestD = d; bestI = idx; } });
  curSnapIdx = bestI;
  curPlaySec = Math.min(rep.duration_sec || t, t + 6);
  renderChart(rep);
  renderMacroCharts(rep);
  renderInspector(rep);
  renderMinimap(rep);
}

function toggleMinimapPlay() {
  if (mmPlaying) { stopMinimapPlay(); return; }
  const rep = REPORTS[curGameIdx];
  const dur = rep.duration_sec || 600;
  const zf = zoomFightIdx !== null ? (rep.engagements || [])[zoomFightIdx] : null;
  if (zf) {
    const lo = Math.max(0, zf.t_start - 4), hi = Math.min(dur, zf.t_end + 6);
    if (curPlaySec < lo || curPlaySec >= hi - 1) curPlaySec = lo;
  } else if (curPlaySec >= dur - 2) {
    curPlaySec = 0;
  }
  mmPlaying = true;
  const btn = document.getElementById("mmPlayBtn");
  if (btn) btn.textContent = "⏸ Pause";
  mmTimer = setInterval(() => {
    const r = REPORTS[curGameIdx];
    const maxS = r.duration_sec || 600;
    const fz = zoomFightIdx !== null ? (r.engagements || [])[zoomFightIdx] : null;
    curPlaySec += Math.max(0.15, mmSpeed * 0.1);
    if (fz) {
      const lo = Math.max(0, fz.t_start - 4), hi = Math.min(maxS, fz.t_end + 6);
      if (curPlaySec >= hi) curPlaySec = lo;
    } else if (curPlaySec >= maxS) {
      curPlaySec = maxS; stopMinimapPlay();
    }
    syncChartsToSec(r, curPlaySec);
    renderMinimap(r);
  }, 100);
}

function setMinimapSpeed(v) { mmSpeed = Number(v) || 4; }

function onMinimapSlide(val) {
  stopMinimapPlay();
  const rep = REPORTS[curGameIdx];
  curPlaySec = Number(val) || 0;
  syncChartsToSec(rep, curPlaySec);
  renderMinimap(rep);
}

function syncChartsToSec(rep, sec) {
  const tl = rep.timeline;
  let bestI = 0, bestD = 1e9;
  tl.forEach((r, idx) => { const d = Math.abs(r.t - sec); if (d < bestD) { bestD = d; bestI = idx; } });
  if (bestI !== curSnapIdx) {
    curSnapIdx = bestI;
    renderChart(rep);
    renderMacroCharts(rep);
    renderInspector(rep);
  }
}

const UNIT_ABBR = {
  Stalker: "STK", Zealot: "ZLT", Adept: "ADP", Sentry: "SNT", Immortal: "IMM", Colossus: "COL",
  Archon: "ARC", HighTemplar: "HT", DarkTemplar: "DT", Disruptor: "DIS", Phoenix: "PHX",
  VoidRay: "VR", Oracle: "ORC", Carrier: "CAR", Tempest: "TMP", Mothership: "MS", Probe: "PRB",
  Marine: "MRN", Marauder: "MRD", Reaper: "RPR", Medivac: "MDV", SiegeTank: "TNK", SiegeTankSieged: "TNK",
  VikingFighter: "VIK", VikingAssault: "VIK", Liberator: "LIB", LiberatorAG: "LIB", Battlecruiser: "BC",
  Thor: "THR", Banshee: "BNS", Ghost: "GHO", Raven: "RVN", Hellion: "HLN", Hellbat: "HBT",
  Cyclone: "CYC", WidowMine: "WM", WidowMineBurrowed: "WM", SCV: "SCV", MULE: "MUL",
  Zergling: "ZLG", Baneling: "BNG", Roach: "RCH", Ravager: "RAV", Hydralisk: "HYD",
  Lurker: "LRK", LurkerMP: "LRK", LurkerMPBurrowed: "LRK", Mutalisk: "MUT", Corruptor: "COR",
  BroodLord: "BL", Ultralisk: "ULT", Viper: "VIP", Infestor: "INF", Queen: "QN", Drone: "DRN",
};
function unitAbbr(name) {
  if (!name) return "";
  return UNIT_ABBR[name] || name.replace(/[^A-Z]/g, "").slice(0, 3) || name.slice(0, 3).toUpperCase();
}
let lastZoomUnits = [];
let hoverZoomUnit = null;

function drawUnitShape(ctx, px, py, sh, r, isOwn, died, alpha, label) {
  const baseCol = isOwn ? `rgba(56,189,248,${alpha.toFixed(2)})` : `rgba(244,114,182,${alpha.toFixed(2)})`;
  const fillCol = died
    ? (isOwn ? `rgba(248,113,113,${(alpha * 0.35).toFixed(2)})` : `rgba(52,211,153,${(alpha * 0.35).toFixed(2)})`)
    : baseCol;
  ctx.strokeStyle = baseCol;
  ctx.fillStyle = fillCol;
  ctx.lineWidth = died ? 1.8 : 1.2;

  if (sh === 1) {
    ctx.strokeStyle = `rgba(251,191,36,${alpha.toFixed(2)})`;
    ctx.fillStyle = `rgba(251,191,36,${alpha.toFixed(2)})`;
    if (died) {
      ctx.beginPath(); ctx.moveTo(px - r, py - r); ctx.lineTo(px + r, py + r);
      ctx.moveTo(px + r, py - r); ctx.lineTo(px - r, py + r); ctx.stroke();
    } else {
      ctx.fillRect(px - r * 0.7, py - r * 0.7, r * 1.4, r * 1.4);
    }
  } else {
    ctx.beginPath();
    if (sh === 3) {
      ctx.moveTo(px, py - r * 1.25); ctx.lineTo(px + r * 1.15, py + r * 0.95); ctx.lineTo(px - r * 1.15, py + r * 0.95); ctx.closePath();
    } else if (sh === 2) {
      ctx.moveTo(px, py - r * 1.3); ctx.lineTo(px + r * 1.2, py); ctx.lineTo(px, py + r * 1.3); ctx.lineTo(px - r * 1.2, py); ctx.closePath();
    } else if (sh === 4) {
      for (let i = 0; i < 10; i++) {
        const ang = (Math.PI / 5) * i - Math.PI / 2;
        const rad = i % 2 === 0 ? r * 1.4 : r * 0.6;
        const vx = px + Math.cos(ang) * rad, vy = py + Math.sin(ang) * rad;
        if (i === 0) ctx.moveTo(vx, vy); else ctx.lineTo(vx, vy);
      }
      ctx.closePath();
    } else if (sh === 5) {
      ctx.rect(px - r, py - r, r * 2, r * 2);
    } else {
      ctx.arc(px, py, r, 0, Math.PI * 2);
    }
    ctx.fill();
    ctx.stroke();
  }

  if (label && alpha >= 0.4) {
    ctx.font = "bold 8.5px system-ui";
    ctx.textAlign = "center";
    ctx.fillStyle = died ? `rgba(253,230,138,${Math.min(1, alpha + 0.1).toFixed(2)})` : `rgba(241,245,249,${alpha.toFixed(2)})`;
    ctx.fillText(label, px, py - r - 2.5);
    ctx.textAlign = "start";
  }
}

function zoomToFight(idx) {
  stopMinimapPlay();
  const rep = REPORTS[curGameIdx];
  const f = (rep.engagements || [])[idx];
  if (!f) return;
  zoomFightIdx = idx;
  curPlaySec = Math.max(0, f.t_start - 2);
  syncChartsToSec(rep, curPlaySec);
  renderMinimap(rep);
  toggleMinimapPlay();
  document.getElementById("minimapCanvas")?.scrollIntoView({ behavior: "smooth", block: "center" });
}

function toggleCombatZoom() {
  const rep = REPORTS[curGameIdx];
  if (zoomFightIdx !== null) {
    zoomFightIdx = null;
  } else {
    const fights = rep.engagements || [];
    if (!fights.length) return;
    let bestI = 0, bestD = 1e9;
    fights.forEach((f, idx) => {
      const midT = (f.t_start + f.t_end) / 2;
      const d = Math.abs(midT - curPlaySec);
      if (d < bestD) { bestD = d; bestI = idx; }
    });
    zoomFightIdx = bestI;
    curPlaySec = Math.max(0, fights[bestI].t_start - 2);
    syncChartsToSec(rep, curPlaySec);
    if (!mmPlaying) toggleMinimapPlay();
  }
  renderMinimap(rep);
}

function renderMinimap(rep) {
  const cv = document.getElementById("minimapCanvas");
  const feed = document.getElementById("mmFeed");
  const slider = document.getElementById("mmSlider");
  const lbl = document.getElementById("mmTimeLbl");
  const zBtn = document.getElementById("mmZoomBtn");
  if (!cv) return;
  const dur = rep.duration_sec || 600;
  if (slider) { slider.max = dur; slider.value = Math.round(curPlaySec); }
  if (lbl) lbl.textContent = `${fmtSec(curPlaySec)} / ${rep.duration_str}`;

  const fights = rep.engagements || [];
  const zFight = (zoomFightIdx !== null && fights[zoomFightIdx] && fights[zoomFightIdx].cx !== null && fights[zoomFightIdx].cx !== undefined)
    ? fights[zoomFightIdx]
    : null;
  if (zBtn) {
    zBtn.textContent = zFight ? "🗺 Full Map" : "🔍 Zoom Combat";
    zBtn.style.background = zFight ? "rgba(52,211,153,0.2)" : "rgba(251,191,36,0.16)";
    zBtn.style.color = zFight ? "#6ee7b7" : "#fcd34d";
  }

  const ctx = cv.getContext("2d");
  const W = cv.width, H = cv.height;
  ctx.clearRect(0, 0, W, H);
  ctx.fillStyle = "#070d1a";
  ctx.fillRect(0, 0, W, H);

  const mm = rep.minimap;
  if (!mm || !mm.bounds) {
    ctx.fillStyle = "#94a3b8";
    ctx.font = "12px system-ui";
    ctx.fillText("No minimap coordinate data in this replay.", 20, H / 2);
    return;
  }

  let [minX, maxX, minY, maxY] = mm.bounds;
  if (zFight) {
    const rad = 28;
    minX = zFight.cx - rad; maxX = zFight.cx + rad;
    minY = zFight.cy - rad; maxY = zFight.cy + rad;
  }
  const spanX = Math.max(16, maxX - minX), spanY = Math.max(16, maxY - minY);
  const pad = 16;
  const scale = Math.min((W - 2 * pad) / spanX, (H - 2 * pad) / spanY);
  const offX = (W - spanX * scale) / 2;
  const offY = (H - spanY * scale) / 2;
  const sx = x => offX + (x - minX) * scale;
  const sy = y => H - (offY + (y - minY) * scale);

  // Optional SC2-engine terrain layer (elevation + pathing cliffs + ramps), cached per replay
  const cfTer = rep.combat_frames && rep.combat_frames.terrain;
  if (cfTer && cfTer.grid && cfTer.w > 0 && cfTer.h > 0) {
    if (!rep._terrainCanvas) {
      const bin = atob(cfTer.grid);
      const tw = cfTer.w, th = cfTer.h;
      const off = document.createElement("canvas");
      off.width = tw; off.height = th;
      const octx = off.getContext("2d");
      const img = octx.createImageData(tw, th);
      const d = img.data;
      const isPath = (x, y) => (x >= 0 && x < tw && y >= 0 && y < th) ? ((bin.charCodeAt(y * tw + x) & 16) !== 0) : false;
      for (let ry = 0; ry < th; ry++) {
        const imgY = th - 1 - ry;
        for (let rx = 0; rx < tw; rx++) {
          const v = bin.charCodeAt(ry * tw + rx);
          const hNorm = (v & 15) / 15.0;
          const pathable = (v & 16) !== 0;
          const isRamp = (v & 32) !== 0;
          let r, g, b;
          if (pathable) {
            // Low ground (cool dark teal-slate) -> High ground (brighter warm slate-steel)
            r = Math.round(24 + hNorm * 44);
            g = Math.round(37 + hNorm * 52);
            b = Math.round(54 + hNorm * 58);
            if (isRamp) {
              // Subtle amber-ochre highlight on ramps / elevation slopes
              r = Math.min(255, Math.round(r * 0.65 + 210 * 0.35));
              g = Math.min(255, Math.round(g * 0.65 + 165 * 0.35));
              b = Math.min(255, Math.round(b * 0.65 + 95 * 0.35));
            } else if (!isPath(rx - 1, ry) || !isPath(rx + 1, ry) || !isPath(rx, ry - 1) || !isPath(rx, ry + 1)) {
              // Crisp cliff-edge contour along pathable boundary
              r = Math.min(255, r + 18);
              g = Math.min(255, g + 22);
              b = Math.min(255, b + 28);
            }
          } else {
            // Unpathable cliff walls / void
            r = Math.round(9 + hNorm * 11);
            g = Math.round(13 + hNorm * 14);
            b = Math.round(22 + hNorm * 18);
          }
          const idx = (imgY * tw + rx) * 4;
          d[idx] = r; d[idx + 1] = g; d[idx + 2] = b; d[idx + 3] = 255;
        }
      }
      octx.putImageData(img, 0, 0);
      rep._terrainCanvas = off;
    }
    ctx.save();
    ctx.imageSmoothingEnabled = true;
    ctx.drawImage(rep._terrainCanvas, sx(cfTer.x0), sy(cfTer.y0 + cfTer.h), cfTer.w * scale, cfTer.h * scale);
    ctx.restore();
  }

  // Subtle tactical grid
  ctx.strokeStyle = zFight ? "rgba(56,189,248,0.16)" : "rgba(51,65,85,0.28)";
  ctx.lineWidth = 1;
  for (let i = 1; i < 4; i++) {
    ctx.beginPath(); ctx.moveTo((W * i) / 4, 0); ctx.lineTo((W * i) / 4, H); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(0, (H * i) / 4); ctx.lineTo(W, (H * i) / 4); ctx.stroke();
  }

  const t = curPlaySec;
  // Draw structures alive at time t
  (mm.structs || []).forEach(st => {
    const [tb, td, isOwn, kind, x, y] = st;
    if (tb > t || td <= t) return;
    if (x < minX - 4 || x > maxX + 4 || y < minY - 4 || y > maxY + 4) return;
    const px = sx(x), py = sy(y);
    const col = isOwn ? "#38bdf8" : "#f472b6";
    const mult = zFight ? 1.6 : 1.0;
    if (kind === 1) {
      ctx.fillStyle = isOwn ? "rgba(56,189,248,0.22)" : "rgba(244,114,182,0.22)";
      ctx.strokeStyle = col;
      ctx.lineWidth = 2;
      const sz = 6 * mult;
      ctx.fillRect(px - sz, py - sz, sz * 2, sz * 2);
      ctx.strokeRect(px - sz, py - sz, sz * 2, sz * 2);
    } else if (kind === 2) {
      ctx.fillStyle = col;
      const sz = 4 * mult;
      ctx.beginPath();
      ctx.moveTo(px, py - sz); ctx.lineTo(px + sz, py); ctx.lineTo(px, py + sz); ctx.lineTo(px - sz, py);
      ctx.closePath(); ctx.fill();
    } else {
      ctx.fillStyle = isOwn ? "rgba(56,189,248,0.45)" : "rgba(244,114,182,0.45)";
      const sz = 2.4 * mult;
      ctx.fillRect(px - sz, py - sz, sz * 2, sz * 2);
    }
  });

  if (!zFight && mm.mains) {
    ctx.font = "bold 10px system-ui";
    if (mm.mains[0]) { ctx.fillStyle = "#7dd3fc"; ctx.fillText("OURS", sx(mm.mains[0][0]) - 14, sy(mm.mains[0][1]) - 10); }
    if (mm.mains[1]) { ctx.fillStyle = "#f9a8d4"; ctx.fillText("OPP", sx(mm.mains[1][0]) - 10, sy(mm.mains[1][1]) - 10); }
  }

  if (zFight) {
    // Live animated Zoom-In Combat Mode driven by current playhead t!
    lastZoomUnits = [];
    const cf = rep.combat_frames;
    const hasHD = Boolean(cf && cf.frames && cf.frames.length);

    if (hasHD) {
      // HD SC2-Engine Per-Frame Mode: exact unit positions + real HP & Shield bars!
      let bestF = cf.frames[0], bestD = 1e9;
      for (let i = 0; i < cf.frames.length; i++) {
        const d = Math.abs(cf.frames[i][0] - t);
        if (d < bestD) { bestD = d; bestF = cf.frames[i]; }
      }
      const ft = bestF[0];
      const fUnits = bestF[1] || [];
      for (let i = 0; i < fUnits.length; i++) {
        const [isOwn, sh, x, y, hp, hpMax, shd, shdMax, uname] = fUnits[i];
        if (x < minX - 2 || x > maxX + 2 || y < minY - 2 || y > maxY + 2) continue;
        const px = sx(x), py = sy(y);
        const r = sh === 2 || sh === 3 || sh === 4 ? 6.8 : 5.0;
        drawUnitShape(ctx, px, py, sh, r, isOwn === 1, false, 0.96, unitAbbr(uname));
        // Real HP & Protoss Shield bars directly below each unit
        const bw = 18;
        if (hpMax > 0) {
          const hr = Math.max(0, Math.min(1, hp / hpMax));
          ctx.fillStyle = "rgba(15,23,42,0.9)";
          ctx.fillRect(px - bw / 2, py + r + 2, bw, 3);
          ctx.fillStyle = hr > 0.5 ? "#4ade80" : (hr > 0.25 ? "#facc15" : "#ef4444");
          ctx.fillRect(px - bw / 2, py + r + 2, Math.max(1, bw * hr), 3);
        }
        if (shdMax > 0) {
          const sr = Math.max(0, Math.min(1, shd / shdMax));
          ctx.fillStyle = "rgba(15,23,42,0.9)";
          ctx.fillRect(px - bw / 2, py + r + 5.5, bw, 2.2);
          ctx.fillStyle = "#38bdf8";
          ctx.fillRect(px - bw / 2, py + r + 5.5, Math.max(0, bw * sr), 2.2);
        }
        const shTxt = shdMax > 0 ? ` · Shield ${shd}/${shdMax}` : "";
        lastZoomUnits.push({ px, py, text: `${isOwn === 1 ? 'Ours' : 'Opp'} · ${uname} · HP ${hp}/${hpMax}${shTxt} (t=${ft.toFixed(1)}s)` });
      }
    } else {
      // Tracker fallback: nearest UnitPositionsEvent snapshot to t
      const posSnaps = mm.pos_snaps || [];
      let bestPt = null, bestPtDiff = 1e9;
      for (let i = 0; i < posSnaps.length; i++) {
        const pt = posSnaps[i][0];
        const diff = Math.abs(pt - t);
        if (diff < bestPtDiff && diff <= 35) { bestPtDiff = diff; bestPt = pt; }
      }
      if (bestPt !== null) {
        for (let i = 0; i < posSnaps.length; i++) {
          const [pt, isOwn, sh, x, y, uname] = posSnaps[i];
          if (pt !== bestPt) continue;
          if (x < minX - 2 || x > maxX + 2 || y < minY - 2 || y > maxY + 2) continue;
          const px = sx(x), py = sy(y);
          const r = sh === 2 || sh === 3 || sh === 4 ? 6.6 : 4.8;
          drawUnitShape(ctx, px, py, sh, r, isOwn === 1, false, 0.92, unitAbbr(uname));
          lastZoomUnits.push({ px, py, text: `${isOwn === 1 ? 'Ours' : 'Opp'} · ${uname || 'Unit'} (Alive @ ${fmtSec(pt)})` });
        }
      }
    }

    // 2. Draw timed battle deaths up to playhead t (recent <=14s pulse & expand; earlier in this fight stay faint)
    const liveWin = 14;
    let liveOurLost = 0, liveOppLost = 0;
    (mm.deaths || []).forEach(d => {
      const [dt, isOwn, sh, cost, x, y, uname] = d;
      if (dt > t || dt < zFight.t_start - 10) return;
      if (x < minX - 2 || x > maxX + 2 || y < minY - 2 || y > maxY + 2) return;
      if (dt >= zFight.t_start) {
        if (isOwn) liveOurLost += cost; else liveOppLost += cost;
      }
      const px = sx(x), py = sy(y);
      const age = t - dt;
      const baseR = sh === 2 || sh === 3 || sh === 4 ? 6.6 : 5.0;
      if (age <= liveWin) {
        const alpha = Math.max(0.28, 1.0 - age / liveWin);
        drawUnitShape(ctx, px, py, sh, baseR + (age / liveWin) * 4.5, isOwn === 1, true, alpha, hasHD ? "" : unitAbbr(uname));
        if (!hasHD) lastZoomUnits.push({ px, py, text: `${isOwn === 1 ? 'Ours' : 'Opp'} · ${uname || 'Unit'} (Killed @ ${fmtSec(dt)}, ${cost} res)` });
      } else if (!hasHD) {
        drawUnitShape(ctx, px, py, sh, baseR * 0.72, isOwn === 1, true, 0.22, "");
      }
    });

    // Hover tooltip on zoomed canvas
    if (hoverZoomUnit) {
      const tip = hoverZoomUnit.text;
      ctx.font = "bold 10.5px system-ui";
      const tw = ctx.measureText(tip).width + 12;
      const bx = Math.min(W - tw - 6, Math.max(6, hoverZoomUnit.px - tw / 2));
      const by = Math.max(34, hoverZoomUnit.py - 28);
      ctx.fillStyle = "rgba(15,23,42,0.94)";
      ctx.strokeStyle = "#38bdf8";
      ctx.lineWidth = 1;
      ctx.fillRect(bx, by, tw, 19);
      ctx.strokeRect(bx, by, tw, 19);
      ctx.fillStyle = "#f8fafc";
      ctx.fillText(tip, bx + 6, by + 13);
    }

    if (!cv._mmHoverBound) {
      cv._mmHoverBound = true;
      cv.onmousemove = (e) => {
        if (zoomFightIdx === null || !lastZoomUnits.length) return;
        const rect = cv.getBoundingClientRect();
        const mx = ((e.clientX - rect.left) / rect.width) * cv.width;
        const my = ((e.clientY - rect.top) / rect.height) * cv.height;
        let best = null, bestD = 18;
        for (const u of lastZoomUnits) {
          const d = Math.hypot(u.px - mx, u.py - my);
          if (d < bestD) { bestD = d; best = u; }
        }
        if (best !== hoverZoomUnit) {
          hoverZoomUnit = best;
          if (!mmPlaying) renderMinimap(REPORTS[curGameIdx]);
        }
      };
      cv.onmouseleave = () => {
        if (hoverZoomUnit) { hoverZoomUnit = null; if (!mmPlaying) renderMinimap(REPORTS[curGameIdx]); }
      };
    }

    // Zoom badge overlay with live playhead clock & HD/Terrain mode indicator
    const hasTer = Boolean(cfTer && cfTer.grid);
    const badgeTag = hasHD ? (hasTer ? 'HD ENGINE + TERRAIN' : 'HD ENGINE') : '🔍 ZOOM';
    ctx.fillStyle = "rgba(15,23,42,0.9)";
    ctx.fillRect(8, 8, hasTer ? 380 : (hasHD ? 340 : 275), 22);
    ctx.fillStyle = hasHD ? "#4ade80" : "#fcd34d";
    ctx.font = "bold 11px system-ui";
    ctx.fillText(`${badgeTag} ${zFight.window_str} [${zFight.zone}] · t=${fmtSec(t)}`, 14, 23);
    if (hasTer) {
      ctx.fillStyle = "rgba(15,23,42,0.85)";
      ctx.fillRect(W - 188, H - 24, 180, 18);
      ctx.fillStyle = "#182536"; ctx.fillRect(W - 182, H - 19, 9, 9);
      ctx.fillStyle = "#44627e"; ctx.fillRect(W - 170, H - 19, 9, 9);
      ctx.fillStyle = "#94a3b8"; ctx.font = "10px system-ui"; ctx.fillText("Low→High", W - 157, H - 11);
      ctx.fillStyle = "#b5915b"; ctx.fillRect(W - 102, H - 19, 9, 9);
      ctx.fillStyle = "#cbd5e1"; ctx.fillText("Ramp", W - 89, H - 11);
      ctx.fillStyle = "#0b1120"; ctx.strokeStyle = "#475569"; ctx.strokeRect(W - 55, H - 19, 9, 9); ctx.fillRect(W - 55, H - 19, 9, 9);
      ctx.fillStyle = "#94a3b8"; ctx.fillText("Cliff", W - 42, H - 11);
    }

    if (feed) {
      const ourLU = (zFight.our_local_units || []).join(", ") || "none tracked";
      const oppLU = (zFight.opp_local_units || []).join(", ") || "none tracked";
      const net = Math.round(zFight.net_trade || 0);
      const hd = zFight.hd_diag;
      const hdStrip = hd ? `
        <div style="margin:6px 0;padding:7px 9px;background:rgba(74,222,128,0.08);border:1px solid rgba(74,222,128,0.3);border-radius:6px;font-size:11px;">
          <div style="font-weight:700;color:#4ade80;margin-bottom:4px;">⚡ HD ENGINE MICRO &amp; TERRAIN SCORECARD</div>
          <div style="display:flex;flex-wrap:wrap;gap:10px;color:#e2e8f0;">
            <span>Local EHP: <strong>${hd.our_local_ehp}</strong> vs <strong>${hd.opp_local_ehp}</strong> (${hd.our_local_share_pct}% of army)</span>
            <span>Pre-HP: <strong>${hd.our_hp_pct}%</strong> vs ${hd.opp_hp_pct}%</span>
            ${hd.has_terrain ? `<span>High-Ground Δ: <strong style="color:${hd.elev_diff < -1.5 ? '#fca5a5' : (hd.elev_diff > 1.5 ? '#4ade80' : '#e2e8f0')}">${hd.elev_diff >= 0 ? '+' : ''}${hd.elev_diff}</strong> (choke ${hd.our_choke_pct}%)</span>` : ''}
            ${hd.our_active_firing_pct !== null && hd.our_active_firing_pct !== undefined ? `<span>Active Firing: <strong style="color:${hd.our_active_firing_pct < 38 ? '#fca5a5' : '#4ade80'}">${hd.our_active_firing_pct}%</strong>${hd.opp_active_firing_pct !== null && hd.opp_active_firing_pct !== undefined ? ` vs opp ${hd.opp_active_firing_pct}%` : ''}</span>` : ''}
            <span>Trickle: <strong>${hd.trickle_ratio}x</strong></span>
            <span>Spread: <strong>${hd.our_spread}</strong>t</span>
          </div>
          ${(hd.hd_tags && hd.hd_tags.length) ? `<div style="margin-top:5px;display:flex;flex-wrap:wrap;gap:5px;">${hd.hd_tags.map(tg => `<span style="background:rgba(248,113,113,0.2);border:1px solid rgba(248,113,113,0.45);color:#fca5a5;padding:1px 6px;border-radius:4px;font-weight:700;font-size:10px;">${tg}</span>`).join('')}</div>` : ''}
          ${(hd.hd_notes && hd.hd_notes.length) ? `<div style="margin-top:4px;color:#fde68a;">${hd.hd_notes.map(n => `• ${n}`).join('<br>')}</div>` : ''}
        </div>
      ` : "";
      feed.innerHTML = `
        <div style="font-weight:700;color:#fcd34d;margin-bottom:6px;">🔍 Combat Zoom: ${zFight.window_str} [${zFight.zone}] · ${zFight.verdict} (${zFight.trade_ratio}x) · <span style="color:#7dd3fc;">t=${fmtSec(t)}</span></div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:8px;">
          <div style="background:rgba(56,189,248,0.1);border:1px solid rgba(56,189,248,0.35);border-radius:6px;padding:7px;">
            <div style="font-size:10.5px;color:#7dd3fc;font-weight:700;">OUR PARTICIPATING ARMY</div>
            <div style="font-size:14px;font-weight:700;color:var(--text);">${Math.round(zFight.our_local_army_val || 0)} res <span style="font-size:11px;color:var(--amber);">(${Math.round(zFight.our_participation_pct || 0)}% of ${Math.round(zFight.our_army_pre || 0)})</span></div>
            <div style="font-size:11px;color:#cbd5e1;margin-top:3px;">${ourLU}</div>
          </div>
          <div style="background:rgba(244,114,182,0.1);border:1px solid rgba(244,114,182,0.35);border-radius:6px;padding:7px;">
            <div style="font-size:10.5px;color:#f9a8d4;font-weight:700;">OPP PARTICIPATING ARMY</div>
            <div style="font-size:14px;font-weight:700;color:var(--text);">${Math.round(zFight.opp_local_army_val || 0)} res <span style="font-size:11px;color:var(--amber);">(${Math.round(zFight.opp_participation_pct || 0)}% of ${Math.round(zFight.opp_army_pre || 0)})</span></div>
            <div style="font-size:11px;color:#cbd5e1;margin-top:3px;">${oppLU}</div>
          </div>
        </div>
        ${hdStrip}
        <div style="margin-bottom:4px;">Live casualties up to <strong>${fmtSec(t)}</strong>: Lost <strong style="color:#fca5a5">${liveOurLost}</strong> vs Killed <strong style="color:#6ee7b7">${liveOppLost}</strong> &nbsp;|&nbsp; Full fight net: <span style="color:${net >= 0 ? 'var(--green)' : 'var(--red)'};font-weight:700;">${net >= 0 ? '+' : ''}${net}</span></div>
        <div style="font-size:11px;color:#fde68a;">${(zFight.reasons || []).map(r => `• ${r}`).join(" &nbsp; ")}</div>
      `;
    }
    return;
  }

  // Full-Map Playback Mode: show live surviving UnitPositionsEvent army dots + 22s death rings
  const heatmap = document.getElementById("mmHeatmap")?.checked;
  const winSec = 22;
  const ourDead = {}, oppDead = {};
  let ourRes = 0, oppRes = 0;

  if (!heatmap) {
    (mm.pos_snaps || []).forEach(ps => {
      const [pt, isOwn, sh, x, y] = ps;
      if (Math.abs(pt - t) > 20) return;
      drawUnitShape(ctx, sx(x), sy(y), sh, 3.2, isOwn === 1, false, 0.72);
    });
  }

  (mm.deaths || []).forEach(d => {
    const [dt, isOwn, sh, cost, x, y, uname] = d;
    if (dt > t) return;
    const age = t - dt;
    if (!heatmap && age > winSec) return;
    const alpha = heatmap ? 0.28 : Math.max(0.18, 1.0 - age / winSec);
    if (age <= winSec) {
      if (isOwn) { ourDead[uname] = (ourDead[uname] || 0) + 1; ourRes += cost; }
      else { oppDead[uname] = (oppDead[uname] || 0) + 1; oppRes += cost; }
    }
    const r = sh === 2 || sh === 3 || sh === 4 ? 5.2 : (cost >= 150 ? 4.4 : 3.2);
    drawUnitShape(ctx, sx(x), sy(y), sh, r + (heatmap ? 0 : (age / winSec) * 2.5), isOwn === 1, true, alpha);
  });

  if (feed) {
    const fmtTop = obj => Object.entries(obj).sort((a, b) => b[1] - a[1]).slice(0, 6).map(([k, v]) => `${v} ${k}`).join(", ") || "none";
    const net = oppRes - ourRes;
    feed.innerHTML = `
      <div style="font-weight:700;color:var(--text);margin-bottom:5px;">Live 22s Battle Window (${fmtSec(Math.max(0, t - winSec))} – ${fmtSec(t)})</div>
      <div style="margin-bottom:4px;">Lost <strong style="color:#fca5a5">${ourRes}</strong> vs Killed <strong style="color:#6ee7b7">${oppRes}</strong> (<span style="color:${net >= 0 ? 'var(--green)' : 'var(--red)'};font-weight:700;">${net >= 0 ? '+' : ''}${net} net</span>)</div>
      <div style="font-size:11.5px;color:#fca5a5;">Our losses: ${fmtTop(ourDead)}</div>
      <div style="font-size:11.5px;color:#6ee7b7;">Opp losses: ${fmtTop(oppDead)}</div>
      <div style="margin-top:8px;font-size:11px;color:var(--muted);">Tip: Click <strong>🔍 Zoom Combat</strong> or any <strong>Fight Card</strong> below to zoom into the battle with distinct unit shapes &amp; true participating army counts!</div>
    `;
  }
}

function renderCombatBreakdown(rep) {
  const fights = rep.engagements || [];
  const insightsBox = document.getElementById("combatInsights");
  if (insightsBox) {
    const ins = rep.combat_insights || [];
    insightsBox.innerHTML = ins.map(line =>
      `<div style="background:var(--bg);border-left:3px solid var(--accent);border-radius:6px;padding:6px 10px;font-size:12px;color:#e2e8f0;">${line}</div>`
    ).join("");
  }
  const grid = document.getElementById("combatGrid");
  if (!grid) return;
  if (!fights.length) {
    grid.innerHTML = `<div style="color:var(--muted);font-size:12.5px;">No major combat engagements (&gt;=350 res) detected.</div>`;
    return;
  }
  const vCol = { DISASTER: "var(--red)", BAD_TRADE: "var(--orange)", EVEN: "var(--muted)", WON_FIGHT: "var(--green)" };
  grid.innerHTML = fights.map((f, idx) => {
    const netS = f.net_trade >= 0 ? `+${Math.round(f.net_trade)}` : `${Math.round(f.net_trade)}`;
    const ourL = (f.our_top_losses || []).join(", ") || "none";
    const oppL = (f.opp_top_losses || []).join(", ") || "none";
    const reasons = f.reasons || [];
    const reasonCol = f.verdict === "WON_FIGHT" ? "#86efac" : (f.verdict === "EVEN" ? "var(--muted)" : "#fde68a");
    const reasonHtml = reasons.length
      ? `<div style="margin-top:5px;padding-top:5px;border-top:1px solid var(--border);font-size:11px;color:${reasonCol};">` +
        reasons.map(r => `<div>• ${r}</div>`).join("") + `</div>`
      : "";
    const preHtml = (f.our_army_pre !== undefined && f.opp_army_pre !== undefined)
      ? `<div style="font-size:10.5px;color:var(--muted);margin-bottom:2px;">Global army: ${Math.round(f.our_army_pre)} vs ${Math.round(f.opp_army_pre)}${f.p_win_fight !== null && f.p_win_fight !== undefined ? ` | <strong style="color:#93c5fd;">P(win): ${Math.round(f.p_win_fight * 100)}%</strong>` : ""}${f.p_win_fight_fow !== null && f.p_win_fight_fow !== undefined ? ` <span style="color:#a78bfa;">(FoW: ${Math.round(f.p_win_fight_fow * 100)}%)</span>` : ""}</div>`
      : "";
    const localHtml = (f.our_local_army_val !== undefined && f.opp_local_army_val !== undefined)
      ? `<div style="font-size:10.5px;color:#fcd34d;margin-bottom:3px;">Participating army: <strong>${Math.round(f.our_local_army_val)}</strong> (${Math.round(f.our_participation_pct || 0)}%) vs <strong>${Math.round(f.opp_local_army_val)}</strong> (${Math.round(f.opp_participation_pct || 0)}%)</div>`
      : "";
    const gradeMap = {
      MICRO_THROW: ["MICRO THROW", "#f87171"],
      BAD_FIGHT_SELECTION: ["BAD FIGHT", "#fb923c"],
      MICRO_OUTPLAY: ["MICRO OUTPLAY", "#34d399"],
      CLEAN_EXECUTION: ["CLEAN WIN", "#60a5fa"],
    };
    const gInfo = gradeMap[f.combat_grade];
    const gradeHtml = gInfo ? `<span style="display:inline-block;padding:1px 5px;border-radius:4px;font-size:9.5px;font-weight:700;background:rgba(255,255,255,0.08);color:${gInfo[1]};margin-right:4px;">${gInfo[0]}</span>` : "";
    return `
      <div class="fight-card ${f.verdict}" onclick="zoomToFight(${idx})">
        <div class="fight-top">
          <strong style="color:var(--amber)">🔍 ${f.window_str}</strong>
          <div>${gradeHtml}<span class="zone ${f.zone}">${f.zone}</span> <strong style="color:${vCol[f.verdict] || 'var(--text)'};font-size:11px;">${f.verdict} (${f.trade_ratio}x)</strong></div>
        </div>
        <div style="margin-bottom:2px;">Lost <strong>${Math.round(f.our_lost)}</strong> vs Killed <strong>${Math.round(f.opp_lost)}</strong> (<span style="color:${f.net_trade >= 0 ? 'var(--green)' : 'var(--red)'}">${netS} net</span>)</div>
        ${preHtml}
        ${localHtml}
        <div style="font-size:11px;color:#fca5a5;">Lost: ${ourL}</div>
        <div style="font-size:11px;color:#6ee7b7;">Killed: ${oppL}</div>
        ${reasonHtml}
      </div>
    `;
  }).join("");
}

function renderAll() {
  const rep = REPORTS[curGameIdx];
  renderTabs();
  renderKPIs(rep);
  renderChart(rep);
  renderMacroCharts(rep);
  renderInspector(rep);
  renderMinimap(rep);
  renderStyleTimeline(rep);
  renderCombatBreakdown(rep);
  renderTakeawaysAndBars(rep);
  renderEvents(rep);
}

if (REPORTS[0] && REPORTS[0].turning_point) { curPlaySec = REPORTS[0].turning_point.t_start + 15; }
renderAll();
</script>
</body>
</html>
"""


def render_interactive_html(reports: list[dict[str, Any]], out_html: str | Path) -> Path:
    """Write a self-contained interactive HTML coaching viewer for one or more game reports."""
    if not reports:
        raise ValueError("Need at least one coaching report to render HTML viewer.")
    payload = json.dumps(reports, separators=(",", ":")).replace("</", "<\\/")
    html = _HTML_TEMPLATE.replace("__REPORTS_JSON__", payload)
    out_p = Path(out_html)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(html, encoding="utf-8")
    return out_p


def main() -> None:
    ap = argparse.ArgumentParser(description="Generate Interactive HTML SC2 Game Coach Viewer")
    ap.add_argument("replays", nargs="*", help="One or more .SC2Replay paths")
    ap.add_argument("--replay-dir", type=str, default="", help="Directory of .SC2Replay files")
    ap.add_argument("--limit", type=int, default=5, help="Max replays when using --replay-dir")
    ap.add_argument("--player-name", type=str, default=None)
    ap.add_argument("--frames-json", type=str, default="", help="Optional SC2-engine per-frame combat JSON or .json.gz (from render_replay_video.py --export-combat-frames)")
    ap.add_argument("--out-html", type=str, required=True)
    args = ap.parse_args()

    paths = [Path(p) for p in args.replays]
    if args.replay_dir:
        paths.extend(sorted(Path(args.replay_dir).glob("*.SC2Replay"))[: args.limit * 3])

    reports: list[dict[str, Any]] = []
    for rp in paths:
        try:
            if args.frames_json:
                fj: Path | str | None = args.frames_json
            elif rp.with_suffix(".frames.json.gz").exists():
                fj = rp.with_suffix(".frames.json.gz")
            elif rp.with_suffix(".frames.json").exists():
                fj = rp.with_suffix(".frames.json")
            else:
                fj = None
            rep = gc.coach_replay(rp, player_name=args.player_name, frames_json=fj)
            reports.append(rep)
        except Exception:
            continue
        if args.replay_dir and len(reports) >= args.limit:
            break

    if not reports:
        raise SystemExit("No valid replays could be coached.")
    out_p = render_interactive_html(reports, args.out_html)
    print(f"Wrote interactive HTML coach viewer ({len(reports)} game(s)) -> {out_p}")


if __name__ == "__main__":
    main()
