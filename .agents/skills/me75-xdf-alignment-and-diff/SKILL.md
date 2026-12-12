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

## Step 1: バイナリの基本素性・ハードウェア互換性チェック (`src/inspect_rom.py`)

まず **`src/inspect_rom.py`** を実行し、1MBサイズ、SHA-256、ECU ID文字列、`IROM` 互換性、同一SW (`Offset 0`) 判定、`0xFE000..` カスタム領域の有無を一括検査する：

```bash
python3 src/inspect_rom.py data/<NEW>.bin
```

1. **サイズとCPUマスクROM (`IROM`) の検証**：
   * ファイルサイズが `1,048,576` bytes (1MB) であり、先頭 32KB (`0x00000..0x07FFF`) が基準純正 `362287.bin` と `0 diff bytes`（CPUレベル互換）であるか確認する。
2. **ECU ID・EPK・ソフト番号の抽出**：
   * EPK 文字列、VAG 品番 (`06A906032xx`)、Bosch HW (`026120xxxx`) ＆ SW (`1037xxxxxx`) を確認する。
3. **全1MB領域別の大局比較（同一SW vs 異SW / カスタムコード検出）**：
   * コード領域 (`0x08000..0x0FFFF`, `0x30000..0xFDFFF`) が `100.000% IDENTICAL` なら **`Offset 0`（`06A906032HJ_EN_aligned.xdf` をそのまま使用可）**、数バイトだけ異なる場合は KWP2000 OBD読出プロテクト (`0x0881D` 等) やフック命令、大きく異なる場合は異SWビルドと判定できる。
   * **上位フラッシュ空き領域 (`0xFE000..0xFFFDF`)** に非 `0xFF` データがある場合は、Revo Technik 等のカスタムコード・SPSマルチマップが存在するため逆アセンブル調査対象に含める。

---

## Step 2: C167 ポインタ抽出と XDF 自動アライメント ＆ 25ランドマーク定量検証

対象 `.bin` に対応する `.xdf` を生成する際は、手書きスクリプトではなく必ず **`src/align_xdf.py`** と **`src/verify_landmarks.py`** を実行する。

1. **同一SWファミリーの確認**：
   * `HJ` (`362287`) と `EN` (`363089`) のように C167 実行コードが 100% 同一であれば、マップアドレスはすべて **`Offset 0` で完全一致** する（`reports/06A906032HJ_EN_aligned.xdf` をそのまま使用し、`verify_landmarks.py` で確認するだけでよい）。
2. **異SWビルドのアライメント CLI 実行（必須手順）**：
   ```bash
   python3 src/align_xdf.py data/<NEW>.bin reports/06A906032XX_aligned.xdf
   python3 src/verify_landmarks.py data/<NEW>.bin reports/06A906032XX_aligned.xdf
   ```
   * `align_xdf.py` はデフォルト (`--base-xdf auto`, `--max-shift 2400`) で 180hp AUQ 系テンプレート (`data/06A906032HN.xdf`) と 150hp AUM 系テンプレート (`reports/06A906032HJ_EN_aligned.xdf`) の両方を評価し、ランドマーク通過数と Viterbi スコアが最も高い方を自動選択する（`-1,992 B` 等の大きなシフトにも対応）。
   * 内部で双子マップ `LDRXNZK`、再配置 `DHFM` (`KFMLDMN`/`KFMLDMX`)、遠距離 `R12:R13/R14:R15` 共有軸マップ (`KFLDIMX`)、埋め込み混合ヘッダ (`LAMFA`)、ギア配列先頭ペダルマップ (`KFPED`) を固定アドレスなしの汎用構造ルールで自動解決する。
   * **`verify_landmarks.py` の強制チェック**：`KRKTE` (`0.025..0.160 ms/%`), `TVUB` (電圧に対し単調減少), `MLHFM` (512点単調増加), `LDRXN` (`60..260%` ＆ RPM軸単調増加), `LDDIMNN` (`0..105%`), `KFLDIMX`, `KFLDRL`, `KFPED`, `KFMIRL`, `KFMIOP`, `KFZW`, `KFZWOP`, `LAMFA`, `KFLBTS`, `NMAX`, `VMAXNB` 等 **全25項目の具体的数値レンジとX/Y軸の単調増加** を自動判定し、1項目でも範囲外なら終了コード `1` で失敗する。失敗したまま解析を進めてはならない。

---

## Step 3: 対純正の網羅的差分抽出（同一SW / 異SW モードの使い分け）

1. **同一SW（Offset 0）同士の比較（例：`HJ` 純正 vs `EN` 改変ROM）**：
   ```bash
   python3 src/generate_reports.py \
     --stock data/Skoda_Octavia_1.8T_06A906032HJ_0261207436_362287.bin \
     --mod data/<TARGET_SAME_SW>.bin \
     --xdf reports/06A906032HJ_EN_aligned.xdf --prealigned \
     --out-dir reports --html-name <target>_diff.html --csv-name <target>_changed.csv --json-name <target>_diff.json
   ```
   * `--aligned-xdf-out` を指定しない限り、既存の基準 XDF (`06A906032HJ_EN_aligned.xdf`) が上書きされることはない。
   * XDF 定義済み項目に加え、`0x10000..0x2FFFF` 内の未定義バイト差分クラスタ（`unmapped_clusters`）もすべて出力される。
2. **異SW（オフセットが異なる別品番）同士の対純正物理値比較（例：`HJ` 純正 vs `ES.bin` / `LP.bin` / 新規ROM）**：
   * 異なるSW同士ではアドレスが異なるため、**必ず `--prealigned` な純正側 XDF と、Step 2 で生成した `--mod-xdf` をペアで渡すこと**：
   ```bash
   python3 src/generate_reports.py \
     --stock data/Skoda_Octavia_1.8T_06A906032HJ_0261207436_362287.bin \
     --xdf reports/06A906032HJ_EN_aligned.xdf --prealigned \
     --mod data/<NEW>.bin \
     --mod-xdf reports/06A906032XX_aligned.xdf \
     --out-dir reports --html-name <new>_dashboard.html --csv-name <new>_changed.csv --json-name <new>_summary.json
   ```
   * 市場・トランスミッション仕様差（日本OBD `CWOBD=5`, `DCLA` `0x13/0x14`, `TSF=0xFF`, `DKATLRS`, 5AT/5MT差）と実質的なチューニング変更箇所を明確に分離してレポート化する。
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
