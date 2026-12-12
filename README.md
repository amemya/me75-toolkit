# me75-toolkit

**English** | [日本語 (README.ja.md)](./README.ja.md)

> **Bosch ME7.5 (VAG 1.8T) ROM analysis & calibration toolkit — C167 disassembly-driven XDF auto-alignment, physical map diffing, and deterministic ROM building.**

A Python 3 toolkit for reverse-engineering, auditing, and building **Bosch ME7.5 (1MB `29F800BB` Flash / Infineon C167CR)** ECU binaries for VAG 1.8T 20V (`AUM` / `AUQ` / `AWP` etc.) platforms. Runs with the Python standard library alone, with optional `numpy` (`requirements.txt`) acceleration for Viterbi XDF alignment.

Instead of relying on fragile heuristic hex-hunting, `me75-toolkit` disassembles C167 calibration pointer references directly from the binary to automatically align full DAMOS-derived TunerPro `.xdf` definitions across different ECU part numbers and software builds.

---

## Key Features

* **C167 Disassembly-Driven XDF Auto-Alignment (`src/c167_aligner.py`)**
  * Extracts C167 calibration memory references (`DPP0=0x204`, `DPP1=0x205`, `EXTP #0x204..0x20B`, `EXTS #0x81..0x82`, and `(R12, R13)` map-lookup register pairs) and aligns a 4,359-item master DAMOS XDF (`06A906032HN.xdf`) onto arbitrary ME7.5 1.8T software builds via Viterbi dynamic programming.
* **Full Physical & Unmapped Raw-Byte Diff Engine (`src/xdf_parser.py`, `src/diff_analyzer.py`, `src/generate_reports.py`)**
  * Decodes scalars, 1D curves, and 2D maps into physical engineering units, diffs all 4,359 defined calibration items against OEM stock, and audits every unmapped raw-byte diff cluster (e.g., VCDS soft-coding tables, SAE P-code lookup tables, embedded axis headers). Exports CSV, JSON, and self-contained interactive HTML heatmap dashboards.
* **Aftermarket Tune & High-Flash Multi-Map Inspection (`src/analyze_es.py`, `src/analyze_lp.py`)**
  * Produces vs-stock engineering breakdowns for Stage 1 calibrations (`06A906032ES` NEUSPEED / Ishikawa Engineering) as well as custom high-flash (`0xFE000..0xFFFFF`) C167 hook code and SPS multi-map boost/timing/fuel surfaces (`06A906032LP` Revo Technik Stage 3).
* **Deterministic Clean ROM Builder (`src/build_en_roms.py`)**
  * Reconstructs pure factory OEM stock ROMs (e.g., Japanese-spec 5MT `06A906032EN`) via 3-way context-window byte auditing, and ports verified calibration maps across ECU variants (e.g., 5AT `ES` -> 5MT `EN`) with strict `assert` checks on C167 `IROM` identity and byte-for-byte X/Y axis equivalence.

---

## Repository Structure

```text
me75-toolkit/
├── README.md                  # English documentation (default)
├── README.ja.md               # Japanese documentation
├── requirements.txt           # Optional NumPy accelerator (pure-Python fallback included)
├── AGENTS.md                  # Root guide for AI coding agents
├── .agents/                   # Cross-agent safety rules, skills, and ME7.5 architecture references
│   ├── rules/
│   │   └── me75-safety-and-conventions.md
│   └── skills/
│       ├── me75-xdf-alignment-and-diff/
│       └── me75-rom-builder-and-porting/
├── .claude/skills             # Symlink -> ../.agents/skills for native Claude Code discovery
├── data/                      # Master/reference .xdf files & local .bin dumps (*.bin gitignored)
│   ├── 06A906032HN.xdf
│   └── 06A906032LP_0261207955_367518_publish.xdf
├── src/                       # Modular CLI & library scripts
│   ├── xdf_parser.py          # TunerPro v1.50 XML parser, deduplicator & physical decoder
│   ├── c167_aligner.py        # C167 calibration pointer extractor & Viterbi DP XDF aligner
│   ├── inspect_rom.py         # CLI for Step-1 ROM fingerprinting, IROM check, same-SW & 0xFE000 scan
│   ├── align_xdf.py           # CLI to align XDFs onto any ME7.5 1.8T .bin + auto landmark check
│   ├── verify_landmarks.py    # CLI enforcing quantitative bounds & axis monotonicity on 25 landmarks
│   ├── audit_roms.py          # CLI for 16B-context 3-way cluster audit & 4,359-item post-build check
│   ├── diff_analyzer.py       # Same-SW & cross-SW (--mod-xdf) 4,359-item + raw-byte diff engine
│   ├── generate_reports.py    # CSV & interactive HTML heatmap dashboard generator CLI
│   ├── analyze_es.py          # 06A906032ES (Stage 1) vs-stock HTML dashboard CLI
│   ├── analyze_lp.py          # 06A906032LP (Revo Stage 3 SPS Multi-Map) decoder & dashboard CLI
│   └── build_en_roms.py       # Deterministic 06A906032EN OEM stock & ES Stage 1 ROM builder CLI
├── xdf/                       # Generated aligned TunerPro .xdf files (4,359 items each)
│   ├── 06A906032HJ_EN_aligned.xdf
│   ├── 06A906032ES_aligned.xdf
│   └── 06A906032LP_aligned.xdf
├── reports/                   # Technical analysis reports (.md), CSV/JSON & HTML heatmap viewers
│   ├── analysis_report.md     # Root-cause audit of buggy remapped 06A906032EN vs 06A906032HJ stock
│   ├── diff_dashboard.html    # Interactive heatmap viewer (rom1.bin vs 362287.bin)
│   ├── es_analysis.md         # 06A906032ES Stage 1 vs-stock calibration breakdown
│   ├── es_dashboard.html      # Interactive heatmap viewer (ES.bin vs stock)
│   ├── lp_revo_analysis.md    # 06A906032LP Revo Stage 3 & 0xFE000 multi-map breakdown
│   ├── lp_revo_dashboard.html # Interactive heatmap viewer (LP.bin vs stock)
│   └── en_es_build_report.md  # Build manifest & verification report for 06A906032EN ROMs
└── output/                    # Built 1MB ROM output directory (*.bin gitignored)
```

