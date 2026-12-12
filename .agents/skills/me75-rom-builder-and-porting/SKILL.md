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

## Step 2: 改変ROMからの純粋な純正復元（3者間コンテキスト窓照合）

手元に「改変済みの現車品番ROM（例：`rom1.bin` [`EN`]）」と「同一SWコードの欧州純正ROM（例：`362287.bin` [`HJ`]）」および「別品番の同市場ROM（例：`ES.bin` 日本仕様）」がある場合、以下の手順で **1バイトの曖昧さもなく** 純正復元を行う：

1. **3者間コンテキスト照合 CLI の実行（手書き実装ではなく必ず以下のコマンドを使用）**：
   ```bash
   python3 src/audit_roms.py three-way \
     --ref-stock data/Skoda_Octavia_1.8T_06A906032HJ_0261207436_362287.bin \
     --target-mod data/rom1.bin \
     --sibling-oem data/ES.bin \
     --context-bytes 16
   ```
2. **前後16バイトの周辺コンテキスト窓による判定仕様**：
   * `audit_roms.py` は各差分クラスタ `[s..e]` について、基準純正の左16B `ref[s-16:s]` と右16B `ref[e+1:e+17]`（隣接差分干渉時のみ最小8B両側必須）をアンカーとして `sibling-oem` 内の対応位置を一意特定する。
   * **絶対禁止事項**：`es.find(en[s:e+1])` のように差分データ単体で検索してはならない（`0xFF` 塗りつぶしハック `KFMIZUFIL` 64B や `KFVPDKLD` 120B がROM空き領域の `0xFF` パディングに誤ヒットするため、`audit_roms.py` では文脈なし一致を完全に拒否している）。
3. **仕分け基準**：
   * **`ES == HJ`（かつ `EN` のみ異なる）** → 100% 後付けリマップによる改変。`HJ` の純正バイト列へ復元（Revert）する。
   * **`ES == EN`（周辺コンテキスト込みで一致）** → 100% 日本仕様純正（Factory OEM）の正規設定（`CWOBD=5`, `TSF=0xFF`, `DKATLRS`, `AHEAGW*=0xFFFF`, `FKSTT`, `FNSSM` 等）。`EN` の値を保持（Keep）する。
   * **ECU固有ID・コーディング領域** → `EN` の EPK (`0x10006..0x1002E`)、品番 `"EN"` (`0x1124B`)、Bosch HW/SW (`0x183C5..0x183D1`)、`VARDEF=4500` (`0x159A0`)、5MTコーディング許可表 (`0x28002..0x28031`)、日本純正 `VMAXNB=210.0 km/h` (`0x1FA3E`) を保持する。
   * **個別精査ポイント**：`DCLA` ブロック (`0x1078D..0x10824`) のように日本純正が規則的に `0x03 → 0x13` / `0x0D → 0x14` へ置換されている領域で、1バイトだけ `0x00` になっている項目（例：`CLAKAT` `0x107D8`）は後付けの触媒エラー殺しであるため、日本純正の `0x13`（`ES.bin` と同一）へ復元する。
   * **`CW_NOROMCHKRESET` (`0x11C67`)** は必ず純正の **`0`** に戻す。

---

## Step 3: チューンドマップの 1:1 移植と強制アサーション

復元したクリーンな `*_stock.bin` に対し、移植元ROM（例：`ES.bin`）からチューニング変更マップ・リミッターのみをパッチ適用するスクリプト（例：`src/build_en_roms.py`）を作成する。

1. **軸データ完全一致の `assert` 強制**：
   * 移植するすべての1D/2Dマップについて、参照される **X軸バイト列・Y軸バイト列・先頭埋め込みヘッダ軸バイト列** が移植元と移植先で **1バイトの差もなく完全一致 (`==`)** することをスクリプト内で `assert` する。
   * 万一軸が異なるマップを移植する場合は、その軸が他の未変更マップと共有されていないかを `XDF` 全体で検索し、共有軸なら新軸に合わせてデータを再補間（リサンプリング）するか、共有マップ群への影響を検証すること。
2. **協調マップのセット移植確認**：
   * `LDRXN` と `LDRXNZK`
   * `KFLDIMX` と `KFLDRL`（かつ `LDDIMNN = 100.0%` が純正維持されていること！）
   * `KFZW` と `KFZWOP`
   * `NMAX` / `NMAXDV` / `VMAXNB`

---

## Step 4: 全4,359項目での独立事後検証とユーザー引き渡し案内

ビルド完了後、必ず **`src/audit_roms.py post-build`** および **`src/verify_landmarks.py`** を実行して生成済みバイナリを独立検証する（`src/build_en_roms.py` 内でも `verify_post_build()` が自動実行される）：

```bash
# 1. 純正復元ROM vs 欧州純正HJ の全4,359項目差分一覧確認（エンジン制御系の意図しない差分が0件であること）
python3 src/audit_roms.py post-build \
  --built output/06A906032EN_stock.bin \
  --base data/Skoda_Octavia_1.8T_06A906032HJ_0261207436_362287.bin \
  --xdf reports/06A906032HJ_EN_aligned.xdf

# 2. Stage 1 移植ROM vs 純正復元ROM の全4,359項目＋生バイト監査（許可リスト外の変更があれば exit 1 で失敗）
python3 src/audit_roms.py post-build \
  --built output/06A906032EN_ES_stage1.bin \
  --base output/06A906032EN_stock.bin \
  --xdf reports/06A906032HJ_EN_aligned.xdf \
  --donor-rom data/ES.bin \
  --donor-xdf reports/06A906032ES_aligned.xdf \
  --allow-items KFKHFM,KFZWOP,KFMIZUFIL,KFZW,NMAX,NMAXDV,KFLDIMX,KFLDRL,LDRXN,LDRXNZK,VMAXNB

# 3. ビルド済みROMの25ランドマーク物理値＆軸単調増加チェック
python3 src/verify_landmarks.py output/06A906032EN_ES_stage1.bin reports/06A906032HJ_EN_aligned.xdf
```
3. **実機書き込みチェックリストの提示（必須）**：
   * **`ME7Sum.exe` の実行**：書き込み前にユーザー側で `ME7Sum.exe` を通してチェックサムを確定させること。
   * **`95040` EEPROM と VCDS ソフトコーディング**：別品番基板（例：`ES` 5AT基板）に焼く場合、Immo-Off 処置とあわせて VCDS `01 - Engine` → `Coding - 07` を車両仕様（日本5MTなら `04530 → 04500`）へ変更すること。
   * **スロットル基本調整 (TBA)**：初回始動前に VCDS `Basic Settings - 04` → `Group 060` で `ADP. O.K.` を確認すること。
   * **実走ログ確認項目**：ハイオク（RON100）給油の確認と、VCDS `Group 115`（目標 vs 実過給圧）、`Group 118`（N75デューティ）、`Group 020`（ノック遅角）のログ確認基準。
