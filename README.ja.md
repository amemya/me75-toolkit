# me75-toolkit

[English (README.md)](./README.md) | **日本語**

> **Bosch ME7.5 (VAG 1.8T) ROM analysis & calibration toolkit — C167 disassembly-driven XDF auto-alignment, physical map diffing, and deterministic ROM building.**

VW Golf 4 / Bora 1.8T (`AUM`) などに搭載される **Bosch ME7.5 (1MB `29F800BB` Flash / Infineon C167CR)** 向けの Python 解析・ROM構築ツールキットです（Python 標準ライブラリのみで動作可能、`requirements.txt` の `numpy` 導入で Viterbi アライメントを高速化）。

生バイナリの目視推測に頼らず、**C167 機械語のキャリブレーション参照抽出＋Viterbi 動的計画法による異品番間 `.xdf` 自動アライメント**、**全4,359定義項目＋未定義生バイト領域の物理値差分解析**、**上位フラッシュ (`0xFE000..`) カスタムマルチマップ解析**、および **軸一致アサーション付きの決定論的ROMビルド** を行います。

---

## 主な機能

* **C167 逆アセンブル駆動の XDF 自動アライメント (`src/c167_aligner.py`)**
  * `06A906032HN.xdf`（フル DAMOS 相当・重複排除後 4,359 項目）をマスター定義とし、対象 `.bin` の C167 命令列（`DPP0=0x204`, `DPP1=0x205`, `EXTP #0x204..0x20B`, `EXTS #0x81..0x82`, 補間ルーチン `R12/R13` ペア）を解析して異品番・異SWビルド専用の `.xdf` を自動生成します。
* **物理値 ＆ 未定義領域の網羅的差分解析 (`src/xdf_parser.py`, `src/diff_analyzer.py`, `src/generate_reports.py`)**
  * 全スカラー定数・1D/2Dマップを物理値へ変換して純正ROMと比較し、XDF未定義の差分クラスタ（ソフトコーディング許可テーブルやPコード表など）も漏れなく抽出。CSV / JSON / インタラクティブヒートマップ HTML を出力します。
* **社外チューンドROM・マルチマップ解析 (`src/analyze_es.py`, `src/analyze_lp.py`)**
  * Stage 1 ROM（`06A906032ES` NEUSPEED / イシカワエンジニアリング）の対純正変更マップ抽出や、Stage 3 ROM（`06A906032LP` Revo Technik）の `0xFE000..0xFFFFF` カスタムコード＆SPSマルチマップ構造のデコード・可視化に対応。
* **決定論的クリーンROMビルダー (`src/build_en_roms.py`)**
  * 3者間コンテキスト照合に基づく日本仕様 5MT (`06A906032EN`) の完全純正復元ROM生成、および X軸・Y軸のバイト完全一致アサーションを強制したうえでの Stage 1 マップ 1:1 移植ROM生成を行います。

---

## ディレクトリ構成

```text
me75-toolkit/
├── README.md                  # 英語ドキュメント（GitHub デフォルト表示）
├── README.ja.md               # 日本語ドキュメント（本ファイル）
├── requirements.txt           # Viterbi DP 高速化用オプション依存 (numpy / 未導入時は標準ライブラリで動作)
├── AGENTS.md                  # AIコーディングエージェント向けプロジェクト共通ガイド
├── .agents/                   # エージェント用安全規約 (rules/)・解析/ビルド手順 (skills/)・技術資料
│   ├── rules/
│   │   └── me75-safety-and-conventions.md
│   └── skills/
│       ├── me75-xdf-alignment-and-diff/
│       └── me75-rom-builder-and-porting/
├── .claude/skills             # Claude Code 自動認識用シンボリックリンク (-> ../.agents/skills)
├── data/                      # 入力 .xdf および解析対象 .bin（※ *.bin は .gitignore により追跡除外）
│   ├── 06A906032HN.xdf
│   └── 06A906032LP_0261207955_367518_publish.xdf
├── src/                       # 解析・アライメント・検証・ROMビルド用 CLI スクリプト群
│   ├── xdf_parser.py          # TunerPro v1.50 XDF パーサー＆物理値デコーダ
│   ├── c167_aligner.py        # C167 ポインタ抽出＆Viterbi DP XDF自動アライナー
│   ├── inspect_rom.py         # Step-1 素性検査（EPK・品番・IROM互換性・同一SW判定・0xFE000検出）CLI
│   ├── align_xdf.py           # 任意 ME7.5 1.8T .bin への XDF 自動アライメント＆ランドマーク検証 CLI
│   ├── verify_landmarks.py    # 主要25ランドマークの定量物理値レンジ＆軸単調増加検証 CLI
│   ├── audit_roms.py          # 16B文脈付き3者照合 (three-way) ＆ 全4,359項目事後監査 (post-build) CLI
│   ├── diff_analyzer.py       # 同一SW / 異SW (--mod-xdf) 対応の全項目＋未定義バイト領域差分解析エンジン
│   ├── generate_reports.py    # CSV / インタラクティブHTMLダッシュボード生成 CLI
│   ├── analyze_es.py          # 06A906032ES (Stage 1) 対純正ダッシュボード生成 CLI
│   ├── analyze_lp.py          # 06A906032LP (Revo Stage 3 SPS Multi-Map) 解析＆ダッシュボード生成 CLI
│   └── build_en_roms.py       # 06A906032EN 純正復元ROM ＆ ES Stage 1 移植ROMビルダー CLI
├── xdf/                       # 自動アライメント済み TunerPro .xdf 定義ファイル群（各 4,359 項目）
│   ├── 06A906032HJ_EN_aligned.xdf
│   ├── 06A906032ES_aligned.xdf
│   └── 06A906032LP_aligned.xdf
├── reports/                   # 解析・検証レポート (.md)、CSV/JSON、HTMLヒートマップビューア
│   ├── analysis_report.md     # 現車 rom1.bin (EN) の不具合原因解析レポート (vs 純正 HJ)
│   ├── diff_dashboard.html    # rom1.bin vs 純正 HJ インタラクティブ差分ビューア
│   ├── es_analysis.md         # ES.bin (Stage 1) 対純正解析レポート
│   ├── es_dashboard.html      # ES.bin vs 純正 インタラクティブ差分ビューア
│   ├── lp_revo_analysis.md    # LP.bin (Revo Stage 3) 対純正＆マルチマップ解析レポート
│   ├── lp_revo_dashboard.html # LP.bin vs 純正 インタラクティブ差分ビューア
│   └── en_es_build_report.md  # 06A906032EN 純正復元＆ES Stage 1 移植ROM ビルド検証レポート
└── output/                    # ビルド済み 1MB ROM 出力先（※ *.bin は .gitignore により追跡除外）
```

