"""Generate an interactive HTML accuracy dashboard and Markdown log from analysis/accuracy_history.json.

Usage:
    python3 analysis/render_accuracy_dashboard.py
    python3 analysis/render_accuracy_dashboard.py --out-html /tmp/accuracy_dashboard.html --out-md docs/MODEL_ACCURACY_LOG.md
"""

from __future__ import annotations

import argparse
import html
import json
import re
from pathlib import Path
from typing import Any

DEFAULT_HISTORY = Path(__file__).resolve().parent / "accuracy_history.json"
DEFAULT_MD = Path(__file__).resolve().parent.parent / "docs" / "MODEL_ACCURACY_LOG.md"

_FAM_META = {
    "v5": ("v5 Value", "t-v5", "#38bdf8"),
    "v5_bot": ("v5-bot (3-18m)", "t-bot", "#f472b6"),
    "fow": ("FoW Value", "t-fow", "#a78bfa"),
    "combat": ("Combat (1,359-rep)", "t-cmb", "#4ade80"),
    "combat_hd": ("Combat HD (30-rep)", "t-hd", "#22d3ee"),
    "policy": ("Policy", "t-pol", "#fbbf24"),
}


def load_accuracy_history(path: str | Path = DEFAULT_HISTORY) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _pr_num(it: dict[str, Any]) -> int:
    digits = re.sub(r"[^0-9]", "", str(it.get("pr", "")))
    return int(digits) if digits else 0


def render_markdown_log(history: dict[str, Any], out_md: str | Path | None = None) -> str:
    """Render a clean GitHub-friendly Markdown accuracy table from `accuracy_history.json`."""
    lines = [
        "# SC2 Analysis — Model Accuracy & Iteration Log",
        "",
        f"> Auto-generated from [`analysis/accuracy_history.json`](../analysis/accuracy_history.json) via `python3 analysis/render_accuracy_dashboard.py` (Updated: `{history.get('updated', '')}`).",
        "",
        "## Current Best Metrics",
        "",
        "| Track | Headline Metric | Delta / Benchmark | Details |",
        "|---|---|---|---|",
    ]
    for k in history.get("kpis", []):
        lines.append(
            f"| **{k['title']}** | **`{k['value']}` {k['unit']}** | {k['delta']} | {k['meta']} |"
        )

    lines += [
        "",
        "## Iteration History (Newest First)",
        "",
        "| PR | Date | Track | Milestone | Primary Metric | Calibration / Aux | What Changed |",
        "|---|---|---|---|---|---|---|",
    ]
    for it in sorted(history.get("iterations", []), key=_pr_num, reverse=True):
        fam_lbl = _FAM_META.get(it["family"], (it["family"], "", ""))[0]
        val_s = f"+{it['value']:.2f} pp" if it["family"] == "policy" else f"{it['value']:.4f}"
        lines.append(
            f"| `{it['pr']}` | {it.get('date', '')} | {fam_lbl} | **{it['label']}** | "
            f"`{val_s}` {it['metric']} | {it['aux']} | {it['change']} |"
        )

    if history.get("design_note"):
        lines += ["", "## Training Loss & Calibration Note", "", history["design_note"], ""]

    md_text = "\n".join(lines)
    if out_md is not None:
        out_p = Path(out_md)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(md_text, encoding="utf-8")
    return md_text


def render_dashboard_html(history: dict[str, Any], out_html: str | Path) -> Path:
    """Render a self-contained interactive HTML accuracy dashboard from `accuracy_history.json`."""
    data_json = json.dumps(history, separators=(",", ":"))
    updated = html.escape(str(history.get("updated", "")))
    design_note = html.escape(str(history.get("design_note", "")))

    kpi_cards = []
    for k in history.get("kpis", []):
        col = _FAM_META.get(k["family"], ("", "", "#38bdf8"))[2]
        kpi_cards.append(
            f'<div class="kpi">'
            f'<div class="lbl">{html.escape(k["title"])}</div>'
            f'<div class="val" style="color:{col};">{html.escape(k["value"])} '
            f'<span style="font-size:13px;font-weight:600;color:var(--muted);">{html.escape(k["unit"])}</span></div>'
            f'<div class="delta">{html.escape(k["delta"])}</div>'
            f'<div class="meta">{html.escape(k["meta"])}</div>'
            f'</div>'
        )
    kpi_html = "\n    ".join(kpi_cards)

    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>SC2 Analysis — Model Accuracy &amp; Iteration Dashboard</title>