> **Note on `.bin` files**: To respect OEM firmware copyright and commercial tuner IP, all raw ECU dumps and generated binaries (`*.bin`) are excluded via `.gitignore`. Place your local `.bin` dumps inside `data/` before running the scripts.

---

## Quick Start

Requires **Python 3.9+**. All scripts run out-of-the-box with the Python standard library; installing `numpy` (`pip install -r requirements.txt`) is recommended for faster Viterbi DP alignment.

```bash
# Optional: install NumPy for faster Viterbi XDF alignment
pip install -r requirements.txt

# 1. Inspect a new 1MB .bin (EPK, VAG/Bosch IDs, 32KB IROM compatibility, Offset-0 check, 0xFE000 scan)
python3 src/inspect_rom.py data/LP.bin

# 2. Align an XDF onto any target ME7.5 1.8T .bin and verify 25 physical landmarks
python3 src/align_xdf.py data/ES.bin xdf/06A906032ES_aligned.xdf
python3 src/verify_landmarks.py data/ES.bin xdf/06A906032ES_aligned.xdf

# 2. Run full physical + raw-byte diff & generate HTML dashboard (same-SW or cross-SW via --mod-xdf)
python3 src/generate_reports.py

# 3. Regenerate vs-stock HTML dashboards for 06A906032ES (Stage 1) & 06A906032LP (Revo Stage 3)
python3 src/analyze_es.py
python3 src/analyze_lp.py

# 4. Build factory-restored 06A906032EN (5MT) & 06A906032EN + ES Stage 1 1MB ROMs (with 4,359-item audit)
python3 src/build_en_roms.py
python3 src/audit_roms.py post-build \
  --built output/06A906032EN_ES_stage1.bin \
  --base output/06A906032EN_stock.bin \
  --xdf xdf/06A906032HJ_EN_aligned.xdf \
  --donor-rom data/ES.bin --donor-xdf xdf/06A906032ES_aligned.xdf \
  --allow-items KFKHFM,KFZWOP,KFMIZUFIL,KFZW,NMAX,NMAXDV,KFLDIMX,KFLDRL,LDRXN,LDRXNZK,VMAXNB

# Regression tests (~45 s; skipped automatically when the local data/*.bin dumps are absent)
python3 -m unittest discover -s tests -v
```

---

## Flashing & Hardware Safety Notes

1. **Flash Checksums (`ME7Sum.exe`)**
   * Built ROMs explicitly keep normal Bosch ROM checksum verification active (`CW_NOROMCHKRESET = 0`). Always run **`ME7Sum.exe`** (and verify with `ME7Check.exe`) on generated `.bin` files prior to flashing onto `29F800BB`.
2. **C167 Internal Mask-ROM (`IROM`) & `95040` EEPROM**
   * When cross-flashing across ME7.5 hardware part numbers in Boot Mode, always verify that the first 32KB (`0x00000..0x07FFF` C167 `IROM`) matches 100% (`build_en_roms.py` enforces this via `assert`).
   * Immobilizer pairing and VCDS Soft Coding (e.g., `04500` for Japan 5MT vs `04530` for Japan 5AT) reside in the onboard `95040` serial EEPROM.

---

## AI Coding Agent Integration (`.agents/`)

This repository ships with structured rules, runbook skills, and Bosch ME7.5 technical references under `AGENTS.md` and `.agents/` (compatible with Antigravity, Claude Code, Codex, Cursor, and other Agent-Skills-aware coding assistants) so any agent can reliably align new ME7.5 dumps, diagnose calibration bugs (such as `LDDIMNN` PID clamp inversion or `KFMIRL`/`KFMIOP` torque-monitor `P1335` trips), and build verified ROMs.
