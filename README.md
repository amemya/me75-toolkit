# ECU Binary & XDF Diff Analyzer / ROM Builder (Bosch ME7.5 1.8T)

純正ECUデータ（`.bin`）と書き換え済みECUデータ（`.bin`）を、TunerPro定義ファイル（`.xdf`）および Infineon C167 機械語ポインタ解析を用いて物理値・生バイナリの両面から比較・解析し、クリーンな純正復元ROMや異品番間マップ移植ROMを構築するプロジェクトです。

## ディレクトリ構成

- `data/` : 解析対象および基準の `.bin`（1MB `29F800BB`）・`.xdf`（`06A906032HN.xdf` 等）
- `src/` : XDFパーサー・C167 Viterbi アライナー・差分解析・HTMLダッシュボード生成・ROMビルドスクリプト
- `reports/` : アライメント済み `.xdf` および解析・検証レポート（Markdown / CSV / インタラクティブHTML）
- `output/` : ビルド済みの書き込み用 1MB ROM バイナリ（※実機書き込み前に `ME7Sum.exe` でチェックサム更新必須）
- `.agents/` & `AGENTS.md` : コーディングエージェント向けの安全規約（`rules/`）、解析・ROM作成手順スキル（`skills/`）、および ME7.5 技術リファレンス
