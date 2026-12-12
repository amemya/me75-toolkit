---
name: me75-xdf-alignment-and-diff
description: >-
  Aligns Bosch ME7.5 1.8T DAMOS/XDF definitions (06A906032HN.xdf) onto any ME7.5 1MB binary
  via C167 machine-code pointer extraction and Viterbi DP, performs physical-value and
  unmapped raw-byte diffing against OEM stock, decodes custom high-flash multi-map regions,
  and diagnoses ECU tuning bugs. Use this skill whenever analyzing a new ME7.5 .bin dump,
  creating an aligned .xdf, generating vs-stock tuning summaries/dashboards, or investigating
  drivability/fault-code issues.
---

# Bosch ME7.5 XDF アライメント・対純正差分解析スキル

新しい Bosch ME7.5 (1.8T 20V, 1MB `29F800BB`) の `.bin` ダンプを解析し、専用 `.xdf` と対純正レポート（`.md` / `.html` / `.csv`）を生成する標準手順です。作業前に必ず詳細リファレンス [me75-architecture-and-pitfalls.md](./references/me75-architecture-and-pitfalls.md) も参照してください。

---

## Step 1: バイナリの基本素性・ハードウェア互換性チェック

1. **サイズとCPUマスクROM (`IROM`) の検証**：
   * ファイルサイズが `1,048,576` bytes (1MB) であることを確認する。
   * 先頭 32KB (`0x00000..0x07FFF`) を基準純正 `data/Skoda_Octavia_1.8T_06A906032HJ_0261207436_362287.bin` と比較し、C167 内部マスクROMが一致するか確認する。
2. **ECU ID・EPK・ソフト番号の抽出**：
   * `0x10000..0x10040` 付近の EPK 文字列（例：`40/1/ME7.5/5/4013.00//24b/...`）
   * VAG 品番文字列 `06A906032xx` / サフィックス2文字（`0x111E0..0x11260` 付近または ASCII 検索）
   * Bosch HW番号 `026120xxxx` ＆ SW番号 `1037xxxxxx`（`0x183B0..0x18400` 付近）
   * デフォルトコーディング `VARDEF`（例：`04500`=日本5MT、`04530`=日本5AT、`11500`=EU4 5MT）と OBD 種別 `CWOBD`（`5`=日本、`6`=EU4）
3. **全1MB領域別の大局比較**：
   * 基準純正 `362287.bin`（または同一SWの純正）に対し、コード領域 (`0x08000..0x0FFFF`, `0x30000..0xFDFFF`) が完全一致（`Offset 0`）か、別SWビルドでオフセットがズレているかを判定する。
   * **上位フラッシュ空き領域 (`0xFE000..0xFFFFF`)** が `0xFF` 以外で埋まっていないか必ず確認する（Revo Technik 等のカスタムコード・SPSマルチマップ・OBD読出プロテクトの検出）。

---

## Step 2: C167 ポインタ抽出と XDF 自動アライメント

対象 `.bin` の SW バージョンが `06A906032HN.xdf` と異なる場合、`src/c167_aligner.py` を使ってアライメント済み `.xdf` を `reports/06A906032XX_aligned.xdf` に出力する。

1. **同一SWファミリーの確認**：
   * `HJ` (`362287`) と `EN` (`363089`) のように C167 実行コードが 100% 同一であれば、マップアドレスはすべて **`Offset 0` で完全一致** する（`reports/06A906032HJ_EN_aligned.xdf` を共用可能）。
