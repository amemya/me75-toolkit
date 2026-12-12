# Bosch ME7.5 (VW Golf 4 1.8T AUM) ECU Analyzer & ROM Builder — Agent Guide

このリポジトリは、VW Golf 4 / Bora 1.8T (`AUM`, 5MT, 日本仕様) などに搭載される **Bosch ME7.5 (1MB `29F800BB` Flash / Infineon C167CR)** のバイナリ (`.bin`) と DAMOS 由来 TunerPro 定義 (`.xdf`) を用い、**C167 機械語ポインタ解析に基づく自動アドレスアライメント・物理値差分解析・不具合原因特定・クリーンROM構築（純正復元＆マップ移植）** を行うプロジェクトです。

どのコーディングエージェント（Antigravity / Claude Code / Codex / Cursor / Gemini CLI 等）でも同じ精度で解析・ROM作成を再現できるよう、知識・手順・安全規約を **`.agents/`** に集約しています。

---

## 1. ディレクトリ構成と主要スクリプト

* `data/` : 入力バイナリ (`.bin`, 1,048,576 bytes) および基準 `.xdf` (`06A906032HN.xdf` 等)
* `src/` : 解析・アライメント・検証・ROMビルド用 Python スクリプト群
  * `src/xdf_parser.py` : TunerPro v1.50 XML パーサー・重複カテゴリ統合・物理値デコーダ
  * `src/c167_aligner.py` : C167 逆アセンブル参照抽出 (`DPP0=0x204`, `DPP1=0x205`, `EXTP`, `EXTS`, 近距離/遠距離 `R12..R15` ペア) ＋ Viterbi DP エンジン（`numpy` 高速化＋標準ライブラリフォールバック両対応）
  * `src/inspect_rom.py` : 1MB `.bin` の素性検査（EPK・品番・32KB `IROM` 互換性・同一SW `Offset 0` 判定・`0xFE000` カスタム領域検出）CLI
  * `src/align_xdf.py` : 任意の ME7.5 1MB `.bin` に対する `.xdf` 自動アライメント＆ランドマーク自動検証 CLI
  * `src/verify_landmarks.py` : 主要25ランドマークの定量物理値レンジ＆軸単調増加チェック CLI
  * `src/audit_roms.py` : 前後16バイト文脈付き3者間バイト照合 (`three-way`) ＆ 全4,359項目ビルド後独立監査 (`post-build`) CLI
  * `src/diff_analyzer.py` / `src/generate_reports.py` : 全4,359項目＋XDF未定義領域の差分抽出（同一SW `Offset 0` 比較および `--mod-xdf` 異SW間比較の両対応）と CSV / JSON / HTML 生成
  * `src/analyze_lp.py` : `06A906032LP` (Revo Technik Stage 3 SPS マルチマップ `0xFE000..0xFFFFF`) 解析
  * `src/analyze_es.py` : `06A906032ES` (イシカワエンジニアリング / NEUSPEED Stage 1) 対純正解析
  * `src/build_en_roms.py` : 日本仕様 5MT `06A906032EN` 純正復元ROM ＆ `ES` Stage 1 移植ROMの決定論的ビルダー（全4,359項目自動事後監査付き）
* `tests/test_regression.py` : アライメント再現性・ランドマーク検出・3者照合の判定・post-build ポリシー（HJ への戻しすぎ検知）・ビルド決定性の回帰テスト。**`src/` を変更したら必ず `python3 -m unittest discover -s tests -v` を実行し、全件 OK を確認してからコミットすること**（`data/*.bin` が無い環境では skip される）
* `.claude/skills` : Claude Code からも `.agents/skills` を自動認識させるためのシンボリックリンク
* `xdf/` : C167 機械語参照＋Viterbi DP で各品番向けに自動アライメントされた `.xdf` 定義ファイル群
* `reports/` : 解析・検証レポート (`.md`)、差分サマリー (`.csv` / `.json`)、インタラクティブ差分ビューア (`.html`)
* `output/` : ビルド済み書き込み用 1MB ROM バイナリ（**実機書き込み前に必ず `ME7Sum.exe` を通すこと**）
* `.agents/` : エージェント向けルール・手順書（Skills）・ECU技術リファレンス

---

## 2. 作業開始時に読むべき `.agents/` リソース

タスクに応じて以下のファイルを参照してください（`.agents/skills/` 対応エージェントでは自動認識されますが、非対応エージェントは直接 `SKILL.md` と `references/*.md` を読んでから作業してください）。

1. **常時遵守ルール**：`.agents/rules/me75-safety-and-conventions.md`
2. **新規 `.bin` の解析・不具合調査・XDFアライメント・対純正レポート作成**：
   * スキル手順書：`.agents/skills/me75-xdf-alignment-and-diff/SKILL.md`
   * 技術詳細・既知バグパターン：`.agents/skills/me75-xdf-alignment-and-diff/references/me75-architecture-and-pitfalls.md`
3. **純正ROM復元・異品番間マップ移植・書き込み用 `.bin` ビルド**：
   * スキル手順書：`.agents/skills/me75-rom-builder-and-porting/SKILL.md`
   * 現有ECUインベントリ＆日本仕様OEM仕様表：`.agents/skills/me75-rom-builder-and-porting/references/ecu-inventory-and-japan-oem.md`

---

## 3. 絶対遵守のゴールデンルール（要約）

1. **生バイナリの推測読み禁止**：必ず `.xdf` と C167 コード参照 (`c167_aligner.py`) でアドレスと軸 (`X/Y`) の整合を検証してから物理値で議論すること。
2. **`0xFF` / `0x00` 均一ブロックの部分文字列検索禁止**：`es.find(block)` 等で `0xFF` 埋め（安全機能殺し）を検索すると、ROM末尾の空きパディング領域に誤マッチして「純正同一」と誤判定する。必ず **前後16バイトの周辺コンテキスト付き照合** を使うこと。
3. **マップ移植時の軸完全一致アサーション必須**：異品番からマップ本体をコピーする際は、参照される X軸・Y軸（および埋め込みヘッダ軸）がコピー先とバイト単位で一致することを `assert` で検証すること。
4. **チェックサム無効化ハック禁止**：`CW_NOROMCHKRESET` (`0x11C67` 等) は必ず純正 `0` とし、生成 `.bin` はユーザー側で **`ME7Sum.exe`** を通してから書き込む前提を明記すること。
5. **比較基準の明確化**：チューンドROMの特性レポートを作成する際は、不具合ROM (`rom1.bin`) との比較ではなく **純正ROM (`362287.bin` / `EN_stock.bin`) に対する変更内容** を主軸にまとめること。
