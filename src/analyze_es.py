"""Generate Interactive HTML Heatmap Viewer & aligned XDF fixups for ES.bin (06A906032ES)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from align_xdf import align_rom_to_xdf
from xdf_parser import parse_xdf, read_item_physical


ROOT = Path(__file__).resolve().parents[1]


def generate_es_dashboard(
    es_path: Optional[Path] = None,
    hj_path: Optional[Path] = None,
    es_xdf_path: Optional[Path] = None,
    hj_xdf_path: Optional[Path] = None,
    out_html_path: Optional[Path] = None,
    realign: bool = False,
) -> None:
    es_bin = es_path or (ROOT / "data" / "ES.bin")
    hj_bin = hj_path or (ROOT / "data" / "Skoda_Octavia_1.8T_06A906032HJ_0261207436_362287.bin")
    es_xdf = es_xdf_path or (ROOT / "reports" / "06A906032ES_aligned.xdf")
    hj_xdf = hj_xdf_path or (ROOT / "reports" / "06A906032HJ_EN_aligned.xdf")
    out_html = out_html_path or (ROOT / "reports" / "es_dashboard.html")

    if realign or not es_xdf.exists():
        align_rom_to_xdf(es_bin, es_xdf, base_xdf_arg="auto", max_shift=2400, verify=True)

    es = es_bin.read_bytes()
    hj = hj_bin.read_bytes()

    es_items, _ = parse_xdf(es_xdf)
    hj_items, _ = parse_xdf(hj_xdf)
    es_by_t = {it.title: it for it in es_items}
    hj_by_t = {it.title: it for it in hj_items}

    key_tables = [
        # Modified maps in ES.bin
        ("LDRXN", "最大目標負荷 (純正ピーク121.0% → 156.1% / 約0.90〜0.95 bar フラットトルク特性)"),
        ("LDRXNZK", "連続ノック時 最大目標負荷 (156.1%へ引き上げ)"),
        ("KFLDIMX", "ブーストPID I項上限 (1100 hPa列の2250〜4500rpmのみ +5.1% 引き上げ)"),
        ("KFLDRL", "N75デューティ線形化マップ (80%列を80.0%に整列・6500rpm@95%を95.0%へ引き上げ)"),
        ("KFZW", "基本点火時期マップ1 (国内ハイオクRON100向けに中〜高負荷域を +1.5°〜+3.0° 進角)"),
        ("KFZWOP", "最適点火角＝トルク効率基準マップ (KFZW進角に合わせ +0.75°〜+3.0° 整合補正)"),
        ("KFMIZUFIL", "Level 1 トルク制限フィルタ前マップ (発進〜1480rpm低速域のみ許容枠を +1.2〜+9.8% 拡大)"),
        ("KFKHFM", "エアフロ脈動・流量微補正マップ (中高負荷全域を +1%〜+2% リッチ/安全側へ補正)"),
        ("NLLM_0_A", "目標アイドル回転数 (日本仕様純正設定: 温間 760→700 rpm)"),
        # Verified 100% stock maps
        ("KFMIRL", "要求トルク→目標充填効率 (純正同一: 最大184.9%のためLDRXN 156%を無改造でカバー)"),
        ("KFMIOP", "最適エンジントルク (純正同一: 負荷軸上限160.0%内にLDRXN 156.1%が完全に収まる設計)"),
        ("KFPED", "アクセルペダル→要求トルク特性 (純正同一)"),
        ("LDDIMNN", "ブーストPID I項下限マージン (純正同一: 全域100%)"),
        ("KFLDRQ0", "ブーストPID Pゲイン (純正同一)"),
        ("KFLDRQ1", "ブーストPID 動的Iゲイン (純正同一)"),
        ("KFDLULS", "オーバーブースト保護診断閾値 (純正同一: 保護有効)"),
        ("LAMFA", "ドライバー要求ラムダ (純正同一)"),
        ("KFLBTS", "部品保護ラムダ (純正同一)"),
        ("KFZW2", "点火時期マップ2 (純正同一)"),
        ("MLHFM", "エアフロ電圧→空気流量特性 (純正同一: 純正MAF対応)"),
        ("TVUB", "インジェクタ無効噴射時間 (純正同一: 純正インジェクタ対応)"),
        ("KFMIZUOF", "Level 1 トルク制限マップ (純正同一)"),
        ("KFMI_UC", "Level 2 監視トルクマップ (純正同一)"),
        ("KFMLDMX", "エアフロ最大流量診断閾値 (純正同一)"),
    ]

    entries: List[Dict[str, Any]] = []
    for t_name, note in key_tables:
        if t_name not in es_by_t or t_name not in hj_by_t:
            continue
        it_es = es_by_t[t_name]
        it_hj = hj_by_t[t_name]
        m_es, x_es, y_es = read_item_physical(it_es, es, use_aligned=False)
        m_hj, x_hj, y_hj = read_item_physical(it_hj, hj, use_aligned=False)
        if len(m_es) != len(m_hj) or len(m_es[0]) != len(m_hj[0]):
            continue
        # Fix display of LDRXNZK X-axis (mesim HN.xdf has 0.1*X instead of 0.25*X on LDRXNZK)
        if t_name == "LDRXNZK" and x_es and max(x_es) < 3000:
            x_es = [round(v * 2.5, 1) for v in x_es]

        fl_es = [v for r in m_es for v in r]
        fl_hj = [v for r in m_hj for v in r]
        df = [m - s for s, m in zip(fl_hj, fl_es)]
        chg = sum(1 for d in df if abs(d) > 1e-4)
        entries.append(
            {
                "title": t_name,
                "kind": "TABLE",
                "description": note,
                "categories": it_es.categories,
                "aligned_address": it_es.hn_address,
                "rows": it_es.row_count,
                "cols": it_es.col_count,
                "units": it_es.units,
                "decimal_places": it_es.decimal_places,
                "changed_cells": chg,
                "total_cells": len(fl_es),
                "stock_min": min(fl_hj),
                "stock_max": max(fl_hj),
                "mod_min": min(fl_es),
                "mod_max": max(fl_es),
                "min_delta": min(df),
                "max_delta": max(df),
                "max_abs_delta": max(abs(d) for d in df),
                "is_changed": chg > 0,
                "badge": f"純正から変更 ({chg}/{len(fl_es)} セル)" if chg > 0 else "純正同一",
                "x_axis": x_es,
                "y_axis": y_es,
                "x_units": it_es.x_axis.units if it_es.x_axis else "",
                "y_units": it_es.y_axis.units if it_es.y_axis else "",
                "stock_matrix": m_hj,
                "mod_matrix": m_es,
            }
        )

    payload_json = json.dumps({"tables": entries}, ensure_ascii=False)
    out_html.parent.mkdir(parents=True, exist_ok=True)
    out_html.write_text(
        f"""<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="UTF-8">
