---
name: skill-omakase-settings
description: Manage Skill Omakase scope only when explicitly invoked. Show status and switch the current project, all local projects, or folderless chats on or off, and refresh the local installed-skill index.
disable-model-invocation: true
---
# Skill Omakase 設定
この SKILL.md と同じフォルダにある router.py を使う。実行には Windows では `python -I -B -X utf8`、macOS/Linux では `python3 -I -B -X utf8` を使う。スクリプトパスはこのスキルの場所から解決する。作業ディレクトリは現在のチャットの作業フォルダを維持する。
- 利用環境の診断は `router.py environment`。現在の版・プラグイン本体・プロファイルの索引とスキルフォルダ、両ホストで最後に確認できた環境を表示する。未観測のホストは null。
- 有効化時に検索の準備を済ませ、結果の `preparation` に件数と秒数を示す。手動で再確認するには `router.py index prepare`。
- 状態を確認: `router.py status`
- このプロジェクトだけを有効/無効: `router.py project on` / `router.py project off`。対象は現在のチャットの作業フォルダそのもの。親のGitルート・別フォルダは登録しない。別フォルダで有効にするなら、そのフォルダのチャットで操作する。結果の `current_project` と `current_project_enabled` を確認する。全プロジェクトがオンなら個別解除後も全体の対象になることを伝える。
- 全プロジェクトを有効/無効: `router.py all-projects on` / `router.py all-projects off`
- Claude Codeで自動選択をオンにしたとき（`project on`・`all-projects on`・`folderless on` のあと）は、`router.py permissions status` を実行し、`permissions` が `on` でなければ利用者に1回だけ尋ねる：「Claude Codeは標準では、作業フォルダの外にあるスキル（`~/.agents/skills` など）を読むときと、Skill Omakaseの検索コマンドを実行するときに、毎回確認を求めます。スキルのフォルダの読み取りと検索・評価保存コマンドを、確認なしで許可しますか？」。許可されたときだけ `router.py permissions on` を実行し、追加した規則（`rules`）と書き込んだ設定ファイル（`settings`）を伝える。追加するのは、索引の対象フォルダの読み取り（`Read(...)`）と検索コマンドと評価専用コマンド（`Bash(...)`）だけで、書き込みや他のコマンドは許可しない。断られたら何もしない（毎回の確認は出るが、そのまま使える）。「許可を外して」と言われたら `router.py permissions off`（Skill Omakaseが追加した規則だけを外す）。Codexではこの手順は不要。
- フォルダなしを有効/無効: `router.py folderless on` / `router.py folderless off`
- 返答の最後に使ったスキルを、依頼のどの作業に使ったかの一言つきで1行に出す表示（`Skill Omakase: pdf（請求書PDFの表の抜き出し）`）をオン/オフ: `router.py show-picks on` / `router.py show-picks off`。初期状態はオン。`router.py off` をしても、この設定は保たれる。
- 使われ方の記録をオン/オフ: `router.py record on` / `router.py record off`（`record-gaps` と同じ）。オフにすると、会話ごとのメモに残る「使ったスキルとその作業」も消える。初期状態はオン。自動選択がオンのフォルダで、作業の依頼ごとに、日時・Claude CodeかCodexか・渡した候補の名前・実際に開いたスキルの名前・結果（候補を使った／自分で検索して使った／候補にないスキルを使った／使わなかった）・内容の語を `usage.jsonl` に、どのスキルも使わなかった依頼の日付と語を `no-fit.jsonl` に残す（どちらも設定の隣）。skill-suggest のおすすめに使う。依頼の本文は残さず、PCの外へは送らない。オフにするとそれまでの記録も消える。`router.py off` をしても、この設定は保たれる。
- 記録の確認と共有: 「使われ方の記録を見せて」には `router.py usage`（`--days 1-180`、既定60日）。結果別の件数、`offered_when_used`（使ったスキルを Skill Omakase が渡していた割合）、スキルごとの `offered`・`used`・`used_when_offered`・`used_not_offered`・`marked_bad` を短く伝える。「記録を書き出して」「開発者に送りたい」には `router.py usage export` を実行し、`file` の場所と含まれるもの（`includes`）を伝える。内容の語は既定で含めない。利用者が語も含めると言ったときだけ `--words` を付ける。スキル名に人に見せたくないものがあれば、送る前にファイルを確かめるよう添える。ファイルはこのPCに書くだけで、送るのは利用者自身。
- 「さっきのスキル選びは外れ／合っていた」と言われたら `router.py usage mark bad` / `router.py usage mark good`、評価の取り消しなら `router.py usage mark clear`。特定のスキルのことなら `--skill <名前>` を付ける。フックが渡した場合は `--chat <符号>` を付ける。会話の判定には呼び出し元の環境変数も使う。conversation_required が返ったら、対象の会話を特定できず評価を保存していないと伝える。記録がない（`error: nothing_recorded`）ときはそう伝える。記録を消したいだけなら `router.py usage forget`。
- 検索語の自動作成をオン/オフ: `router.py auto-keywords on` / `router.py auto-keywords off`（下の「導入済みスキルの索引」を参照）。
- すべてを無効: `router.py off`。個別登録も削除する。「両モードだけオフ」なら個別にオフにする。
設定の変更は利用者が明示したときだけ行い、曖昧なら状態を返すか確認する。設定の反映とフックの信頼は別。レビューを回避しない。スクリプトが失敗したら設定が変わったと言わない。確認は処理結果に従い、依頼やファイルをこのスクリプトに渡さない。

