"""Quantitative physical-range & axis-monotonicity verifier for Bosch ME7.5 1.8T XDF alignments.

Prevents broken/misaligned XDFs from causing false diagnostics (e.g. misreading LDDIMNN
or KRKTE due to an out-of-range shift). Exits with code 1 if any core landmark has
non-monotonic axes or physically impossible values for a Bosch ME7.5 1.8T 20V ROM.

Usage:
    python3 src/verify_landmarks.py <target.bin> <aligned.xdf> [--strict-stock]
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
import sys
from typing import Dict, List, Optional, Sequence, Tuple

from xdf_parser import XdfItem, parse_xdf, read_item_physical


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_HJ_BIN = ROOT / "data" / "Skoda_Octavia_1.8T_06A906032HJ_0261207436_362287.bin"
DEFAULT_HJ_XDF = ROOT / "xdf" / "06A906032HJ_EN_aligned.xdf"


@dataclass(frozen=True)
class LandmarkRule:
    title: str
    # Broad valid physical bounds for ANY properly aligned ME7.5 1.8T ROM (Stock through Stage 3 Big Turbo)
    broad_min: float
    broad_max: float
    # Narrower OEM stock physical bounds (used when --strict-stock is passed or reported as info)
    stock_min: float
    stock_max: float
    check_x_monotonic: bool = False
    check_y_monotonic: bool = False
    # Optional structural check name
    extra_check: str = ""


# Concrete quantitative bounds for Bosch ME7.5 1.8T 20V calibrations
ME75_18T_LANDMARKS: Tuple[LandmarkRule, ...] = (
    # Fueling & Injector / MAF / MAP Hardware Scaling
    LandmarkRule("KRKTE", 0.025, 0.160, 0.095, 0.115),  # Stock 317cc ~0.103, 520..1000cc ~0.032..0.065; never 0!
    LandmarkRule("TVUB", 0.05, 3.50, 0.20, 1.80, check_x_monotonic=True, extra_check="tvub_decreasing"),
    LandmarkRule("MLHFM", 0.0, 2500.0, 0.0, 1100.0, extra_check="mlhfm_monotonic"),
    LandmarkRule("MLOFS", 0.0, 500.0, 150.0, 250.0),  # Bosch HFM5 offset = 200 kg/h
    LandmarkRule("KFKHFM", 0.70, 1.35, 0.90, 1.10, check_x_monotonic=True, check_y_monotonic=True),
    LandmarkRule("DSLGRAD", 200.0, 1200.0, 500.0, 580.0),  # Stock 2.5bar ~541, 3bar/4bar ~650..950
    LandmarkRule("DSLOFS", -150.0, 150.0, -30.0, 30.0),
    # Load / Boost / LDRPID
    LandmarkRule("LDRXN", 60.0, 260.0, 80.0, 165.0, check_x_monotonic=True, extra_check="rpm_x_axis"),
    LandmarkRule("LDRXNZK", 50.0, 260.0, 75.0, 165.0, check_x_monotonic=True),
    LandmarkRule("KFLDIMX", 0.0, 100.5, 0.0, 96.0, check_x_monotonic=True, check_y_monotonic=True),
    LandmarkRule("KFLDRL", 0.0, 100.5, 0.0, 96.0, check_x_monotonic=True, check_y_monotonic=True),
    LandmarkRule("LDDIMNN", 0.0, 105.0, 95.0, 100.5, check_x_monotonic=True),
    LandmarkRule("KFLDHBN", 0.80, 4.50, 1.00, 2.50, check_x_monotonic=True, check_y_monotonic=True),
    LandmarkRule("KFLDRQ0", 1.0, 200.0, 10.0, 100.0, check_x_monotonic=True, check_y_monotonic=True),
    # Torque Model & Pedal
    LandmarkRule("KFPED", 0.0, 105.0, 0.0, 100.5, extra_check="kfped_shape"),
    LandmarkRule("KFMIRL", 0.0, 260.0, 0.0, 195.0, check_x_monotonic=True, check_y_monotonic=True),
    LandmarkRule("KFMIOP", 0.0, 100.5, 0.0, 92.0, check_x_monotonic=True, check_y_monotonic=True),
    LandmarkRule("KFMIZUFIL", 0.0, 100.5, 0.0, 100.0, check_x_monotonic=True, check_y_monotonic=True),
    # Ignition & Fuel Enrichment & Limiters
    LandmarkRule("KFZW", -25.0, 55.0, -15.0, 45.0, check_x_monotonic=True, check_y_monotonic=True),
    LandmarkRule("KFZWOP", -15.0, 65.0, 0.0, 55.0, check_x_monotonic=True, check_y_monotonic=True),
    LandmarkRule("LAMFA", 0.65, 1.15, 0.90, 1.05, check_x_monotonic=True, check_y_monotonic=True),
    LandmarkRule("KFLBTS", 0.60, 1.40, 0.68, 1.36, check_x_monotonic=True, check_y_monotonic=True),
    LandmarkRule("KFMLDMX", 10.0, 6550.0, 40.0, 900.0, check_x_monotonic=True, check_y_monotonic=True),
    LandmarkRule("NMAX", 5500.0, 8500.0, 6500.0, 6900.0),
    LandmarkRule("VMAXNB", 160.0, 520.0, 200.0, 260.0),  # 0xFFFF speed-limit delete = 512.03 km/h
)


@dataclass
class LandmarkCheckResult:
    title: str
    address: int
    passed: bool
    is_stock_range: bool
    val_min: float
    val_max: float
    units: str
    detail: str


def _is_strictly_increasing(seq: Optional[Sequence[float]]) -> bool:
    if not seq or len(seq) < 2:
        return False
    return all(seq[i] < seq[i + 1] for i in range(len(seq) - 1))


def verify_rom_landmarks(
    rom: bytes,
    items: Sequence[XdfItem],
    use_aligned: bool = False,
    strict_stock: bool = False,
) -> Tuple[bool, List[LandmarkCheckResult]]:
    """Verify all ME75_18T_LANDMARKS on (rom, items).

    Set use_aligned=True when `items` are in-memory objects right after `align_xdf_items()`,
    or use_aligned=False when `items` were loaded from an already-exported aligned `.xdf`.
    """
    by_title: Dict[str, XdfItem] = {it.title: it for it in items}
    results: List[LandmarkCheckResult] = []
    all_ok = True

    for rule in ME75_18T_LANDMARKS:
        it = by_title.get(rule.title)
        if it is None:
            results.append(
                LandmarkCheckResult(rule.title, 0, False, False, 0.0, 0.0, "", "Missing from XDF")
            )
            all_ok = False
            continue

        addr = (it.aligned_address if (use_aligned and it.aligned_address is not None) else it.hn_address)
        try:
            mat, x_ax, y_ax = read_item_physical(it, rom, use_aligned=use_aligned)
        except Exception as exc:
            results.append(
                LandmarkCheckResult(rule.title, addr, False, False, 0.0, 0.0, it.units, f"Decode error: {exc}")
            )
            all_ok = False
            continue

        flat = [v for row in mat for v in row]
        vmin, vmax = min(flat), max(flat)
        lo_bound = rule.stock_min if strict_stock else rule.broad_min
        hi_bound = rule.stock_max if strict_stock else rule.broad_max

        reasons: List[str] = []
        if vmin < lo_bound - 1e-4 or vmax > hi_bound + 1e-4:
            reasons.append(f"values [{vmin:.3f}..{vmax:.3f}] outside [{lo_bound}..{hi_bound}]")

        if rule.check_x_monotonic and not _is_strictly_increasing(x_ax):
            reasons.append(f"X-axis not strictly increasing: {x_ax[:5] if x_ax else None}")
        if rule.check_y_monotonic and not _is_strictly_increasing(y_ax):
            reasons.append(f"Y-axis not strictly increasing: {y_ax[:5] if y_ax else None}")

        if rule.extra_check == "tvub_decreasing":
            if len(flat) >= 3 and not (flat[0] > flat[-1]):
                reasons.append("TVUB must decrease as battery voltage increases")
        elif rule.extra_check == "mlhfm_monotonic":
            if len(flat) >= 64 and not all(flat[i] <= flat[i + 1] + 0.5 for i in range(len(flat) - 1)):
                reasons.append("MLHFM 512-point curve is not monotonic")
        elif rule.extra_check == "rpm_x_axis":
            if not x_ax or not (400.0 <= x_ax[0] <= 2000.0 and 5500.0 <= x_ax[-1] <= 8500.0):
                reasons.append(f"LDRXN RPM axis out of range: {x_ax}")
        elif rule.extra_check == "kfped_shape":
            if any(abs(v) > 0.1 for v in mat[0]) or max(mat[-1]) < 90.0:
                reasons.append("KFPED row0 != 0% or max row != ~100%")

        in_stock = (vmin >= rule.stock_min - 1e-4) and (vmax <= rule.stock_max + 1e-4)
        passed = len(reasons) == 0
        if not passed:
            all_ok = False

        note = "OK (OEM stock range)" if (passed and in_stock) else ("OK (tuned/modified range)" if passed else "; ".join(reasons))
        results.append(
            LandmarkCheckResult(
                title=rule.title,
                address=addr,
                passed=passed,
                is_stock_range=in_stock,
                val_min=vmin,
                val_max=vmax,
                units=it.units,
                detail=note,
            )
        )

    return all_ok, results


def count_non_monotonic_table_axes(
    rom: bytes,
    items: Sequence[XdfItem],
    use_aligned: bool = False,
) -> Tuple[int, int]:
    """Count tables across the entire XDF whose numeric X or Y axis is not strictly increasing."""
    non_mono = 0
    total_with_axes = 0
    for it in items:
        if it.kind != "TABLE":
            continue
        has_x = it.x_axis is not None and it.x_axis.address is not None and it.x_axis.count >= 2
        has_y = it.y_axis is not None and it.y_axis.address is not None and it.y_axis.count >= 2
        if not (has_x or has_y):
            continue
        total_with_axes += 1
        try:
            _, x_ax, y_ax = read_item_physical(it, rom, use_aligned=use_aligned)
        except Exception:
            non_mono += 1
            continue
        bad_x = has_x and not _is_strictly_increasing(x_ax)
        bad_y = has_y and not _is_strictly_increasing(y_ax)
        if bad_x or bad_y:
            non_mono += 1
    return non_mono, total_with_axes


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify Bosch ME7.5 1.8T physical landmark bounds and axis monotonicity for an aligned XDF."
    )
    parser.add_argument("rom", type=Path, help="Target 1MB ME7.5 .bin file")
    parser.add_argument("xdf", type=Path, help="Aligned .xdf file matching the target .bin")
    parser.add_argument(
        "--strict-stock",
        action="store_true",
        help="Require all landmarks to fall within unmodified OEM 150/180hp stock bounds",
    )
    args = parser.parse_args(argv)

    rom = args.rom.read_bytes()
    if len(rom) != 1048576:
        print(f"ERROR: Expected 1,048,576-byte (1MB) ME7.5 ROM, got {len(rom):,} bytes.", file=sys.stderr)
        return 1

    items, _ = parse_xdf(args.xdf)
    ok, results = verify_rom_landmarks(rom, items, use_aligned=False, strict_stock=args.strict_stock)

    passed_cnt = sum(1 for r in results if r.passed)
    print(f"=== Landmark Verification: {args.rom.name} with {args.xdf.name} ({passed_cnt}/{len(results)} passed) ===")
    for r in results:
        status = "PASS" if r.passed else "FAIL"
        print(
            f"  [{status}] {r.title:10s} @ 0x{r.address:05X} | "
            f"[{r.val_min:8.3f} .. {r.val_max:8.3f}] {r.units:8s} | {r.detail}"
        )

    if not ok:
        print("\nERROR: Landmark verification FAILED — XDF alignment is likely shifted or corrupted!", file=sys.stderr)
        return 1

    non_mono, total_ax_tables = count_non_monotonic_table_axes(rom, items, use_aligned=False)
    base_msg = ""
    if DEFAULT_HJ_BIN.exists() and DEFAULT_HJ_XDF.exists():
        hj_items, _ = parse_xdf(DEFAULT_HJ_XDF)
        hj_nm, _ = count_non_monotonic_table_axes(DEFAULT_HJ_BIN.read_bytes(), hj_items, use_aligned=False)
        excess = non_mono - hj_nm
        base_msg = f" (HJ stock baseline: {hj_nm}, excess unanchored/shifted tables: {excess:+d})"

    print(
        f"\nFull-XDF axis monotonicity scan: {non_mono}/{total_ax_tables} tables have non-monotonic axes{base_msg}."
    )
    print(
        "NOTE: Passing 25 landmarks validates core engine/boost/fuel/ignition blocks, not all 4,359 items. "
        "Always inspect X/Y axes individually when quoting non-landmark tables in cross-SW analysis!"
    )
    print("SUCCESS: All 25 ME7.5 1.8T landmarks and axes passed verification.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