<title>ES.bin (06A906032ES イシカワエンジニアリング Stage 1) 対純正 比較ビューア</title>
<style>
  :root {{
    --bg: #0f172a; --panel: #1e293b; --panel2: #273449; --text: #e2e8f0;
    --muted: #94a3b8; --accent: #10b981; --border: #334155;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background: var(--bg); color: var(--text); font-size: 13px; }}
  header {{ padding: 14px 24px; background: #0b1120; border-bottom: 1px solid var(--border); display: flex; justify-content: space-between; align-items: center; }}
  header h1 {{ margin: 0; font-size: 17px; }}
  .layout {{ display: grid; grid-template-columns: 380px 1fr; height: calc(100vh - 64px); }}
  .sidebar {{ border-right: 1px solid var(--border); overflow-y: auto; padding: 12px; background: #131c2e; }}
  .main {{ overflow-y: auto; padding: 18px 24px; }}
  select {{ width: 100%; padding: 7px 10px; margin-bottom: 10px; background: var(--panel); color: var(--text); border: 1px solid var(--border); border-radius: 6px; }}
  .item {{ padding: 9px 10px; border: 1px solid var(--border); border-radius: 6px; margin-bottom: 7px; cursor: pointer; background: var(--panel); }}
  .item.selected {{ border-color: var(--accent); background: var(--panel2); box-shadow: inset 3px 0 0 var(--accent); }}
  .badge-chg {{ display: inline-block; padding: 2px 6px; border-radius: 4px; font-size: 10px; font-weight: 700; margin-top: 4px; background: rgba(16,185,129,0.2); color: #6ee7b7; border: 1px solid rgba(16,185,129,0.45); }}
  .badge-same {{ display: inline-block; padding: 2px 6px; border-radius: 4px; font-size: 10px; font-weight: 700; margin-top: 4px; background: rgba(148,163,184,0.15); color: #cbd5e1; border: 1px solid rgba(148,163,184,0.3); }}
  .card {{ background: var(--panel); border: 1px solid var(--border); border-radius: 8px; padding: 14px; margin-bottom: 16px; overflow-x: auto; }}
  .card h3 {{ margin: 0 0 10px 0; font-size: 13.5px; color: #6ee7b7; }}
  table.hm {{ border-collapse: collapse; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11.5px; }}
  table.hm th, table.hm td {{ border: 1px solid #334155; padding: 4px 7px; text-align: right; white-space: nowrap; }}
  table.hm th {{ background: #0f172a; color: #94a3b8; }}
</style>
</head>
<body>
<header>
  <div>
    <h1>ES.bin (06A906032ES — イシカワエンジニアリング / NEUSPEED Stage 1) 対純正 比較ビューア</h1>
    <div style="color:var(--muted);font-size:12px;margin-top:2px;">Bosch 0261207208 / SW 1037354893 (1.8L R4/5VT 0001) vs 比較純正 362287.bin (06A906032HJ)</div>
  </div>
</header>
<div class="layout">
  <div class="sidebar">
    <select id="flt" onchange="render()">
      <option value="all">すべて表示 (変更マップ + 純正同一確認マップ)</option>
      <option value="chg">純正から変更されているマップのみ</option>
      <option value="same">純正同一を確認した主要マップのみ</option>
    </select>
    <div id="list"></div>
  </div>
  <div class="main" id="detail"></div>
</div>
<script>
const DATA = {payload_json};
let sel = 0;
function hex5(n) {{ return '0x' + n.toString(16).toUpperCase().padStart(5, '0'); }}
function fmt(v, d) {{ return Number(v).toFixed(Math.min(Math.max(d ?? 2, 0), 3)); }}
function deltaBg(d, m) {{
  if (Math.abs(d) < 1e-5 || m < 1e-9) return 'transparent';
  const a = (0.15 + 0.5 * Math.min(Math.abs(d)/m, 1)).toFixed(2);
  return d > 0 ? `rgba(16,185,129,${{a}})` : `rgba(56,189,248,${{a}})`;
}}
function valBg(v, lo, hi) {{
  if (hi - lo < 1e-9) return 'rgba(16,185,129,0.12)';
  const r = Math.min(Math.max((v - lo)/(hi - lo), 0), 1);
  return `hsla(${{(210 - 190*r).toFixed(0)}}, 75%, 45%, 0.28)`;
}}
function tbl(mat, xAx, yAx, xU, yU, dec, bgFn) {{
  let s = `<table class="hm"><thead><tr><th>${{yU||'Row'}} \\\\ ${{xU||'Col'}}</th>`;
  for (let c=0; c<mat[0].length; c++) s += `<th>${{xAx && xAx[c]!==undefined ? Number(xAx[c]).toFixed(1) : c}}</th>`;
  s += '</tr></thead><tbody>';
  for (let r=0; r<mat.length; r++) {{
    s += `<tr><th>${{yAx && yAx[r]!==undefined ? Number(yAx[r]).toFixed(1) : r}}</th>`;
    for (let c=0; c<mat[r].length; c++) s += `<td style="background:${{bgFn(mat[r][c], r, c)}}">${{fmt(mat[r][c], dec)}}</td>`;
    s += '</tr>';
  }}
  return s + '</tbody></table>';
}}
function render() {{
  const f = document.getElementById('flt').value;
  document.getElementById('list').innerHTML = DATA.tables.map((t, i) => {{
    if (f === 'chg' && !t.is_changed) return '';
    if (f === 'same' && t.is_changed) return '';
    return `<div class="item ${{i===sel?'selected':''}}" onclick="sel=${{i}};render()">
      <div style="display:flex;justify-content:space-between;font-weight:700;">
        <span>${{t.title}}</span><span style="color:#6ee7b7;font-family:monospace;font-size:11px;">${{hex5(t.aligned_address)}} (${{t.rows}}x${{t.cols}})</span>
      </div>
      <div style="color:var(--muted);font-size:11px;margin-top:3px;">${{t.description}}</div>
      <div><span class="${{t.is_changed ? 'badge-chg' : 'badge-same'}}">${{t.badge}}</span></div>
    </div>`;
  }}).join('');
  const t = DATA.tables[sel];
  const all = t.stock_matrix.flat().concat(t.mod_matrix.flat());
  const lo = Math.min(...all), hi = Math.max(...all), md = Math.max(t.max_abs_delta||0, 1e-6);
  const dMat = t.mod_matrix.map((row, r) => row.map((v, c) => v - t.stock_matrix[r][c]));
  document.getElementById('detail').innerHTML = `
    <h2 style="margin:0 0 6px 0;">${{t.title}} <span style="color:#6ee7b7;font-family:monospace;font-size:14px;">@ ${{hex5(t.aligned_address)}}</span></h2>
    <div style="color:var(--muted);margin-bottom:14px;">${{t.description}} | カテゴリ: <b>${{t.categories.join(', ')}}</b> | 単位: <b>${{t.units||'-'}}</b></div>
    <div class="card"><h3>差分 Δ (ES.bin − 比較純正 362287.bin) [${{t.units||'-'}}] — 緑: 増加 / 青: 減少</h3>${{tbl(dMat, t.x_axis, t.y_axis, t.x_units, t.y_units, t.decimal_places, d=>deltaBg(d,md))}}</div>
    <div class="card"><h3>ES.bin (06A906032ES イシカワエンジニアリング) [${{t.units||'-'}}]</h3>${{tbl(t.mod_matrix, t.x_axis, t.y_axis, t.x_units, t.y_units, t.decimal_places, (v,r,c)=>Math.abs(dMat[r][c])>1e-5?valBg(v,lo,hi):'transparent')}}</div>
    <div class="card"><h3>比較純正 362287.bin (06A906032HJ 150hp) [${{t.units||'-'}}]</h3>${{tbl(t.stock_matrix, t.x_axis, t.y_axis, t.x_units, t.y_units, t.decimal_places, v=>valBg(v,lo,hi))}}</div>
  `;
}}
render();
</script>
</body>
</html>""",
        encoding="utf-8",
    )
    print(f"Wrote {out_html} with {len(entries)} interactive maps.")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Generate vs-stock HTML dashboard for 06A906032ES (Stage 1).")
    parser.add_argument("--rom", type=Path, default=ROOT / "data" / "ES.bin", help="Target ES .bin")
    parser.add_argument(
        "--stock",
        type=Path,
        default=ROOT / "data" / "Skoda_Octavia_1.8T_06A906032HJ_0261207436_362287.bin",
        help="Reference stock .bin",
    )
    parser.add_argument("--es-xdf", type=Path, default=ROOT / "reports" / "06A906032ES_aligned.xdf")
    parser.add_argument("--stock-xdf", type=Path, default=ROOT / "reports" / "06A906032HJ_EN_aligned.xdf")
    parser.add_argument("--out-html", type=Path, default=ROOT / "reports" / "es_dashboard.html")
    parser.add_argument("--realign", action="store_true", help="Re-run C167+Viterbi XDF alignment before generating")
    args = parser.parse_args(argv)

    generate_es_dashboard(
        es_path=args.rom,
        hj_path=args.stock,
        es_xdf_path=args.es_xdf,
        hj_xdf_path=args.stock_xdf,
        out_html_path=args.out_html,
        realign=args.realign,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
