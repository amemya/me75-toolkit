"""Reusable 3-way context-matched byte-cluster auditor and full 4,359-item post-build ROM verifier.

Implements the core safety procedures required by `.agents/rules/me75-safety-and-conventions.md`:

1. `three-way`:
   Multi-stage audit of all raw byte-difference clusters between a reference OEM stock ROM
   (e.g. `362287.bin` [HJ]) and a modified target ROM (e.g. `rom1.bin` [EN]) using a sibling
   same-market ROM (e.g. `ES.bin`):
     - Stage 1 (`CHECKSUM_IGNORE`): Excludes Bosch ME7.5 multipoint checksum descriptor table
       (`0x1FBFE..0x1FFFD`) and main checksum blocks (`0x8FC3C..0x8FC43`, `0x90B4E..0x90B5E`,
       `0xFFFE0..0xFFFFF`), which `ME7Sum.exe` recalculates.
     - Stage 2 (`--sibling-tuned-items` guard): Prevents tuned regions in `sibling_oem` (e.g.
       ES Stage 1's 11 modified maps/limiters) from ever being falsely accepted as `KEEP_TARGET_OEM`.
     - Stage 3 (16B surrounding context byte match -> XDF item-level physical comparison fallback
       when `--target-xdf` & `--sibling-xdf` are supplied -> optional `--known-oem-profile japan-en`).
     - Stage 4 (`UNRESOLVED_ASK_USER`): Explicitly isolates any cluster that cannot be proven by
       Stages 1-3 so an agent asks the user instead of guessing.

2. `post-build`:
   Independent full 4,359-item XDF physical-value + unmapped raw-byte audit on a built ROM:
     - IMPORTANT: Never reports `PASSED` unless an explicit verification policy (`--allow-items`
       or `--policy japan-oem-stock`) is provided! Without one, runs in `INFO (diff listing only)`
       mode so a buggy ROM can never pass a vacuous audit.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import struct
import sys
from typing import Dict, List, Optional, Sequence, Set, Tuple

from xdf_parser import XdfItem, parse_xdf, read_item_physical


# Bosch ME7.5 1MB (06A906032HJ / EN family) checksum & multipoint CRC descriptor regions
# 0x1FBFE..0x1FFFD: 64 x 16-byte Multipoint Checksum Table ([u32 start, u32 end, u32 sum, u32 ~sum])
ME75_CHECKSUM_RANGES: Tuple[Tuple[int, int, str], ...] = (
    (0x1FBFE, 0x1FFFD, "Multipoint CRC/Checksum Descriptor Table (64x16B)"),
    (0x8FC3C, 0x8FC43, "Code-bank Intermediate Checksum Block 1"),
    (0x90B4E, 0x90B5E, "Code-bank Intermediate Checksum Block 2"),
    (0xFFFE0, 0xFFFFF, "Main Flash Footer Checksum Block"),
)

# Verified Japanese-spec 06A906032EN (5MT) OEM differences vs 06A906032HJ (EU4 5MT)
# Documented in `.agents/skills/me75-rom-builder-and-porting/references/ecu-inventory-and-japan-oem.md` §4
JAPAN_EN_OEM_RANGES: Tuple[Tuple[int, int, str], ...] = (
    (0x10006, 0x1002E, "EN EPK software build identification string"),
    (0x104A8, 0x104A8, "AZSTLU misfire blanking after start (EN=1 vs HJ=4)"),
    (0x1078D, 0x10824, "DCLA Japanese OBD (CWOBD=5) error classes (0x13/0x14; CLAKAT must be != 0)"),
    (0x10940, 0x109D7, "TSF Japanese OBD healing counters (0xFF, verified EN==ES)"),
    (0x1124B, 0x1124C, "VAG part suffix 'EN'"),
    (0x13314, 0x1331B, "AHEAGW_1_A..AHEARV_0_A (0xFFFF, verified EN==ES)"),
    (0x13A04, 0x13A1B, "SAE J2012 P-code table entry (EN P0324 vs HJ/ES P0642)"),
    (0x15548, 0x1555F, "FKSTT_1_A cold-start factor (verified EN==ES)"),
    (0x159A0, 0x159A1, "VARDEF default soft coding (04500 Japan 5MT)"),
    (0x181BE, 0x181BE, "CWOBD = 5 (Japan OBD config, verified EN==ES)"),
    (0x181DF, 0x18208, "DKATLRS catalyst diagnosis axes (verified EN==ES)"),
    (0x183C5, 0x183D2, "Bosch HW/SW string (0261207297 / 363089) & CWNOSCAT=0"),
    (0x1844D, 0x1844D, "TMILAS = 1 (verified EN==ES)"),
    (0x187C0, 0x18886, "DKATLRS catalyst diagnosis maps (verified EN==ES)"),
    (0x18C53, 0x18C5E, "FNSSM_1_A post-start factor (verified EN==ES)"),
    (0x1A155, 0x1A165, "DLDP EVAP leak-diagnosis config (CWDLDP/DELTATA/DTMLDP)"),
    (0x1BBE0, 0x1BC5F, "DKATLRS & SDLAOF rear-O2/catalyst thresholds (verified EN==ES)"),
    (0x1BFDF, 0x1BFDF, "KFWWNS tail byte 0x8E (verified EN==ES)"),
    (0x1DDBA, 0x1DDBD, "CWFA196/CWFA196A readiness codeword = 0 (verified EN==ES)"),
    (0x1E2B8, 0x1E72F, "OBD Mode $06 / KWP measuring block PID table"),
    (0x1FA3E, 0x1FA3F, "VMAXNB = 210.0 km/h Japanese factory speed limiter"),
    (0x28002, 0x28031, "VCDS valid Soft Coding table for Japan 5MT (04500 etc.)"),
)

# Documented §4.4 decision for 06A906032EN (5MT): boost/DV diagnosis tables where 5AT ES differs slightly from 5MT HJ
JAPAN_EN_SECTION44_REVERT_RANGES: Tuple[Tuple[int, int, str], ...] = (
    (0x19A2F, 0x19A33, "EDLDRP / LKVDKNMN boost/DV diagnosis thresholds (§4.4: use 5MT HJ stock)"),
    (0x19A38, 0x19A3F, "TDLDRA / TDLKVDK* diagnosis debounce timers (§4.4: use 5MT HJ stock)"),
    (0x1F18D, 0x1F204, "KFVPDKLD throttle pressure-ratio map (§4.4: use 5MT HJ stock over 5AT ES)"),
)

DEFAULT_ES_TUNED_ITEMS: Set[str] = {
    "LDRXN",
    "LDRXNZK",
    "KFLDIMX",
    "KFLDRL",
    "KFZW",
    "KFZWOP",
    "KFKHFM",
    "KFMIZUFIL",
    "NMAX",
    "NMAXDV",
    "VMAXNB",
}


def _in_ranges(addr: int, ranges: Sequence[Tuple[int, int, str]]) -> Optional[str]:
    for lo, hi, desc in ranges:
        if lo <= addr <= hi:
            return desc
    return None


def _span_in_ranges(s: int, e: int, ranges: Sequence[Tuple[int, int, str]]) -> Optional[str]:
    descs: List[str] = []
    for b in range(s, e + 1):
        d = _in_ranges(b, ranges)
        if d is None:
            return None
        if d not in descs:
            descs.append(d)
    return "; ".join(descs)


@dataclass
class ThreeWayClusterVerdict:
    cluster_index: int
    start_addr: int
    end_addr: int
    length: int
    raw_ctx_verdict: str  # REVERT_TO_REF_STOCK | KEEP_TARGET_OEM | INSPECT_3WAY | NO_CTX_MATCH
    final_decision: str   # REVERT_TO_REF_STOCK | KEEP_TARGET_OEM | CHECKSUM_IGNORE | SIBLING_TUNED_REVERT | UNRESOLVED_ASK_USER
    resolution_source: str
    overlapping_xdf_items: List[str] = field(default_factory=list)
    sibling_addr: Optional[int] = None
    eq_ref_bytes: int = 0
    eq_target_bytes: int = 0
    ref_hex_preview: str = ""
    target_hex_preview: str = ""
    sibling_hex_preview: str = ""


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
    allowed: Optional[bool]  # None when running in diff-only INFO mode
    reason: str = ""


def audit_three_way_clusters(
    ref_stock: bytes,
    target_mod: bytes,
    sibling_oem: bytes,
    context_bytes: int = 16,
    merge_gap: int = 4,
    search_radius: int = 0x1000,
    target_xdf_items: Optional[Sequence[XdfItem]] = None,
    sibling_xdf_items: Optional[Sequence[XdfItem]] = None,
    sibling_tuned_titles: Optional[Set[str]] = None,
    known_oem_profile: str = "none",
) -> List[ThreeWayClusterVerdict]:
    """Run multi-stage 3-way cluster audit between ref_stock, target_mod, and sibling_oem."""
    if not (len(ref_stock) == len(target_mod) == len(sibling_oem)):
        raise ValueError("All three ROMs must have identical byte length (1,048,576 bytes).")
    if context_bytes < 8:
        raise ValueError("context_bytes must be >= 8 to prevent uniform 0xFF/0x00 padding false matches.")

    rom_len = len(ref_stock)
    sib_tuned = sibling_tuned_titles or set()
    sib_by_title: Dict[str, XdfItem] = {it.title: it for it in sibling_xdf_items} if sibling_xdf_items else {}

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

        # Find overlapping XDF items that actually differ between ref_stock and target_mod
        ov_items: List[XdfItem] = []
        if target_xdf_items:
            raw_ov = [
                it
                for it in target_xdf_items
                if it.hn_address <= e
                and (it.hn_address + it.byte_size - 1) >= s
                and ref_stock[it.hn_address : it.hn_address + it.byte_size]
                != target_mod[it.hn_address : it.hn_address + it.byte_size]
            ]
            non_alias = [it for it in raw_ov if it.title not in ("KFTARXZK", "SWK108LDUW", "SWK208LDUW", "TKFTARX")]
            # If a single relocated TABLE (e.g. KFMLDMX 128B) completely covers [s..e], prefer it over unmoved scalar aliases
            covering_tables = [
                it
                for it in non_alias
                if it.kind == "TABLE" and it.byte_size >= 64 and it.hn_address <= s and (it.hn_address + it.byte_size - 1) >= e
            ]
            ov_items = covering_tables if len(covering_tables) == 1 else (non_alias if non_alias else raw_ov)
        ov_titles = [it.title for it in ov_items]
        hits_sib_tuned = any(t in sib_tuned for t in ov_titles)

        # Raw 16B context window lookup
        lo = max(0, s - search_radius)
        hi = min(rom_len, e + search_radius)
        sib_addr: Optional[int] = None
        sib_bytes: Optional[bytes] = None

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
                raw_v = "REVERT_TO_REF_STOCK"
            elif sib_bytes == b_tgt:
                raw_v = "KEEP_TARGET_OEM"
            else:
                raw_v = "INSPECT_3WAY"
        else:
            raw_v = "NO_CTX_MATCH"

        # Multi-stage final decision cascade:
        cs_desc = _span_in_ranges(s, e, ME75_CHECKSUM_RANGES)
        oem_desc = (
            _span_in_ranges(s, e, JAPAN_EN_OEM_RANGES) if known_oem_profile == "japan-en" else None
        )
        sec44_desc = (
            _span_in_ranges(s, e, JAPAN_EN_SECTION44_REVERT_RANGES) if known_oem_profile == "japan-en" else None
        )

        if cs_desc is not None:
            final_dec = "CHECKSUM_IGNORE"
            src_note = f"Stage 1 Checksum exclusion: {cs_desc}"
        elif hits_sib_tuned:
            # Stage 2: Sibling ROM is tuned here, so sibling == target MUST NOT be used as OEM proof!
            if raw_v == "REVERT_TO_REF_STOCK":
                final_dec = "REVERT_TO_REF_STOCK"
                src_note = "Stage 2 Sibling-tuned item, but these specific bytes are untouched OEM (sibling==ref)"
            elif oem_desc is not None:
                final_dec = "KEEP_TARGET_OEM"
                src_note = f"Stage 2/3 Sibling tuned here, resolved via OEM profile: {oem_desc}"
            elif known_oem_profile == "none":
                final_dec = "UNRESOLVED_ASK_USER"
                src_note = (
                    f"Stage 2 Overlaps sibling-tuned item(s) {ov_titles} with no OEM profile — "
                    "confirm whether market OEM equals ref_stock or target_mod (e.g. VMAXNB)"
                )
            else:
                final_dec = "SIBLING_TUNED_REVERT"
                src_note = f"Stage 2 Overlaps sibling-tuned item(s) {ov_titles}; revert to ref_stock for pure stock base"
        elif raw_v == "REVERT_TO_REF_STOCK":
            # Note: check if known OEM profile explicitly overrides (e.g. EPK byte 0x10006 or EN-specific P-code/PID table)
            if oem_desc is not None:
                final_dec = "KEEP_TARGET_OEM"
                src_note = f"Stage 3 Known EN-specific OEM profile override (ES==HJ here): {oem_desc}"
            else:
                final_dec = "REVERT_TO_REF_STOCK"
                src_note = "Stage 3 16B-context exact byte match (sibling==ref_stock)"
        elif raw_v == "KEEP_TARGET_OEM":
            final_dec = "KEEP_TARGET_OEM"
            src_note = "Stage 3 16B-context exact byte match (sibling==target_mod)"
        else:
            # Stage 3b: XDF item-level physical value comparison when byte context failed (e.g. adjacent edits)
            resolved_by_xdf = False
            if ov_items and sib_by_title:
                all_eq_ref = True
                all_eq_tgt = True
                compared_any = False
                for tit in ov_items:
                    sit = sib_by_title.get(tit.title)
                    if sit is None or sit.byte_size != tit.byte_size or tit.title in sib_tuned:
                        all_eq_ref = False
                        all_eq_tgt = False
                        break
                    m_ref, _, _ = read_item_physical(tit, ref_stock, use_aligned=False)
                    m_tgt, _, _ = read_item_physical(tit, target_mod, use_aligned=False)
                    m_sib, _, _ = read_item_physical(sit, sibling_oem, use_aligned=False)
                    f_ref = [v for r in m_ref for v in r]
                    f_tgt = [v for r in m_tgt for v in r]
                    f_sib = [v for r in m_sib for v in r]
                    compared_any = True
                    if not all(abs(a - b) < 1e-4 for a, b in zip(f_sib, f_ref)):
                        all_eq_ref = False
                    if not all(abs(a - b) < 1e-4 for a, b in zip(f_sib, f_tgt)):
                        all_eq_tgt = False

                if compared_any and all_eq_ref:
                    final_dec = "REVERT_TO_REF_STOCK"
                    src_note = f"Stage 3b XDF item physical match (sibling==ref_stock on {ov_titles})"
                    resolved_by_xdf = True
                elif compared_any and all_eq_tgt:
                    final_dec = "KEEP_TARGET_OEM"
                    src_note = f"Stage 3b XDF item physical match (sibling==target_mod on {ov_titles})"
                    resolved_by_xdf = True

            if not resolved_by_xdf:
                if sec44_desc is not None:
                    final_dec = "REVERT_TO_REF_STOCK"
                    src_note = f"Stage 3c Resolved via OEM inventory: {sec44_desc}"
                elif oem_desc is not None:
                    # Check DCLA 0x00 single-byte decat hack warning inside DCLA block!
                    if 0x1078D <= s <= 0x10824 and any(
                        target_mod[p] == 0x00 and ref_stock[p] != 0x00 for p in range(s, e + 1)
                    ):
                        zero_addrs = [
                            f"0x{p:05X}" for p in range(s, e + 1) if target_mod[p] == 0x00 and ref_stock[p] != 0x00
                        ]
                        final_dec = "KEEP_TARGET_OEM"
                        src_note = (
                            f"Stage 3c Known OEM DCLA ({oem_desc}), EXCEPT zeroed byte(s) {zero_addrs} "
                            "must be restored to 0x13!"
                        )
                    else:
                        final_dec = "KEEP_TARGET_OEM"
                        src_note = f"Stage 3c Known OEM inventory match: {oem_desc}"
                else:
                    final_dec = "UNRESOLVED_ASK_USER"
                    src_note = "Stage 4 Undecided by checksum/context/XDF/inventory — MUST confirm with user!"

        verdicts.append(
            ThreeWayClusterVerdict(
                cluster_index=ci,
                start_addr=s,
                end_addr=e,
                length=ln,
                raw_ctx_verdict=raw_v,
                final_decision=final_dec,
                resolution_source=src_note,
                overlapping_xdf_items=ov_titles,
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
    policy: str = "none",
    target_oem_ref: Optional[bytes] = None,
) -> Tuple[Optional[bool], List[PostBuildItemChange], List[Tuple[int, int, bool, str]]]:
    """Audit all 4,359 XDF items + unmapped raw bytes between built_rom and base_rom.

    Returns `(verdict_ok, item_changes, unmapped_clusters_with_status)`:
      - When BOTH `allowed_titles is None` and `policy == "none"`, `verdict_ok` is `None`
        (informational diff-listing mode ONLY — never claims `PASSED`!).
      - When `policy == "japan-oem-stock"`, every differing byte (both XDF-mapped and unmapped)
        must lie inside `JAPAN_EN_OEM_RANGES` or `ME75_CHECKSUM_RANGES`, AND safety invariants
        (`CW_NOROMCHKRESET == 0`, `CLAKAT != 0`) must hold, otherwise `verdict_ok` is `False`!
      - When `allowed_titles` is supplied, every changed XDF item (or overlapping byte alias)
        must belong to `allowed_titles`, `unmapped` must be empty, and `donor_rom` (if given)
        must match 1:1 in physical units.
    """
    if len(built_rom) != len(base_rom):
        raise ValueError(f"ROM size mismatch: built={len(built_rom)} vs base={len(base_rom)}")

    has_policy = (allowed_titles is not None) or (policy != "none")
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

        is_allowed: Optional[bool] = None
        reason = ""

        if not has_policy:
            is_allowed = None
        elif policy == "japan-oem-stock":
            diff_positions = [k for k in range(a, a + sz) if built_rom[k] != base_rom[k]]
            bad_pos = [
                k
                for k in diff_positions
                if _in_ranges(k, JAPAN_EN_OEM_RANGES) is None and _in_ranges(k, ME75_CHECKSUM_RANGES) is None
            ]
            if bad_pos:
                is_allowed = False
                reason = f"non-OEM diff @ 0x{bad_pos[0]:05X}"
            elif it.title == "CLAKAT" and built_rom[a] == 0:
                is_allowed = False
                reason = "CLAKAT==0 (cat diagnosis disabled hack!)"
            elif it.title == "CW_NOROMCHKRESET" and built_rom[a] != 0:
                is_allowed = False
                reason = f"CW_NOROMCHKRESET=={built_rom[a]} (checksum reset bypass!)"
            else:
                is_allowed = True
                reason = _in_ranges(diff_positions[0], JAPAN_EN_OEM_RANGES) or "Checksum block"
        else:
            assert allowed_titles is not None
            if it.title in allowed_titles:
                if donor_rom is not None and donor_match is False:
                    is_allowed = False
                    reason = "donor physical value mismatch"
                else:
                    is_allowed = True
                    reason = "explicitly allowed"
            else:
                diff_positions = [k for k in range(a, a + sz) if built_rom[k] != base_rom[k]]
                if all(allowed_byte_mask[k] == 1 for k in diff_positions):
                    is_allowed = True
                    reason = "overlapping XDF alias of allowed map"
                else:
                    is_allowed = False
                    reason = "not in --allow-items"

        if is_allowed is False:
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
                reason=reason,
            )
        )

    unmapped_diffs = [i for i in range(len(base_rom)) if built_rom[i] != base_rom[i] and covered[i] == 0]
    raw_unmapped: List[Tuple[int, int]] = []
    for idx in unmapped_diffs:
        if not raw_unmapped or idx > raw_unmapped[-1][1] + 4:
            raw_unmapped.append((idx, idx))
        else:
            raw_unmapped[-1] = (raw_unmapped[-1][0], idx)

    unmapped_status: List[Tuple[int, int, bool, str]] = []
    for s, e in raw_unmapped:
        if not has_policy:
            unmapped_status.append((s, e, True, "info mode"))
        elif policy == "japan-oem-stock":
            desc = _span_in_ranges(s, e, JAPAN_EN_OEM_RANGES) or _span_in_ranges(s, e, ME75_CHECKSUM_RANGES)
            if desc is not None:
                unmapped_status.append((s, e, True, desc))
            else:
                unmapped_status.append((s, e, False, "unexpected unmapped byte change"))
                all_ok = False
        else:
            unmapped_status.append((s, e, False, "unexpected unmapped byte change outside --allow-items"))
            all_ok = False

    if policy == "japan-oem-stock":
        # Mandatory Japan 5MT 06A906032EN OEM invariants (prevents over-reverting to EU HJ!)
        coding_words = struct.unpack_from("<24H", built_rom, 0x28002)
        invariants = [
            (built_rom[0x1124B:0x1124D] == b"EN", 0x1124B, "ECU part suffix must be 'EN' (0x1124B)"),
            (struct.unpack_from("<H", built_rom, 0x159A0)[0] == 4500, 0x159A0, "VARDEF must be 4500 (Japan 5MT)"),
            (4500 in coding_words, 0x28002, "VCDS coding table 0x28002..0x28031 must include 04500 (Japan 5MT)"),
            (built_rom[0x181BE] == 5, 0x181BE, "CWOBD must be 5 (Japan OBD)"),
            (built_rom[0x107D8] == 0x13, 0x107D8, "CLAKAT must be 0x13 (Japan OEM, not 0x03 EU or 0x00 decat)"),
            (built_rom[0x11C67] == 0, 0x11C67, "CW_NOROMCHKRESET must be 0"),
            (struct.unpack_from("<H", built_rom, 0x1FA3E)[0] == 26880, 0x1FA3E, "VMAXNB must be 210.0 km/h (raw 26880)"),
        ]
        for inv_ok, inv_addr, inv_msg in invariants:
            if not inv_ok:
                all_ok = False
                unmapped_status.append((inv_addr, inv_addr + 1, False, f"Missing mandatory Japan EN invariant: {inv_msg}"))

        # If original target EN dump (--target-oem-ref) is supplied, enforce 100% byte preservation across all 22 JAPAN_EN_OEM_RANGES
        if target_oem_ref is not None:
            for lo, hi, desc in JAPAN_EN_OEM_RANGES:
                for p in range(lo, hi + 1):
                    expected_b = 0x13 if (p == 0x107D8 and target_oem_ref[p] == 0x00) else target_oem_ref[p]
                    if built_rom[p] != expected_b:
                        all_ok = False
                        unmapped_status.append(
                            (p, p, False, f"OEM range byte mismatch @ 0x{p:05X} ({desc}): got 0x{built_rom[p]:02X}, expected 0x{expected_b:02X}")
                        )
                        break

    verdict_ok: Optional[bool] = all_ok if has_policy else None
    return verdict_ok, changes, unmapped_status


def _cmd_three_way(args: argparse.Namespace) -> int:
    ref_b = args.ref_stock.read_bytes()
    tgt_b = args.target_mod.read_bytes()
    sib_b = args.sibling_oem.read_bytes()

    tgt_xdf = parse_xdf(args.target_xdf)[0] if args.target_xdf else None
    sib_xdf = parse_xdf(args.sibling_xdf)[0] if args.sibling_xdf else None

    if args.sibling_tuned_items == "es-stage1":
        sib_tuned = set(DEFAULT_ES_TUNED_ITEMS)
    elif args.sibling_tuned_items:
        sib_tuned = {x.strip() for x in args.sibling_tuned_items.split(",") if x.strip()}
    else:
        sib_tuned = set()

    verdicts = audit_three_way_clusters(
        ref_stock=ref_b,
        target_mod=tgt_b,
        sibling_oem=sib_b,
        context_bytes=args.context_bytes,
        target_xdf_items=tgt_xdf,
        sibling_xdf_items=sib_xdf,
        sibling_tuned_titles=sib_tuned,
        known_oem_profile=args.known_oem_profile,
    )

    raw_counts: Dict[str, int] = {}
    final_counts: Dict[str, int] = {}
    for v in verdicts:
        raw_counts[v.raw_ctx_verdict] = raw_counts.get(v.raw_ctx_verdict, 0) + 1
        final_counts[v.final_decision] = final_counts.get(v.final_decision, 0) + 1

    print(
        f"=== 3-Way Multi-Stage Audit (context={args.context_bytes}B, profile={args.known_oem_profile}): "
        f"{len(verdicts)} clusters ==="
    )
    print("  Raw 16B-context counts :", raw_counts)
    print("  Final decision counts  :", final_counts)

    if not args.unresolved_only:
        for v in verdicts:
            sib_loc = f"@0x{v.sibling_addr:05X}" if v.sibling_addr is not None else "   -    "
            xdf_str = ",".join(v.overlapping_xdf_items[:3]) or "(unmapped)"
            print(
                f"  #{v.cluster_index:03d} 0x{v.start_addr:05X}..0x{v.end_addr:05X} ({v.length:4d}B) | "
                f"{v.final_decision:21s} (raw={v.raw_ctx_verdict:19s} {sib_loc}) | {xdf_str:24s} | {v.resolution_source}"
            )

    unresolved = [v for v in verdicts if v.final_decision == "UNRESOLVED_ASK_USER"]
    print(f"\n=== UNRESOLVED CLUSTERS REQUIRING USER CONFIRMATION: {len(unresolved)} ===")
    for v in unresolved:
        xdf_str = ",".join(v.overlapping_xdf_items) or "(unmapped)"
        print(
            f"  [ASK USER] #{v.cluster_index:03d} 0x{v.start_addr:05X}..0x{v.end_addr:05X} ({v.length}B) "
            f"items={xdf_str} | ref={v.ref_hex_preview} | tgt={v.target_hex_preview} | sib={v.sibling_hex_preview}"
        )

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        revert_spans = [
            {
                "start_hex": f"0x{v.start_addr:05X}",
                "end_hex": f"0x{v.end_addr:05X}",
                "start": v.start_addr,
                "end_inclusive": v.end_addr,
                "items": v.overlapping_xdf_items,
                "reason": v.resolution_source,
            }
            for v in verdicts
            if v.final_decision in ("REVERT_TO_REF_STOCK", "SIBLING_TUNED_REVERT")
        ]
        byte_overrides = []
        for v in verdicts:
            if 0x1078D <= v.start_addr <= 0x10824 and v.final_decision == "KEEP_TARGET_OEM":
                for p in range(v.start_addr, v.end_addr + 1):
                    if tgt_b[p] == 0x00 and ref_b[p] != 0x00:
                        byte_overrides.append(
                            {
                                "address_hex": f"0x{p:05X}",
                                "address": p,
                                "value_hex": "0x13",
                                "value": 0x13,
                                "reason": "Restore zeroed DCLA byte (e.g. CLAKAT decat hack) to Japan OEM 0x13",
                            }
                        )
        payload = {
            "raw_counts": raw_counts,
            "final_counts": final_counts,
            "unresolved_count": len(unresolved),
            "revert_regions": revert_spans,
            "byte_overrides": byte_overrides,
            "clusters": [asdict(v) for v in verdicts],
        }
        args.json_out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Wrote JSON audit + candidate revert_regions list to {args.json_out}")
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

    target_oem_b = args.target_oem_ref.read_bytes() if args.target_oem_ref else None

    verdict_ok, changes, unmapped = verify_post_build(
        built_rom=built_b,
        base_rom=base_b,
        xdf_items=xdf_items,
        donor_rom=donor_b,
        donor_items=donor_items,
        allowed_titles=allow_set,
        policy=args.policy,
        target_oem_ref=target_oem_b,
    )

    raw_diff_cnt = sum(1 for a, b in zip(built_b, base_b) if a != b)
    mode_label = (
        f"policy={args.policy}"
        if args.policy != "none"
        else (f"allow-items ({len(allow_set)} items)" if allow_set is not None else "INFO / DIFF-LIST ONLY (no policy)")
    )
    print(
        f"=== Post-Build Full XDF Audit [{mode_label}]: {args.built.name} vs {args.base.name} "
        f"({len(xdf_items)} items checked, {raw_diff_cnt} raw bytes changed) ==="
    )
    for c in changes:
        if c.allowed is None:
            tag = "DIFF"
        elif c.allowed:
            tag = "OK  "
        else:
            tag = "FAIL"
        d_str = f", donor_1to1={c.donor_exact_match}" if c.donor_exact_match is not None else ""
        r_str = f" ({c.reason})" if c.reason else ""
        print(
            f"  [{tag}] 0x{c.address:05X} ({c.byte_size:3d}B) {c.title:16s} [{','.join(c.categories[:2]):18s}]: "
            f"[{c.base_min:.3f}..{c.base_max:.3f}] -> [{c.built_min:.3f}..{c.built_max:.3f}] {c.units}{d_str}{r_str}"
        )

    if unmapped:
        print(f"  Unmapped raw-byte diff clusters ({len(unmapped)}):")
        for s, e, u_ok, u_note in unmapped:
            utag = "INFO" if verdict_ok is None else ("OK  " if u_ok else "FAIL")
            print(f"    [{utag}] 0x{s:05X}..0x{e:05X} ({e - s + 1:3d}B) — {u_note}")

    if verdict_ok is None:
        print(
            "\nNOTE: Listed all differences (INFO mode). No PASS/FAIL judgment was made because neither "
            "--allow-items nor --policy was specified."
        )
        return 0
    if not verdict_ok:
        failed_titles = [c.title for c in changes if c.allowed is False]
        print(
            f"\nERROR: Post-build audit FAILED! Disallowed/mismatched items ({len(failed_titles)}): "
            f"{failed_titles[:20]}",
            file=sys.stderr,
        )
        return 1

    print(f"\nSUCCESS: Post-build full 4,359-item XDF & raw-byte audit PASSED under [{mode_label}].")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Bosch ME7.5 multi-stage 3-way byte auditor & policy-enforced 4,359-item post-build verifier."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p3 = sub.add_parser("three-way", help="Run multi-stage 16B-context + XDF + OEM-profile 3-way cluster audit")
    p3.add_argument("--ref-stock", type=Path, required=True, help="Clean reference stock .bin (e.g. 362287.bin)")
    p3.add_argument("--target-mod", type=Path, required=True, help="Modified target .bin to restore (e.g. rom1.bin)")
    p3.add_argument("--sibling-oem", type=Path, required=True, help="Same-market sibling .bin (e.g. ES.bin)")
    p3.add_argument("--context-bytes", type=int, default=16, help="Surrounding context window size (default: 16)")
    p3.add_argument("--target-xdf", type=Path, default=None, help="Aligned .xdf for ref-stock/target-mod (enables XDF fallback)")
    p3.add_argument("--sibling-xdf", type=Path, default=None, help="Aligned .xdf for sibling-oem (enables XDF fallback)")
    p3.add_argument(
        "--sibling-tuned-items",
        type=str,
        default="",
        help="Comma-separated titles tuned in sibling-oem (or preset 'es-stage1') to exclude from OEM KEEP proof",
    )
    p3.add_argument(
        "--known-oem-profile",
        choices=("none", "japan-en"),
        default="none",
        help="Optional documented market-OEM region profile ('japan-en' for 06A906032EN vs HJ)",
    )
    p3.add_argument("--unresolved-only", action="store_true", help="Print only summary + unresolved clusters")
    p3.add_argument("--json-out", type=Path, default=None, help="Optional JSON output (includes candidate revert_regions)")
    p3.set_defaults(func=_cmd_three_way)

    pp = sub.add_parser("post-build", help="Run full 4,359-item XDF + raw-byte post-build verification")
    pp.add_argument("--built", type=Path, required=True, help="Newly built 1MB .bin")
    pp.add_argument("--base", type=Path, required=True, help="Base 1MB .bin to compare against")
    pp.add_argument("--xdf", type=Path, required=True, help="Aligned .xdf matching built/base .bin")
    pp.add_argument("--donor-rom", type=Path, default=None, help="Optional donor tuned .bin for 1:1 physical check")
    pp.add_argument("--donor-xdf", type=Path, default=None, help="Aligned .xdf matching --donor-rom")
    pp.add_argument(
        "--allow-items",
        type=str,
        default=None,
        help="Comma-separated allowlist of XDF item titles permitted to change vs --base",
    )
    pp.add_argument(
        "--policy",
        choices=("none", "japan-oem-stock"),
        default="none",
        help="Built-in verification policy ('japan-oem-stock' verifies pure 06A906032EN stock vs 06A906032HJ)",
    )
    pp.add_argument(
        "--target-oem-ref",
        type=Path,
        default=None,
        help="Optional original target ROM (e.g. data/rom1.bin) to verify 100%% byte preservation across all JAPAN_EN_OEM_RANGES",
    )
    pp.set_defaults(func=_cmd_post_build)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
