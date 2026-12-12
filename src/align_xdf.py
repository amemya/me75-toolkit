"""CLI tool to align a Bosch ME7.5 1.8T XDF definition onto any target 1MB ME7.5 ROM.

Supports automatic base-template selection (`--base-xdf auto`) across:
  - data/06A906032HN.xdf (180hp AUQ / 06A906032HN / 06A906032LP structural layout)
  - xdf/06A906032HJ_EN_aligned.xdf (150hp AUM / 06A906032HJ / EN / ES structural layout, if present)
choosing whichever base XDF achieves full landmark validity and the highest C167+Viterbi
structural alignment score on the target binary, and then runs quantitative 25-landmark
verification automatically.

Usage:
    python3 src/align_xdf.py <target.bin> <out.xdf> [--base-xdf auto|<path.xdf>] [--max-shift 2400]
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import List, Optional, Sequence, Tuple

from c167_aligner import align_xdf_items_with_score, export_aligned_xdf, extract_c167_refs
from verify_landmarks import verify_rom_landmarks
from xdf_parser import XdfItem, parse_xdf


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_HN_XDF = ROOT / "data" / "06A906032HN.xdf"
DEFAULT_HJ_XDF = ROOT / "xdf" / "06A906032HJ_EN_aligned.xdf"


def align_rom_to_xdf(
    rom_path: Path,
    out_xdf_path: Path,
    base_xdf_arg: str = "auto",
    max_shift: int = 2400,
    verify: bool = True,
) -> Tuple[Path, List[XdfItem], float]:
    """Align base XDF(s) onto rom_path, write out_xdf_path, and optionally verify landmarks."""
    rom = rom_path.read_bytes()
    if len(rom) != 1048576:
        raise ValueError(f"Expected 1,048,576-byte (1MB) ME7.5 ROM, got {len(rom):,} bytes: {rom_path}")

    c167 = extract_c167_refs(rom)

    if base_xdf_arg == "auto":
        candidates: List[Path] = []
        if DEFAULT_HN_XDF.exists():
            candidates.append(DEFAULT_HN_XDF)
        if DEFAULT_HJ_XDF.exists() and DEFAULT_HJ_XDF.resolve() != out_xdf_path.resolve():
            candidates.append(DEFAULT_HJ_XDF)
        if not candidates:
            raise FileNotFoundError(f"No default base XDF found at {DEFAULT_HN_XDF}")
    else:
        bx = Path(base_xdf_arg)
        if not bx.exists():
            raise FileNotFoundError(f"Base XDF not found: {bx}")
        candidates = [bx]

    best_choice: Optional[Tuple[int, int, float, Path, List[XdfItem], int]] = None

    for cand_idx, cand_xdf in enumerate(candidates):
        items, _ = parse_xdf(cand_xdf)
        _, transitions, v_score = align_xdf_items_with_score(items, rom, c167=c167, max_shift=max_shift)
        _, lm_results = verify_rom_landmarks(rom, items, use_aligned=True, strict_stock=False)
        lm_passed = sum(1 for r in lm_results if r.passed)
        # Prefer master DAMOS XDF (cand_idx == 0, 06A906032HN.xdf) whenever it achieves the same
        # (or higher) landmark pass count; fall back to derived sibling XDFs only when they pass MORE landmarks!
        key = (lm_passed, -cand_idx, v_score)
        if best_choice is None or key > (best_choice[0], best_choice[1], best_choice[2]):
            best_choice = (lm_passed, -cand_idx, v_score, cand_xdf, items, len(transitions))

    assert best_choice is not None
    lm_passed, _, best_score, chosen_base, best_items, n_trans = best_choice

    # Write to a staging file first so a failed verification NEVER leaves a broken XDF at out_xdf_path!
    out_xdf_path.parent.mkdir(parents=True, exist_ok=True)
    staging_path = out_xdf_path.with_suffix(out_xdf_path.suffix + ".tmp")
    export_aligned_xdf(chosen_base, staging_path, best_items, target_label=rom_path.name)

    if verify:
        reloaded_items, _ = parse_xdf(staging_path)
        ok, results = verify_rom_landmarks(rom, reloaded_items, use_aligned=False, strict_stock=False)
        passed_cnt = sum(1 for r in results if r.passed)
        if not ok:
            staging_path.unlink(missing_ok=True)
            print(f"Landmark check: {passed_cnt}/{len(results)} passed — aborted writing {out_xdf_path}!", file=sys.stderr)
            for r in results:
                if not r.passed:
                    print(f"  [FAIL] {r.title:10s} @ 0x{r.address:05X}: {r.detail}", file=sys.stderr)
            raise RuntimeError(
                f"Aligned XDF failed landmark verification ({passed_cnt}/{len(results)} passed). "
                "No output XDF was written. Try increasing --max-shift or specifying --base-xdf."
            )

    staging_path.replace(out_xdf_path)
    print(
        f"Aligned {chosen_base.name} -> {out_xdf_path} for {rom_path.name} "
        f"(max_shift=+-{max_shift}, C167 refs={len(c167.all_refs)}, R12/R13 pairs={len(c167.r12_r13_pairs)}, "
        f"segments={n_trans}, Viterbi score={best_score:.1f})"
    )
    if verify:
        print(f"Landmark check: {lm_passed}/25 passed.")

    return chosen_base, best_items, best_score


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Align Bosch ME7.5 DAMOS/XDF definitions onto a target 1MB ME7.5 .bin via C167+Viterbi DP."
    )
    parser.add_argument("target_bin", type=Path, help="Target 1MB ME7.5 .bin file")
    parser.add_argument("output_xdf", type=Path, help="Destination path for aligned .xdf")
    parser.add_argument(
        "--base-xdf",
        default="auto",
        help="Source XDF template path, or 'auto' (default) to evaluate 06A906032HN.xdf & 06A906032HJ_EN_aligned.xdf",
    )
    parser.add_argument(
        "--max-shift",
        type=int,
        default=2400,
        help="Maximum calibration byte shift to search in +-bytes (default: 2400)",
    )
    parser.add_argument(
        "--no-verify",
        action="store_true",
        help="Skip automatic 25-landmark physical range verification after alignment",
    )
    args = parser.parse_args(argv)

    try:
        align_rom_to_xdf(
            rom_path=args.target_bin,
            out_xdf_path=args.output_xdf,
            base_xdf_arg=args.base_xdf,
            max_shift=args.max_shift,
            verify=not args.no_verify,
        )
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
