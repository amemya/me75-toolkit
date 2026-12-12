"""Generate CSV, Markdown, and Interactive HTML Heatmap Dashboard for ME7.5 ECU Analysis."""

from __future__ import annotations

import argparse
import csv
import html
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from diff_analyzer import analyze_roms
from xdf_parser import read_item_physical


ROOT = Path(__file__).resolve().parents[1]


PRIORITY_UNCHANGED_WATCHLIST = [
    "DSLGRAD",
    "DSLOFS",
    "KFPBRK",
    "KFPBRKNW",
    "KFURL",
    "KFLDRQ0",
    "KFLDRQ1",
    "KFLDRQ2",
    "KFLDRAPP",
    "LDDIMXN",
    "KFPED",
    "MLHFM",
    "KFKHFM",
    "KRKTE",
    "TVUB",
    "FKKVS",
    "TABGBTS",
    "KFZWOP",
    "KFZWOP2",
    "KFMI_UC",
    "KFMPED_UC",
    "KFMDZOF_UC",
]


def write_csv(summary: Dict[str, Any], out_csv: Path) -> None:
    fields = [
        "kind",
        "title",
        "categories",
        "aligned_address_hex",
        "hn_address_hex",
        "alignment_delta",
        "dimensions",
        "changed_cells",
        "total_cells",
        "units",
        "stock_min",
        "stock_max",
        "mod_min",
        "mod_max",
        "min_delta",
        "max_delta",
        "anomalies",
        "description",
    ]
    with out_csv.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for it in summary["changed_items"]:
            w.writerow(
                {
                    "kind": it["kind"],
                    "title": it["title"],
                    "categories": "|".join(it["categories"]),
                    "aligned_address_hex": f"0x{it['aligned_address']:05X}",
                    "hn_address_hex": f"0x{it['hn_address']:05X}",
                    "alignment_delta": it["alignment_delta"],
                    "dimensions": f"{it['rows']}x{it['cols']}",
                    "changed_cells": it["changed_cells"],
                    "total_cells": it["total_cells"],
                    "units": it["units"],
                    "stock_min": round(it["stock_min"], 4),
                    "stock_max": round(it["stock_max"], 4),
                    "mod_min": round(it["mod_min"], 4),
                    "mod_max": round(it["mod_max"], 4),
                    "min_delta": round(it["min_delta"], 4),
                    "max_delta": round(it["max_delta"], 4),
                    "anomalies": " / ".join(it["anomalies"]),
                    "description": it["description"],
                }
            )


