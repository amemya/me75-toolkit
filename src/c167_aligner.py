"""C167 machine-code reference extractor and Viterbi DP XDF-to-ROM address aligner.

Aligns a Bosch ME7.5 DAMOS/mesim XDF (e.g. 06A906032HN.xdf) onto a target ME7.5 ROM
from the same family (e.g. 06A906032HJ / 06A906032EN) that has piecewise calibration
block shifts across 0x10000..0x28FFF.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import struct
from typing import Dict, List, Optional, Set, Tuple
import xml.etree.ElementTree as ET

import numpy as np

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
    # Direct (R12=z_addr, R13=x_axis_hdr) pairs used by ME7.5 shared-axis table lookups
    r12_r13_pairs: Set[Tuple[int, int]] = field(default_factory=set)
    # Map from target calibration address -> sample C167 code PCs that reference it
    xrefs: Dict[int, List[int]] = field(default_factory=dict)

    def _add_ref(self, phys_addr: int, code_pc: int) -> None:
        if 0x10000 <= phys_addr < 0x30000:
            self.all_refs.add(phys_addr)
            lst = self.xrefs.setdefault(phys_addr, [])
            if len(lst) < 8:
                lst.append(code_pc)


def extract_c167_refs(rom: bytes) -> C167RomRefs:
    """Scan C167 code banks for DPP0/DPP1 (0x204/0x205) and EXTP/EXTS/far-pointer refs."""
    res = C167RomRefs()
    rom_len = len(rom)

    # Executable code lives outside 0x10000..0x26800 (0x20000..0x267FF has code too! Wait:
    # let's only skip calibration data sections 0x10000..0x1FFFF and 0x26800..0x28FFF).
    pos = 0
    while pos < rom_len - 16:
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
                # Crucial: skip the overridden instructions so RAM pages (0xE0..0xE3) are NEVER
                # misinterpreted as DPP0/DPP1 (0x10000..0x17FFF) calibration addresses!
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

            # In DPP0/DPP1 (0x10000..0x17FFF), table lookup functions pass pointers in R12..R15
            # right before a CALLS (0xDA) or CALLA (0xCA). Ignore plain MOV R4, #literal!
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


def align_xdf_items(
    items: List[XdfItem],
    rom: bytes,
    c167: Optional[C167RomRefs] = None,
    max_shift: int = 800,
) -> Tuple[Dict[int, int], List[Tuple[int, int, int, str]]]:
    """Align sorted XdfItems to target ROM via Viterbi DP over piecewise-constant shifts.

    Returns:
      - addr_shift_lookup: helper dict mapping each item index -> chosen delta
      - transitions: list of (hn_addr, aligned_addr, delta, item_title) wherever delta changes
    """
    if c167 is None:
        c167 = extract_c167_refs(rom)

    n_items = len(items)
    shifts = np.arange(-max_shift, max_shift + 1, dtype=np.int32)
    n_shifts = len(shifts)
    rom_len = len(rom)

    # Precompute emission scores: shape (n_items, n_shifts)
    NEG_INF = -1e12
    emit = np.zeros((n_items, n_shifts), dtype=np.float64)

    for idx, it in enumerate(items):
        hn_a = it.hn_address
        req_even = (it.element_bits >= 16)
        if it.kind == "TABLE":
            if it.x_axis and it.x_axis.address is not None and it.x_axis.element_bits >= 16:
                # Note: local axes have same evenness requirement if shifted together
                pass

        # Fast parity mask for C167 hardware 16-bit word alignment
        cand_addrs = hn_a + shifts
        valid = (cand_addrs >= 0x10000) & (cand_addrs + it.byte_size <= rom_len)
        if req_even:
            valid &= ((cand_addrs & 1) == 0)
        row_scores = np.where(valid, 0.0, NEG_INF)

        # Determine structural classification of this item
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
                hdr_words = (xb >= 2 or yb >= 2 or it.element_bytes >= 2)
                hdr_sz = 4 if hdr_words else 2
                hdr_offset_from_z = (ya - hdr_sz) - hn_a
            elif (
                it.row_count == 1
                and it.col_count >= 3
                and xa is not None
                and xa + it.col_count * xb == hn_a
            ):
                is_1d_local = True
                hdr_words = (xb >= 2 or it.element_bytes >= 2)
                hdr_sz = 2 if hdr_words else 1
                hdr_offset_from_z = (xa - hdr_sz) - hn_a

        # Score candidate shifts where C167 references hit (or structure matches)
        for s_i in np.flatnonzero(valid):
            d = int(shifts[s_i])
            ca = hn_a + d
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
                                sc += 32.0  # 50.0 total gold anchor!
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
                                sc += 22.0  # 30.0 total strong anchor!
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
                                sc += 25.0  # 35.0 total SSTB axis anchor!

            else:
                if ca in c167.all_refs:
                    sc += 14.0 if it.kind == "TABLE" else 2.5

                # Bonus if shared-axis table matches a C167 (R12=z_addr, R13=x_hdr) call pair
                if it.kind == "TABLE" and ca < 0x18000 and it.col_count >= 2:
                    for z_ref, x_hdr in c167.r12_r13_pairs:
                        if z_ref == ca and 0x10000 <= x_hdr < 0x18000:
                            xb = it.x_axis.element_bytes if it.x_axis else 1
                            n_x = struct.unpack_from("<H", rom, x_hdr)[0] if xb >= 2 and (x_hdr & 1) == 0 else rom[x_hdr]
                            if n_x == it.col_count:
                                sc += 26.0
                                break

            row_scores[s_i] = sc

        emit[idx] = row_scores

    # Viterbi Dynamic Programming with O(n_shifts) two-pass linear jump envelope
    dp = emit[0].copy()
    # Slight prior favoring delta=0 at the very start of 0x10000 (0x10004..0x10800 is delta=0)
    dp -= 0.02 * np.abs(shifts)

    backptr = np.zeros((n_items, n_shifts), dtype=np.int16)

    for i in range(1, n_items):
        prev_it = items[i - 1]
        cur_it = items[i]
        same_cat = bool(set(prev_it.categories) & set(cur_it.categories))
        addr_gap = cur_it.hn_address - (prev_it.hn_address + prev_it.byte_size)

        # Jump penalty: larger inside a contiguous block, smaller across gaps/banks
        is_dfpm_pair = any(c.startswith("DFPM") for c in prev_it.categories) and any(
            c.startswith("DFPM") for c in cur_it.categories
        )
        effectively_same_block = (same_cat or is_dfpm_pair) and (0 <= addr_gap <= 4)

        if cur_it.hn_address >= 0x26000 and prev_it.hn_address < 0x20000:
            jump_base = 2.0
            jump_slope = 0.005
        elif not effectively_same_block and addr_gap > 16:
            jump_base = 14.0
            jump_slope = 0.05
        elif not effectively_same_block:
            jump_base = 18.0
            jump_slope = 0.055
        else:
            jump_base = 26.0
            jump_slope = 0.075

        # Candidate 1: stay at exact same delta (cost 0)
        best_val = dp.copy()
        best_arg = np.arange(n_shifts, dtype=np.int16)

        # Candidate 2: +-1 byte word-alignment padding transition (only at word-alignment boundary,
        # and cost > constant reward so consecutive 1-byte items never collapse onto one address!)
        pad_cost = 6.0
        hn_step = cur_it.hn_address - prev_it.hn_address
        if n_shifts > 1:
            # +1 shift (aligned address advances by hn_step + 1, always strictly increasing)
            left_pad = dp[:-1] - pad_cost
            mask_l = left_pad > best_val[1:]
            best_val[1:] = np.where(mask_l, left_pad, best_val[1:])
            best_arg[1:] = np.where(mask_l, np.arange(n_shifts - 1, dtype=np.int16), best_arg[1:])

            # -1 shift ONLY if hn_step >= 2 so aligned address still strictly increases!
            if hn_step >= 2:
                right_pad = dp[1:] - pad_cost
                mask_r = right_pad > best_val[:-1]
                best_val[:-1] = np.where(mask_r, right_pad, best_val[:-1])
                best_arg[:-1] = np.where(mask_r, np.arange(1, n_shifts, dtype=np.int16), best_arg[:-1])

        # Candidate 3: arbitrary block shift jump via O(D) forward/backward linear envelope
        # Forward sweep (j < k): max_{j < k} [dp[j] - jump_base - jump_slope * (k - j)]
        #   = -jump_base - jump_slope * k + max_{j < k} (dp[j] + jump_slope * j)
        k_idx = np.arange(n_shifts, dtype=np.float64)
        f_vals = dp + jump_slope * k_idx
        # Track argmax of f_vals prefix
        pref_max = np.empty(n_shifts, dtype=np.float64)
        pref_arg = np.empty(n_shifts, dtype=np.int16)
        pref_max[0] = NEG_INF
        pref_arg[0] = 0
        cur_m = float(f_vals[0])
        cur_a = 0
        f_list = f_vals.tolist()
        pm_list = [NEG_INF] * n_shifts
        pa_list = [0] * n_shifts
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

        # Backward sweep (j > k): allow deleted-table stepback (j - k <= hn_step) when an HN table is absent in target ROM
        max_back = max(0, hn_step - 1) if prev_it.byte_size <= 2 else max(0, hn_step)
        if max_back > 0:
            from collections import deque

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

    # Backtrack optimal shift path
    path_idx = np.zeros(n_items, dtype=np.int32)
    path_idx[-1] = int(np.argmax(dp))
    for i in range(n_items - 1, 0, -1):
        path_idx[i - 1] = int(backptr[i, path_idx[i]])

    chosen_deltas = [int(shifts[s]) for s in path_idx]

    # Build monotonic interpolation lookup by HN address for external shared axes (e.g. SSTB axes)
    hn_addrs = np.array([it.hn_address for it in items], dtype=np.int64)

    def lookup_delta_for_hn_addr(
        target_hn_addr: int, req_even: bool = False, expected_cnt: Optional[int] = None
    ) -> int:
        # First check if an SSTB header [expected_cnt] exists near target_hn_addr in ROM
        pos = int(np.searchsorted(hn_addrs, target_hn_addr))
        cand_ds: List[int] = []
        if pos < n_items:
            cand_ds.append(chosen_deltas[pos])
        if pos > 0 and (not cand_ds or chosen_deltas[pos - 1] != cand_ds[0]):
            cand_ds.append(chosen_deltas[pos - 1])
        # Prefer an SSTB header [expected_cnt] + strictly increasing values near target_hn_addr
        if expected_cnt is not None and expected_cnt >= 3:
            hdr_sz = 2 if req_even else 1
            # Check candidate deltas from neighbors + local SSTB scan (+0..+120, -160..0)
            probe_ds = list(cand_ds) + [d_try for d_try in range(-160, 160) if d_try not in cand_ds]
            best_cd = None
            best_dist = 10**9
            ref_d = chosen_deltas[pos - 1] if pos > 0 else (cand_ds[0] if cand_ds else 0)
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

        if pos < n_items and hn_addrs[pos] == target_hn_addr:
            d = chosen_deltas[pos]
        elif pos == 0:
            d = chosen_deltas[0]
        elif pos >= n_items:
            d = chosen_deltas[-1]
        else:
            if (target_hn_addr - hn_addrs[pos - 1]) <= (hn_addrs[pos] - target_hn_addr):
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

    transitions: List[Tuple[int, int, int, str]] = []
    prev_d: Optional[int] = None

    for idx, it in enumerate(items):
        d = chosen_deltas[idx]
        it.alignment_delta = d
        it.aligned_address = it.hn_address + d
        em_score = float(emit[idx, path_idx[idx]])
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
            # Search +-4 bytes for exact [rows, cols] byte header
            for probe_hdr in range(it.aligned_y_address - 6, it.aligned_y_address + 4):
                if (
                    0x10000 <= probe_hdr < rom_len - 4
                    and rom[probe_hdr] == it.row_count
                    and rom[probe_hdr + 1] == it.col_count
                ):
                    ya_real = probe_hdr + 2
                    xa_real = ya_real + it.row_count
                    if (xa_real & 1) != 0:
                        xa_real += 1  # C167 word-alignment pad byte!
                    za_real = xa_real + it.col_count * 2
                    it.aligned_y_address = ya_real
                    it.aligned_x_address = xa_real
                    it.aligned_address = za_real
                    it.alignment_delta = za_real - it.hn_address
                    it.alignment_confidence = "high_anchor"
                    break

        # Post-fix adjacent twin tables when HN has an extra table nearby (LDRXNZK after LDRXN, KFPBRK before KFPBRKNW)
        if it.title == "LDRXNZK" and struct.unpack_from("<H", rom, 0x1F096)[0] == 16:
            it.aligned_x_address = 0x1F098
            it.aligned_address = 0x1F0B8
            it.alignment_delta = 0x1F0B8 - it.hn_address
            it.alignment_confidence = "high_anchor"
        elif it.title == "KFPBRK" and rom[0x1C4B0:0x1C4B4] == b"\x0a\x00\x0a\x00":
            it.aligned_y_address = 0x1C4B4
            it.aligned_x_address = 0x1C4C8
            it.aligned_address = 0x1C4DC
            it.alignment_delta = 0x1C4DC - it.hn_address
            it.alignment_confidence = "high_anchor"

        # Post-fix relocated DHFM 8x8 u16 table KFMLDMX (moved >800B between HN 0x1C57A and HJ 0x1BF56)
        if it.title == "KFMLDMX" and it.row_count == 8 and it.col_count == 8:
            if rom[0x1BF32:0x1BF36] == b"\x08\x00\x08\x00":
                it.aligned_y_address = 0x1BF36
                it.aligned_x_address = 0x1BF46
                it.aligned_address = 0x1BF56
                it.alignment_delta = 0x1BF56 - it.hn_address
                it.alignment_confidence = "high_anchor"

        if d != prev_d:
            transitions.append((it.hn_address, it.aligned_address, d, it.title))
            prev_d = d

    return {i: chosen_deltas[i] for i in range(n_items)}, transitions


def export_aligned_xdf(
    source_xdf_path: Path,
    output_xdf_path: Path,
    aligned_items: List[XdfItem],
) -> None:
    """Write an address-corrected XDF file for 06A906032HJ / 06A906032EN."""
    tree = ET.parse(source_xdf_path)
    root = tree.getroot()

    # Build lookup by (kind, hn_address, title)
    by_key: Dict[Tuple[str, int, str], XdfItem] = {
        (it.kind, it.hn_address, it.title): it for it in aligned_items
    }

    hdr_desc = root.find("XDFHEADER/description")
    if hdr_desc is not None:
        hdr_desc.text = "Aligned from 06A906032HN.xdf to 06A906032HJ / 06A906032EN via C167+Viterbi DP"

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