## 導入済みスキルの索引
- 索引は自動で更新される。自動選択がオンの作業フォルダで依頼を送ると、フックがスキル置き場の一覧だけを見て、追加・削除・置き換えのあったスキルを読み直す。索引がないとき、プラグイン更新で索引の形式が変わったとき、置き場が増えたとき、1日1回はすべてを確かめる（変更のないファイルは再読込しない）。
- 「索引を更新」「入っているスキルを登録して」など、利用者が明示したときは router.py index refresh を呼ぶ。自動更新を待たずにすぐ反映したいとき用で、通常は不要と伝えてよい。
- router.py index status で件数と追加の置き場を確認する。明示指定があれば router.py index add-root <絶対パス> / router.py index remove-root <絶対パス> で切り替える。追加結果の permissions.missing に読み取り規則が出たら、Claude Codeでそのフォルダの読み取りも許可するか尋ね、同意があれば permissions on を実行する。登録を外すと、このプラグインが各プロファイルに追加したそのフォルダの読み取り許可も外れる。追加・削除後は index refresh を実行する。
- 日本語の依頼でも候補が見つかるよう、スキルごとの日本語の検索語（キーワードと別名）を索引の隣に保存する。導入後に自動選択がオンの作業フォルダで最初に依頼したとき、フックが裏で（別プロセスで、依頼の処理を待たせずに）作り始め、以降は新規・変更のあったスキルやプラグイン更新で作り直しが要る分だけを作る。スキル名と説明の抜粋だけを、Claude Codeでは `claude -p`（既定はhaiku、ツールなし）、Codexでは `codex exec`（読み取り専用、セッションを残さない、推論は low）に渡す（使っているほうのコマンド。片方しかなければそれを使う）。利用者の依頼文は送らない。利用者のClaude Code（またはCodex）の利用枠を使う。大きな作成（50件以上）の間は、依頼のたびに進み具合が1行表示され、終わると1回知らせる。
- 「検索語の自動作成をオフ／オン」と明示されたら `router.py auto-keywords off` / `router.py auto-keywords on`。初期状態はオン。オフにすると作成中のものも次のまとまりで止まり、作った分は残る。`router.py off` をしても、この設定は保たれる。環境変数 SKILL_OMAKASE_NO_AUTO_KEYWORDS=1 でも止まる。
- 「検索語を今すぐ作って」「キーワードも作って」など明示されたときは `router.py index refresh --keywords` を呼ぶ。件数が多いと数分かかり、利用枠を使うことを先に伝える。進み具合は標準エラーに出る。`--limit <件数>` で一度に作る件数を絞れる。結果の `keywords_failed` が0でなければ、失敗した件数をそのまま伝える。`keywords_error` が返ったときはキーワードが1件も作られていないので、その理由（claude も codex も見つからない場合は環境変数 CLAUDE_EXE または CODEX_EXE で場所を指定できる）を伝える。
- `router.py index status` の `auto` で、自動作成がオンか（`keywords_auto`）、作成中の進み具合（`keywords_running` の done/total）、最後の結果（`keywords_last_run`）を確認できる。
- 「スキルを診断して」と明示されたら `router.py doctor` を実行する。読み方と直し案の出し方は skill-suggest の SKILL.md の「スキルの健康診断」に従う。SKILL.md は書き換えない。
- `status` が `settings_error` を返したら、設定ファイルを読めず自動選択が止まっていると伝える。オン・オフの設定コマンドを実行すると、読める設定を残して作り直す（壊れたファイルは settings.json.broken に残る）。