<style>
  :root {{
    --bg: #0b1120; --panel: #131c31; --panel2: #19243d; --border: #29354d;
    --text: #e2e8f0; --muted: #94a3b8; --blue: #38bdf8; --green: #4ade80;
    --amber: #fbbf24; --pink: #f472b6; --purple: #a78bfa; --red: #f87171;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; background: var(--bg); color: var(--text); padding: 18px; }}
  .wrap {{ max-width: 1180px; margin: 0 auto; }}
  header {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: baseline; gap: 10px; border-bottom: 1px solid var(--border); padding-bottom: 12px; margin-bottom: 16px; }}
  h1 {{ margin: 0; font-size: 20px; letter-spacing: -0.01em; }}
  .sub {{ font-size: 12.5px; color: var(--muted); }}
  .kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 10px; margin-bottom: 16px; }}
  .kpi {{ background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 12px 14px; }}
  .kpi .lbl {{ font-size: 11px; text-transform: uppercase; letter-spacing: 0.04em; color: var(--muted); font-weight: 700; }}
  .kpi .val {{ font-size: 24px; font-weight: 800; margin: 4px 0 2px; }}
  .kpi .delta {{ font-size: 11.5px; color: var(--green); }}
  .kpi .meta {{ font-size: 11px; color: var(--muted); margin-top: 2px; }}
  .tabs {{ display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 14px; }}
  .tab {{ background: var(--panel); border: 1px solid var(--border); color: var(--muted); padding: 7px 13px; border-radius: 8px; cursor: pointer; font-size: 12.5px; font-weight: 600; transition: all .15s; }}
  .tab:hover {{ border-color: var(--blue); color: var(--text); }}
  .tab.active {{ background: rgba(56,189,248,0.14); border-color: var(--blue); color: #7dd3fc; }}
  .grid {{ display: grid; grid-template-columns: 1.15fr 0.85fr; gap: 14px; margin-bottom: 16px; }}
  @media (max-width: 860px) {{ .grid {{ grid-template-columns: 1fr; }} }}
  .card {{ background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 14px; }}
  .card h2 {{ margin: 0 0 10px; font-size: 14px; color: #f8fafc; display: flex; justify-content: space-between; align-items: center; }}
  .pill {{ font-size: 10.5px; padding: 2px 8px; border-radius: 999px; background: rgba(56,189,248,0.14); color: #7dd3fc; font-weight: 600; }}
  canvas {{ width: 100%; height: 250px; display: block; border-radius: 6px; background: #0d1526; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 12px; }}
  th {{ text-align: left; color: var(--muted); font-weight: 700; font-size: 11px; text-transform: uppercase; letter-spacing: 0.03em; padding: 8px; border-bottom: 1px solid var(--border); }}
  td {{ padding: 8px; border-bottom: 1px solid rgba(41,53,77,0.55); vertical-align: top; }}
  tr:hover td {{ background: rgba(56,189,248,0.04); }}
  .pr {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11px; color: var(--blue); white-space: nowrap; }}
  .num {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-weight: 700; white-space: nowrap; color: var(--green); }}
  .tag {{ display: inline-block; font-size: 10px; font-weight: 700; padding: 1px 6px; border-radius: 4px; }}
  .t-v5 {{ background: rgba(56,189,248,0.16); color: #7dd3fc; }}
  .t-bot {{ background: rgba(244,114,182,0.16); color: #f9a8d4; }}
  .t-fow {{ background: rgba(167,139,250,0.18); color: #c4b5fd; }}
  .t-cmb {{ background: rgba(74,222,128,0.16); color: #86efac; }}
  .t-hd {{ background: rgba(34,211,238,0.16); color: #67e8f9; }}
  .t-pol {{ background: rgba(251,191,36,0.16); color: #fde68a; }}
  .note {{ background: var(--panel2); border-left: 3px solid var(--blue); border-radius: 6px; padding: 10px 12px; font-size: 12px; color: #cbd5e1; line-height: 1.5; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>SC2 Replay Analyzer — Model Accuracy &amp; Iteration Dashboard</h1>
      <div class="sub">Generated from <code>analysis/accuracy_history.json</code> · Online-only 5-Fold GroupKFold benchmarks · 0.0 ULP swap antisymmetry</div>
    </div>
    <div class="pill">Updated: {updated}</div>
  </header>

  <div class="kpis">
    {kpi_html}
  </div>

  <div class="tabs" id="tabs">
    <button class="tab active" data-fam="all">All Tracks Overview</button>
    <button class="tab" data-fam="v5">Omniscient Win Prob (v5)</button>
    <button class="tab" data-fam="fow">Live FoW Value</button>
    <button class="tab" data-fam="combat">Combat Win + HD Engine</button>
    <button class="tab" data-fam="policy">Macro &amp; Style Policy</button>
  </div>

  <div class="grid">
    <div class="card">
      <h2 id="chartTitle">Accuracy Progression Across Iterations <span class="pill">5-Fold GroupKFold</span></h2>
      <canvas id="trendChart" width="660" height="250"></canvas>
    </div>
    <div class="card">
      <h2>Biggest Lever Gains (What Moved the Needle) <span class="pill">Empirical Lift</span></h2>
      <canvas id="liftChart" width="460" height="250"></canvas>
    </div>
  </div>

  <div class="card" style="margin-bottom:14px;">
    <h2>Iteration Changelog &amp; Verified Metrics <span class="pill" id="rowCount"></span></h2>
    <div style="overflow-x:auto;">
      <table>
        <thead>
          <tr><th>Iter</th><th>PR</th><th>Track</th><th>Milestone</th><th>Primary Metric</th><th>Calibration / Aux</th><th>What Changed</th></tr>
        </thead>
        <tbody id="logBody"></tbody>
      </table>
    </div>
  </div>

  <div class="note"><strong>Training Loss &amp; Calibration Note:</strong> {design_note}</div>
</div>
<script>
const HISTORY = {data_json};
const ITERATIONS = (HISTORY.iterations || []).slice().sort((a, b) => {{
  const pa = parseInt(String(a.pr || "0").replace(/[^0-9]/g, ""), 10) || 0;
  const pb = parseInt(String(b.pr || "0").replace(/[^0-9]/g, ""), 10) || 0;
  return pa - pb;
}}).map((r, idx) => ({{ ...r, iter_num: idx + 1 }}));
const LIFTS = HISTORY.lifts || [];
const FAM_META = {{ v5: ["v5 Value", "t-v5", "#38bdf8"], v5_bot: ["v5-bot (3-18m)", "t-bot", "#f472b6"], fow: ["FoW Value", "t-fow", "#a78bfa"], combat: ["Combat (1,359-rep)", "t-cmb", "#4ade80"], combat_hd: ["Combat HD (30-rep)", "t-hd", "#22d3ee"], policy: ["Policy", "t-pol", "#fbbf24"] }};

function drawAxes(ctx, W, H, padL, padR, padT, padB, yLabel, xLabel) {{
  ctx.strokeStyle = "#475569"; ctx.lineWidth = 1.2;
  ctx.beginPath();
  ctx.moveTo(padL, padT); ctx.lineTo(padL, H - padB); ctx.lineTo(W - padR, H - padB);
  ctx.stroke();
  ctx.save();
  ctx.fillStyle = "#f8fafc"; ctx.font = "bold 11px system-ui"; ctx.textAlign = "center";
  ctx.translate(14, padT + (H - padT - padB) / 2);
  ctx.rotate(-Math.PI / 2);
  ctx.fillText(yLabel, 0, 0);
  ctx.restore();
  ctx.fillStyle = "#f8fafc"; ctx.font = "bold 11px system-ui"; ctx.textAlign = "center";
  ctx.fillText(xLabel, padL + (W - padL - padR) / 2, H - 6);
  ctx.textAlign = "left";
}}

function drawTrend(fam) {{
  const cv = document.getElementById("trendChart");
  const ctx = cv.getContext("2d");
  const W = cv.width, H = cv.height;
  ctx.clearRect(0, 0, W, H);
  const padL = 62, padR = 22, padT = 26, padB = 46;
  const cw = W - padL - padR, ch = H - padT - padB;

  if (fam === "all" || fam === "combat" || fam === "v5") {{
    const rawTracks = fam === "all"
      ? ["v5", "v5_bot", "fow", "combat", "combat_hd"]
      : (fam === "v5" ? ["v5", "v5_bot"] : ["combat", "combat_hd"]);
    const tracks = rawTracks.filter(f => ITERATIONS.some(r => r.family === f));
    document.getElementById("chartTitle").innerHTML = fam === "all"
      ? 'Accuracy (AUC) vs. Iteration # <span class="pill">Apples-to-Apples Series</span>'
      : (fam === "v5"
          ? 'Omniscient Win Prob (v5 &amp; v5-bot) vs. Iteration # <span class="pill">Apples-to-Apples Tracks</span>'
          : 'Combat Accuracy (AUC) vs. Iteration # <span class="pill">1,359-Replay Pool</span>');
    const predRows = ITERATIONS.filter(r => tracks.includes(r.family));
    const allVals = predRows.map(r => r.value);
    const minY = Math.max(0.70, Math.min(...allVals) - 0.025);
    const maxY = Math.min(0.95, Math.max(...allVals) + 0.02);
    const xList = fam === "all" ? ITERATIONS.map(r => r.iter_num) : predRows.map((_, i) => i + 1);
    const maxX = Math.max(2, xList.length);
    const sx = idx1 => padL + ((idx1 - 1) / (maxX - 1)) * cw;
    const sy = v => padT + ch - ((v - minY) / Math.max(0.001, maxY - minY)) * ch;

    ctx.strokeStyle = "rgba(51,65,85,0.4)"; ctx.lineWidth = 1;
    for (let k = 0; k <= 5; k++) {{
      const yv = minY + (maxY - minY) * (k / 5);
      const py = sy(yv);
      ctx.beginPath(); ctx.moveTo(padL, py); ctx.lineTo(W - padR, py); ctx.stroke();
      ctx.fillStyle = "#e2e8f0"; ctx.font = "10px ui-monospace"; ctx.textAlign = "right";
      ctx.fillText(yv.toFixed(2), padL - 6, py + 3);
    }}
    ctx.textAlign = "center";
    for (let it = 1; it <= maxX; it++) {{
      const px = sx(it);
      ctx.strokeStyle = "rgba(51,65,85,0.22)";
      ctx.beginPath(); ctx.moveTo(px, padT); ctx.lineTo(px, H - padB); ctx.stroke();
      ctx.fillStyle = "#cbd5e1"; ctx.font = "10px ui-monospace";
      const lbl = fam === "all" ? `#${{it}}` : `Iter ${{it}} (${{predRows[it - 1].pr}})`;
      ctx.fillText(lbl, px, H - padB + 14);
    }}
    ctx.textAlign = "left";
    drawAxes(ctx, W, H, padL, padR, padT, padB, "Accuracy (AUC)", "Iteration #");

    const xOf = (r) => fam === "all" ? r.iter_num : (predRows.indexOf(r) + 1);
    const stepW = Math.min(148, Math.floor(cw / Math.max(1, tracks.length)));
    tracks.forEach((f, si) => {{
      const pts = ITERATIONS.filter(r => r.family === f);
      const col = FAM_META[f][2];
      ctx.strokeStyle = col; ctx.lineWidth = 2.6;
      ctx.beginPath();
      pts.forEach((r, i) => {{
        const px = sx(xOf(r)), py = sy(r.value);
        if (i === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
      }});
      ctx.stroke();
      pts.forEach((r) => {{
        const px = sx(xOf(r)), py = sy(r.value);
        ctx.fillStyle = col; ctx.beginPath(); ctx.arc(px, py, 4.5, 0, Math.PI * 2); ctx.fill();
        ctx.fillStyle = "#f8fafc"; ctx.font = "bold 9.5px ui-monospace"; ctx.textAlign = "center";
        ctx.fillText(r.value.toFixed(4), px, py - 8);
      }});
      ctx.textAlign = "left";
      ctx.fillStyle = col; ctx.fillRect(padL + si * stepW, 7, 10, 10);
      ctx.fillStyle = "#f8fafc"; ctx.font = "10.5px system-ui"; ctx.fillText(FAM_META[f][0], padL + si * stepW + 14, 16);
    }});
    return;
  }}

  const rows = ITERATIONS.filter(r => r.family === fam);
  const col = (FAM_META[fam] || ["", "", "#38bdf8"])[2];
  const isPol = fam === "policy";
  document.getElementById("chartTitle").innerHTML = `${{(FAM_META[fam] || [fam])[0]}} — ${{isPol ? 'DR-ATE Lift' : 'Accuracy (AUC)'}} vs. Iteration # <span class="pill">${{isPol ? '+pp Lift' : 'AUC'}}</span>`;
  const vals = rows.map(r => r.value);
  const minY = isPol ? 0 : Math.max(0.70, Math.min(...vals) - 0.03);
  const maxY = isPol ? Math.max(...vals) * 1.2 : Math.min(0.95, Math.max(...vals) + 0.03);
  const sx = i => padL + (rows.length === 1 ? cw / 2 : (i / (rows.length - 1)) * cw);
  const sy = v => padT + ch - ((v - minY) / Math.max(0.001, maxY - minY)) * ch;

  ctx.strokeStyle = "rgba(51,65,85,0.4)"; ctx.lineWidth = 1;
  for (let k = 0; k <= 4; k++) {{
    const yv = minY + (maxY - minY) * (k / 4);
    const py = sy(yv);
    ctx.beginPath(); ctx.moveTo(padL, py); ctx.lineTo(W - padR, py); ctx.stroke();
    ctx.fillStyle = "#e2e8f0"; ctx.font = "10px ui-monospace"; ctx.textAlign = "right";
    ctx.fillText(isPol ? `+${{yv.toFixed(1)}}` : yv.toFixed(3), padL - 6, py + 3);
  }}
  drawAxes(ctx, W, H, padL, padR, padT, padB, isPol ? "DR-ATE Lift (+pp)" : "Accuracy (AUC)", "Iteration #");

  ctx.strokeStyle = col; ctx.lineWidth = 2.8;
  ctx.beginPath();
  rows.forEach((r, i) => {{
    const px = sx(i), py = sy(r.value);
    if (i === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
  }});
  ctx.stroke();
  rows.forEach((r, i) => {{
    const px = sx(i), py = sy(r.value);
    ctx.fillStyle = col; ctx.beginPath(); ctx.arc(px, py, 5, 0, Math.PI * 2); ctx.fill();
    ctx.fillStyle = "#f8fafc"; ctx.font = "bold 10.5px ui-monospace"; ctx.textAlign = "center";
    ctx.fillText(isPol ? `+${{r.value.toFixed(2)}}pp` : r.value.toFixed(4), px, py - 9);
    ctx.fillStyle = "#cbd5e1"; ctx.font = "10px ui-monospace";
    ctx.fillText(`Iter ${{i + 1}} (${{r.pr}})`, px, H - padB + 14);
  }});
  ctx.textAlign = "left";
}}

function drawLift() {{
  const cv = document.getElementById("liftChart");
  const ctx = cv.getContext("2d");
  const W = cv.width, H = cv.height;
  ctx.clearRect(0, 0, W, H);
  const padL = 162, padR = 76, padT = 14, padB = 14;
  const cw = W - padL - padR, ch = H - padT - padB;
  const rowH = ch / Math.max(1, LIFTS.length);
  const maxG = Math.max(1, ...LIFTS.map(x => x.gain));
  LIFTS.forEach((item, i) => {{
    const y = padT + i * rowH + 6;
    const bh = Math.max(14, rowH - 12);
    const bw = (item.gain / maxG) * cw;
    ctx.fillStyle = "#cbd5e1"; ctx.font = "11px system-ui"; ctx.textAlign = "right";
    ctx.fillText(item.name, padL - 8, y + bh / 2 + 4);
    ctx.fillStyle = item.color || "#38bdf8";
    ctx.fillRect(padL, y, bw, bh);
    ctx.fillStyle = "#f8fafc"; ctx.font = "bold 10.5px ui-monospace"; ctx.textAlign = "left";
    ctx.fillText(`+${{item.gain}} ${{item.unit}}`, padL + bw + 6, y + bh / 2 + 4);
  }});
  ctx.textAlign = "left";
}}

function renderTable(fam) {{
  const rows = fam === "all"
    ? ITERATIONS
    : (fam === "combat"
        ? ITERATIONS.filter(r => r.family === "combat" || r.family === "combat_hd")
        : (fam === "v5"
            ? ITERATIONS.filter(r => r.family === "v5" || r.family === "v5_bot")
            : ITERATIONS.filter(r => r.family === fam)));
  document.getElementById("rowCount").textContent = `${{rows.length}} milestones`;
  document.getElementById("logBody").innerHTML = rows.slice().reverse().map((r, idx, arr) => {{
    const [flbl, fcls] = FAM_META[r.family] || [r.family, "t-v5"];
    const valStr = r.family === "policy" ? `+${{r.value.toFixed(2)}} pp` : r.value.toFixed(4);
    const iterLabel = fam === "all" ? `#${{r.iter_num}}` : `#${{arr.length - idx}}`;
    return `<tr>
      <td class="pr" style="color:#f8fafc;font-weight:700;">${{iterLabel}}</td>
      <td class="pr">${{r.pr}}</td>
      <td><span class="tag ${{fcls}}">${{flbl}}</span></td>
      <td style="font-weight:600;color:#f8fafc;">${{r.label}}</td>
      <td class="num">${{valStr}} <span style="font-weight:400;color:var(--muted);font-size:10.5px;">${{r.metric}}</span></td>
      <td style="color:#cbd5e1;font-size:11.5px;">${{r.aux}}</td>
      <td style="color:#94a3b8;">${{r.change}}</td>
    </tr>`;
  }}).join("");
}}

document.querySelectorAll(".tab").forEach(btn => {{
  btn.onclick = () => {{
    document.querySelectorAll(".tab").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    drawTrend(btn.dataset.fam);
    renderTable(btn.dataset.fam);
  }};
}});
drawTrend("all"); drawLift(); renderTable("all");
</script>
</body>
</html>
"""
    out_p = Path(out_html)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(page, encoding="utf-8")
    return out_p


def main() -> None:
    ap = argparse.ArgumentParser(description="Render SC2 model accuracy dashboard & Markdown log")
    ap.add_argument("--history", type=str, default=str(DEFAULT_HISTORY), help="Path to accuracy_history.json")
    ap.add_argument("--out-md", type=str, default=str(DEFAULT_MD), help="Output Markdown log path")
    ap.add_argument("--out-html", type=str, default="", help="Optional output interactive HTML path")
    args = ap.parse_args()

    hist = load_accuracy_history(args.history)
    if args.out_md:
        render_markdown_log(hist, args.out_md)
        print(f"Wrote Markdown log -> {args.out_md}")
    if args.out_html:
        render_dashboard_html(hist, args.out_html)
        print(f"Wrote HTML dashboard -> {args.out_html}")


if __name__ == "__main__":
    main()
