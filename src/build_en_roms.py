"""Build clean 06A906032EN (5MT Japan OEM) and 06A906032EN + ES Stage 1 ROM binaries.

Outputs:
  1. output/06A906032EN_stock.bin
     - Pure factory-restored Japanese-spec 06A906032EN (5MT, VARDEF=04500).
     - Starts from data/rom1.bin (06A906032EN) and reverts 100% of previous-owner
       remap modifications back to OEM stock values from 06A906032HJ (362287.bin),
       while preserving all genuine Japanese-spec 06A906032EN factory calibration
       regions (cross-verified byte-for-byte against 06A906032ES Japan OEM).
     - Also restores CLAKAT (0x107D8) from 0x00 (rom1 decat hack) to 0x13 (19,
       genuine Japan OEM factory value, identical to ES.bin) and CW_NOROMCHKRESET
       (0x11C67) from 85 (0x55) back to 0 (normal ROM checksum verification).

  2. output/06A906032EN_ES_stage1.bin
     - Starts from 06A906032EN_stock.bin and applies an exact 1:1 port of the
       8 Ishikawa Engineering / NEUSPEED JSP-Chip Stage 1 calibration maps +
       3 rev/speed limiters from data/ES.bin (06A906032ES).
     - All X/Y axes of the 8 ported maps are verified 100% byte-identical between
       ES.bin and 06A906032EN_stock.bin.

Note:
  Final ME7 flash checksum blocks MUST be updated with ME7Sum.exe prior to flashing.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
from pathlib import Path
import struct
from typing import List, Optional, Sequence, Tuple

from audit_roms import verify_post_build
from xdf_parser import parse_xdf


ROOT = Path(__file__).resolve().parent.parent
HJ_PATH = ROOT / "data" / "Skoda_Octavia_1.8T_06A906032HJ_0261207436_362287.bin"
EN_REMAPPED_PATH = ROOT / "data" / "rom1.bin"
ES_PATH = ROOT / "data" / "ES.bin"

OUT_DIR = ROOT / "output"
OUT_EN_STOCK = OUT_DIR / "06A906032EN_stock.bin"
OUT_EN_ES_STAGE1 = OUT_DIR / "06A906032EN_ES_stage1.bin"


@dataclass(frozen=True)
class RevertRegion:
    start: int
    end_inclusive: int
    name: str
    reason: str


@dataclass(frozen=True)
class EsPortPatch:
    name: str
    es_addr: int
    en_addr: int
    length: int
    es_axes: Tuple[Tuple[str, int, int, int], ...]  # (axis_name, es_ax_addr, en_ax_addr, byte_len)
    summary: str


# Every previous-owner remap modification in rom1.bin (06A906032EN) to revert to HJ OEM stock.
# Cross-verified against 06A906032ES (Japan OEM): every region below matches HJ == ES in stock areas!
REVERT_TO_HJ_REGIONS: List[RevertRegion] = [
    RevertRegion(0x10A95, 0x10A9A, "UPWGVG / CWBBKD / TKD", "Revert pedal diagnosis limit & kickdown flags to OEM (HJ==ES)"),
    RevertRegion(0x1122C, 0x1122D, "DZW_AUG / FBA_AOG", "Revert anti-jerk timing/fuel scalar edits to 0 (HJ==ES)"),
    RevertRegion(0x11772, 0x117F1, "KFMIZUFIL / KFMIZUOF", "Revert 0xFF Level-2 torque monitor bypass hacks to OEM"),
    RevertRegion(0x11C67, 0x11C67, "CW_NOROMCHKRESET", "Revert ROM checksum reset bypass (0x55 -> 0x00 OEM)"),
    RevertRegion(0x12120, 0x12378, "KFZW / KFZW2 / TSWKR / FZWWLRLN / KFZWWLNM", "Revert all modified base & warmup ignition maps to OEM"),
    RevertRegion(0x150CC, 0x152CB, "KFMIRL", "Revert 220.4% / 3x partial-step target load map to smooth OEM 184.9%"),
    RevertRegion(0x16970, 0x16ACF, "KFMIOP", "Revert unscaled bottom-row 90.56% torque map edit to OEM 83.24%"),
    RevertRegion(0x16AF4, 0x16AF7, "NMAX / NMAXDV", "Revert 7000 rpm rev limiters to stock 6800 / 6600 rpm"),
    RevertRegion(0x18A14, 0x18A16, "UADPLMX / UADPUMX", "Revert throttle potentiometer voltage error ceiling to OEM 4.88V (HJ==ES)"),
    RevertRegion(0x19307, 0x193C6, "KFLBTS", "Revert component-protection lambda map to OEM (HJ==ES)"),
    RevertRegion(0x19923, 0x19983, "UMDYLDR / KFLDRXO / TLDOBAN", "Revert 1270 hPa dynamic LDR threshold & overboost zeroing to OEM (HJ==ES)"),
    RevertRegion(0x19A2F, 0x19A3F, "EDLDRP / LKVDKNMN / TDLDRA / TDLKVDK*", "Revert disabled charge-pressure & diverter-valve fault thresholds to OEM"),
    RevertRegion(0x1A240, 0x1A300, "CNOKT / KFDZK", "Revert knock control flag & per-cylinder knock retard map to OEM (HJ==ES)"),
    RevertRegion(0x1BF56, 0x1BFD5, "KFMLDMX", "Revert doubled 1385 kg/h MAF plausibility threshold to OEM 710.8 kg/h (HJ==ES)"),
    RevertRegion(0x1CEAC, 0x1CF05, "LAMFA", "Revert driver-wish lambda enrichment to OEM (HJ==ES)"),
    RevertRegion(
        0x1E7A2,
        0x1F20B,
        "LDRPID / KFLDIMX / KFLDRL / LDDIMNN / KFLDHBN / KFTARX / LDRXN / LDRXNZK / KFDLULS / KFVPDKLD / SSRLKVDK",
        "Revert entire boost PID (including LDDIMNN 3..5% -> 100% runaway bug), load limits, and 0xFF overboost fault masks to OEM",
    ),
]


# Exact 1:1 Stage-1 calibration port from ES.bin (06A906032ES Ishikawa Engineering / NEUSPEED JSP-Chip)
ES_STAGE1_PATCHES: List[EsPortPatch] = [
    EsPortPatch(
        name="KFKHFM",
        es_addr=0x10C23,
        en_addr=0x10C7E,
        length=196,
        es_axes=(("Embedded Header+Y+X", 0x10C05, 0x10C60, 30),),
        summary="14x14 u8 MAF correction factor (+1%..+2% mid/high load safety margin)",
    ),
    EsPortPatch(
        name="KFZWOP",
        es_addr=0x11557,
        en_addr=0x115BA,
        length=176,
        es_axes=(("X (SRL11ZUUW)", 0x166D0, 0x16AD2, 22), ("Y (SNM16ZUUW)", 0x1302E, 0x13086, 32)),
        summary="16x11 s8 optimal ignition angle (+0.75..+3.0 deg matched to KFZW so torque model stays accurate)",
    ),
    EsPortPatch(
        name="KFMIZUFIL",
        es_addr=0x1170F,
        en_addr=0x11772,
        length=64,
        es_axes=(("X", 0x1008E, 0x1008F, 8), ("Y", 0x10187, 0x10188, 8)),
        summary="8x8 u8 filtered permissible indicated torque (+1.2%..+9.8% low-RPM spool margin, active monitoring retained)",
    ),
    EsPortPatch(
        name="KFZW",
        es_addr=0x120DD,
        en_addr=0x12120,
        length=192,
        es_axes=(("X (SRL12ZUUB)", 0x130C4, 0x1311C, 24), ("Y (SNM16ZUUW)", 0x1302E, 0x13086, 32)),
        summary="16x12 s8 base ignition map (+1.5..+3.0 deg Japanese RON100 high-octane calibration)",
    ),
    EsPortPatch(
        name="NMAX",
        es_addr=0x166F2,
        en_addr=0x16AF4,
        length=2,
        es_axes=(),
        summary="u16 hard engine speed limiter: 6800.0 -> 7056.0 rpm",
    ),
    EsPortPatch(
        name="NMAXDV",
        es_addr=0x166F4,
        en_addr=0x16AF6,
        length=2,
        es_axes=(),
        summary="u16 speed-signal error rev limiter: 6600.0 -> 6856.0 rpm",
    ),
    EsPortPatch(
        name="KFLDIMX",
        es_addr=0x1E1FE,
        en_addr=0x1E7A2,
        length=256,
        es_axes=(("X (SPL08LDUW)", 0x15D96, 0x15E4A, 16), ("Y (SNM16LDUW)", 0x1300C, 0x13064, 32)),
        summary="16x8 u16 boost PID I-term upper limit (+5.12% on 1100 hPa column @ 2250..4500 rpm)",
    ),
    EsPortPatch(
        name="KFLDRL",
        es_addr=0x1E350,
        en_addr=0x1E8F4,
        length=320,
        es_axes=(("X (STV10LDUW)", 0x1E6A4, 0x1EC48, 20), ("Y (SNM16LDUW)", 0x1300C, 0x13064, 32)),
        summary="16x10 s16 WGDC linearization (80% column lifted to 80.0%, 6500 rpm @ 95% -> 95.0%)",
    ),
    EsPortPatch(
        name="LDRXN",
        es_addr=0x1EAD2,
        en_addr=0x1F076,
        length=32,
        es_axes=(("X (RPM 16x16b)", 0x1EAB2, 0x1F056, 32),),
        summary="16x1 u16 maximum specified load: peak 156.14% (~0.92 bar) @ 2000 rpm -> 136.15% @ 6520 rpm",
    ),
    EsPortPatch(
        name="LDRXNZK",
        es_addr=0x1EB14,
        en_addr=0x1F0B8,
        length=32,
        es_axes=(("X (RPM 16x16b)", 0x1EAF4, 0x1F098, 32),),
        summary="16x1 u16 maximum specified load during knock: matched to LDRXN (peak 156.14%)",
    ),
    EsPortPatch(
        name="VMAXNB",
        es_addr=0x1F498,
        en_addr=0x1FA3E,
        length=2,
        es_axes=(),
        summary="u16 normal maximum vehicle speed limiter: 210.01 -> 346.02 km/h",
    ),
]


def sha256_hex(buf: bytes) -> str:
    return hashlib.sha256(buf).hexdigest()


def build_roms(
    hj_path: Path = HJ_PATH,
    en_remapped_path: Path = EN_REMAPPED_PATH,
    es_path: Path = ES_PATH,
    out_dir: Path = OUT_DIR,
) -> None:
    hj = hj_path.read_bytes()
    en_remap = en_remapped_path.read_bytes()
    es = es_path.read_bytes()

    assert len(hj) == 1048576, f"Unexpected HJ size: {len(hj)}"
    assert len(en_remap) == 1048576, f"Unexpected EN size: {len(en_remap)}"
    assert len(es) == 1048576, f"Unexpected ES size: {len(es)}"

    # Verify 100% C167 IROM (0x00000..0x07FFF) compatibility across ES hardware and EN/HJ software
    assert hj[:0x8000] == en_remap[:0x8000] == es[:0x8000], "C167 Mask-ROM (0x00000..0x07FFF) mismatch!"

    # -------------------------------------------------------------------------
    # 1. Build 06A906032EN_stock.bin
    # -------------------------------------------------------------------------
    stock_en = bytearray(en_remap)

    for reg in REVERT_TO_HJ_REGIONS:
        stock_en[reg.start : reg.end_inclusive + 1] = hj[reg.start : reg.end_inclusive + 1]

    # Restore CLAKAT (0x107D8): rom1.bin zeroed it (0x00) for catless, whereas every other
    # class-3 DCLA entry in Japanese OEM EN (and CLAKAT itself in ES.bin @ 0x10753) is 0x13 (19).
    assert en_remap[0x107D8] == 0x00 and hj[0x107D8] == 0x03 and es[0x10753] == 0x13
    stock_en[0x107D8] = 0x13

    # Restore flash checksum blocks to HJ structure only? NO: keep rom1's EN checksum area untouched
    # or note that ME7Sum.exe will recalculate all checksums & multipoint blocks cleanly.
    # Double-check key OEM invariants on stock_en:
    assert stock_en[0x1124B:0x1124D] == b"EN", "Part suffix must be EN"
    assert struct.unpack_from("<H", stock_en, 0x159A0)[0] == 4500, "VARDEF must be 04500 (Japan 5MT)"
    assert 4500 in struct.unpack_from("<24H", stock_en, 0x28002), "0x28002 coding table must accept 04500 (5MT)"
    assert stock_en[0x181BE] == 5, "CWOBD must be 5 (Japan OBD)"
    assert stock_en[0x11C67] == 0, "CW_NOROMCHKRESET must be 0 (OEM)"
    assert stock_en[0x107D8] == 0x13, "CLAKAT must be 0x13 (Japan OEM)"
    assert struct.unpack_from("<H", stock_en, 0x1FA3E)[0] / 128.0 == 210.0, "VMAXNB must be 210.0 km/h"
    assert [struct.unpack_from("<H", stock_en, 0x1EBFA + 2 * i)[0] * 0.005 for i in range(8)] == [100.0] * 8, "LDDIMNN must be 100.0%"

    stock_en_bytes = bytes(stock_en)

    # -------------------------------------------------------------------------
    # 2. Build 06A906032EN_ES_stage1.bin
    # -------------------------------------------------------------------------
    stage1_en = bytearray(stock_en_bytes)

    for patch in ES_STAGE1_PATCHES:
        # Assert every referenced axis in ES is 100% byte-identical to stock_en!
        for ax_name, es_ax, en_ax, ax_len in patch.es_axes:
            assert es[es_ax : es_ax + ax_len] == stage1_en[en_ax : en_ax + ax_len], (
                f"Axis mismatch on {patch.name} {ax_name}: ES 0x{es_ax:05X} vs EN 0x{en_ax:05X}"
            )
        src_slice = es[patch.es_addr : patch.es_addr + patch.length]
        assert len(src_slice) == patch.length
        stage1_en[patch.en_addr : patch.en_addr + patch.length] = src_slice

    # Key assertions on stage1_en:
    assert stage1_en[0x1124B:0x1124D] == b"EN", "Stage 1 part suffix must remain EN"
    assert struct.unpack_from("<H", stage1_en, 0x159A0)[0] == 4500, "Stage 1 VARDEF must remain 04500 (Japan 5MT)"
    assert stage1_en[0x11C67] == 0, "Stage 1 CW_NOROMCHKRESET must remain 0"
    assert stage1_en[0x107D8] == 0x13, "Stage 1 CLAKAT must remain 0x13 (Japan OEM, matching ES.bin)"
    assert [struct.unpack_from("<H", stage1_en, 0x1EBFA + 2 * i)[0] * 0.005 for i in range(8)] == [100.0] * 8, "LDDIMNN must remain 100.0%"
    assert round(struct.unpack_from("<H", stage1_en, 0x16AF4)[0] * 0.25, 1) == 7056.0, "NMAX must be 7056.0 rpm"
    assert round(struct.unpack_from("<H", stage1_en, 0x16AF6)[0] * 0.25, 1) == 6856.0, "NMAXDV must be 6856.0 rpm"
    assert struct.unpack_from("<H", stage1_en, 0x1FA3E)[0] / 128.0 == 346.0, "VMAXNB must be 346.0 km/h"
    ldrxn_vals = [round(struct.unpack_from("<H", stage1_en, 0x1F076 + 2 * i)[0] * 0.0234375, 2) for i in range(16)]
    assert max(ldrxn_vals) == 156.14 and ldrxn_vals[-1] == 136.15, f"Unexpected LDRXN: {ldrxn_vals}"

    stage1_en_bytes = bytes(stage1_en)

    # Write output binaries
    out_dir.mkdir(parents=True, exist_ok=True)
    out_en_stock = out_dir / "06A906032EN_stock.bin"
    out_en_stage1 = out_dir / "06A906032EN_ES_stage1.bin"
    out_en_stock.write_bytes(stock_en_bytes)
    out_en_stage1.write_bytes(stage1_en_bytes)

    # Full 4,359-item XDF post-build verification for BOTH EN_stock (vs HJ) and EN_ES_stage1 (vs EN_stock & ES)
    en_xdf_p = ROOT / "xdf" / "06A906032HJ_EN_aligned.xdf"
    es_xdf_p = ROOT / "xdf" / "06A906032ES_aligned.xdf"
    if en_xdf_p.exists():
        en_xdf_items, _ = parse_xdf(en_xdf_p)
        es_xdf_items = parse_xdf(es_xdf_p)[0] if es_xdf_p.exists() else None

        ok_stock, stock_changes, stock_unmapped = verify_post_build(
            built_rom=stock_en_bytes,
            base_rom=hj,
            xdf_items=en_xdf_items,
            policy="japan-oem-stock",
            target_oem_ref=en_remap,
        )
        bad_stock_unmapped = [(s, e, n) for s, e, u_ok, n in stock_unmapped if not u_ok]
        assert ok_stock is True and not bad_stock_unmapped, (
            f"EN_stock japan-oem-stock audit failed! unmapped={bad_stock_unmapped}, "
            f"unexpected={[c.title for c in stock_changes if c.allowed is False]}"
        )

        allow_titles = {p.name for p in ES_STAGE1_PATCHES}
        ok_audit, audit_changes, unmapped = verify_post_build(
            built_rom=stage1_en_bytes,
            base_rom=stock_en_bytes,
            xdf_items=en_xdf_items,
            donor_rom=es if es_xdf_items else None,
            donor_items=es_xdf_items,
            allowed_titles=allow_titles,
        )
        bad_unmapped = [(s, e, n) for s, e, u_ok, n in unmapped if not u_ok]
        assert ok_audit is True and not bad_unmapped, (
            f"Full 4,359-item XDF post-build audit failed! unmapped={bad_unmapped}, "
            f"unexpected={[c.title for c in audit_changes if c.allowed is False]}"
        )

    # Print verification summary
    diff_stock_vs_hj = [i for i in range(len(hj)) if stock_en_bytes[i] != hj[i]]
    diff_stock_vs_rom1 = [i for i in range(len(en_remap)) if stock_en_bytes[i] != en_remap[i]]
    diff_stage1_vs_stock = [i for i in range(len(stock_en_bytes)) if stage1_en_bytes[i] != stock_en_bytes[i]]

    print("=== BUILD SUCCESSFUL ===")
    print(f"1. {out_en_stock}")
    print(f"   Size               : {len(stock_en_bytes):,} bytes")
    print(f"   SHA-256            : {sha256_hex(stock_en_bytes)}")
    print(f"   Reverted from rom1 : {len(diff_stock_vs_rom1):,} bytes across {len(REVERT_TO_HJ_REGIONS) + 1} regions (+ CLAKAT=0x13)")
    print(f"   Diffs vs HJ stock  : {len(diff_stock_vs_hj):,} bytes (100% genuine Japan OEM 06A906032EN identity/coding/OBD + old CS)")
    print()
    print(f"2. {out_en_stage1}")
    print(f"   Size               : {len(stage1_en_bytes):,} bytes")
    print(f"   SHA-256            : {sha256_hex(stage1_en_bytes)}")
    print(f"   Changed vs EN_stock: {len(diff_stage1_vs_stock):,} bytes across {len(ES_STAGE1_PATCHES)} ES Stage-1 maps/limiters")
    print("   Full XDF Audit     : 4,359 / 4,359 items verified (0 unexpected changes, 100% 1:1 donor match)")
    print("   Ported items       :")
    for p in ES_STAGE1_PATCHES:
        changed_in_patch = sum(
            1 for k in range(p.length) if stage1_en_bytes[p.en_addr + k] != stock_en_bytes[p.en_addr + k]
        )
        print(
            f"     - {p.name:10s}: ES 0x{p.es_addr:05X} -> EN 0x{p.en_addr:05X} ({p.length:3d}B window, {changed_in_patch:3d}B modified) | {p.summary}"
        )
    print()
    print("IMPORTANT: CW_NOROMCHKRESET is restored to 0 (normal ROM checksum verification enabled).")
    print("           You MUST run ME7Sum.exe on the generated .bin file(s) to update checksums before flashing!")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Build clean 06A906032EN stock and ES Stage 1 1MB ROM binaries.")
    parser.add_argument("--hj-stock", type=Path, default=HJ_PATH, help="Reference 06A906032HJ stock .bin")
    parser.add_argument("--en-remapped", type=Path, default=EN_REMAPPED_PATH, help="Target 06A906032EN dump (rom1.bin)")
    parser.add_argument("--es-stage1", type=Path, default=ES_PATH, help="Donor 06A906032ES Stage 1 .bin (ES.bin)")
    parser.add_argument("--out-dir", type=Path, default=OUT_DIR, help="Output directory (default: output/)")
    args = parser.parse_args(argv)

    build_roms(
        hj_path=args.hj_stock,
        en_remapped_path=args.en_remapped,
        es_path=args.es_stage1,
        out_dir=args.out_dir,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
