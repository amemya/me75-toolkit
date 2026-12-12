# `.agents/` — Cross-Agent Knowledge Base & Skills

このディレクトリには、本プロジェクト（Bosch ME7.5 1.8T ECU バイナリ解析・XDFアライメント・クリーンROM構築）をどのコーディングエージェントに引き継いでも同等の精度・安全性で遂行できるよう、ルール・ワークフロースキル・技術リファレンスを格納しています。

## 構成一覧

```text
.agents/
├── README.md                                  # このファイル（構成ガイド）
├── rules/
│   └── me75-safety-and-conventions.md         # 常時適用の安全規約・コーディング規約
└── skills/
    ├── me75-xdf-alignment-and-diff/           # スキル1: 新規ECUダンプの解析・XDFアライメント・不具合診断
    │   ├── SKILL.md
    │   └── references/
    │       └── me75-architecture-and-pitfalls.md
    └── me75-rom-builder-and-porting/          # スキル2: 純正復元ROM構築・異品番マップ移植・書き込み前検証
        ├── SKILL.md
        └── references/
            └── ecu-inventory-and-japan-oem.md
```

## エージェント別の利用方法

* **Antigravity / Agent Skills 準拠エージェント**：ルートの `AGENTS.md` および `.agents/rules/*.md`、`.agents/skills/*/SKILL.md` が自動検出されます。対象タスクに該当する `SKILL.md` とその `references/` を読み込んで手順通りに実行してください。
* **その他のエージェント (Claude Code / Codex / Cursor 等)**：作業開始時にルートの `AGENTS.md` と `.agents/rules/me75-safety-and-conventions.md` を読み、解析タスクなら `me75-xdf-alignment-and-diff/SKILL.md`、ROM作成・移植タスクなら `me75-rom-builder-and-porting/SKILL.md` を開いて手順に従ってください。
