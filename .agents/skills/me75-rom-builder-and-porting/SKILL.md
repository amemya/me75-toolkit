---
name: me75-rom-builder-and-porting
description: >-
  Reconstructs clean factory-stock Bosch ME7.5 ROMs from modified dumps via 3-way
  context-matched byte auditing, and safely ports tuned Stage-1+ calibration maps across
  different ME7.5 ECU part numbers (e.g. 5AT ES to 5MT EN) with strict X/Y axis byte-identity
  assertions and full 4,359-item XDF verification. Use this skill whenever building,
  restoring, patching, or porting ME7.5 .bin ROM files for flashing.
---

# Bosch ME7.5 純正復元 ＆ 異品番間マップ移植ROMビルドスキル

改変済みダンプからのクリーンな純正ROM復元、および異品番チューンドECU（5AT仕様など）から対象車両用ベース（5MT日本仕様など）への安全なマップ移植を行う手順です。作業前に必ず [ecu-inventory-and-japan-oem.md](./references/ecu-inventory-and-japan-oem.md) を確認してください。

---

## Step 1: 書き込み先基板とベースROMのハードウェア互換性確認

1. 書き込み予定の物理ECU基板から吸い出した `.bin` と、構築ベースにする `.bin` の **先頭 32KB (`0x00000..0x07FFF`, C167 `IROM`) が 100% バイト一致すること** を Python の `assert` で検証する。
2. 対象車両のトランスミッション・仕向地仕様に合ったベースソフトウェアを選ぶ：
   * 現車（日本仕様 Golf 4 1.8T AUM 5MT）には **`06A906032EN`**（`VARDEF = 04500`、`0x28002..0x28031` に 5MT コーディング `04500` を持つ）をベースにする。
   * `06A906032ES` は 5AT 専用（`VARDEF = 04530`、ATコーディングのみ許可）、`06A906032HJ` は欧州 EU4 仕様（`CWOBD = 6`、コーディング `11500` 系のみ許可）である点に注意する。

---

## Step 2: 改変ROMからの純粋な純正復元（多段3者照合パイプライン）

手元に「改変済みの現車品番ROM（例：`rom1.bin` [`EN`]）」と「同一SWコードの欧州純正ROM（例：`362287.bin` [`HJ`]）」および「別品番の同市場ROM（例：`ES.bin` 日本仕様）」がある場合、`src/audit_roms.py three-way` で多段照合を実行する。

> **重要な前提1（`ES.bin` は Stage 1 チューン済み）**：`ES.bin` は純正ではなく 11項目（`LDRXN, LDRXNZK, KFLDIMX, KFLDRL, KFZW, KFZWOP, KFKHFM, KFMIZUFIL, NMAX, NMAXDV, VMAXNB`）がチューンされている。したがって **日本仕様純正の根拠として `ES == EN` を使ってよいのは `ES` の未改変領域のみ** である。必ず `--sibling-tuned-items es-stage1`（別ROMならそのチューン項目リスト）を渡して `ES` チューン領域を OEM 根拠から除外すること。
>
> **重要な前提2（循環参照の禁止）**：`output/06A906032EN_stock.bin` はこの3者照合から作られた生成物であるため、`rom1.bin` 復元時の比較基準 (`--ref-stock` や `--sibling-oem`) に使ってはならない（用途は Step 4 の Stage 1 移植後監査のベースのみ）。