> **Note on `.bin` files**: 著作権および商用チューナー知財保護のため、すべての ECU ダンプ・ビルド済みバイナリ（`*.bin`）は `.gitignore` で Git 追跡外としています。ローカル実行時は `data/` 配下に対象 `.bin` を配置してください。

---

## 使い方（Quick Start）

Python 3.9+ 標準ライブラリのみで全スクリプトが動作します（`pip install -r requirements.txt` で `numpy` を入れると XDF アライメントが高速化されます）。

```bash
# オプション: Viterbi XDF アライメント高速化用に NumPy を導入
pip install -r requirements.txt

# 1. 新規 1MB .bin の素性検査（EPK・VAG/Bosch品番・32KB IROM互換・Offset 0判定・0xFE000カスタム領域検出）
python3 src/inspect_rom.py data/LP.bin

# 2. 新規/異品番 ME7.5 .bin への XDF 自動アライメントと主要25ランドマーク定量検証
python3 src/align_xdf.py data/ES.bin xdf/06A906032ES_aligned.xdf
python3 src/verify_landmarks.py data/ES.bin xdf/06A906032ES_aligned.xdf

# 2. rom1.bin (06A906032EN) vs 純正 362287.bin (06A906032HJ) の全差分解析・HTMLレポート生成
#    （異SW同士の場合は --prealigned と --mod-xdf を指定可能）
python3 src/generate_reports.py

# 3. 06A906032ES (Stage 1) / 06A906032LP (Revo Stage 3 Multi-Map) の対純正ダッシュボード再生成
python3 src/analyze_es.py
python3 src/analyze_lp.py

# 4. 日本仕様 5MT 06A906032EN 純正復元ROM & ES Stage 1 移植ROMのビルド＋全4,359項目事後監査
python3 src/build_en_roms.py
python3 src/audit_roms.py post-build \
  --built output/06A906032EN_ES_stage1.bin \
  --base output/06A906032EN_stock.bin \
  --xdf xdf/06A906032HJ_EN_aligned.xdf \
  --donor-rom data/ES.bin --donor-xdf xdf/06A906032ES_aligned.xdf \
  --allow-items KFKHFM,KFZWOP,KFMIZUFIL,KFZW,NMAX,NMAXDV,KFLDIMX,KFLDRL,LDRXN,LDRXNZK,VMAXNB

# 回帰テスト（約45秒。data/*.bin が無い環境では自動的に skip）
python3 -m unittest discover -s tests -v
```

---

## 実機書き込み時の重要事項

1. **チェックサム補正 (`ME7Sum.exe`)**：
   * `src/build_en_roms.py` で生成される `.bin` は正規の ROM チェックサム診断を有効（`CW_NOROMCHKRESET = 0`）に戻してあります。フラッシュ書き込み前に必ず **`ME7Sum.exe`** を通してチェックサムを更新してください。
2. **CPUマスクROM (`IROM`) と `95040` EEPROM**：
   * 異品番基板へ Boot 書き込みする際は、先頭 32KB (`0x00000..0x07FFF`) が一致していることを確認してください（`build_en_roms.py` 内で自動 `assert` 済み）。
   * イモビライザ認証およびソフトコーディング（日本仕様 5MT：`04500`）は基板上の `95040` EEPROM 側に保持されます。

---

## AI コーディングエージェント連携 (`.agents/`)

新規 ECU ダンプの解析や別マップの移植を AI エージェント（Antigravity / Claude Code / Codex / Cursor 等）に依頼する場合は、ルートの `AGENTS.md` および `.agents/` 配下のスキル・安全規約が自動的に文脈と手順を提供します。
