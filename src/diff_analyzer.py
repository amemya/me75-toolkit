"""Comprehensive ECU Binary & XDF Diff Analyzer for Bosch ME7.5.

Supports both:
  1. Same-software (Offset 0) diffing (e.g. 06A906032HJ stock vs 06A906032EN rom1.bin),
     including full unmapped raw-byte cluster auditing across the entire 1MB ROM.
  2. Cross-software physical diffing when `--mod-xdf <mod_aligned.xdf>` is supplied alongside
     an already-aligned `--stock-xdf <stock_aligned.xdf>` (comparing physical map/scalar values
     and axes by item title across differing ROM memory layouts).

Usage:
    python3 src/diff_analyzer.py [--stock <stock.bin>] [--mod <mod.bin>] [--xdf <xdf>] \\
        [--mod-xdf <mod_aligned.xdf>] [--aligned-xdf-out <out.xdf>] [--out-json <diff_summary.json>]
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from c167_aligner import align_xdf_items, export_aligned_xdf, extract_c167_refs
from xdf_parser import XdfItem, decode_raw_array, parse_xdf, read_item_physical


ROOT = Path(__file__).resolve().parents[1]


@dataclass
class ItemDiff:
    title: str
    kind: str
    description: str
    categories: List[str]
    hn_address: int
    aligned_address: int
    alignment_delta: int
    alignment_confidence: str
    byte_size: int
    rows: int
    cols: int
    units: str
    decimal_places: int
    changed_cells: int
    total_cells: int
    x_axis_changed: bool
    y_axis_changed: bool
    stock_min: float
    stock_max: float
    mod_min: float
    mod_max: float
    max_abs_delta: float
    min_delta: float
    max_delta: float
    anomalies: List[str] = field(default_factory=list)
    x_axis_stock: Optional[List[float]] = None
    x_axis_mod: Optional[List[float]] = None
    x_units: str = ""
    y_axis_stock: Optional[List[float]] = None
    y_axis_mod: Optional[List[float]] = None
    y_units: str = ""
    stock_matrix: List[List[float]] = field(default_factory=list)
    mod_matrix: List[List[float]] = field(default_factory=list)
    stock_raw_hex: str = ""
    mod_raw_hex: str = ""


@dataclass
class UnmappedCluster:
    start_addr: int
    end_addr: int
    span_bytes: int
    changed_bytes: int
    region_type: str
    stock_hex: str
    mod_hex: str
    stock_ascii: str
    mod_ascii: str
    c167_xrefs: List[str]
    nearest_xdf_before: str
    nearest_xdf_after: str


def _safe_ascii(data: bytes) -> str:
    return "".join(chr(b) if 32 <= b < 127 else "." for b in data)


def detect_anomalies(
    item: XdfItem,
    stock_raw: Tuple[int, ...],
    mod_raw: Tuple[int, ...],
    stock_mat: List[List[float]],
    mod_mat: List[List[float]],
) -> List[str]:
    anomalies: List[str] = []
    max_unsigned = (1 << item.element_bits) - 1

    if not item.is_signed and len(mod_raw) >= 4:
        ff_mod = sum(1 for v in mod_raw if v == max_unsigned)
        ff_stk = sum(1 for v in stock_raw if v == max_unsigned)
        if ff_mod > ff_stk and ff_mod >= max(4, int(0.75 * len(mod_raw))):
            anomalies.append(f"0xFF/MAX塗りつぶし ({ff_mod}/{len(mod_raw)} セル = 最大値張り付き・監視/診断無効化の疑い)")

    if len(mod_raw) >= 4:
        z_mod = sum(1 for v in mod_raw if v == 0)
        z_stk = sum(1 for v in stock_raw if v == 0)
        if z_mod == len(mod_raw) and z_stk < len(stock_raw) // 2:
            anomalies.append("全セル 0 埋め（機能無効化）")

    if item.row_count >= 4 and item.col_count >= 4:
        max_ratio = 0.0
        spike_loc = ""
        for r in range(item.row_count):
            for c in range(item.col_count - 1):
                ds = abs(stock_mat[r][c + 1] - stock_mat[r][c])
                dm = abs(mod_mat[r][c + 1] - mod_mat[r][c])
                if ds > 1e-3 and dm > 5.0 and (dm / ds) > max_ratio:
                    max_ratio = dm / ds
                    spike_loc = f"row={r}, col={c}->{c+1}"
        for r in range(item.row_count - 1):
            for c in range(item.col_count):
                ds = abs(stock_mat[r + 1][c] - stock_mat[r][c])
                dm = abs(mod_mat[r + 1][c] - mod_mat[r][c])
                if ds > 1e-3 and dm > 5.0 and (dm / ds) > max_ratio:
                    max_ratio = dm / ds
                    spike_loc = f"row={r}->{r+1}, col={c}"
        if max_ratio >= 2.8:
            anomalies.append(f"隣接セル勾配急変 (純正比 {max_ratio:.1f}倍 @ {spike_loc})")

    return anomalies


def _mark_prealigned_inplace(items: List[XdfItem]) -> None:
    for it in items:
        it.aligned_address = it.hn_address
        it.alignment_delta = 0
        it.alignment_confidence = "prealigned"
        if it.x_axis and it.x_axis.address is not None:
            it.aligned_x_address = it.x_axis.address
        if it.y_axis and it.y_axis.address is not None:
            it.aligned_y_address = it.y_axis.address


def analyze_roms(
    xdf_path: Path,
    stock_path: Path,
    mod_path: Path,
    reports_dir: Optional[Path] = None,
    aligned_xdf_out: Optional[Path] = None,
    prealigned_xdf: bool = False,
    mod_xdf_path: Optional[Path] = None,
    out_json_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Compare stock_path and mod_path using xdf_path (and optional mod_xdf_path for cross-SW).

    Important:
      - Unlike earlier versions, `aligned_xdf_out` is ONLY written when explicitly supplied,
        preventing accidental overwrites of `06A906032HJ_EN_aligned.xdf` when analyzing other ROMs.
      - When `mod_xdf_path` is provided, each item in `xdf_path` (for `stock_path`) is paired
        by `(kind, title, byte_size)` against `mod_xdf_path` (for `mod_path`), enabling accurate
        cross-software physical comparisons across different ECU part numbers.
    """
    stock_buf = stock_path.read_bytes()
    mod_buf = mod_path.read_bytes()
    assert len(stock_buf) == len(mod_buf), "ROM sizes do not match!"

    items, _ = parse_xdf(xdf_path)
    c167 = extract_c167_refs(stock_buf)

    if prealigned_xdf:
        _mark_prealigned_inplace(items)
        transitions: List[Tuple[int, int, int, str]] = []
    else:
        _, transitions = align_xdf_items(items, stock_buf, c167)

    if aligned_xdf_out is not None:
        export_aligned_xdf(xdf_path, aligned_xdf_out, items, target_label=stock_path.name)

    cross_sw = mod_xdf_path is not None
    mod_items_by_key: Dict[Tuple[str, str, int], XdfItem] = {}
    if mod_xdf_path is not None:
        m_items, _ = parse_xdf(mod_xdf_path)
        _mark_prealigned_inplace(m_items)
        for mit in m_items:
            mod_items_by_key.setdefault((mit.kind, mit.title, mit.byte_size), mit)

    covered_bytes = bytearray(len(stock_buf))
    changed_items: List[ItemDiff] = []
    all_items_by_title: Dict[str, XdfItem] = {}

    for it in items:
        all_items_by_title.setdefault(it.title, it)
        addr_s = it.aligned_address
        if addr_s is None:
            continue
        sz = it.byte_size

        mit = mod_items_by_key.get((it.kind, it.title, sz), it) if cross_sw else it
        if cross_sw and (it.kind, it.title, sz) not in mod_items_by_key:
            continue
        addr_m = mit.aligned_address
        if addr_m is None:
            continue

        for b_i in range(addr_s, min(len(stock_buf), addr_s + sz)):
            covered_bytes[b_i] = 1

        if it.aligned_x_address is not None and it.x_axis is not None:
            x_sz = it.x_axis.byte_size
            for b_i in range(it.aligned_x_address, min(len(stock_buf), it.aligned_x_address + x_sz)):
                covered_bytes[b_i] = 1
            if abs(it.aligned_x_address - addr_s) <= 128:
                hdr_b = 2 if (it.x_axis.element_bytes >= 2 or it.element_bytes >= 2) else 1
                for b_i in range(max(0, it.aligned_x_address - hdr_b), it.aligned_x_address):
                    covered_bytes[b_i] = 1

        if it.aligned_y_address is not None and it.y_axis is not None:
            y_sz = it.y_axis.byte_size
            for b_i in range(it.aligned_y_address, min(len(stock_buf), it.aligned_y_address + y_sz)):
                covered_bytes[b_i] = 1
            if abs(it.aligned_y_address - addr_s) <= 128:
                hdr_b = 4 if (it.y_axis.element_bytes >= 2 or it.element_bytes >= 2) else 2
                for b_i in range(max(0, it.aligned_y_address - hdr_b), it.aligned_y_address):
                    covered_bytes[b_i] = 1

        z_changed = stock_buf[addr_s : addr_s + sz] != mod_buf[addr_m : addr_m + sz]
        x_changed = False
        if (
            it.aligned_x_address is not None
            and mit.aligned_x_address is not None
            and it.x_axis is not None
            and it.x_axis.count > 0
        ):
            xsz = it.x_axis.byte_size
            x_changed = stock_buf[it.aligned_x_address : it.aligned_x_address + xsz] != mod_buf[
                mit.aligned_x_address : mit.aligned_x_address + xsz
            ]

        y_changed = False
        if (
            it.aligned_y_address is not None
            and mit.aligned_y_address is not None
            and it.y_axis is not None
            and it.y_axis.count > 0
        ):
            ysz = it.y_axis.byte_size
            y_changed = stock_buf[it.aligned_y_address : it.aligned_y_address + ysz] != mod_buf[
                mit.aligned_y_address : mit.aligned_y_address + ysz
            ]

        if not (z_changed or x_changed or y_changed):
            continue

        total_cells = it.row_count * it.col_count
        stk_raw = decode_raw_array(stock_buf, addr_s, total_cells, it.element_bits, it.is_signed, it.is_lsb_first)
        mod_raw = decode_raw_array(mod_buf, addr_m, total_cells, mit.element_bits, mit.is_signed, mit.is_lsb_first)
        changed_cells = sum(1 for a, b in zip(stk_raw, mod_raw) if a != b)

        stk_mat, x_stk, y_stk = read_item_physical(it, stock_buf, use_aligned=True)
        mod_mat, x_mod, y_mod = read_item_physical(mit, mod_buf, use_aligned=True)

        stk_flat = [v for row in stk_mat for v in row]
        mod_flat = [v for row in mod_mat for v in row]
        deltas_flat = [m - s for s, m in zip(stk_flat, mod_flat)]

        anoms = detect_anomalies(it, stk_raw, mod_raw, stk_mat, mod_mat)
        if x_changed:
            anoms.append("X軸ブレークポイント変更あり")
        if y_changed:
            anoms.append("Y軸ブレークポイント変更あり")

        changed_items.append(
            ItemDiff(
                title=it.title,
                kind=it.kind,
                description=it.description,
                categories=it.categories,
                hn_address=it.hn_address,
                aligned_address=addr_m,
                alignment_delta=(addr_m - addr_s) if cross_sw else (it.alignment_delta or 0),
                alignment_confidence=mit.alignment_confidence,
                byte_size=sz,
                rows=it.row_count,
                cols=it.col_count,
                units=it.units,
                decimal_places=it.decimal_places,
                changed_cells=changed_cells,
                total_cells=total_cells,
                x_axis_changed=x_changed,
                y_axis_changed=y_changed,
                stock_min=min(stk_flat),
                stock_max=max(stk_flat),
                mod_min=min(mod_flat),
                mod_max=max(mod_flat),
                max_abs_delta=max(abs(d) for d in deltas_flat),
                min_delta=min(deltas_flat),
                max_delta=max(deltas_flat),
                anomalies=anoms,
                x_axis_stock=x_stk,
                x_axis_mod=x_mod,
                x_units=it.x_axis.units if it.x_axis else "",
                y_axis_stock=y_stk,
                y_axis_mod=y_mod,
                y_units=it.y_axis.units if it.y_axis else "",
                stock_matrix=stk_mat,
                mod_matrix=mod_mat,
                stock_raw_hex=stock_buf[addr_s : min(addr_s + sz, addr_s + 64)].hex(" "),
                mod_raw_hex=mod_buf[addr_m : min(addr_m + sz, addr_m + 64)].hex(" "),
            )
        )

    unmapped_clusters: List[UnmappedCluster] = []
    unmapped_addrs: List[int] = []

    if not cross_sw:
        aligned_sorted = sorted(
            [it for it in items if it.aligned_address is not None],
            key=lambda x: x.aligned_address,
        )

        def nearest_neighbors(a: int) -> Tuple[str, str]:
            before = "none"
            after = "none"
            for it in aligned_sorted:
                end_a = it.aligned_address + it.byte_size - 1
                if end_a < a:
                    before = f"{it.title} (0x{it.aligned_address:05X}..0x{end_a:05X})"
                elif it.aligned_address > a:
                    after = f"{it.title} (0x{it.aligned_address:05X})"
                    break
            return before, after

        unmapped_addrs = [
            a for a in range(len(stock_buf)) if stock_buf[a] != mod_buf[a] and covered_bytes[a] == 0
        ]
        if unmapped_addrs:
            c_start = unmapped_addrs[0]
            c_prev = unmapped_addrs[0]
            raw_clusters: List[Tuple[int, int]] = []
            for a in unmapped_addrs[1:]:
                if a - c_prev <= 16:
                    c_prev = a
                else:
                    raw_clusters.append((c_start, c_prev))
                    c_start = a
                    c_prev = a
            raw_clusters.append((c_start, c_prev))

            for s, e in raw_clusters:
                if s >= 0x80000:
                    rtype = "Checksum / Multipoint CRC Block"
                elif 0x10000 <= s < 0x10040:
                    rtype = "ECU Identification / EPK / Part Number String"
                elif 0x10000 <= s < 0x20000:
                    rtype = "Unmapped Calibration Area (0x10000-0x1FFFF)"
                elif 0x20000 <= s < 0x30000:
                    rtype = "Extended Calibration / Pointer Table Area (0x20000-0x2FFFF)"
                else:
                    rtype = "Other ROM Area"

                xref_hits: List[str] = []
                for probe_a in range(max(0x10000, s - 4), e + 2):
                    if probe_a in c167.xrefs:
                        pcs = ",".join(f"0x{pc:05X}" for pc in c167.xrefs[probe_a][:4])
                        xref_hits.append(f"0x{probe_a:05X} <- [{pcs}]")

                nb_before, nb_after = nearest_neighbors(s)
                chg_cnt = sum(1 for i in range(s, e + 1) if stock_buf[i] != mod_buf[i] and covered_bytes[i] == 0)
                unmapped_clusters.append(
                    UnmappedCluster(
                        start_addr=s,
                        end_addr=e,
                        span_bytes=e - s + 1,
                        changed_bytes=chg_cnt,
                        region_type=rtype,
                        stock_hex=stock_buf[s : min(e + 1, s + 64)].hex(" "),
                        mod_hex=mod_buf[s : min(e + 1, s + 64)].hex(" "),
                        stock_ascii=_safe_ascii(stock_buf[s : min(e + 1, s + 64)]),
                        mod_ascii=_safe_ascii(mod_buf[s : min(e + 1, s + 64)]),
                        c167_xrefs=xref_hits,
                        nearest_xdf_before=nb_before,
                        nearest_xdf_after=nb_after,
                    )
                )

    total_diff_bytes = sum(1 for a, b in zip(stock_buf, mod_buf) if a != b)
    cal_diff_bytes = sum(1 for a, b in zip(stock_buf[0x10000:0x20000], mod_buf[0x10000:0x20000]) if a != b)
    mapped_diff_bytes = (
        sum(1 for a in range(len(stock_buf)) if stock_buf[a] != mod_buf[a] and covered_bytes[a] == 1)
        if not cross_sw
        else 0
    )

    summary = {
        "rom_size_bytes": len(stock_buf),
        "cross_software_mode": cross_sw,
        "total_unique_xdf_items": len(items),
        "alignment_segments_count": len(transitions),
        "total_diff_bytes_1mb": total_diff_bytes,
        "cal_0x10000_0x1ffff_diff_bytes": cal_diff_bytes,
        "xdf_covered_diff_bytes": mapped_diff_bytes,
        "unmapped_diff_bytes": len(unmapped_addrs),
        "changed_xdf_items_count": len(changed_items),
        "changed_tables_count": sum(1 for x in changed_items if x.kind == "TABLE"),
        "changed_constants_count": sum(1 for x in changed_items if x.kind == "CONSTANT"),
        "unmapped_clusters_count": len(unmapped_clusters),
        "changed_items": [asdict(x) for x in changed_items],
        "unmapped_clusters": [asdict(u) for u in unmapped_clusters],
    }

    json_dest = out_json_path or ((reports_dir / "diff_summary.json") if reports_dir is not None else None)
    if json_dest is not None:
        json_dest.parent.mkdir(parents=True, exist_ok=True)
        json_dest.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "summary": summary,
        "items": items,
        "items_by_title": all_items_by_title,
        "changed_items": changed_items,
        "unmapped_clusters": unmapped_clusters,
        "stock_buf": stock_buf,
        "mod_buf": mod_buf,
        "c167": c167,
        "transitions": transitions,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Analyze physical & raw-byte diffs between two Bosch ME7.5 ROMs.")
    parser.add_argument(
        "--stock",
        type=Path,
        default=ROOT / "data" / "Skoda_Octavia_1.8T_06A906032HJ_0261207436_362287.bin",
        help="Reference OEM stock .bin",
    )
    parser.add_argument(
        "--mod",
        type=Path,
        default=ROOT / "data" / "rom1.bin",
        help="Target / modified .bin to compare against --stock",
    )
    parser.add_argument(
        "--xdf",
        type=Path,
        default=ROOT / "data" / "06A906032HN.xdf",
        help="XDF definition for --stock (either master 06A906032HN.xdf or a pre-aligned XDF with --prealigned)",
    )
    parser.add_argument(
        "--prealigned",
        action="store_true",
        help="Treat --xdf as already aligned to --stock (skip Viterbi alignment)",
    )
    parser.add_argument(
        "--mod-xdf",
        type=Path,
        default=None,
        help="Optional pre-aligned XDF for --mod when --stock and --mod are different software versions",
    )
    parser.add_argument(
        "--aligned-xdf-out",
        type=Path,
        default=None,
        help="Optional path to export the XDF aligned to --stock (never overwrites existing XDFs unless specified)",
    )
    parser.add_argument(
        "--out-json",
        type=Path,
        default=ROOT / "reports" / "diff_summary.json",
        help="Output JSON summary path (default: reports/diff_summary.json)",
    )
    args = parser.parse_args(argv)

    res = analyze_roms(
        xdf_path=args.xdf,
        stock_path=args.stock,
        mod_path=args.mod,
        aligned_xdf_out=args.aligned_xdf_out,
        prealigned_xdf=args.prealigned,
        mod_xdf_path=args.mod_xdf,
        out_json_path=args.out_json,
    )
    s = res["summary"]
    print(
        f"Done! Unique XDF items: {s['total_unique_xdf_items']}, "
        f"Changed XDF items: {s['changed_xdf_items_count']} "
        f"({s['changed_tables_count']} tables, {s['changed_constants_count']} constants), "
        f"Mapped diff bytes: {s['xdf_covered_diff_bytes']}/{s['total_diff_bytes_1mb']}, "
        f"Unmapped diff bytes: {s['unmapped_diff_bytes']} across {s['unmapped_clusters_count']} clusters."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