1. **多段3者照合 CLI の実行**：
   ```bash
   python3 src/audit_roms.py three-way \
     --ref-stock data/Skoda_Octavia_1.8T_06A906032HJ_0261207436_362287.bin \
     --target-mod data/rom1.bin \
     --sibling-oem data/ES.bin \
     --target-xdf xdf/06A906032HJ_EN_aligned.xdf \
     --sibling-xdf xdf/06A906032ES_aligned.xdf \
     --sibling-tuned-items es-stage1 \
     --known-oem-profile japan-en \
     --json-out reports/three_way_audit.json
   ```
   * 新規車種・別品番で既知プロファイルを使わずに未知箇所を洗い出す場合は `--known-oem-profile none`（デフォルト）で実行する。
   * **絶対禁止事項**：`es.find(en[s:e+1])` のように周辺文脈なしで差分データ単体を検索してはならない（`0xFF` 塗りつぶしハック `KFMIZUFIL` 64B や `KFVPDKLD` 120B がROM空き領域の `0xFF` パディングに誤ヒットする）。

2. **`NO_CTX_MATCH` / `INSPECT_3WAY` を含む4段階の判定ルール（`audit_roms.py` が自動実行）**：
   前後16バイトの生バイト文脈照合だけでは、隣接バイトも改変されている場合やSW構造差がある場合に `NO_CTX_MATCH` や `INSPECT_3WAY` になる。これらは以下の順序で処理する：
   1. **Stage 1 — チェックサム領域の除外 (`CHECKSUM_IGNORE`)**：
      `0x1FBFE..0x1FFFD`（64×16B マルチポイントチェックサム記述子テーブル：`0x1FC46..0x1FE4C` 等の7バイト差はすべてここ）、`0x8FC3C..0x8FC43`、`0x90B4E..0x90B5E`、`0xFFFE0..0xFFFFF` に該当する場合は判定対象外とし、最終工程の `ME7Sum.exe` に委ねる。
   2. **Stage 2 — 兄弟ROMチューン領域の分離 (`SIBLING_TUNED_REVERT`)**：
      `--sibling-tuned-items` に重なるクラスタは、`sibling == target` でも日本純正の根拠には使えない。純正ベースを作る際は原則 `--ref-stock` 側に戻す（日本純正車速制限 `VMAXNB = 210 km/h` のように [ecu-inventory-and-japan-oem.md](./references/ecu-inventory-and-japan-oem.md) §4 で確定している項目のみ target 保持）。
   3. **Stage 3 — 16B文脈一致 → XDF項目単位の物理値比較 → 既知OEM一覧照合**：
      * 生バイト16B文脈で `sibling == ref_stock` なら `REVERT_TO_REF_STOCK`、`sibling == target_mod` なら `KEEP_TARGET_OEM`。
      * 周辺も改変されて `NO_CTX_MATCH` になった領域（例：`EDLDRP/LKVDKNMN`, `CNOKT/KFDZK`, `KFMLDMX`, `LAMFA`, ブーストPID群）は、`--target-xdf` と `--sibling-xdf` で **XDF項目単位の物理値** を読み比べ、`sibling`（未チューン項目）と `ref_stock` が一致すれば `REVERT_TO_REF_STOCK` と判定する。
      * [ecu-inventory-and-japan-oem.md](./references/ecu-inventory-and-japan-oem.md) §4 の日本OEM領域に該当する場合は `KEEP_TARGET_OEM`（ただし `DCLA` 内で `0x00` 潰しされている `CLAKAT` `0x107D8` のような単発ハックは `0x13` へ復元）。
   4. **Stage 4 — 未解決クラスタのユーザー確認 (`UNRESOLVED_ASK_USER`)**：
      上記 1〜3 のいずれでも決まらないクラスタは `=== UNRESOLVED CLUSTERS REQUIRING USER CONFIRMATION ===` に出力される。**エージェントは勝手に推測で決めず、該当アドレス・XDF項目名・3者の値をユーザーに提示して方針を確認すること。**

---

## Step 3: チューンドマップの 1:1 移植と強制アサーション

1. **復元領域リストの構成**：
   * 新規車両用のビルダースクリプトを組む際は、`audit_roms.py three-way --json-out ...` が出力する JSON 内の `"revert_regions"`（`REVERT_TO_REF_STOCK` / `SIBLING_TUNED_REVERT` と判定された全アドレス範囲リスト）をベースに使い、手作業でのアドレス転記ミスを防ぐこと（完成例：`src/build_en_roms.py`）。

