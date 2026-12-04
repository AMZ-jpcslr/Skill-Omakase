# 1.0.1 正式公開前の確認

対象候補は 1.0.1-rc.2。正式版のタグと公開ZIPは、下記の手元確認を済ませてから作る。

- [ ] rc.1を導入したClaude CodeとCodex Desktopのプラグイン画面からrc.2に更新し、再起動後の版と候補を確かめる。
- [ ] Claude Codeで2つのプロファイルを使い、片方の設定を解除しても他方の利用者ルールが残ることを確認する。
- [ ] 2つの実際の会話を並行して使い、スキル選択の評価が依頼した側の履歴に付くことを確かめる。
- [ ] 正式版のマニフェストとフック表示の版をそろえ、Windows・LinuxのCI、ZIP検査、展開したZIPからの起動を確認する。
- [ ] 正式版のタグに対応するZIPとSHA-256を公開する。

# 1.0.0 リリース前チェック

## 自動で確かめたこと

- [x] `python -m unittest discover tests` がすべて通る。
- [x] `python tools/check_release_zip.py` で配布ZIPの中身（リンク切れ・JSON・必要なファイル・2つのplugin.jsonの版がそろっていること・開発用ファイルを含まないこと）を確認。
- [x] 性能（mainの5455131、1.0.0と同じコード）: 299件 283/299、120件 117/120、公開ベンチ 68/72（`~/.claude/skills`・`~/.agents/skills` とも）、フック 中央値0.22秒。

## 公開前に手元で確かめること

- [x] Windows の Claude Code で、`skill-omakase-preview` を外してから `/plugin marketplace add AMZ-jpcslr/Skill-Omakase` と `/plugin install skill-omakase@skill-omakase` で入る。返答の最後に `Skill Omakase: …` の行が出る。
- [x] Windows の Codex Desktop で、配布ZIPを展開したフォルダを開き、プラグイン画面から入れて（CLIなし）、フックを承認して候補が届く。
- [x] 検索語の自動作成（1.0.0で追加）を Windows で確かめる。`~/.skill-omakase/` の検索語を消した状態（またはスキルを50件以上足した状態）で、自動選択がオンのフォルダで依頼すると、窓が出ずに「検索語を作成中 …」の1行が出て、数分後に「作り終えました」が1回出る。Claude Code と Codex の両方で1回ずつ。

2026-12-01、本人のWindowsで3つとも確認済み（検索語は Claude Code で開始の表示まで確認）。

## 公開の手順（GitHub上で本人が行う）

1. 版上げのPRをマージする。
2. 新しいリリースを作る。タグ `v1.0.0` を main から作り、タイトルも `v1.0.0`、本文は `RELEASE-NOTES.md`。**プレリリースにはせず**、Latest にする。
3. 配布ZIP `skill-omakase-v1.0.0.zip` と `skill-omakase-v1.0.0.zip.sha256` を添付して公開する。
