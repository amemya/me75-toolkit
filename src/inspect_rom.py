"""Step-1 Bosch ME7.5 1MB ROM Fingerprinting, Hardware Compatibility & Custom-Code Inspector CLI.

Codifies the ad-hoc binary inspection checks required before XDF alignment or cross-ECU flashing:
  1. File size (1,048,576 B) & SHA-256 digest.
  2. ECU identification strings: EPK, VAG part number (`06A906032xx`), Bosch HW (`026120xxxx`) & SW (`1037xxxxxx`).
  3. C167 32KB internal Mask-ROM (`0x00000..0x07FFF` `IROM`) hardware compatibility check vs reference stock.
  4. Executable code-bank (`0x08000..0x0FFFF` & `0x30000..0xFDFFF`) comparison vs reference stock:
     - Detects `Offset 0` same-software clones (100% identical code -> share aligned XDF directly!).
     - Detects single-byte KWP2000 `RequestUpload` OBD read-protection patches.
  5. High-flash (`0xFE000..0xFFFD0`) scan for aftermarket custom C167 code, multi-map tables (e.g. Revo SPS),
     and embedded tuner copyright strings.

Usage:
    python3 src/inspect_rom.py <target.bin> [--ref-stock <362287.bin>]
"""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import re
import sys
from typing import List, Optional, Sequence


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REF_STOCK = ROOT / "data" / "Skoda_Octavia_1.8T_06A906032HJ_0261207436_362287.bin"


def _extract_ascii_matches(buf: bytes, pattern: bytes, start: int = 0, end: Optional[int] = None) -> List[str]:
    region = buf[start : (end if end is not None else len(buf))]
    found: List[str] = []
    for m in re.finditer(pattern, region):
        s = m.group(0).decode("ascii", errors="ignore").strip()
        if s and s not in found:
            found.append(s)
    return found


def inspect_rom(target_path: Path, ref_stock_path: Optional[Path] = None) -> int:
    rom = target_path.read_bytes()
    rom_len = len(rom)
    sha256 = hashlib.sha256(rom).hexdigest()

    print(f"=== Bosch ME7.5 ROM Inspection: {target_path.name} ===")
    print(f"  File size          : {rom_len:,} bytes ({'OK: 1MB 29F800BB' if rom_len == 1048576 else 'WARNING: NON-1MB!'})")
    print(f"  SHA-256            : {sha256}")
    if rom_len != 1048576:
        return 1

    # 1. Extract EPK, VAG part numbers, Bosch HW & SW numbers
    epk_hits = _extract_ascii_matches(rom, rb"[0-9]{2}/[0-9]/ME7\.5/[0-9A-Za-z/.\-_]{10,48}", 0x10000, 0x14000)
    vag_hits = _extract_ascii_matches(rom, rb"06A906032[A-Z0-9]{1,3}(?:\s+[0-9]{4})?", 0x10000, 0x20000)
    bosch_hw = _extract_ascii_matches(rom, rb"026120[0-9]{4}", 0x10000, 0x20000)
    bosch_sw = _extract_ascii_matches(rom, rb"10373[0-9]{5}", 0x10000, 0x20000)

    print(f"  EPK string         : {', '.join(epk_hits) if epk_hits else '(not found in 0x10000..0x14000)'}")
    print(f"  VAG Part Number(s) : {', '.join(vag_hits) if vag_hits else '(not found)'}")
    print(f"  Bosch HW Number(s) : {', '.join(bosch_hw) if bosch_hw else '(not found)'}")
    print(f"  Bosch SW Number(s) : {', '.join(bosch_sw) if bosch_sw else '(not found)'}")

    # 2. High-flash (0xFE000..0xFFFDF) custom code / multi-map / tuner signature scan
    high_region = rom[0xFE000:0xFFFE0]
    non_ff_high = sum(1 for b in high_region if b != 0xFF)
    print(f"  High Flash 0xFE000 : {non_ff_high:,} / {len(high_region):,} non-0xFF bytes", end="")
    if non_ff_high == 0:
        print(" (clean OEM empty space)")
    else:
        print(" -> CUSTOM CODE / MULTI-MAP DATA DETECTED!")
        sigs = [
            s
            for s in _extract_ascii_matches(rom, rb"[\x20-\x7E]{8,64}", 0xFE000, 0xFFFE0)
            if re.search(r"[A-Za-z]{4,}", s)
        ]
        if sigs:
            print(f"    Embedded strings : {sigs[:5]}")

    # 3. Compare against reference OEM stock ROM if available
    if ref_stock_path is not None and ref_stock_path.exists():
        ref = ref_stock_path.read_bytes()
        if len(ref) == 1048576:
            irom_diffs = sum(1 for a, b in zip(rom[:0x8000], ref[:0x8000]) if a != b)
            code_lo_diffs = [i for i in range(0x08000, 0x10000) if rom[i] != ref[i]]
            # Exclude known checksum blocks (0x8FC3C..0x8FC43, 0x90B4E..0x90B5E) when checking main code identity
            code_hi_diffs = [
                i
                for i in range(0x30000, 0xFE000)
                if rom[i] != ref[i] and not (0x8FC3C <= i <= 0x8FC43) and not (0x90B4E <= i <= 0x90B5E)
            ]
            cal_diffs = sum(1 for a, b in zip(rom[0x10000:0x30000], ref[0x10000:0x30000]) if a != b)

            print(f"\n  --- Comparison vs Reference Stock ({ref_stock_path.name}) ---")
            print(
                f"  C167 IROM (0..32KB): {irom_diffs} diff bytes "
                f"({'100% CPU/Boot-flash compatible' if irom_diffs == 0 else 'WARNING: IROM MISMATCH!'})"
            )
            if len(code_lo_diffs) == 0 and len(code_hi_diffs) == 0:
                print("  Executable Code    : 100.000% IDENTICAL -> Same-SW family (Offset 0 XDF compatible!)")
            elif len(code_lo_diffs) <= 4 and len(code_hi_diffs) <= 16:
                locs = [f"0x{x:05X}" for x in (code_lo_diffs + code_hi_diffs)[:8]]
                print(
                    f"  Executable Code    : Near-identical ({len(code_lo_diffs)+len(code_hi_diffs)} patched bytes @ {locs}) "
                    "-> Check for OBD read-protect / custom call hooks!"
                )
            else:
                print(
                    f"  Executable Code    : Different SW build ({len(code_lo_diffs)+len(code_hi_diffs):,} diff bytes) "
                    "-> Run `python3 src/align_xdf.py` to generate an aligned XDF!"
                )
            print(f"  Calibration 64-192K: {cal_diffs:,} diff bytes in 0x10000..0x2FFFF")

    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Inspect Bosch ME7.5 1MB ROM identity, C167 IROM compatibility, same-SW status, and 0xFE000 custom regions."
    )
    parser.add_argument("target_bin", type=Path, help="Target 1MB ME7.5 .bin file to inspect")
    parser.add_argument(
        "--ref-stock",
        type=Path,
        default=DEFAULT_REF_STOCK,
        help="Optional reference stock 1MB .bin for IROM & code-bank comparison",
    )
    args = parser.parse_args(argv)
    return inspect_rom(args.target_bin, args.ref_stock)


if __name__ == "__main__":
    raise SystemExit(main())