2. **軸データ完全一致の `assert` 強制**：
   * 移植するすべての1D/2Dマップについて、参照される **X軸バイト列・Y軸バイト列・先頭埋め込みヘッダ軸バイト列** が移植元と移植先で **1バイトの差もなく完全一致 (`==`)** することをスクリプト内で `assert` する。
   * 万一軸が異なるマップを移植する場合は、その軸が他の未変更マップと共有されていないかを `XDF` 全体で検索し、共有軸なら新軸に合わせてデータを再補間（リサンプリング）するか、共有マップ群への影響を検証すること。
3. **協調マップのセット移植確認**：
   * `LDRXN` と `LDRXNZK`
   * `KFLDIMX` と `KFLDRL`（かつ `LDDIMNN = 100.0%` が純正維持されていること！）
   * `KFZW` と `KFZWOP`
   * `NMAX` / `NMAXDV` / `VMAXNB`

---

## Step 4: 全4,359項目での独立事後検証とユーザー引き渡し案内

ビルド完了後、必ず **`src/audit_roms.py post-build`** および **`src/verify_landmarks.py`** を実行して生成済みバイナリを独立検証する（`src/build_en_roms.py` 内でも `verify_post_build()` が自動実行される）：

```bash
# 1. 純正復元ROM vs 欧州純正HJ の全4,359項目＋生バイト監査
#    ※ --policy japan-oem-stock 単体では主要7不変条件を検証し、--target-oem-ref data/rom1.bin も併記すると
#      inventory §4 の日本OEM全22領域のバイト完全保持（CLAKAT=0x13補正込み）まで厳密検証する。
python3 src/audit_roms.py post-build \
  --built output/06A906032EN_stock.bin \
  --base data/Skoda_Octavia_1.8T_06A906032HJ_0261207436_362287.bin \
  --xdf xdf/06A906032HJ_EN_aligned.xdf \
  --policy japan-oem-stock \
  --target-oem-ref data/rom1.bin

# 2. Stage 1 移植ROM vs 純正復元ROM の全4,359項目＋生バイト監査（許可リスト外の変更があれば exit 1 で失敗）
python3 src/audit_roms.py post-build \
  --built output/06A906032EN_ES_stage1.bin \
  --base output/06A906032EN_stock.bin \
  --xdf xdf/06A906032HJ_EN_aligned.xdf \
  --donor-rom data/ES.bin \
  --donor-xdf xdf/06A906032ES_aligned.xdf \
  --allow-items KFKHFM,KFZWOP,KFMIZUFIL,KFZW,NMAX,NMAXDV,KFLDIMX,KFLDRL,LDRXN,LDRXNZK,VMAXNB

# 3. ビルド済みROMの25ランドマーク物理値＆軸単調増加チェック
python3 src/verify_landmarks.py output/06A906032EN_ES_stage1.bin xdf/06A906032HJ_EN_aligned.xdf
```
3. **実機書き込みチェックリストの提示（必須）**：
   * **`ME7Sum.exe` の実行**：書き込み前にユーザー側で `ME7Sum.exe` を通してチェックサムを確定させること。
   * **`95040` EEPROM と VCDS ソフトコーディング**：別品番基板（例：`ES` 5AT基板）に焼く場合、Immo-Off 処置とあわせて VCDS `01 - Engine` → `Coding - 07` を車両仕様（日本5MTなら `04530 → 04500`）へ変更すること。
   * **スロットル基本調整 (TBA)**：初回始動前に VCDS `Basic Settings - 04` → `Group 060` で `ADP. O.K.` を確認すること。
   * **実走ログ確認項目**：ハイオク（RON100）給油の確認と、VCDS `Group 115`（目標 vs 実過給圧）、`Group 118`（N75デューティ）、`Group 020`（ノック遅角）のログ確認基準。