def build_html_dashboard(
    res: Dict[str, Any],
    out_html: Path,
    stock_label: str = "06A906032HJ (SW 362287 Stock)",
    mod_label: str = "06A906032EN rom1.bin (SW 363089 Remap)",
    xdf_label: str = "06A906032HN.xdf (C167 + Viterbi Aligned)",
) -> None:
    summary = res["summary"]
    items_by_title = res["items_by_title"]
    stock_buf = res["stock_buf"]
    mod_buf = res["mod_buf"]

    # Export watchlist unchanged items so user can inspect them in the dashboard too
    changed_titles = {x["title"] for x in summary["changed_items"]}
    watchlist_entries: List[Dict[str, Any]] = []
    for t in PRIORITY_UNCHANGED_WATCHLIST:
        if t in changed_titles or t not in items_by_title:
            continue
        it = items_by_title[t]
        stk_m, xs, ys = read_item_physical(it, stock_buf, True)
        sf = [v for r in stk_m for v in r]
        watchlist_entries.append(
            {
                "title": it.title,
                "kind": it.kind,
                "description": it.description,
                "categories": it.categories,
                "hn_address": it.hn_address,
                "aligned_address": it.aligned_address,
                "alignment_delta": it.alignment_delta or 0,
                "rows": it.row_count,
                "cols": it.col_count,
                "units": it.units,
                "decimal_places": it.decimal_places,
                "changed_cells": 0,
                "total_cells": it.row_count * it.col_count,
                "stock_min": min(sf),
                "stock_max": max(sf),
                "mod_min": min(sf),
                "mod_max": max(sf),
                "min_delta": 0.0,
                "max_delta": 0.0,
                "max_abs_delta": 0.0,
                "anomalies": ["純正同一 (確認済み)"],
                "x_axis_stock": xs,
                "x_axis_mod": xs,
                "x_units": it.x_axis.units if it.x_axis else "",
                "y_axis_stock": ys,
                "y_axis_mod": ys,
                "y_units": it.y_axis.units if it.y_axis else "",
                "stock_matrix": stk_m,
                "mod_matrix": stk_m,
                "unchanged_watch": True,
            }
        )

    payload = {
        "meta": {
            "stock_name": stock_label,
            "mod_name": mod_label,
            "xdf_name": xdf_label,
            "total_unique": summary["total_unique_xdf_items"],
            "total_diff_bytes": summary["total_diff_bytes_1mb"],
            "mapped_diff_bytes": summary["xdf_covered_diff_bytes"],
            "unmapped_diff_bytes": summary["unmapped_diff_bytes"],
            "changed_tables": summary["changed_tables_count"],
            "changed_constants": summary["changed_constants_count"],
        },
        "tables": [x for x in summary["changed_items"] if x["kind"] == "TABLE"]
        + [x for x in watchlist_entries if x["kind"] == "TABLE"],
        "constants": [x for x in summary["changed_items"] if x["kind"] == "CONSTANT"]
        + [x for x in watchlist_entries if x["kind"] == "CONSTANT"],
        "unmapped": summary["unmapped_clusters"],
    }

    data_json = json.dumps(payload, ensure_ascii=False)

    html_doc = f"""<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Golf 4 1.8T ME7.5 ECU Diff & Heatmap Dashboard</title>
<style>
  :root {{
    --bg: #0f172a;
    --panel: #1e293b;
    --panel2: #273449;
    --text: #e2e8f0;
    --muted: #94a3b8;
    --accent: #38bdf8;
    --danger: #f43f5e;
    --warn: #f59e0b;
    --ok: #10b981;
    --border: #334155;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: var(--bg); color: var(--text); font-size: 13px;
  }}
  header {{
    padding: 16px 24px; background: #0b1120; border-bottom: 1px solid var(--border);
    display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px;
  }}
  header h1 {{ margin: 0; font-size: 18px; color: #f8fafc; }}
  .stats {{ display: flex; gap: 12px; flex-wrap: wrap; }}
  .stat-pill {{
    background: var(--panel); border: 1px solid var(--border); border-radius: 6px;
    padding: 6px 12px; font-size: 12px;
  }}
  .stat-pill b {{ color: var(--accent); }}
  .tabs {{
    display: flex; gap: 8px; padding: 10px 24px; background: var(--panel); border-bottom: 1px solid var(--border);
  }}
  .tab-btn {{
    background: transparent; color: var(--muted); border: 1px solid var(--border);
    padding: 7px 14px; border-radius: 6px; cursor: pointer; font-weight: 600;
  }}
  .tab-btn.active {{ background: var(--accent); color: #0f172a; border-color: var(--accent); }}
  .layout {{ display: grid; grid-template-columns: 360px 1fr; height: calc(100vh - 115px); }}
  .sidebar {{
    border-right: 1px solid var(--border); overflow-y: auto; padding: 12px; background: #131c2e;
  }}
  .controls {{ display: flex; flex-direction: column; gap: 8px; margin-bottom: 12px; }}
  input, select {{
    background: var(--panel); color: var(--text); border: 1px solid var(--border);
    padding: 7px 10px; border-radius: 6px; width: 100%;
  }}
  .map-item {{
    padding: 9px 10px; border: 1px solid var(--border); border-radius: 6px;
    margin-bottom: 6px; cursor: pointer; background: var(--panel); transition: 0.12s;
  }}
  .map-item:hover {{ border-color: var(--accent); }}
  .map-item.selected {{ border-color: var(--accent); background: var(--panel2); box-shadow: inset 3px 0 0 var(--accent); }}
  .map-title {{ font-weight: 700; color: #f8fafc; display: flex; justify-content: space-between; }}
  .map-sub {{ color: var(--muted); font-size: 11px; margin-top: 3px; }}
  .badge {{
    display: inline-block; padding: 2px 6px; border-radius: 4px; font-size: 10px; font-weight: 700; margin-top: 4px; margin-right: 4px;
  }}
  .badge-danger {{ background: rgba(244,63,94,0.2); color: #fda4af; border: 1px solid rgba(244,63,94,0.4); }}
  .badge-ok {{ background: rgba(16,185,129,0.18); color: #6ee7b7; border: 1px solid rgba(16,185,129,0.4); }}
  .badge-cat {{ background: rgba(56,189,248,0.15); color: #7dd3fc; }}
  .main-pane {{ overflow-y: auto; padding: 18px 24px; }}
  .matrix-grid {{ display: flex; flex-direction: column; gap: 18px; }}
  .matrix-card {{ background: var(--panel); border: 1px solid var(--border); border-radius: 8px; padding: 14px; overflow-x: auto; }}
  .matrix-card h3 {{ margin: 0 0 10px 0; font-size: 14px; color: var(--accent); }}
  table.hm {{ border-collapse: collapse; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11.5px; }}
  table.hm th, table.hm td {{ border: 1px solid #334155; padding: 4px 7px; text-align: right; white-space: nowrap; }}
  table.hm th {{ background: #0f172a; color: #94a3b8; font-weight: 600; }}
  table.list-tbl {{ width: 100%; border-collapse: collapse; font-size: 12px; }}
  table.list-tbl th, table.list-tbl td {{ border-bottom: 1px solid var(--border); padding: 8px 10px; text-align: left; }}
  table.list-tbl th {{ background: #0f172a; position: sticky; top: 0; color: var(--accent); }}
  .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }}
  .hidden {{ display: none !important; }}
</style>
</head>
<body>
<header>
  <div>
    <h1>VW Golf 4 1.8T (AUM / Bosch ME7.5) ECU Binary Diff Dashboard</h1>
    <div style="color:var(--muted);font-size:12px;margin-top:3px;">
      比較: <b>06A906032HJ (362287 純正)</b> vs <b>06A906032EN (rom1.bin 現車)</b> | 定義: <b>06A906032HN.xdf (C167機械語+Viterbi補正済)</b>
    </div>
  </div>
  <div class="stats" id="top-stats"></div>
</header>
<div class="tabs">
  <button class="tab-btn active" onclick="switchTab('tables', this)">変更マップ & 主要監視マップ (ヒートマップ比較)</button>
  <button class="tab-btn" onclick="switchTab('constants', this)">変更定数・コードワード一覧</button>
  <button class="tab-btn" onclick="switchTab('unmapped', this)">XDF未定義バイト差分・チェックサム</button>
</div>

<div id="view-tables" class="layout">
  <div class="sidebar">
    <div class="controls">
      <input type="text" id="tbl-search" placeholder="マップ名・説明・カテゴリで検索 (例: LDR, KFMIRL, LAMFA)..." oninput="renderTableList()">
      <select id="tbl-filter" onchange="renderTableList()">
        <option value="all">すべて表示 (変更マップ + 主要確認済み純正同一マップ)</option>
        <option value="changed" selected>変更ありマップのみ</option>
        <option value="anom">異常値・無効化フラグ検出マップのみ</option>
        <option value="watch">純正同一を確認した重要マップ (GGDSAS/BGSRM/UC等)</option>
      </select>
    </div>
    <div id="tbl-list"></div>
  </div>
  <div class="main-pane" id="tbl-detail"></div>
</div>

<div id="view-constants" class="main-pane hidden" style="height:calc(100vh - 115px);">
  <div style="display:flex;gap:12px;margin-bottom:12px;max-width:720px;">
    <input type="text" id="const-search" placeholder="定数名・カテゴリ・説明で検索 (例: UMDYLDR, EDLDRP, CLA, NMAX)..." oninput="renderConstants()">
    <select id="const-filter" onchange="renderConstants()" style="max-width:260px;">
      <option value="func" selected>制御・診断閾値定数 (DFPMクラス除外)</option>
      <option value="all">全定数 (DFPM/DCLA エラークラス含む)</option>
      <option value="watch">純正同一を確認した重要定数 (DSLGRAD等)</option>
    </select>
  </div>
  <table class="list-tbl">
    <thead>
      <tr>
        <th>アドレス(HJ/EN)</th><th>名前</th><th>カテゴリ</th><th>純正 (HJ)</th><th>現車 (rom1)</th><th>差分</th><th>単位</th><th>説明</th>
      </tr>
    </thead>
    <tbody id="const-tbody"></tbody>
  </table>
</div>

<div id="view-unmapped" class="main-pane hidden" style="height:calc(100vh - 115px);">
  <p style="color:var(--muted);margin-top:0;">
    1MB 全域の差分のうち、補正後 XDF の定義範囲外に残ったバイトクラスタ一覧（ECU品番文字列、McMess領域、チェックサム領域など）です。
  </p>
  <table class="list-tbl">
    <thead>
      <tr>
        <th>アドレス範囲</th><th>サイズ(変更B)</th><th>分類</th><th>直前/直後XDF項目</th><th>C167参照元PC</th><th>純正 HEX / ASCII</th><th>現車 HEX / ASCII</th>
      </tr>
    </thead>
    <tbody id="unmapped-tbody"></tbody>
  </table>
</div>

<script>
const DATA = {data_json};
let selectedTableIdx = 0;

function init() {{
  const m = DATA.meta;
  document.getElementById('top-stats').innerHTML = `
    <div class="stat-pill">総XDF項目: <b>${{m.total_unique}}</b></div>
    <div class="stat-pill">変更マップ: <b>${{m.changed_tables}}</b></div>
    <div class="stat-pill">変更定数: <b>${{m.changed_constants}}</b></div>
    <div class="stat-pill">1MB総差分: <b>${{m.total_diff_bytes}} B</b> (XDFカバー: <b>${{m.mapped_diff_bytes}} B</b>)</div>
  `;
  // Default select LDDIMNN or LDRXN if present
  const pref = DATA.tables.findIndex(t => t.title === 'LDDIMNN');
  if (pref >= 0) selectedTableIdx = pref;
  renderTableList();
  renderTableDetail(DATA.tables[selectedTableIdx]);
  renderConstants();
  renderUnmapped();
}}

function switchTab(tab, btn) {{
  document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  document.getElementById('view-tables').classList.toggle('hidden', tab !== 'tables');
  document.getElementById('view-constants').classList.toggle('hidden', tab !== 'constants');
  document.getElementById('view-unmapped').classList.toggle('hidden', tab !== 'unmapped');
}}

function hex5(n) {{ return '0x' + n.toString(16).toUpperCase().padStart(5, '0'); }}

function renderTableList() {{
  const q = document.getElementById('tbl-search').value.toLowerCase();
  const f = document.getElementById('tbl-filter').value;
  const container = document.getElementById('tbl-list');
  let htmlStr = '';
  DATA.tables.forEach((t, idx) => {{
    const isWatch = !!t.unchanged_watch;
    if (f === 'changed' && isWatch) return;
    if (f === 'watch' && !isWatch) return;
    if (f === 'anom' && (isWatch || !t.anomalies || t.anomalies.length === 0)) return;
    const hay = (t.title + ' ' + t.description + ' ' + t.categories.join(' ') + ' ' + hex5(t.aligned_address)).toLowerCase();
    if (q && !hay.includes(q)) return;

    const badges = t.categories.map(c => `<span class="badge badge-cat">${{c}}</span>`).join('') +
      (t.anomalies || []).map(a => `<span class="badge ${{isWatch ? 'badge-ok' : 'badge-danger'}}">${{a}}</span>`).join('');
    htmlStr += `
      <div class="map-item ${{idx === selectedTableIdx ? 'selected' : ''}}" onclick="selectTable(${{idx}})">
        <div class="map-title">
          <span>${{t.title}}</span>
          <span class="mono" style="color:var(--accent);font-size:11px;">${{hex5(t.aligned_address)}} (${{t.rows}}x${{t.cols}})</span>
        </div>
        <div class="map-sub">${{t.description || '-'}} | 変更: ${{t.changed_cells}}/${{t.total_cells}} セル</div>
        <div>${{badges}}</div>
      </div>`;
  }});
  container.innerHTML = htmlStr || '<div style="color:var(--muted);padding:12px;">該当するマップがありません</div>';
}}

function selectTable(idx) {{
  selectedTableIdx = idx;
  renderTableList();
  renderTableDetail(DATA.tables[idx]);
}}

function fmtNum(v, dec) {{
  const d = Math.min(Math.max(dec ?? 2, 0), 4);
  return Number(v).toFixed(d);
}}

function deltaBg(d, maxAbs) {{
  if (Math.abs(d) < 1e-6 || maxAbs < 1e-9) return 'transparent';
  const ratio = Math.min(Math.abs(d) / maxAbs, 1.0);
  const alpha = (0.15 + 0.50 * ratio).toFixed(2);
  return d > 0 ? `rgba(244, 63, 94, ${{alpha}})` : `rgba(56, 189, 248, ${{alpha}})`;
}}

function valBg(v, vmin, vmax) {{
  if (vmax - vmin < 1e-9) return 'rgba(56, 189, 248, 0.1)';
  const r = Math.min(Math.max((v - vmin) / (vmax - vmin), 0), 1);
  const hue = (210 - 195 * r).toFixed(0);
  return `hsla(${{hue}}, 75%, 45%, 0.28)`;
}}

function buildMatrixTable(mat, xAx, yAx, xU, yU, dec, colorFn) {{
  let s = '<table class="hm"><thead><tr><th>' + (yU || 'Row') + ' \\\\ ' + (xU || 'Col') + '</th>';
  for (let c = 0; c < mat[0].length; c++) {{
    const xv = xAx && xAx[c] !== undefined ? Number(xAx[c]).toFixed(1) : c;
    s += `<th>${{xv}}</th>`;
  }}
  s += '</tr></thead><tbody>';
  for (let r = 0; r < mat.length; r++) {{
    const yv = yAx && yAx[r] !== undefined ? Number(yAx[r]).toFixed(1) : r;
    s += `<tr><th>${{yv}}</th>`;
    for (let c = 0; c < mat[r].length; c++) {{
      const v = mat[r][c];
      const bg = colorFn(v, r, c);
      s += `<td style="background:${{bg}}">${{fmtNum(v, dec)}}</td>`;
    }}
    s += '</tr>';
  }}
  s += '</tbody></table>';
  return s;
}}

function renderTableDetail(t) {{
  if (!t) return;
  const dec = t.decimal_places ?? 2;
  const allVals = t.stock_matrix.flat().concat(t.mod_matrix.flat());
  const vmin = Math.min(...allVals);
  const vmax = Math.max(...allVals);
  const maxAbsD = Math.max(t.max_abs_delta || 0, 1e-6);

  const deltaMat = t.mod_matrix.map((row, r) => row.map((v, c) => v - t.stock_matrix[r][c]));

  const anomHtml = (t.anomalies || []).map(a => `<span class="badge ${{t.unchanged_watch ? 'badge-ok' : 'badge-danger'}}">${{a}}</span>`).join('');
  document.getElementById('tbl-detail').innerHTML = `
    <div style="margin-bottom:14px;">
      <h2 style="margin:0;font-size:18px;">${{t.title}} <span class="mono" style="color:var(--accent);font-size:14px;">@ ${{hex5(t.aligned_address)}}</span>
        <span style="color:var(--muted);font-size:12px;font-weight:normal;">(HN.xdf: ${{hex5(t.hn_address)}}, offset: ${{t.alignment_delta >= 0 ? '+' : ''}}${{t.alignment_delta}} B)</span>
      </h2>
      <div style="color:var(--muted);margin-top:4px;">${{t.description}} | カテゴリ: <b>${{t.categories.join(', ')}}</b> | 単位: <b>${{t.units || '-'}}</b></div>
      <div style="margin-top:6px;">${{anomHtml}}</div>
    </div>
    <div class="matrix-grid">
      <div class="matrix-card">
        <h3>差分 Δ (rom1.bin 現車 − 362287 純正) [${{t.units || '-'}}] — 赤: 増加 / 青: 減少</h3>
        ${{buildMatrixTable(deltaMat, t.x_axis_mod, t.y_axis_mod, t.x_units, t.y_units, dec, (d) => deltaBg(d, maxAbsD))}}
      </div>
      <div class="matrix-card">
        <h3>現車 rom1.bin (06A906032EN) [${{t.units || '-'}}]</h3>
        ${{buildMatrixTable(t.mod_matrix, t.x_axis_mod, t.y_axis_mod, t.x_units, t.y_units, dec, (v, r, c) => Math.abs(t.mod_matrix[r][c] - t.stock_matrix[r][c]) > 1e-6 ? valBg(v, vmin, vmax) : 'transparent')}}
      </div>
      <div class="matrix-card">
        <h3>比較純正 362287.bin (06A906032HJ) [${{t.units || '-'}}]</h3>
        ${{buildMatrixTable(t.stock_matrix, t.x_axis_stock, t.y_axis_stock, t.x_units, t.y_units, dec, (v) => valBg(v, vmin, vmax))}}
      </div>
    </div>
  `;
}}

function renderConstants() {{
  const q = document.getElementById('const-search').value.toLowerCase();
  const f = document.getElementById('const-filter').value;
  let rows = '';
  DATA.constants.forEach(c => {{
    const isWatch = !!c.unchanged_watch;
    const isDfpm = c.categories.every(cat => cat.startsWith('DFPM') || cat === 'DCLA' || cat === 'TC1MOD' || cat === 'TC5MOD');
    if (f === 'func' && (isDfpm || isWatch)) return;
    if (f === 'watch' && !isWatch) return;
    if (f === 'all' && isWatch) return;
    const hay = (c.title + ' ' + c.description + ' ' + c.categories.join(' ') + ' ' + hex5(c.aligned_address)).toLowerCase();
    if (q && !hay.includes(q)) return;
    const d = c.mod_min - c.stock_min;
    const dColor = Math.abs(d) < 1e-6 ? 'var(--ok)' : (d > 0 ? '#fda4af' : '#7dd3fc');
    rows += `<tr>
      <td class="mono">${{hex5(c.aligned_address)}}</td>
      <td><b>${{c.title}}</b></td>
      <td>${{c.categories.join(', ')}}</td>
      <td class="mono">${{fmtNum(c.stock_min, c.decimal_places)}}</td>
      <td class="mono"><b>${{fmtNum(c.mod_min, c.decimal_places)}}</b></td>
      <td class="mono" style="color:${{dColor}}">${{d >= 0 ? '+' : ''}}${{fmtNum(d, c.decimal_places)}}</td>
      <td>${{c.units || ''}}</td>
      <td style="color:var(--muted)">${{c.description}}</td>
    </tr>`;
  }});
  document.getElementById('const-tbody').innerHTML = rows;
}}

function renderUnmapped() {{
  let rows = '';
  DATA.unmapped.forEach(u => {{
    rows += `<tr>
      <td class="mono">${{hex5(u.start_addr)}}..${{hex5(u.end_addr)}}</td>
      <td class="mono">${{u.span_bytes}} B (${{u.changed_bytes}} B)</td>
      <td>${{u.region_type}}</td>
      <td style="font-size:11px;color:var(--muted)">前: ${{u.nearest_xdf_before}}<br>後: ${{u.nearest_xdf_after}}</td>
      <td class="mono" style="font-size:11px;">${{(u.c167_xrefs || []).join('<br>') || '-'}}</td>
      <td class="mono" style="font-size:11px;max-width:260px;word-break:break-all;">${{u.stock_hex}}<br><span style="color:var(--muted)">${{u.stock_ascii}}</span></td>
      <td class="mono" style="font-size:11px;max-width:260px;word-break:break-all;">${{u.mod_hex}}<br><span style="color:var(--accent)">${{u.mod_ascii}}</span></td>
    </tr>`;
  }});
  document.getElementById('unmapped-tbody').innerHTML = rows;
}}

init();
</script>
</body>
</html>
"""
    out_html.write_text(html_doc, encoding="utf-8")


