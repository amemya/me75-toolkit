# ECU Binary & XDF Diff Analyzer

純正ECUデータ（`.bin`）と書き換え済みECUデータ（`.bin`）を、TunerPro定義ファイル（`.xdf`）を用いて物理値レベルおよび生バイナリレベルで比較・解析するプロジェクトです。

## ディレクトリ構成

- `data/` : 解析対象のファイルを配置するディレクトリ
  - 純正 `.bin`
  - 書き換え済み（不具合あり） `.bin`
  - 定義ファイル `.xdf`
- `src/` : XDFパーサー・バイナリ差分抽出・異常値検出スクリプト
- `reports/` : 出力される差分レポート（Markdown / CSV / ヒートマップHTML）
