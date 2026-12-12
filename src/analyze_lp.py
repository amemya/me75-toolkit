"""Generate Interactive HTML Heatmap Viewer & JSON data for LP.bin (Revo Technik Stage 3)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import struct
from typing import Any, Dict, List, Optional, Sequence

from align_xdf import align_rom_to_xdf
from xdf_parser import parse_xdf, read_item_physical


ROOT = Path(__file__).resolve().parents[1]


def decode_revo_hidden_maps(lp: bytes) -> List[Dict[str, Any]]:
    """Decode Revo Technik's custom hidden maps in 0xFE050..0xFE4CD."""
    zw_x = [round(v * 0.0234375, 2) for v in struct.unpack_from("<12H", lp, 0x13158)]
    zw_y = [round(v * 0.25, 1) for v in struct.unpack_from("<16H", lp, 0x13106)]

    # Base KFZW (0x12102) vs Revo High-Octane KFZW (0xFE050)
    base_kfzw = [
        [round(b * 0.75, 2) for b in struct.unpack_from("<12b", lp, 0x12102 + r * 12)]
        for r in range(16)
    ]
    revo_kfzw = [
        [round(b * 0.75, 2) for b in struct.unpack_from("<12b", lp, 0xFE050 + r * 12)]
        for r in range(16)
    ]

    # Base KFZW2 (0x121C2) vs Revo High-Octane KFZW2 (0xFE150)
    base_kfzw2 = [
        [round(b * 0.75, 2) for b in struct.unpack_from("<12b", lp, 0x121C2 + r * 12)]
        for r in range(16)
    ]
    revo_kfzw2 = [
        [round(b * 0.75, 2) for b in struct.unpack_from("<12b", lp, 0xFE150 + r * 12)]
        for r in range(16)
    ]

    # Revo 5-Stage Switchable LDRXN @ 0xFE400 (5 boost rows x 16 RPM cols)
    sps_y = [float(v) for v in struct.unpack_from("<5H", lp, 0xFE404)]
    sps_rpm = [round(v * 0.25, 1) for v in struct.unpack_from("<16H", lp, 0xFE40E)]
    revo_ldrxn = [
        [round(v * 0.0234375, 2) for v in struct.unpack_from("<16H", lp, 0xFE42E + r * 32)]
        for r in range(5)
    ]
    # Base stock-mode LDRXN @ 0x1F684 repeated 5x for visual delta comparison
    base_ldrxn_1d = [round(v * 0.0234375, 2) for v in struct.unpack_from("<16H", lp, 0x1F684)]
    base_ldrxn_5x = [base_ldrxn_1d[:] for _ in range(5)]

    def make_entry(
        title: str,
        desc: str,
        addr: int,
        base_m: List[List[float]],
        revo_m: List[List[float]],
        x_ax: List[float],
        y_ax: List[float],
        x_u: str,
        y_u: str,
        z_u: str,
        badge: str,
    ) -> Dict[str, Any]:
        bf = [v for r in base_m for v in r]
        rf = [v for r in revo_m for v in r]
        df = [m - s for s, m in zip(bf, rf)]
        chg = sum(1 for d in df if abs(d) > 1e-5)
        return {
            "title": title,
            "kind": "TABLE",
            "description": desc,
            "categories": ["REVO_CUSTOM_0xFE000"],
            "aligned_address": addr,
            "rows": len(revo_m),
            "cols": len(revo_m[0]),
            "units": z_u,
            "decimal_places": 2,
            "changed_cells": chg,
            "total_cells": len(rf),
            "stock_min": min(bf),
            "stock_max": max(bf),
            "mod_min": min(rf),
            "mod_max": max(rf),
            "min_delta": min(df),
            "max_delta": max(df),
            "max_abs_delta": max(abs(d) for d in df),
            "anomalies": [badge],
            "x_axis": x_ax,
            "y_axis": y_ax,
            "x_units": x_u,
            "y_units": y_u,
            "stock_label": "LP Base (SPS未有効/Stockモード時)",
            "mod_label": "Revo Custom (SPS有効時 0xFE000領域)",
            "stock_matrix": base_m,
            "mod_matrix": revo_m,
        }

    return [
        make_entry(
            "REVO_LDRXN_5STAGE",
            "Revo SPS 5段階切替ブースト目標負荷マップ (Valet=10 / Low=20 / Mid=60 / Stage3-Std=100 / Stage3-Max=200)",
            0xFE400,
            base_ldrxn_5x,
            revo_ldrxn,
            sps_rpm,
            sps_y,
            "U/min",
            "SPS Boost",
            "%",
            "Revo独自拡張マルチマップ (PC=0xFFD00フック)",
        ),
        make_entry(
            "REVO_KFZW_PERF",
            "Revo SPS ハイオク最大進角マップ1 (SPS Timing設定に応じて Base KFZW 0x12102 と線形ブレンド)",
            0xFE050,
            base_kfzw,
            revo_kfzw,
            zw_x,
            zw_y,
            "% Load",
            "U/min",
            "grad KW",
            "Revo独自拡張マップ (PC=0xFFC00フック, 軸最大193.4%/7125rpm)",
        ),
        make_entry(
            "REVO_KFZW2_PERF",
            "Revo SPS ハイオク最大進角マップ2 (SPS Timing設定に応じて Base KFZW2 0x121C2 と線形ブレンド)",
            0xFE150,
            base_kfzw2,
            revo_kfzw2,
            zw_x,
            zw_y,
            "% Load",
            "U/min",
            "grad KW",
            "Revo独自拡張マップ (PC=0xFFC80フック, 軸最大193.4%/7125rpm)",
        ),
    ]