def main(argv: Optional[Sequence[str]] = None) -> int:
    default_stock = ROOT / "data" / "Skoda_Octavia_1.8T_06A906032HJ_0261207436_362287.bin"
    default_mod = ROOT / "data" / "rom1.bin"
    default_xdf = ROOT / "data" / "06A906032HN.xdf"
    default_reports = ROOT / "reports"

    parser = argparse.ArgumentParser(
        description="Generate CSV, JSON, and interactive HTML diff dashboard for Bosch ME7.5 ROMs."
    )
    parser.add_argument("--stock", type=Path, default=default_stock, help="Reference stock .bin")
    parser.add_argument("--mod", type=Path, default=default_mod, help="Target / modified .bin")
    parser.add_argument("--xdf", type=Path, default=default_xdf, help="Base or stock-aligned .xdf")
    parser.add_argument(
        "--prealigned",
        action="store_true",
        help="Treat --xdf as already aligned to --stock (skip Viterbi alignment)",
    )
    parser.add_argument(
        "--mod-xdf",
        type=Path,
        default=None,
        help="Optional pre-aligned .xdf for --mod when comparing across different software builds",
    )
    parser.add_argument(
        "--aligned-xdf-out",
        type=Path,
        default=None,
        help="Optional output path for aligned .xdf (never overwrites existing XDFs unless requested)",
    )
    parser.add_argument("--out-dir", type=Path, default=default_reports, help="Output directory for reports")
    parser.add_argument("--csv-name", default="changed_items.csv", help="Output CSV filename")
    parser.add_argument("--html-name", default="diff_dashboard.html", help="Output HTML filename")
    parser.add_argument("--json-name", default="diff_summary.json", help="Output JSON filename")
    args = parser.parse_args(argv)

    reports_dir = args.out_dir
    reports_dir.mkdir(parents=True, exist_ok=True)

    # Preserve default HJ/EN XDF export only when running with the default HJ stock + HN XDF inputs
    aligned_xdf_out = args.aligned_xdf_out
    if (
        aligned_xdf_out is None
        and not args.prealigned
        and args.stock.resolve() == default_stock.resolve()
        and args.xdf.resolve() == default_xdf.resolve()
    ):
        aligned_xdf_out = ROOT / "xdf" / "06A906032HJ_EN_aligned.xdf"

    res = analyze_roms(
        xdf_path=args.xdf,
        stock_path=args.stock,
        mod_path=args.mod,
        reports_dir=reports_dir,
        aligned_xdf_out=aligned_xdf_out,
        prealigned_xdf=args.prealigned,
        mod_xdf_path=args.mod_xdf,
        out_json_path=reports_dir / args.json_name,
    )
    write_csv(res["summary"], reports_dir / args.csv_name)
    build_html_dashboard(res, reports_dir / args.html_name)
    s = res["summary"]
    print(
        f"Generated reports in {reports_dir}: "
        f"changed_items={s['changed_xdf_items_count']} "
        f"({s['changed_tables_count']} tables, {s['changed_constants_count']} constants), "
        f"mapped_bytes={s['xdf_covered_diff_bytes']}/{s['total_diff_bytes_1mb']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
