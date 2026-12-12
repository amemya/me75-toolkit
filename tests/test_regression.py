"""Regression tests for the ME7.5 toolkit CLIs.

Each test pins a behaviour that an AI agent relies on when following `.agents/`:
alignment reproducibility, landmark rejection of broken XDFs, the 3-way resolver
decisions, post-build policy failures on over-reverted ROMs, and deterministic builds.

Requires the local (gitignored) dumps in data/. Tests are skipped when they are absent.

Run:  python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
XDF = ROOT / "xdf"

HJ = DATA / "Skoda_Octavia_1.8T_06A906032HJ_0261207436_362287.bin"
ROM1 = DATA / "rom1.bin"
ES = DATA / "ES.bin"
LP = DATA / "LP.bin"
HN_XDF = DATA / "06A906032HN.xdf"
HJ_EN_XDF = XDF / "06A906032HJ_EN_aligned.xdf"
ES_XDF = XDF / "06A906032ES_aligned.xdf"
LP_XDF = XDF / "06A906032LP_aligned.xdf"

# SHA-256 of the known-good builds (before ME7Sum).
EN_STOCK_SHA256 = "85926aae0e849a341e53c92f057aa18676d11c8ff5d0642103f8e06f5986a607"
EN_STAGE1_SHA256 = "030ea92e06acda0a36463cef03b344fd8878ec0df0fe120a475606b7c01ad7ca"

REQUIRED_BINS = (HJ, ROM1, ES, LP)
MISSING = [p.name for p in REQUIRED_BINS if not p.exists()]
skip_without_bins = unittest.skipIf(MISSING, f"local dumps missing in data/: {MISSING}")


def run_cli(script: str, *args: object) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(ROOT / "src" / script), *map(str, args)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=600,
    )


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@skip_without_bins
class BuildAndAuditTests(unittest.TestCase):
    """Shares one temporary build of EN_stock / EN_ES_stage1 across tests."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)
        cls.out = cls.tmp / "output"
        res = run_cli("build_en_roms.py", "--out-dir", cls.out)
        if res.returncode != 0:
            raise AssertionError(f"build_en_roms.py failed:\n{res.stdout}\n{res.stderr}")
        cls.en_stock = cls.out / "06A906032EN_stock.bin"
        cls.en_stage1 = cls.out / "06A906032EN_ES_stage1.bin"

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def mutate_stock(self, name: str, start: int, end_excl: int) -> Path:
        """EN_stock with [start, end_excl) over-reverted to HJ values."""
        buf = bytearray(self.en_stock.read_bytes())
        hj = HJ.read_bytes()
        self.assertNotEqual(bytes(buf[start:end_excl]), hj[start:end_excl], f"{name}: mutation is a no-op")
        buf[start:end_excl] = hj[start:end_excl]
        path = self.tmp / f"mut_{name}.bin"
        path.write_bytes(buf)
        return path

    def post_build_stock(self, built: Path, with_ref: bool = True) -> subprocess.CompletedProcess:
        args = ["--built", built, "--base", HJ, "--xdf", HJ_EN_XDF, "--policy", "japan-oem-stock"]
        if with_ref:
            args += ["--target-oem-ref", ROM1]
        return run_cli("audit_roms.py", "post-build", *args)

    # --- build -----------------------------------------------------------------

    def test_build_is_deterministic(self) -> None:
        self.assertEqual(sha256(self.en_stock), EN_STOCK_SHA256)
        self.assertEqual(sha256(self.en_stage1), EN_STAGE1_SHA256)

    # --- post-build policy -----------------------------------------------------

    def test_policy_passes_clean_stock(self) -> None:
        res = self.post_build_stock(self.en_stock)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_policy_fails_on_buggy_and_eu_roms(self) -> None:
        for rom in (ROM1, HJ):
            with self.subTest(rom=rom.name):
                self.assertEqual(self.post_build_stock(rom).returncode, 1)

    def test_policy_fails_on_over_reverted_japan_oem_regions(self) -> None:
        cases = {
            "vcds_coding_table": (0x28002, 0x28032),
            "cwobd": (0x181BE, 0x181BF),
            "vmaxnb": (0x1FA3E, 0x1FA40),
            "dcla": (0x10795, 0x10824),
            "tmilas": (0x1844D, 0x1844E),
            "dkatlrs": (0x187C0, 0x18884),
            "pcode_table": (0x13A04, 0x13A1C),
        }
        for name, (start, end) in cases.items():
            with self.subTest(region=name):
                res = self.post_build_stock(self.mutate_stock(name, start, end))
                self.assertEqual(res.returncode, 1, f"{name} over-revert was not detected:\n{res.stdout[-800:]}")

    def test_without_policy_is_info_only(self) -> None:
        res = run_cli("audit_roms.py", "post-build", "--built", ROM1, "--base", HJ, "--xdf", HJ_EN_XDF)
        self.assertNotIn("PASSED", res.stdout)

    def test_stage1_allowlist_is_enforced(self) -> None:
        allow = "KFKHFM,KFZWOP,KFMIZUFIL,KFZW,NMAX,NMAXDV,KFLDIMX,KFLDRL,LDRXN,LDRXNZK,VMAXNB"
        base_args = ["post-build", "--built", self.en_stage1, "--base", self.en_stock, "--xdf", HJ_EN_XDF,
                     "--donor-rom", ES, "--donor-xdf", ES_XDF]
        ok = run_cli("audit_roms.py", *base_args, "--allow-items", allow)
        self.assertEqual(ok.returncode, 0, ok.stdout[-800:])
        missing_kfzw = allow.replace("KFZW,", "")
        self.assertEqual(run_cli("audit_roms.py", *base_args, "--allow-items", missing_kfzw).returncode, 1)

    # --- 3-way resolver --------------------------------------------------------

    def three_way(self, profile: str) -> dict:
        out = self.tmp / f"three_way_{profile}.json"
        res = run_cli(
            "audit_roms.py", "three-way",
            "--ref-stock", HJ, "--target-mod", ROM1, "--sibling-oem", ES,
            "--target-xdf", HJ_EN_XDF, "--sibling-xdf", ES_XDF,
            "--sibling-tuned-items", "es-stage1", "--known-oem-profile", profile,
            "--json-out", out,
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        return json.loads(out.read_text(encoding="utf-8"))

    def test_three_way_json_rebuilds_en_stock_exactly(self) -> None:
        report = self.three_way("japan-en")
        self.assertEqual(report["unresolved_count"], 0)

        def addr(v: object) -> int:
            return int(v, 16) if isinstance(v, str) else int(v)

        hj = HJ.read_bytes()
        rebuilt = bytearray(ROM1.read_bytes())
        for r in report["revert_regions"]:
            start = addr(r.get("start", r.get("start_addr")))
            end = addr(r.get("end_inclusive", r.get("end", r.get("end_addr"))))
            rebuilt[start : end + 1] = hj[start : end + 1]
        for o in report["byte_overrides"]:
            rebuilt[o["address"]] = o["value"]
        self.assertEqual(bytes(rebuilt), self.en_stock.read_bytes())

    def test_three_way_without_profile_asks_user_for_vmaxnb(self) -> None:
        report = self.three_way("none")
        vmax = [c for c in report["clusters"] if "VMAXNB" in (c.get("overlapping_xdf_items") or [])]
        self.assertTrue(vmax, "VMAXNB cluster not found")
        self.assertTrue(all(c["final_decision"] == "UNRESOLVED_ASK_USER" for c in vmax))


@skip_without_bins
class AlignmentTests(unittest.TestCase):

    def test_realign_reproduces_committed_xdfs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for rom, committed in ((ES, ES_XDF), (LP, LP_XDF)):
                with self.subTest(rom=rom.name):
                    out = Path(tmp) / committed.name
                    res = run_cli("align_xdf.py", rom, out)
                    self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                    self.assertEqual(out.read_bytes(), committed.read_bytes())

    def test_failed_alignment_writes_no_file(self) -> None:
        # ES.bin cannot be aligned from the 180hp HN template alone (LAMFA fails).
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "es_from_hn.xdf"
            res = run_cli("align_xdf.py", ES, out, "--base-xdf", HN_XDF)
            self.assertEqual(res.returncode, 1)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_landmarks_accept_matching_and_reject_mismatched_xdf(self) -> None:
        for rom, xdf in ((ROM1, HJ_EN_XDF), (ES, ES_XDF), (LP, LP_XDF)):
            with self.subTest(rom=rom.name):
                self.assertEqual(run_cli("verify_landmarks.py", rom, xdf).returncode, 0)
        # A wrong-SW XDF must fail (shifted addresses).
        self.assertEqual(run_cli("verify_landmarks.py", ROM1, ES_XDF).returncode, 1)


if __name__ == "__main__":
    unittest.main()