def generate_lp_dashboard(
    lp_path: Optional[Path] = None,
    hj_path: Optional[Path] = None,
    lp_xdf_path: Optional[Path] = None,
    hj_xdf_path: Optional[Path] = None,
    out_html_path: Optional[Path] = None,
    realign: bool = False,
) -> None:
    lp_bin = lp_path or (ROOT / "data" / "LP.bin")
    hj_bin = hj_path or (ROOT / "data" / "Skoda_Octavia_1.8T_06A906032HJ_0261207436_362287.bin")
    lp_xdf = lp_xdf_path or (ROOT / "reports" / "06A906032LP_aligned.xdf")
    hj_xdf = hj_xdf_path or (ROOT / "reports" / "06A906032HJ_EN_aligned.xdf")
    out_html = out_html_path or (ROOT / "reports" / "lp_revo_dashboard.html")

    if realign or not lp_xdf.exists():
        align_rom_to_xdf(lp_bin, lp_xdf, base_xdf_arg="auto", max_shift=2400, verify=True)

    lp = lp_bin.read_bytes()
    hj = hj_bin.read_bytes()

    lp_items, _ = parse_xdf(lp_xdf)
    hj_items, _ = parse_xdf(hj_xdf)
    lp_by_t = {it.title: it for it in lp_items}
    hj_by_t = {it.title: it for it in hj_items}

    key_tables = [
        ("KFPED", "アクセルペダル→要求トルク特性 (中間開度をリニア化し高出力での扱いやすさを向上)"),
        ("KFMIRL", "要求トルク→目標充填効率 (純正184.9%→最大199.2%まで滑らかに拡張)"),
        ("KFMIOP", "最適エンジントルク (負荷軸を純正160%→199.2%までリスケーリング済)"),
        ("LDRXN", "通常領域 最大目標負荷 (SPS未設定時のベース値: 最大138.0%)"),
        ("LDRXNZK", "連続ノック時 最大目標負荷 (ベースLDRXNより1〜6%低い安全値)"),
        ("KFLDIMX", "ブーストPID I項上限 (圧力軸を純正1100→1545hPaへ拡張・3000rpmまで100%スプール維持)"),
        ("KFLDRL", "N75デューティ線形化マップ (純正K03非線形→ビッグタービン用 1:1 完全直線化)"),
        ("KFLDRQ1", "ブーストPID 動的Iゲイン (スプール立ち上がり強化のため純正最大9.85→25.0へ引き上げ)"),
        ("LDRQ1ST", "ブーストPID 定常Iゲイン (高回転ハンチング防止のため純正1.0→0.50へ減衰)"),
        ("LDDIMNN", "ブーストPID I項下限マージン (純正同一 100%)"),
        ("KFLDHBN", "コンプレッサー圧力比上限 (純正最大2.20→全セル3.98で上限解除)"),
        ("LAMFA", "ドライバー要求ラムダ (全開列を純正0.945一定→3000rpm〜0.906..0.836へリッチ化)"),
        ("KFLBTS", "部品保護ラムダ (高負荷域を純正0.70付近→0.820〜0.789へ適正化)"),
        ("FKKVS", "燃料供給系パルス幅補正マップ (大容量インジェクタ特性に合わせ微調整)"),
        ("TVUB", "インジェクタ無効噴射時間 (大容量インジェクタ用に全域+0.024ms変更)"),
        ("MLHFM", "エアフロ電圧→空気流量特性 (3インチ大径MAFハウジング用に全域 約+31% スケーリング)"),
        ("KFZW", "ベース点火時期マップ1 (SPS Timing=0時, 負荷軸193.4%・回転軸7125rpmへ拡張)"),
        ("KFZW2", "ベース点火時期マップ2 (SPS Timing=0時, 負荷軸193.4%・回転軸7125rpmへ拡張)"),
        ("KFMLDMX", "エアフロ最大流量診断閾値 (純正最大711→6116 kg/hへ上限拡大)"),
        ("KFMIZUFIL", "Level 1 トルク制限マップ (純正同一)"),
        ("KFMI_UC", "Level 2 監視トルクマップ (純正同一)"),
    ]

    entries: List[Dict[str, Any]] = decode_revo_hidden_maps(lp)

    for t_name, note in key_tables:
        if t_name not in lp_by_t or t_name not in hj_by_t:
            continue
        it_lp = lp_by_t[t_name]
        it_hj = hj_by_t[t_name]
        m_lp, x_lp, y_lp = read_item_physical(it_lp, lp, use_aligned=False)
        m_hj, x_hj, y_hj = read_item_physical(it_hj, hj, use_aligned=False)
        if len(m_lp) != len(m_hj) or len(m_lp[0]) != len(m_hj[0]):
            continue
        fl_lp = [v for r in m_lp for v in r]
        fl_hj = [v for r in m_hj for v in r]
        df = [m - s for s, m in zip(fl_hj, fl_lp)]
        chg = sum(1 for d in df if abs(d) > 1e-4)
        ax_note = []
        if x_lp and x_hj and any(abs(a - b) > 0.5 for a, b in zip(x_lp, x_hj)):
            ax_note.append("X軸リスケーリング済")
        if y_lp and y_hj and any(abs(a - b) > 0.5 for a, b in zip(y_lp, y_hj)):
            ax_note.append("Y軸リスケーリング済")
        entries.append(
            {
                "title": t_name,
                "kind": "TABLE",
                "description": note,
                "categories": it_lp.categories,
                "aligned_address": it_lp.hn_address,
                "rows": it_lp.row_count,
                "cols": it_lp.col_count,
                "units": it_lp.units,
                "decimal_places": it_lp.decimal_places,
                "changed_cells": chg,
                "total_cells": len(fl_lp),
                "stock_min": min(fl_hj),
                "stock_max": max(fl_hj),
                "mod_min": min(fl_lp),
                "mod_max": max(fl_lp),
                "min_delta": min(df),
                "max_delta": max(df),
                "max_abs_delta": max(abs(d) for d in df),
                "anomalies": ax_note or (["純正同一"] if chg == 0 else ["純正から変更あり"]),
                "x_axis": x_lp,
                "y_axis": y_lp,
                "x_units": it_lp.x_axis.units if it_lp.x_axis else "",
                "y_units": it_lp.y_axis.units if it_lp.y_axis else "",
                "stock_label": "比較純正 362287.bin (06A906032HJ 150hp)",
                "mod_label": "予備ECU LP.bin (06A906032LP 0007 Revo Stage 3)",
                "stock_matrix": m_hj,
                "mod_matrix": m_lp,
            }
        )

    payload_json = json.dumps({"tables": entries}, ensure_ascii=False)
    out_html.parent.mkdir(parents=True, exist_ok=True)
    out_html.write_text(
        f"""<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="UTF-8">
<title>LP.bin (06A906032LP Revo Technik Stage 3) Map Explorer</title>
<style>
  :root {{
    --bg: #0f172a; --panel: #1e293b; --panel2: #273449; --text: #e2e8f0;
    --muted: #94a3b8; --accent: #f97316; --border: #334155;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background: var(--bg); color: var(--text); font-size: 13px; }}
  header {{ padding: 14px 24px; background: #0b1120; border-bottom: 1px solid var(--border); display: flex; justify-content: space-between; align-items: center; }}
  header h1 {{ margin: 0; font-size: 17px; }}
  .layout {{ display: grid; grid-template-columns: 370px 1fr; height: calc(100vh - 64px); }}
  .sidebar {{ border-right: 1px solid var(--border); overflow-y: auto; padding: 12px; background: #131c2e; }}
  .main {{ overflow-y: auto; padding: 18px 24px; }}
  .item {{ padding: 9px 10px; border: 1px solid var(--border); border-radius: 6px; margin-bottom: 7px; cursor: pointer; background: var(--panel); }}
  .item.selected {{ border-color: var(--accent); background: var(--panel2); box-shadow: inset 3px 0 0 var(--accent); }}
  .badge {{ display: inline-block; padding: 2px 6px; border-radius: 4px; font-size: 10px; font-weight: 700; margin-top: 4px; margin-right: 4px; background: rgba(249,115,22,0.18); color: #fdba74; border: 1px solid rgba(249,115,22,0.4); }}
  .card {{ background: var(--panel); border: 1px solid var(--border); border-radius: 8px; padding: 14px; margin-bottom: 16px; overflow-x: auto; }}
  .card h3 {{ margin: 0 0 10px 0; font-size: 13.5px; color: #fdba74; }}
  table.hm {{ border-collapse: collapse; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11.5px; }}
  table.hm th, table.hm td {{ border: 1px solid #334155; padding: 4px 7px; text-align: right; white-space: nowrap; }}
  table.hm th {{ background: #0f172a; color: #94a3b8; }}
</style>
</head>
<body>
<header>
  <div>
    <h1>予備ECU LP.bin — Revo Technik Stage 3 (Big Turbo / 520cc / 3" MAF) マルチマップ解析ビューア</h1>
    <div style="color:var(--muted);font-size:12px;margin-top:2px;">06A906032LP 0007 (Bosch 0261207955 / SW 1037367518) | 0xFE000 隠しSPSマップ + 主要制御マップ</div>
  </div>
</header>
<div class="layout">
  <div class="sidebar" id="list"></div>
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
  return d > 0 ? `rgba(249,115,22,${{a}})` : `rgba(56,189,248,${{a}})`;
}}
function valBg(v, lo, hi) {{
  if (hi - lo < 1e-9) return 'rgba(249,115,22,0.12)';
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
  document.getElementById('list').innerHTML = DATA.tables.map((t, i) => `
    <div class="item ${{i===sel?'selected':''}}" onclick="sel=${{i}};render()">
      <div style="display:flex;justify-content:space-between;font-weight:700;">
        <span>${{t.title}}</span><span style="color:#fdba74;font-family:monospace;font-size:11px;">${{hex5(t.aligned_address)}} (${{t.rows}}x${{t.cols}})</span>
      </div>
      <div style="color:var(--muted);font-size:11px;margin-top:3px;">${{t.description}}</div>
      <div>${{(t.anomalies||[]).map(a=>`<span class="badge">${{a}}</span>`).join('')}}</div>
    </div>`).join('');
  const t = DATA.tables[sel];
  const all = t.stock_matrix.flat().concat(t.mod_matrix.flat());
  const lo = Math.min(...all), hi = Math.max(...all), md = Math.max(t.max_abs_delta||0, 1e-6);
  const dMat = t.mod_matrix.map((row, r) => row.map((v, c) => v - t.stock_matrix[r][c]));
  document.getElementById('detail').innerHTML = `
    <h2 style="margin:0 0 6px 0;">${{t.title}} <span style="color:#fdba74;font-family:monospace;font-size:14px;">@ ${{hex5(t.aligned_address)}}</span></h2>
    <div style="color:var(--muted);margin-bottom:14px;">${{t.description}} | 単位: <b>${{t.units||'-'}}</b></div>
    <div class="card"><h3>${{t.mod_label}} [${{t.units||'-'}}]</h3>${{tbl(t.mod_matrix, t.x_axis, t.y_axis, t.x_units, t.y_units, t.decimal_places, v=>valBg(v,lo,hi))}}</div>
    <div class="card"><h3>差分 Δ (LP.bin − 比較ベース) [${{t.units||'-'}}]</h3>${{tbl(dMat, t.x_axis, t.y_axis, t.x_units, t.y_units, t.decimal_places, d=>deltaBg(d,md))}}</div>
    <div class="card"><h3>${{t.stock_label}} [${{t.units||'-'}}]</h3>${{tbl(t.stock_matrix, t.x_axis, t.y_axis, t.x_units, t.y_units, t.decimal_places, v=>valBg(v,lo,hi))}}</div>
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
    parser = argparse.ArgumentParser(
        description="Generate vs-stock & 0xFE000 multi-map HTML dashboard for 06A906032LP (Revo Stage 3)."
    )
    parser.add_argument("--rom", type=Path, default=ROOT / "data" / "LP.bin", help="Target LP .bin")
    parser.add_argument(
        "--stock",
        type=Path,
        default=ROOT / "data" / "Skoda_Octavia_1.8T_06A906032HJ_0261207436_362287.bin",
        help="Reference stock .bin",
    )
    parser.add_argument("--lp-xdf", type=Path, default=ROOT / "reports" / "06A906032LP_aligned.xdf")
    parser.add_argument("--stock-xdf", type=Path, default=ROOT / "reports" / "06A906032HJ_EN_aligned.xdf")
    parser.add_argument("--out-html", type=Path, default=ROOT / "reports" / "lp_revo_dashboard.html")
    parser.add_argument("--realign", action="store_true", help="Re-run C167+Viterbi XDF alignment before generating")
    args = parser.parse_args(argv)

    generate_lp_dashboard(
        lp_path=args.rom,
        hj_path=args.stock,
        lp_xdf_path=args.lp_xdf,
        hj_xdf_path=args.stock_xdf,
        out_html_path=args.out_html,
        realign=args.realign,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
