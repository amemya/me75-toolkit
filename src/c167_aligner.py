"""C167 machine-code reference extractor and Viterbi DP XDF-to-ROM address aligner.

Aligns a Bosch ME7.5 DAMOS/mesim XDF (e.g. 06A906032HN.xdf or an already-aligned sibling
XDF such as 06A906032HJ_EN_aligned.xdf) onto any target ME7.5 1.8T 1MB ROM that has
piecewise calibration block shifts across 0x10000..0x2FFFF.

Works both with NumPy (fast vectorized DP) and without NumPy (pure Python 3 stdlib
fallback so fresh environments without pip packages never fail with ImportError).
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
import struct
from typing import Dict, List, Optional, Sequence, Set, Tuple
import xml.etree.ElementTree as ET

try:
    import numpy as np  # type: ignore
    HAS_NUMPY = True
except ImportError:
    np = None  # type: ignore
    HAS_NUMPY = False

from xdf_parser import XdfItem, decode_raw_array


# C167 direct memory load opcodes (reg, mem16) — guaranteed memory address, never immediate literal!
C167_DIRECT_MEM_READ_OPS = {
    0xF2,  # MOV reg, mem16
    0xF4,  # MOVB rl/rh, mem16
    0xC2,  # MOVBZ reg, mem16
    0xD2,  # MOVBS reg, mem16
    0x02,  # ADD reg, mem16
    0x12,  # ADDC reg, mem16
    0x22,  # SUB reg, mem16
    0x42,  # CMP reg, mem16
    0x62,  # AND reg, mem16
    0x72,  # OR reg, mem16
}


@dataclass
class C167RomRefs:
    """Calibration pointers extracted from C167 executable sections."""

    all_refs: Set[int] = field(default_factory=set)
    # Direct (z_addr, x_axis_hdr) pairs used by ME7.5 shared-axis table lookups (near & far)
    r12_r13_pairs: Set[Tuple[int, int]] = field(default_factory=set)
    # Map from target calibration address -> sample C167 code PCs that reference it
    xrefs: Dict[int, List[int]] = field(default_factory=dict)

    def _add_ref(self, phys_addr: int, code_pc: int) -> None:
        if 0x10000 <= phys_addr < 0x30000:
            self.all_refs.add(phys_addr)
            lst = self.xrefs.setdefault(phys_addr, [])
            if len(lst) < 8:
                lst.append(code_pc)


def _decode_far_pair(off16: int, page_or_seg: int) -> Optional[int]:
    if 0x204 <= page_or_seg <= 0x20B:
        return ((page_or_seg - 0x200) * 0x4000) + (off16 & 0x3FFF)
    if page_or_seg in (0x81, 0x82):
        return ((page_or_seg - 0x80) * 0x10000) + off16
    return None


def extract_c167_refs(rom: bytes) -> C167RomRefs:
    """Scan C167 code banks for DPP0/DPP1 (0x204/0x205) and EXTP/EXTS/far-pointer refs."""
    res = C167RomRefs()
    rom_len = len(rom)

    pos = 0
    while pos < rom_len - 16:
        # Skip calibration data regions (0x10000..0x1FFFF and 0x26800..0x28FFF)
        if (0x10000 <= pos < 0x20000) or (0x26800 <= pos < 0x29000):
            pos += 2
            continue

        b0 = rom[pos]
        b1 = rom[pos + 1]

        # 1. EXTP #pag10, #cnt (D7 [01_cc_0000] pag_lo pag_hi)
        if b0 == 0xD7 and (b1 & 0xCF) == 0x40:
            cnt = ((b1 >> 4) & 0x03) + 1
            pag = rom[pos + 2] | ((rom[pos + 3] & 0x03) << 8)
            cur = pos + 4
            if 0x204 <= pag <= 0x20B:
                for _ in range(cnt):
                    if cur + 4 <= rom_len:
                        off16 = struct.unpack_from("<H", rom, cur + 2)[0]
                        phys = ((pag - 0x200) * 0x4000) + (off16 & 0x3FFF)
                        res._add_ref(phys, cur)
                        cur += 4
            else:
                # Skip overridden instructions so RAM pages (0xE0..0xE3) are never misread as DPP0/DPP1
                cur = pos + 4 + 4 * cnt
            pos = cur
            continue

        # 2. EXTS #seg8, #cnt (D7 [10_cc_0000] seg 00)
        if b0 == 0xD7 and (b1 & 0xCF) == 0x80:
            cnt = ((b1 >> 4) & 0x03) + 1
            seg = rom[pos + 2]
            cur = pos + 4
            if seg in (0x81, 0x82):
                for _ in range(cnt):
                    if cur + 4 <= rom_len:
                        off16 = struct.unpack_from("<H", rom, cur + 2)[0]
                        phys = ((seg - 0x80) * 0x10000) + off16
                        res._add_ref(phys, cur)
                        cur += 4
            else:
                cur = pos + 4 + 4 * cnt
            pos = cur
            continue

        # 3. MOV Rx, #imm16 (E6 F0..FF lo hi) and direct DPP0/DPP1 memory read operands
        if b0 == 0xE6 and (0xF0 <= b1 <= 0xFF):
            imm1 = struct.unpack_from("<H", rom, pos + 2)[0]
            paired_far = False
            for look in (pos + 4, pos - 4, pos + 8):
                if 0 <= look <= rom_len - 4 and rom[look] == 0xE6 and (0xF0 <= rom[look + 1] <= 0xFF):
                    imm2 = struct.unpack_from("<H", rom, look + 2)[0]
                    if 0x204 <= imm2 <= 0x20B:
                        phys = ((imm2 - 0x200) * 0x4000) + (imm1 & 0x3FFF)
                        res._add_ref(phys, pos)
                        paired_far = True
                    elif imm2 in (0x81, 0x82) and look == pos + 4 and (rom[look + 1] == b1 + 1):
                        phys = ((imm2 - 0x80) * 0x10000) + imm1
                        res._add_ref(phys, pos)
                        paired_far = True

            # Record far-pointer (R12:R13 = Z_phys, R14:R15 = X_hdr_phys) table lookup pairs!
            # Pattern: E6 FC lo_z hi_z  E6 FD pag_z  E6 FE lo_x hi_x  E6 FF pag_x  DA/CA (CALLS/CALLA)
            if (
                b1 == 0xFC
                and pos + 16 <= rom_len
                and rom[pos + 4] == 0xE6
                and rom[pos + 5] == 0xFD
                and rom[pos + 8] == 0xE6
                and rom[pos + 9] == 0xFE
                and rom[pos + 12] == 0xE6
                and rom[pos + 13] == 0xFF
            ):
                p_z = _decode_far_pair(imm1, struct.unpack_from("<H", rom, pos + 6)[0])
                p_x = _decode_far_pair(
                    struct.unpack_from("<H", rom, pos + 10)[0],
                    struct.unpack_from("<H", rom, pos + 14)[0],
                )
                if p_z is not None and p_x is not None and 0x10000 <= p_z < 0x30000 and 0x10000 <= p_x < 0x30000:
                    res.r12_r13_pairs.add((p_z, p_x))

            # In DPP0/DPP1 (0x10000..0x17FFF), near table lookup functions pass pointers in R12..R14
            # right before a CALLS (0xDA) or CALLA (0xCA).
            if not paired_far and (0xFC <= b1 <= 0xFE) and 0x0000 <= imm1 < 0x8000:
                has_call = False
                for cpos in range(pos + 4, min(rom_len - 4, pos + 20), 2):
                    if rom[cpos] in (0xDA, 0xCA):
                        has_call = True
                        break
                if has_call:
                    res._add_ref(0x10000 + imm1, pos)
                    if b1 == 0xFC and pos + 8 <= rom_len and rom[pos + 4] == 0xE6 and rom[pos + 5] == 0xFD:
                        imm_r13 = struct.unpack_from("<H", rom, pos + 6)[0]
                        if 0x0000 <= imm_r13 < 0x8000:
                            res.r12_r13_pairs.add((0x10000 + imm1, 0x10000 + imm_r13))

        elif b0 in C167_DIRECT_MEM_READ_OPS:
            imm1 = struct.unpack_from("<H", rom, pos + 2)[0]
            if 0x0000 <= imm1 < 0x8000:
                res._add_ref(0x10000 + imm1, pos)

        pos += 2

    return res


def _axis_phys_plausible(vals: Tuple[int, ...], scale: float, offset: float, units: str) -> bool:
    """Check strict monotonicity and broad physical plausibility of an axis."""
    if len(vals) < 2:
        return True
    for i in range(len(vals) - 1):
        if vals[i] >= vals[i + 1]:
            return False
    p0 = scale * vals[0] + offset
    p1 = scale * vals[-1] + offset
    if p0 > p1:
        p0, p1 = p1, p0
    u = units.lower()
    if "u/min" in u or "upm" in u:
        return -10.0 <= p0 <= 4000.0 and 400.0 <= p1 <= 11000.0
    if "grad c" in u or "°c" in u:
        return -60.0 <= p0 <= 150.0 and -20.0 <= p1 <= 1300.0
    if "hpa" in u:
        return -2000.0 <= p0 <= 3000.0 and 10.0 <= p1 <= 6000.0
    return True


def _is_kfped_signature(rom: bytes, addr: int) -> bool:
    """Check Bosch ME7.5 KFPED (16x12 u16) invariant: 0% pedal row == 0, 100% pedal row == 0x8000 (100%)."""
    if addr < 0x10000 or (addr & 1) != 0 or addr + 384 > len(rom):
        return False
    # Row 0 (wped = 0%) must be 12 words of 0x0000
    if rom[addr : addr + 24] != b"\x00" * 24:
        return False
    # Row 15 (wped = 100%) must have high torque request (~100% = 0x8000) across high-RPM columns
    row15 = struct.unpack_from("<12H", rom, addr + 15 * 24)
    if not all(0x7000 <= w <= 0x8005 for w in row15[2:]):
        return False
    # Non-decreasing down rows for middle RPM column
    col6 = [struct.unpack_from("<H", rom, addr + r * 24 + 12)[0] for r in range(16)]
    return col6[0] == 0 and col6[-1] >= 0x7800 and all(col6[r] <= col6[r + 1] for r in range(15))


def _apply_dynamic_postfixes(items: List[XdfItem], rom: bytes, c167: C167RomRefs) -> None:
    """Apply generalized, zero-hardcoded-address Bosch ME7.5 structural post-fixes."""
    rom_len = len(rom)
    by_title: Dict[str, XdfItem] = {it.title: it for it in items}

    # 1. Twin 1D table LDRXNZK sits immediately after LDRXN ([u16 count=16] + 16x u16 RPM + 16x u16 Z)
    #    whenever KFTARXB is absent between them.
    ldrxn = by_title.get("LDRXN")
    ldrxnzk = by_title.get("LDRXNZK")
    if ldrxn and ldrxnzk and ldrxn.aligned_address is not None:
        zk_hdr = ldrxn.aligned_address + 32
        if zk_hdr + 66 <= rom_len and struct.unpack_from("<H", rom, zk_hdr)[0] == 16:
            rpm_raw = decode_raw_array(rom, zk_hdr + 2, 16, 16, False)
            if _axis_phys_plausible(rpm_raw, 0.25, 0.0, "U/min"):
                ldrxnzk.aligned_x_address = zk_hdr + 2
                ldrxnzk.aligned_address = zk_hdr + 34
                ldrxnzk.alignment_delta = (zk_hdr + 34) - ldrxnzk.hn_address
                ldrxnzk.alignment_confidence = "high_anchor"

    # 2. Twin 2D table KFPBRK (10x10 u16 = 244B with header+axes) immediately precedes KFPBRKNW
    kfpbrknw = by_title.get("KFPBRKNW")
    kfpbrk = by_title.get("KFPBRK")
    if kfpbrknw and kfpbrk and kfpbrknw.aligned_y_address is not None:
        nw_hdr = kfpbrknw.aligned_y_address - 4
        brk_hdr = nw_hdr - 244
        if 0x10000 <= brk_hdr and rom[brk_hdr : brk_hdr + 4] == b"\x0a\x00\x0a\x00":
            kfpbrk.aligned_y_address = brk_hdr + 4
            kfpbrk.aligned_x_address = brk_hdr + 24
            kfpbrk.aligned_address = brk_hdr + 44
            kfpbrk.alignment_delta = (brk_hdr + 44) - kfpbrk.hn_address
            kfpbrk.alignment_confidence = "high_anchor"

    # 3. Relocated DHFM 8x8 u16 tables (KFMLDMN / KFMLDMX): often placed ~600..1600B earlier in 0x1BE00..0x1C200.
    #    Scan C167-referenced [0x0008, 0x0008] local 2D table headers with monotonic RPM & throttle axes.
    kfmldmx = by_title.get("KFMLDMX")
    kfmldmn = by_title.get("KFMLDMN")
    if kfmldmx and kfmldmx.row_count == 8 and kfmldmx.col_count == 8:
        dhfm_cands: List[Tuple[int, float]] = []
        for ref_a in sorted(c167.all_refs):
            if not (0x1B800 <= ref_a <= 0x1C900) or (ref_a & 1) != 0:
                continue
            if ref_a + 164 <= rom_len and rom[ref_a : ref_a + 4] == b"\x08\x00\x08\x00":
                y_raw = decode_raw_array(rom, ref_a + 4, 8, 16, False)
                x_raw = decode_raw_array(rom, ref_a + 20, 8, 16, False)
                if _axis_phys_plausible(y_raw, 0.25, 0.0, "U/min") and all(
                    x_raw[k] < x_raw[k + 1] for k in range(7)
                ):
                    z_raw = decode_raw_array(rom, ref_a + 36, 64, 16, False)
                    max_kg_h = max(z_raw) * 0.1
                    dhfm_cands.append((ref_a, max_kg_h))

        if len(dhfm_cands) >= 2:
            # Pair of (KFMLDMN [min threshold, <400 kg/h], KFMLDMX [max threshold, >=500 kg/h])
            low_cand = min(dhfm_cands, key=lambda t: t[1])
            high_cand = max(dhfm_cands, key=lambda t: t[1])
            if kfmldmn and kfmldmn.row_count == 8 and kfmldmn.col_count == 8 and low_cand[1] < 450.0:
                h0 = low_cand[0]
                kfmldmn.aligned_y_address = h0 + 4
                kfmldmn.aligned_x_address = h0 + 20
                kfmldmn.aligned_address = h0 + 36
                kfmldmn.alignment_delta = (h0 + 36) - kfmldmn.hn_address
                kfmldmn.alignment_confidence = "high_anchor"
            if high_cand[1] >= 450.0:
                h1 = high_cand[0]
                kfmldmx.aligned_y_address = h1 + 4
                kfmldmx.aligned_x_address = h1 + 20
                kfmldmx.aligned_address = h1 + 36
                kfmldmx.alignment_delta = (h1 + 36) - kfmldmx.hn_address
                kfmldmx.alignment_confidence = "high_anchor"
        elif len(dhfm_cands) == 1 and dhfm_cands[0][1] >= 450.0:
            h1 = dhfm_cands[0][0]
            kfmldmx.aligned_y_address = h1 + 4
            kfmldmx.aligned_x_address = h1 + 20
            kfmldmx.aligned_address = h1 + 36
            kfmldmx.alignment_delta = (h1 + 36) - kfmldmx.hn_address
            kfmldmx.alignment_confidence = "high_anchor"

    # 4. Far-pointer shared-axis 2D tables in 0x18000..0x2FFFF (e.g. KFLDIMX 16x8 u16):
    #    If a unique C167 far (R12:R13=z_addr, R14:R15=x_hdr) pair exists near the aligned address
    #    with matching X-axis count and plausible monotonic X-axis, snap Z and X to that exact C167 call pair.
    far_r12_map: Dict[int, List[int]] = {}
    for z_ref, x_hdr in c167.r12_r13_pairs:
        if z_ref >= 0x18000:
            far_r12_map.setdefault(z_ref, []).append(x_hdr)

    kfldimx = by_title.get("KFLDIMX")
    if kfldimx and kfldimx.aligned_address is not None and kfldimx.x_axis is not None:
        if kfldimx.aligned_address not in far_r12_map:
            cands_ld = []
            for z_ref, x_hdrs in far_r12_map.items():
                if abs(z_ref - kfldimx.aligned_address) <= 64 and (z_ref & 1) == 0:
                    for x_hdr in x_hdrs:
                        if 0x10000 <= x_hdr < rom_len - 18 and (x_hdr & 1) == 0:
                            if struct.unpack_from("<H", rom, x_hdr)[0] == kfldimx.col_count:
                                x_raw = decode_raw_array(
                                    rom, x_hdr + 2, kfldimx.col_count, 16, kfldimx.x_axis.is_signed
                                )
                                if _axis_phys_plausible(
                                    x_raw, kfldimx.x_axis.math.scale, kfldimx.x_axis.math.offset, kfldimx.x_axis.units
                                ):
                                    cands_ld.append((abs(z_ref - kfldimx.aligned_address), z_ref, x_hdr + 2))
            if len(cands_ld) == 1:
                _, z_new, x_new = cands_ld[0]
                kfldimx.aligned_address = z_new
                kfldimx.aligned_x_address = x_new
                kfldimx.alignment_delta = z_new - kfldimx.hn_address
                kfldimx.alignment_confidence = "high_anchor"

    # 5. KFPED (16x12 u16): on 5AT ROMs (e.g. 06A906032ES), KFPED is indexed via a gear table base pointer
    #    rather than a direct R12 pointer, so snap within +-400B if exact KFPED structural signature is unique.
    kfped = by_title.get("KFPED")
    if kfped and kfped.row_count == 16 and kfped.col_count == 12 and kfped.aligned_address is not None:
        if not _is_kfped_signature(rom, kfped.aligned_address):
            lo_p = max(0x14000, (kfped.aligned_address - 450) & ~1)
            hi_p = min(0x18000 - 384, kfped.aligned_address + 450)
            hits = [a for a in range(lo_p, hi_p, 2) if _is_kfped_signature(rom, a)]
            if hits:
                # Pick first pedal map (normal forward gear KFPED precedes KFPEDR)
                best_p = hits[0]
                kfped.aligned_address = best_p
                kfped.alignment_delta = best_p - kfped.hn_address
                kfped.alignment_confidence = "high_anchor"


def align_xdf_items_with_score(
    items: List[XdfItem],
    rom: bytes,
    c167: Optional[C167RomRefs] = None,
    max_shift: int = 2400,
) -> Tuple[Dict[int, int], List[Tuple[int, int, int, str]], float]:
    """Align sorted XdfItems to target ROM via Viterbi DP and also return optimal Viterbi score."""
    if c167 is None:
        c167 = extract_c167_refs(rom)

    n_items = len(items)
    shifts_list = list(range(-max_shift, max_shift + 1))
    n_shifts = len(shifts_list)
    rom_len = len(rom)
    NEG_INF = -1e12

    # Map z_ref -> list of x_hdr from C167 near & far R12/R13 pairs for O(1) lookup
    r12_map: Dict[int, List[int]] = {}
    for z_ref, x_hdr in c167.r12_r13_pairs:
        r12_map.setdefault(z_ref, []).append(x_hdr)

    emit_rows: List[List[float]] = []

    for it in items:
        hn_a = it.hn_address
        req_even = it.element_bits >= 16
        sz = it.byte_size

        is_sstb = "SSTB" in it.categories and it.kind == "TABLE" and (it.row_count == 1 or it.col_count == 1)
        is_2d_local = False
        is_1d_local = False
        hdr_offset_from_z = 0
        hdr_words = False

        if it.kind == "TABLE":
            xa = it.x_axis.address if it.x_axis else None
            ya = it.y_axis.address if it.y_axis else None
            xb = it.x_axis.element_bytes if it.x_axis else 1
            yb = it.y_axis.element_bytes if it.y_axis else 1

            if (
                it.row_count >= 2
                and it.col_count >= 2
                and xa is not None
                and ya is not None
                and ya + it.row_count * yb == xa
                and xa + it.col_count * xb == hn_a
            ):
                is_2d_local = True
                hdr_words = xb >= 2 or yb >= 2 or it.element_bytes >= 2
                hdr_sz = 4 if hdr_words else 2
                hdr_offset_from_z = (ya - hdr_sz) - hn_a
            elif it.row_count == 1 and it.col_count >= 3 and xa is not None and xa + it.col_count * xb == hn_a:
                is_1d_local = True
                hdr_words = xb >= 2 or it.element_bytes >= 2
                hdr_sz = 2 if hdr_words else 1
                hdr_offset_from_z = (xa - hdr_sz) - hn_a

        is_kfped_item = it.title == "KFPED" and it.row_count == 16 and it.col_count == 12
        row_scores = [NEG_INF] * n_shifts

        lo_s = max(0, 0x10000 - hn_a + max_shift)
        hi_s = min(n_shifts, (rom_len - sz) - hn_a + max_shift + 1)
        step_s = 1
        if req_even and lo_s < hi_s:
            if ((hn_a + shifts_list[lo_s]) & 1) != 0:
                lo_s += 1
            step_s = 2

        for s_i in range(lo_s, hi_s, step_s):
            ca = hn_a + shifts_list[s_i]
            sc = 0.0

            if is_2d_local:
                hdr_a = ca + hdr_offset_from_z
                if hdr_a >= 0x10000 and (not hdr_words or (hdr_a & 1) == 0):
                    if hdr_words:
                        ny, nx = struct.unpack_from("<2H", rom, hdr_a)
                        hdr_len = 4
                    else:
                        ny, nx = rom[hdr_a], rom[hdr_a + 1]
                        hdr_len = 2
                    if (ny, nx) == (it.row_count, it.col_count):
                        y_raw = decode_raw_array(
                            rom, hdr_a + hdr_len, it.row_count, it.y_axis.element_bits, it.y_axis.is_signed
                        )
                        x_raw = decode_raw_array(
                            rom,
                            hdr_a + hdr_len + it.row_count * it.y_axis.element_bytes,
                            it.col_count,
                            it.x_axis.element_bits,
                            it.x_axis.is_signed,
                        )
                        if _axis_phys_plausible(
                            y_raw, it.y_axis.math.scale, it.y_axis.math.offset, it.y_axis.units
                        ) and _axis_phys_plausible(
                            x_raw, it.x_axis.math.scale, it.x_axis.math.offset, it.x_axis.units
                        ):
                            sc += 18.0
                            if hdr_a in c167.all_refs:
                                sc += 32.0
                    else:
                        sc -= 6.0

            elif is_1d_local:
                hdr_a = ca + hdr_offset_from_z
                if hdr_a >= 0x10000 and (not hdr_words or (hdr_a & 1) == 0):
                    if hdr_words:
                        n_cnt = struct.unpack_from("<H", rom, hdr_a)[0]
                        hdr_len = 2
                    else:
                        n_cnt = rom[hdr_a]
                        hdr_len = 1
                    if n_cnt == it.col_count:
                        x_raw = decode_raw_array(
                            rom, hdr_a + hdr_len, it.col_count, it.x_axis.element_bits, it.x_axis.is_signed
                        )
                        if _axis_phys_plausible(
                            x_raw, it.x_axis.math.scale, it.x_axis.math.offset, it.x_axis.units
                        ):
                            sc += 8.0
                            if hdr_a in c167.all_refs:
                                sc += 22.0
                    else:
                        sc -= 3.0

            elif is_sstb:
                cnt = max(it.row_count, it.col_count)
                hdr_len = 2 if it.element_bytes >= 2 else 1
                hdr_a = ca - hdr_len
                if hdr_a >= 0x10000 and (hdr_len == 1 or (hdr_a & 1) == 0):
                    n_cnt = struct.unpack_from("<H", rom, hdr_a)[0] if hdr_len == 2 else rom[hdr_a]
                    if n_cnt == cnt and cnt >= 3:
                        z_raw = decode_raw_array(rom, ca, cnt, it.element_bits, it.is_signed)
                        if _axis_phys_plausible(z_raw, it.math.scale, it.math.offset, it.units):
                            sc += 10.0
                            if hdr_a in c167.all_refs:
                                sc += 25.0

            else:
                if ca in c167.all_refs:
                    sc += 14.0 if it.kind == "TABLE" else 2.5

                # Shared-axis table bonus in DPP0/DPP1 (0x10000..0x17FFF) for near (R12, R13) call pairs
                if it.kind == "TABLE" and ca < 0x18000 and it.col_count >= 2 and ca in r12_map:
                    xb = it.x_axis.element_bytes if it.x_axis else 1
                    for x_hdr in r12_map[ca]:
                        if 0x10000 <= x_hdr < 0x18000:
                            n_x = struct.unpack_from("<H", rom, x_hdr)[0] if xb >= 2 and (x_hdr & 1) == 0 else rom[x_hdr]
                            if n_x == it.col_count:
                                sc += 26.0
                                break

            row_scores[s_i] = sc

        emit_rows.append(row_scores)

    # Run Viterbi DP (NumPy vectorized fast path when available, pure-Python fallback otherwise)
    if HAS_NUMPY:
        shifts = np.array(shifts_list, dtype=np.int32)
        emit = np.array(emit_rows, dtype=np.float64)
        dp = emit[0].copy() - 0.02 * np.abs(shifts)
        backptr = np.zeros((n_items, n_shifts), dtype=np.int16)
        k_idx = np.arange(n_shifts, dtype=np.float64)
        arange_n = np.arange(n_shifts, dtype=np.int16)
        arange_l = np.arange(n_shifts - 1, dtype=np.int16)
        arange_r = np.arange(1, n_shifts, dtype=np.int16)

        for i in range(1, n_items):
            prev_it = items[i - 1]
            cur_it = items[i]
            same_cat = bool(set(prev_it.categories) & set(cur_it.categories))
            addr_gap = cur_it.hn_address - (prev_it.hn_address + prev_it.byte_size)
            is_dfpm_pair = any(c.startswith("DFPM") for c in prev_it.categories) and any(
                c.startswith("DFPM") for c in cur_it.categories
            )
            effectively_same_block = (same_cat or is_dfpm_pair) and (0 <= addr_gap <= 4)

            if cur_it.hn_address >= 0x26000 and prev_it.hn_address < 0x20000:
                jump_base, jump_slope = 2.0, 0.005
            elif not effectively_same_block and addr_gap > 16:
                jump_base, jump_slope = 14.0, 0.05
            elif not effectively_same_block:
                jump_base, jump_slope = 18.0, 0.055
            else:
                jump_base, jump_slope = 26.0, 0.075

            best_val = dp.copy()
            best_arg = arange_n.copy()

            pad_cost = 6.0
            hn_step = cur_it.hn_address - prev_it.hn_address
            if n_shifts > 1:
                left_pad = dp[:-1] - pad_cost
                mask_l = left_pad > best_val[1:]
                best_val[1:] = np.where(mask_l, left_pad, best_val[1:])
                best_arg[1:] = np.where(mask_l, arange_l, best_arg[1:])
                if hn_step >= 2:
                    right_pad = dp[1:] - pad_cost
                    mask_r = right_pad > best_val[:-1]
                    best_val[:-1] = np.where(mask_r, right_pad, best_val[:-1])
                    best_arg[:-1] = np.where(mask_r, arange_r, best_arg[:-1])

            f_list = (dp + jump_slope * k_idx).tolist()
            pm_list = [NEG_INF] * n_shifts
            pa_list = [0] * n_shifts
            cur_m = f_list[0]
            cur_a = 0
            for k in range(1, n_shifts):
                pm_list[k] = cur_m
                pa_list[k] = cur_a
                if f_list[k] >= cur_m:
                    cur_m = f_list[k]
                    cur_a = k
            fwd_cand = np.array(pm_list, dtype=np.float64) - jump_base - jump_slope * k_idx
            fwd_arg = np.array(pa_list, dtype=np.int16)
            mask_f = fwd_cand > best_val
            best_val = np.where(mask_f, fwd_cand, best_val)
            best_arg = np.where(mask_f, fwd_arg, best_arg)

            max_back = max(0, hn_step - 1) if prev_it.byte_size <= 2 else max(0, hn_step)
            if max_back > 0:
                dp_list = dp.tolist()
                bv_list = best_val.tolist()
                ba_list = best_arg.tolist()
                dq: deque[int] = deque()
                for k in range(n_shifts - 2, -1, -1):
                    j_new = k + 1
                    g_new = dp_list[j_new] - jump_slope * j_new
                    while dq and (dp_list[dq[-1]] - jump_slope * dq[-1]) <= g_new:
                        dq.pop()
                    dq.append(j_new)
                    while dq and dq[0] > k + max_back:
                        dq.popleft()
                    if dq:
                        j_best = dq[0]
                        cand = (dp_list[j_best] - jump_slope * (j_best - k)) - jump_base
                        if cand > bv_list[k]:
                            bv_list[k] = cand
                            ba_list[k] = j_best
                best_val = np.array(bv_list, dtype=np.float64)
                best_arg = np.array(ba_list, dtype=np.int16)

            backptr[i] = best_arg
            dp = best_val + emit[i]

        best_end_idx = int(np.argmax(dp))
        best_total_score = float(dp[best_end_idx])
        path_idx = [0] * n_items
        path_idx[-1] = best_end_idx
        for i in range(n_items - 1, 0, -1):
            path_idx[i - 1] = int(backptr[i, path_idx[i]])
    else:
        # Pure-Python stdlib fallback (0 external dependencies)
        dp_py = [emit_rows[0][k] - 0.02 * abs(shifts_list[k]) for k in range(n_shifts)]
        backptr_py: List[List[int]] = [[0] * n_shifts]
        for i in range(1, n_items):
            prev_it = items[i - 1]
            cur_it = items[i]
            same_cat = bool(set(prev_it.categories) & set(cur_it.categories))
            addr_gap = cur_it.hn_address - (prev_it.hn_address + prev_it.byte_size)
            is_dfpm_pair = any(c.startswith("DFPM") for c in prev_it.categories) and any(
                c.startswith("DFPM") for c in cur_it.categories
            )
            effectively_same_block = (same_cat or is_dfpm_pair) and (0 <= addr_gap <= 4)

            if cur_it.hn_address >= 0x26000 and prev_it.hn_address < 0x20000:
                jump_base, jump_slope = 2.0, 0.005
            elif not effectively_same_block and addr_gap > 16:
                jump_base, jump_slope = 14.0, 0.05
            elif not effectively_same_block:
                jump_base, jump_slope = 18.0, 0.055
            else:
                jump_base, jump_slope = 26.0, 0.075

            bv = dp_py[:]
            ba = list(range(n_shifts))
            pad_cost = 6.0
            hn_step = cur_it.hn_address - prev_it.hn_address

            for k in range(1, n_shifts):
                lp_v = dp_py[k - 1] - pad_cost
                if lp_v > bv[k]:
                    bv[k] = lp_v
                    ba[k] = k - 1
            if hn_step >= 2:
                for k in range(n_shifts - 1):
                    rp_v = dp_py[k + 1] - pad_cost
                    if rp_v > bv[k]:
                        bv[k] = rp_v
                        ba[k] = k + 1

            cur_m = dp_py[0]
            cur_a = 0
            for k in range(1, n_shifts):
                fc = cur_m - jump_base - jump_slope * k
                if fc > bv[k]:
                    bv[k] = fc
                    ba[k] = cur_a
                fk = dp_py[k] + jump_slope * k
                if fk >= cur_m:
                    cur_m = fk
                    cur_a = k

            max_back = max(0, hn_step - 1) if prev_it.byte_size <= 2 else max(0, hn_step)
            if max_back > 0:
                dq = deque()
                for k in range(n_shifts - 2, -1, -1):
                    j_new = k + 1
                    g_new = dp_py[j_new] - jump_slope * j_new
                    while dq and (dp_py[dq[-1]] - jump_slope * dq[-1]) <= g_new:
                        dq.pop()
                    dq.append(j_new)
                    while dq and dq[0] > k + max_back:
                        dq.popleft()
                    if dq:
                        j_best = dq[0]
                        cand = (dp_py[j_best] - jump_slope * (j_best - k)) - jump_base
                        if cand > bv[k]:
                            bv[k] = cand
                            ba[k] = j_best

            backptr_py.append(ba)
            em_row = emit_rows[i]
            dp_py = [bv[k] + em_row[k] for k in range(n_shifts)]

        best_end_idx = max(range(n_shifts), key=lambda k: dp_py[k])
        best_total_score = dp_py[best_end_idx]
        path_idx = [0] * n_items
        path_idx[-1] = best_end_idx
        for i in range(n_items - 1, 0, -1):
            path_idx[i - 1] = backptr_py[i][path_idx[i]]

    chosen_deltas = [shifts_list[s] for s in path_idx]
    hn_addrs_list = [it.hn_address for it in items]

    import bisect

    def lookup_delta_for_hn_addr(
        target_hn_addr: int, req_even: bool = False, expected_cnt: Optional[int] = None
    ) -> int:
        pos = bisect.bisect_left(hn_addrs_list, target_hn_addr)
        cand_ds: List[int] = []
        if pos < n_items:
            cand_ds.append(chosen_deltas[pos])
        if pos > 0 and (not cand_ds or chosen_deltas[pos - 1] != cand_ds[0]):
            cand_ds.append(chosen_deltas[pos - 1])

        if expected_cnt is not None and expected_cnt >= 3:
            hdr_sz = 2 if req_even else 1
            ref_d = chosen_deltas[pos - 1] if pos > 0 else (cand_ds[0] if cand_ds else 0)
            probe_ds = list(cand_ds) + [
                d_try for d_try in range(ref_d - 240, ref_d + 241) if d_try not in cand_ds
            ]
            best_cd = None
            best_dist = 10**9
            for cd in probe_ds:
                ca = target_hn_addr + cd
                if req_even and (ca & 1) != 0:
                    continue
                if 0x10000 <= ca - hdr_sz and ca + expected_cnt * hdr_sz <= rom_len:
                    n_val = struct.unpack_from("<H", rom, ca - 2)[0] if req_even else rom[ca - 1]
                    if n_val == expected_cnt and (ca - hdr_sz) in c167.all_refs:
                        vals = decode_raw_array(rom, ca, expected_cnt, 16 if req_even else 8, False)
                        if all(vals[i] < vals[i + 1] for i in range(len(vals) - 1)):
                            dist = abs(cd - ref_d)
                            if dist < best_dist:
                                best_dist = dist
                                best_cd = cd
            if best_cd is not None:
                return best_cd

        if pos < n_items and hn_addrs_list[pos] == target_hn_addr:
            d = chosen_deltas[pos]
        elif pos == 0:
            d = chosen_deltas[0]
        elif pos >= n_items:
            d = chosen_deltas[-1]
        else:
            if (target_hn_addr - hn_addrs_list[pos - 1]) <= (hn_addrs_list[pos] - target_hn_addr):
                d = chosen_deltas[pos - 1]
            else:
                d = chosen_deltas[pos]
        if req_even and ((target_hn_addr + d) & 1) != 0:
            if pos < n_items and ((target_hn_addr + chosen_deltas[pos]) & 1) == 0:
                d = chosen_deltas[pos]
            elif pos > 0 and ((target_hn_addr + chosen_deltas[pos - 1]) & 1) == 0:
                d = chosen_deltas[pos - 1]
            else:
                d += 1
        return d

    for idx, it in enumerate(items):
        d = chosen_deltas[idx]
        it.alignment_delta = d
        it.aligned_address = it.hn_address + d
        em_score = float(emit_rows[idx][path_idx[idx]])
        if em_score >= 25.0:
            it.alignment_confidence = "high_anchor"
        elif em_score >= 4.0:
            it.alignment_confidence = "c167_ref"
        else:
            it.alignment_confidence = "block_interpolated"

        if it.x_axis is not None and it.x_axis.address is not None:
            xa_hn = it.x_axis.address
            if abs(xa_hn - it.hn_address) <= 128:
                it.aligned_x_address = xa_hn + d
            else:
                xd = lookup_delta_for_hn_addr(
                    xa_hn, req_even=(it.x_axis.element_bits >= 16), expected_cnt=it.x_axis.count
                )
                it.aligned_x_address = xa_hn + xd

        if it.y_axis is not None and it.y_axis.address is not None:
            ya_hn = it.y_axis.address
            if abs(ya_hn - it.hn_address) <= 128:
                it.aligned_y_address = ya_hn + d
            else:
                yd = lookup_delta_for_hn_addr(
                    ya_hn, req_even=(it.y_axis.element_bits >= 16), expected_cnt=it.y_axis.count
                )
                it.aligned_y_address = ya_hn + yd

        # Also if shared-axis table matched an exact C167 (z_ref, x_hdr) far/near pair, snap its X-axis to x_hdr + hdr_len!
        if it.kind == "TABLE" and it.x_axis is not None and it.aligned_address in r12_map:
            xb = it.x_axis.element_bytes
            hdr_len = 2 if xb >= 2 else 1
            for x_hdr in r12_map[it.aligned_address]:
                if 0x10000 <= x_hdr < rom_len - 2:
                    n_x = struct.unpack_from("<H", rom, x_hdr)[0] if hdr_len == 2 and (x_hdr & 1) == 0 else rom[x_hdr]
                    if n_x == it.col_count:
                        it.aligned_x_address = x_hdr + hdr_len
                        break

        # Post-fix mixed 8-bit/16-bit embedded header pad (e.g. LAMFA: [15, 6], 15x u8 Y, 1B pad, 6x u16 X, Z)
        if (
            it.kind == "TABLE"
            and it.y_axis is not None
            and it.x_axis is not None
            and it.y_axis.element_bits == 8
            and it.x_axis.element_bits == 16
            and it.aligned_y_address is not None
            and it.aligned_x_address is not None
            and abs(it.aligned_y_address - it.aligned_address) <= 64
        ):
            for probe_hdr in range(it.aligned_y_address - 6, it.aligned_y_address + 4):
                if (
                    0x10000 <= probe_hdr < rom_len - 4
                    and rom[probe_hdr] == it.row_count
                    and rom[probe_hdr + 1] == it.col_count
                ):
                    ya_real = probe_hdr + 2
                    xa_real = ya_real + it.row_count
                    if (xa_real & 1) != 0:
                        xa_real += 1
                    za_real = xa_real + it.col_count * 2
                    it.aligned_y_address = ya_real
                    it.aligned_x_address = xa_real
                    it.aligned_address = za_real
                    it.alignment_delta = za_real - it.hn_address
                    it.alignment_confidence = "high_anchor"
                    break

    # Apply generalized structural post-fixes (LDRXNZK, KFPBRK, KFMLDMN/KFMLDMX, KFPED)
    _apply_dynamic_postfixes(items, rom, c167)

    transitions: List[Tuple[int, int, int, str]] = []
    prev_d: Optional[int] = None
    out_deltas: Dict[int, int] = {}
    for idx, it in enumerate(items):
        d = it.alignment_delta if it.alignment_delta is not None else chosen_deltas[idx]
        out_deltas[idx] = d
        if d != prev_d:
            transitions.append((it.hn_address, it.aligned_address or (it.hn_address + d), d, it.title))
            prev_d = d

    return out_deltas, transitions, best_total_score


def align_xdf_items(
    items: List[XdfItem],
    rom: bytes,
    c167: Optional[C167RomRefs] = None,
    max_shift: int = 2400,
) -> Tuple[Dict[int, int], List[Tuple[int, int, int, str]]]:
    """Align sorted XdfItems to target ROM via Viterbi DP over piecewise-constant shifts."""
    deltas, transitions, _ = align_xdf_items_with_score(items, rom, c167=c167, max_shift=max_shift)
    return deltas, transitions


def export_aligned_xdf(
    source_xdf_path: Path,
    output_xdf_path: Path,
    aligned_items: Sequence[XdfItem],
    target_label: str = "",
) -> None:
    """Write an address-corrected XDF file derived from source_xdf_path."""
    tree = ET.parse(source_xdf_path)
    root = tree.getroot()

    by_key: Dict[Tuple[str, int, str], XdfItem] = {
        (it.kind, it.hn_address, it.title): it for it in aligned_items
    }

    hdr_desc = root.find("XDFHEADER/description")
    if hdr_desc is not None:
        lbl = target_label or output_xdf_path.stem
        hdr_desc.text = f"Aligned from {source_xdf_path.name} to {lbl} via C167+Viterbi DP"

    for el in root:
        if el.tag == "XDFCONSTANT":
            title = (el.findtext("title") or "").strip()
            ed = el.find("EMBEDDEDDATA")
            if ed is not None and "mmedaddress" in ed.attrib:
                hn_a = int(ed.attrib["mmedaddress"], 16)
                it = by_key.get(("CONSTANT", hn_a, title))
                if it and it.aligned_address is not None:
                    ed.attrib["mmedaddress"] = f"0x{it.aligned_address:X}"
        elif el.tag == "XDFTABLE":
            title = (el.findtext("title") or "").strip()
            ed_z = el.find("XDFAXIS[@id='z']/EMBEDDEDDATA")
            if ed_z is not None and "mmedaddress" in ed_z.attrib:
                hn_a = int(ed_z.attrib["mmedaddress"], 16)
                it = by_key.get(("TABLE", hn_a, title))
                if it and it.aligned_address is not None:
                    ed_z.attrib["mmedaddress"] = f"0x{it.aligned_address:X}"
                    ed_x = el.find("XDFAXIS[@id='x']/EMBEDDEDDATA")
                    if ed_x is not None and "mmedaddress" in ed_x.attrib and it.aligned_x_address is not None:
                        ed_x.attrib["mmedaddress"] = f"0x{it.aligned_x_address:X}"
                    ed_y = el.find("XDFAXIS[@id='y']/EMBEDDEDDATA")
                    if ed_y is not None and "mmedaddress" in ed_y.attrib and it.aligned_y_address is not None:
                        ed_y.attrib["mmedaddress"] = f"0x{it.aligned_y_address:X}"

    output_xdf_path.parent.mkdir(parents=True, exist_ok=True)
    tree.write(output_xdf_path, encoding="utf-8", xml_declaration=True)
