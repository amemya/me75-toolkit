"""Reusable 3-way context-matched byte-cluster auditor and full 4,359-item post-build ROM verifier.

Implements the two core safety procedures required by `.agents/rules/me75-safety-and-conventions.md`:

1. `three-way`:
   Audits all raw byte-difference clusters between a reference OEM stock ROM (e.g. `362287.bin` [HJ])
   and a modified target ROM (e.g. `rom1.bin` [EN]) against a sibling OEM ROM from the same market
   (e.g. `ES.bin` [Japan OEM]), using a 16-byte left+right non-uniform surrounding context window.
   NEVER performs bare substring `find()` on uniform `0xFF` / `0x00` blocks (preventing false hits
   in unused flash padding).

2. `post-build`:
   Performs an independent full 4,359-item XDF physical-value + unmapped raw-byte audit on a built
   ROM against its base ROM (and optionally verifies 1:1 physical value parity against a donor
   tuned ROM + allowlist of ported item names). Exits with code 1 on any unexpected diff.

Usage:
    python3 src/audit_roms.py three-way --ref-stock <hj.bin> --target-mod <rom1.bin> --sibling-oem <es.bin>
    python3 src/audit_roms.py post-build --built <stage1.bin> --base <stock.bin> --xdf <aligned.xdf> \\
        [--donor-rom <es.bin> --donor-xdf <es_aligned.xdf>] [--allow-items LDRXN,LDRXNZK,...]
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import sys
from typing import Dict, List, Optional, Sequence, Set, Tuple

from xdf_parser import XdfItem, parse_xdf, read_item_physical


@dataclass
class ThreeWayClusterVerdict:
    cluster_index: int
    start_addr: int
    end_addr: int
    length: int
    verdict: str  # REVERT_TO_REF_STOCK | KEEP_TARGET_OEM | INSPECT_3WAY | NO_CTX_MATCH
    sibling_addr: Optional[int]
    eq_ref_bytes: int
    eq_target_bytes: int
    ref_hex_preview: str
    target_hex_preview: str
    sibling_hex_preview: str


@dataclass
class PostBuildItemChange:
    title: str
    kind: str
    address: int
    byte_size: int
    categories: List[str]
    base_min: float
    base_max: float
    built_min: float
    built_max: float
    units: str
    donor_exact_match: Optional[bool]
    allowed: bool


def audit_three_way_clusters(
    ref_stock: bytes,
    target_mod: bytes,
    sibling_oem: bytes,
    context_bytes: int = 16,
    merge_gap: int = 4,
    search_radius: int = 0x1000,
) -> List[ThreeWayClusterVerdict]:
    """Audit all byte-diff clusters between ref_stock and target_mod using sibling_oem with 16B context."""
    if not (len(ref_stock) == len(target_mod) == len(sibling_oem)):
        raise ValueError("All three ROMs must have identical byte length (1,048,576 bytes).")
    if context_bytes < 8:
        raise ValueError("context_bytes must be >= 8 to prevent uniform 0xFF/0x00 padding false matches.")

    rom_len = len(ref_stock)
    diff_addrs = [i for i in range(rom_len) if ref_stock[i] != target_mod[i]]
    clusters: List[List[int]] = []
    for idx in diff_addrs:
        if not clusters or idx > clusters[-1][1] + merge_gap:
            clusters.append([idx, idx])
        else:
            clusters[-1][1] = idx

    verdicts: List[ThreeWayClusterVerdict] = []

    for ci, (s, e) in enumerate(clusters, 1):
        ln = e - s + 1
        b_ref = ref_stock[s : e + 1]
        b_tgt = target_mod[s : e + 1]

        lo = max(0, s - search_radius)
        hi = min(rom_len, e + search_radius)

        sib_addr: Optional[int] = None
        sib_bytes: Optional[bytes] = None

        # Primary pass: strict full `context_bytes` (default 16B) on BOTH left and right
        ctx_l = ref_stock[max(0, s - context_bytes) : s]
        ctx_r = ref_stock[e + 1 : min(rom_len, e + 1 + context_bytes)]

        found: List[int] = []
        if len(ctx_l) >= 8 and len(ctx_r) >= 8:
            pos = lo
            while True:
                p = sibling_oem.find(ctx_l, pos, hi)
                if p == -1:
                    break
                cand_s = p + len(ctx_l)
                cand_e = cand_s + ln
                if cand_e + len(ctx_r) <= rom_len and sibling_oem[cand_e : cand_e + len(ctx_r)] == ctx_r:
                    found.append(cand_s)
                pos = p + 1

        if len(found) == 1:
            sib_addr = found[0]
            sib_bytes = sibling_oem[sib_addr : sib_addr + ln]
        else:
            # Fallback pass ONLY with 8B left AND 8B right context (still never bare `find(b_tgt)`!)
            half_c = max(8, context_bytes // 2)
            ctx_l8 = ref_stock[max(0, s - half_c) : s]
            ctx_r8 = ref_stock[e + 1 : min(rom_len, e + 1 + half_c)]
            cands: List[int] = []
            if len(ctx_l8) >= 8 and len(ctx_r8) >= 8:
                for p in range(lo + len(ctx_l8), max(lo + len(ctx_l8), hi - ln - len(ctx_r8))):
                    if (
                        sibling_oem[p - len(ctx_l8) : p] == ctx_l8
                        and sibling_oem[p + ln : p + ln + len(ctx_r8)] == ctx_r8
                    ):
                        cands.append(p)
            if len(cands) == 1:
                sib_addr = cands[0]
                sib_bytes = sibling_oem[sib_addr : sib_addr + ln]

        eq_ref = 0
        eq_tgt = 0
        if sib_bytes is not None:
            eq_ref = sum(1 for a, b in zip(sib_bytes, b_ref) if a == b)
            eq_tgt = sum(1 for a, b in zip(sib_bytes, b_tgt) if a == b)
            if sib_bytes == b_ref:
                verdict = "REVERT_TO_REF_STOCK"
            elif sib_bytes == b_tgt:
                verdict = "KEEP_TARGET_OEM"
            else:
                verdict = "INSPECT_3WAY"
        else:
            verdict = "NO_CTX_MATCH"

        verdicts.append(
            ThreeWayClusterVerdict(
                cluster_index=ci,
                start_addr=s,
                end_addr=e,
                length=ln,
                verdict=verdict,
                sibling_addr=sib_addr,
                eq_ref_bytes=eq_ref,
                eq_target_bytes=eq_tgt,
                ref_hex_preview=b_ref[:12].hex() + ("..." if ln > 12 else ""),
                target_hex_preview=b_tgt[:12].hex() + ("..." if ln > 12 else ""),
                sibling_hex_preview=(sib_bytes[:12].hex() + ("..." if ln > 12 else "")) if sib_bytes else "-",
            )
        )

    return verdicts


def verify_post_build(
    built_rom: bytes,
    base_rom: bytes,
    xdf_items: Sequence[XdfItem],
    donor_rom: Optional[bytes] = None,
    donor_items: Optional[Sequence[XdfItem]] = None,
    allowed_titles: Optional[Set[str]] = None,
) -> Tuple[bool, List[PostBuildItemChange], List[Tuple[int, int]]]:
    """Audit all 4,359 XDF items + unmapped raw bytes between built_rom and base_rom.

    Note: In ME7.5 XDFs (e.g. 06A906032HN.xdf -> HJ/EN), a deleted table (such as KFTARXB) can leave
    residual overlapping XDF alias entries (e.g. KFTARXZK / SWK108LDUW / SWK208LDUW / TKFTARX)
    whose byte range sits completely inside an explicitly allowed item (LDRXN / LDRXNZK).
    An XDF entry is considered allowed if either:
      - its title is in `allowed_titles`, OR
      - 100% of its modified byte offsets between `built_rom` and `base_rom` are covered by
        items in `allowed_titles` (overlapping XDF alias of an allowed map).
    """
    if len(built_rom) != len(base_rom):
        raise ValueError(f"ROM size mismatch: built={len(built_rom)} vs base={len(base_rom)}")

    donor_by_title: Dict[str, XdfItem] = {it.title: it for it in donor_items} if donor_items else {}
    covered = bytearray(len(base_rom))
    allowed_byte_mask = bytearray(len(base_rom))

    if allowed_titles is not None:
        for it in xdf_items:
            if it.title in allowed_titles:
                for b_i in range(it.hn_address, min(len(base_rom), it.hn_address + it.byte_size)):
                    allowed_byte_mask[b_i] = 1

    changes: List[PostBuildItemChange] = []
    all_ok = True

    for it in sorted(xdf_items, key=lambda x: x.hn_address):
        a = it.hn_address
        sz = it.byte_size
        for b_i in range(a, min(len(base_rom), a + sz)):
            covered[b_i] = 1

        if built_rom[a : a + sz] == base_rom[a : a + sz]:
            continue

        z_base, _, _ = read_item_physical(it, base_rom, use_aligned=False)
        z_built, _, _ = read_item_physical(it, built_rom, use_aligned=False)
        f_base = [v for r in z_base for v in r]
        f_built = [v for r in z_built for v in r]

        donor_match: Optional[bool] = None
        if donor_rom is not None and it.title in donor_by_title:
            d_it = donor_by_title[it.title]
            if d_it.byte_size == sz:
                z_don, _, _ = read_item_physical(d_it, donor_rom, use_aligned=False)
                f_don = [v for r in z_don for v in r]
                donor_match = len(f_don) == len(f_built) and all(
                    abs(x - y) < 1e-5 for x, y in zip(f_built, f_don)
                )

        if allowed_titles is None:
            is_allowed = True
        elif it.title in allowed_titles:
            is_allowed = True
            if donor_rom is not None and donor_match is False:
                all_ok = False
        else:
            # Check if every changed byte in this item is just an overlapping XDF alias of an allowed item
            diff_positions = [k for k in range(a, a + sz) if built_rom[k] != base_rom[k]]
            is_allowed = all(allowed_byte_mask[k] == 1 for k in diff_positions)

        if not is_allowed:
            all_ok = False

        changes.append(
            PostBuildItemChange(
                title=it.title,
                kind=it.kind,
                address=a,
                byte_size=sz,
                categories=it.categories,
                base_min=min(f_base),
                base_max=max(f_base),
                built_min=min(f_built),
                built_max=max(f_built),
                units=it.units,
                donor_exact_match=donor_match,
                allowed=is_allowed,
            )
        )

    # Also check unmapped byte diffs outside XDF coverage
    unmapped_diffs = [i for i in range(len(base_rom)) if built_rom[i] != base_rom[i] and covered[i] == 0]
    unmapped_clusters: List[Tuple[int, int]] = []
    for idx in unmapped_diffs:
        if not unmapped_clusters or idx > unmapped_clusters[-1][1] + 4:
            unmapped_clusters.append((idx, idx))
        else:
            unmapped_clusters[-1] = (unmapped_clusters[-1][0], idx)

    if allowed_titles is not None and unmapped_clusters:
        all_ok = False

    return all_ok, changes, unmapped_clusters


def _cmd_three_way(args: argparse.Namespace) -> int:
    ref_b = args.ref_stock.read_bytes()
    tgt_b = args.target_mod.read_bytes()
    sib_b = args.sibling_oem.read_bytes()

    verdicts = audit_three_way_clusters(
        ref_stock=ref_b,
        target_mod=tgt_b,
        sibling_oem=sib_b,
        context_bytes=args.context_bytes,
    )

    counts: Dict[str, int] = {}
    for v in verdicts:
        counts[v.verdict] = counts.get(v.verdict, 0) + 1

    total_bytes = sum(v.length for v in verdicts)
    print(
        f"=== 3-Way Context Audit (context={args.context_bytes}B): "
        f"{len(verdicts)} clusters ({total_bytes} span bytes) ==="
    )
    print("Summary counts:", counts)
    for v in verdicts:
        sib_loc = f"@0x{v.sibling_addr:05X}" if v.sibling_addr is not None else "   -    "
        print(
            f"  #{v.cluster_index:03d} 0x{v.start_addr:05X}..0x{v.end_addr:05X} ({v.length:4d}B) | "
            f"{v.verdict:20s} {sib_loc} (eqRef={v.eq_ref_bytes}/{v.length}, eqTgt={v.eq_target_bytes}/{v.length}) | "
            f"ref={v.ref_hex_preview} | tgt={v.target_hex_preview} | sib={v.sibling_hex_preview}"
        )

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps([asdict(v) for v in verdicts], ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"Wrote JSON report to {args.json_out}")
    return 0


def _cmd_post_build(args: argparse.Namespace) -> int:
    built_b = args.built.read_bytes()
    base_b = args.base.read_bytes()
    xdf_items, _ = parse_xdf(args.xdf)

    donor_b = args.donor_rom.read_bytes() if args.donor_rom else None
    donor_items = parse_xdf(args.donor_xdf)[0] if args.donor_xdf else None
    allow_set = (
        {s.strip() for s in args.allow_items.split(",") if s.strip()} if args.allow_items else None
    )

    ok, changes, unmapped = verify_post_build(
        built_rom=built_b,
        base_rom=base_b,
        xdf_items=xdf_items,
        donor_rom=donor_b,
        donor_items=donor_items,
        allowed_titles=allow_set,
    )

    raw_diff_cnt = sum(1 for a, b in zip(built_b, base_b) if a != b)
    print(
        f"=== Post-Build Full XDF Audit: {args.built.name} vs {args.base.name} "
        f"({len(xdf_items)} items checked, {raw_diff_cnt} raw bytes changed) ==="
    )
    for c in changes:
        tag = "OK  " if c.allowed else "UNEXPECTED"
        d_str = f", donor_1to1={c.donor_exact_match}" if c.donor_exact_match is not None else ""
        print(
            f"  [{tag}] 0x{c.address:05X} ({c.byte_size:3d}B) {c.title:16s} [{','.join(c.categories[:2]):18s}]: "
            f"[{c.base_min:.3f}..{c.base_max:.3f}] -> [{c.built_min:.3f}..{c.built_max:.3f}] {c.units}{d_str}"
        )

    if unmapped:
        print(f"  Unmapped raw-byte diff clusters ({len(unmapped)}):")
        for s, e in unmapped:
            print(f"    - 0x{s:05X}..0x{e:05X} ({e - s + 1}B)")

    if not ok:
        print("\nERROR: Post-build audit FAILED (unexpected item change or donor mismatch)!", file=sys.stderr)
        return 1
    print("\nSUCCESS: Post-build full 4,359-item XDF & raw-byte audit PASSED.")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Bosch ME7.5 3-way context-window byte auditor & full 4,359-item post-build verifier."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p3 = sub.add_parser("three-way", help="Run 16-byte context-matched 3-way cluster audit")
    p3.add_argument("--ref-stock", type=Path, required=True, help="Clean reference stock .bin (e.g. 362287.bin)")
    p3.add_argument("--target-mod", type=Path, required=True, help="Modified target .bin to restore (e.g. rom1.bin)")
    p3.add_argument("--sibling-oem", type=Path, required=True, help="Same-market sibling .bin (e.g. ES.bin)")
    p3.add_argument("--context-bytes", type=int, default=16, help="Surrounding context window size (default: 16)")
    p3.add_argument("--json-out", type=Path, default=None, help="Optional JSON output path")
    p3.set_defaults(func=_cmd_three_way)

    pp = sub.add_parser("post-build", help="Run full 4,359-item XDF + raw-byte post-build verification")
    pp.add_argument("--built", type=Path, required=True, help="Newly built 1MB .bin")
    pp.add_argument("--base", type=Path, required=True, help="Base 1MB .bin before patching")
    pp.add_argument("--xdf", type=Path, required=True, help="Aligned .xdf matching built/base .bin")
    pp.add_argument("--donor-rom", type=Path, default=None, help="Optional donor tuned .bin for 1:1 physical check")
    pp.add_argument("--donor-xdf", type=Path, default=None, help="Aligned .xdf matching --donor-rom")
    pp.add_argument(
        "--allow-items",
        type=str,
        default=None,
        help="Optional comma-separated allowlist of XDF item titles expected to change",
    )
    pp.set_defaults(func=_cmd_post_build)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