2. **異SWビルドのアライメント実行と必須ポストチェック**：
   * `c167_aligner.py` は C167 命令列から `DPP0=0x204`, `DPP1=0x205`, `EXTP #0x204..0x20B`, `EXTS #0x81..0x82`, および `(R12, R13)` ペア参照を抽出し、Viterbi DP で `06A906032HN.xdf`（重複排除後 4,359 項目）をアライメントする。
   * **必ず以下の既知エッジケースを手動またはポストフィックスで検算すること**（実装例は `src/analyze_es.py` / `src/c167_aligner.py` 参照）：
     * **双子1Dマップ `LDRXN` / `LDRXNZK`**：直前の `KFTARXB` が削除されたSW（`HJ`/`EN`/`ES` 等）では、`[u16 count=16] + [16×u16 RPM軸] + [16×u16 データ]`（計 `0x42` bytes）が2連続で並ぶ。RPM軸が `[1000..6520 rpm]` になるかで開始位置を確定させる。
     * **先頭埋め込み軸テーブル `KFKHFM` (14×14 u8) / `LAMFA` (15×6 u8)**：`[rows, cols]` または `[cols, rows]` ヘッダ＋軸データの直後にマップ本体が続く構造を確認する。
     * **再配置されやすいマップ `KFPBRK` / `KFMLDMX`**：前後のコンテキストと物理値レンジ（`KFPBRK` ≒ `1.016`、`KFMLDMX` ≒ `50..710.8 kg/h`）で検証する。
     * **13大ランドマーク検算**：`LDRXN`, `LDRXNZK`, `KFLDIMX`, `KFLDRL`, `LDDIMNN`, `KFDLULS`, `KFMIRL`, `KFMIOP`, `KFMIZUFIL`, `KFZW`, `KFZWOP`, `LAMFA`, `KFLBTS`, `MLHFM` (512×u16), `KRKTE`, `TVUB`, `NMAX`, `VMAXNB` の物理値が妥当な純正レンジに収まることを確認する。

---

## Step 3: 対純正の網羅的差分抽出（XDF定義済み ＋ 未定義領域）

1. **物理値差分の抽出 (`src/diff_analyzer.py`)**：
   * 全 XDF 項目の物理値差分を抽出し、**市場・トランスミッション仕様差（日本OBD `CWOBD=5`, `DCLA` `0x13/0x14`, `TSF=0xFF`, `DKATLRS`, 5AT/5MT差）** と **実質的なチューニング変更箇所** を明確に分離する。
   * 微小な丸め差ではなく、実際にどの回転数・負荷領域が何%／何度変更されているかを定量化する。
2. **XDF未定義領域（Unmapped Raw Clusters）の監査**：
   * `0x10000..0x2FFFF` 内で XDF 項目がカバーしていないバイト差分クラスタをすべて列挙し、軸データの書き換えやカスタムテーブルを見落とさないようにする。
3. **ハードウェア前提の特定**：
   * `MLHFM` / `MLOFS`（エアフロ径変更の有無）
   * `KRKTE` / `TVUB` / `FKKVS`（大容量インジェクター変更の有無：`KRKTE ≈ 0.103..0.105` なら純正317cc、`≈ 0.058..0.063` なら550cc級）
   * `DSLGRAD` / `DSLOFS`（MAPセンサー変更の有無：純正2.5 barか3.0 barか）

---

## Step 4: 出力成果物（レポート＆ダッシュボード）の作成方針

* **比較対象の原則**：チューンドROMのレポート（`reports/*_analysis.md`, `reports/*_dashboard.html`）では、他の不具合ROMとの比較ではなく **「純正データに対してどう変更されているか」** に100%フォーカスする。
* **推定スペックの算出**：
  * ME7.5 1.8T の概算式：目標絶対圧 $\approx (\text{rlmx} + 30) / 100\text{ bar}$（インタークーラー圧損・VE考慮で `LDRXN = 156%` ≒ ゲージ圧 `0.90〜0.95 bar` ≒ 約 `190〜195 PS`；純正K03s＋純正317ccインジェクターの実用限界は約 `205〜215 PS`）。
* **不具合調査時のチェックポイント**：過給暴走・段差・フォルト（`17743 / P1335` 等）の調査時は、[me75-architecture-and-pitfalls.md](./references/me75-architecture-and-pitfalls.md) の既知バグカタログと照合すること。
