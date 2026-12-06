# Skill Omakase

**導入済みスキルを勝手に使ってくれる。**

Skill Omakaseは、依頼に合うスキルの参照先と作業ガイドを自動で渡す、AIエージェント向けプラグインです。

![Skill Omakaseの紹介画像](https://raw.githubusercontent.com/AMZ-jpcslr/Skill-Omakase/main/assets/readme-hero.jpg?v=1.0.0)

- **標準では見えないスキルも使える**：Claude Codeが自分では読まない `~/.agents/skills` などのスキルからも、依頼に合うものを渡します。
- **Claude CodeとCodexの両方で使える**：同じプラグインを両方に導入でき、設定と索引も共通です。
- **2,000件規模でもスキル一覧の文字数枠を消費しない**：スキル一覧をまとめて渡さず、依頼ごとに合う候補だけを渡します。

### 実測：150件のスキルから正しい1件を選べるか

公開されているスキル選択の比較試験（[agentic-skill-router](https://github.com/legendtkl/agentic-skill-router) の `experiments/dci-compare`、SkillsBench由来）で測りました。150件のうち正解は19件で、残りは紛らわしい類似スキル80件と無関係なスキル51件です。スキル名は `skill-NNN` に伏せてあり、名前では当てられません。24問を各3回、Claude Code（opus）で実行しています。時間は中央値です。

| 条件 | 正解率 | 1問の時間（中央値） |
| --- | --- | --- |
| Skill Omakase（`~/.claude/skills` に150件） | **94.4%** | 5.0秒 |
| Skill Omakase（`~/.agents/skills` に150件） | **94.4%** | 5.3秒 |
| Claude Code標準（`~/.claude/skills` に150件） | 75.0% | 5.3秒 |
| Claude Code標準（`~/.agents/skills` に150件） | 使えない（読み込みの対象外） | ― |
| agentic-skill-router 0.1.7 | 98.6% | 14.6秒 |

標準のスキル一覧を使わないまま標準より多く正解し、検索を何往復もするルーターの半分以下の時間で答えます。`~/.agents/skills` に置いたスキルは標準では使われませんが、Skill Omakaseなら同じように選べます。測定はSkill Omakase 1.0.0と同じコード（5455131）で2026年11月30日、標準とagentic-skill-routerは11月27日です。

**1.0.1：Claude Code・Codex Desktop（Windows）**

[最新の正式リリース](https://github.com/AMZ-jpcslr/Skill-Omakase/releases/latest) · [紹介動画（19秒・音あり・MP4）](https://github.com/AMZ-jpcslr/Skill-Omakase/blob/main/assets/skill-omakase-demo.mp4)

## 1. 導入する

PATHに登録したPython 3.10以上が必要です。PowerShellで `python --version` を実行すると、バージョンを確認できます。`python3` が使えない環境（WindowsのMicrosoft Storeの代替コマンドなど）では `python` を使います。

### Claude Code

1. Claude Codeのコマンド（`claude`）がまだ使えない場合は、PowerShellで導入します。

   ```powershell
   irm https://claude.ai/install.ps1 | iex
   ```

   導入先の `%USERPROFILE%\.local\bin` がPATHにないと、`claude` が見つかりません。次の1行でPATHに加え、PowerShellを開き直します。

   ```powershell
   [Environment]::SetEnvironmentVariable("Path", [Environment]::GetEnvironmentVariable("Path", "User") + ";$env:USERPROFILE\.local\bin", "User")
   ```

2. Claude Codeのチャットで、次の2行を実行します。

   ```text
   /plugin marketplace add AMZ-jpcslr/Skill-Omakase
   /plugin install skill-omakase@skill-omakase
   ```

設定は `/skill-omakase:skill-omakase-settings`、おすすめは `/skill-omakase:skill-suggest`（または「おすすめのスキルを教えて」）で呼び出します。Claudeデスクトップアプリでは「Code」タブのローカルセッションで使えます。Coworkは `~/.claude` のプラグインを読まないため、別途「カスタマイズ > プラグイン > マーケットプレイスを追加」で `AMZ-jpcslr/Skill-Omakase` を追加します。`~/.claude/skills` も索引の対象です。

### Codex Desktop

コマンドを使わず、アプリの画面だけで入れられます。

1. [リリースページ](https://github.com/AMZ-jpcslr/Skill-Omakase/releases/latest)から配布ZIPを取得し、展開します（例：`C:\Users\<ユーザー名>\skill-omakase-1.0.1`）。展開先はプラグインの配布元として使うので、導入後も残しておきます。
2. Codex Desktopで、展開したフォルダを作業フォルダとして開きます。
3. Codex Desktopを一度終了して開き直します。
4. **プラグイン（Plugins）** を開き、配布元で **Skill Omakase** を選んでインストールします。

以前の版を入れていた場合は、先に下の「以前の版から乗り換える」の手順で古い配布元を外します。

<details>
<summary>コマンドで入れる場合（Codex CLI）</summary>

[プラグイン管理に対応したCodex CLI](https://developers.openai.com/codex/cli)を使う場合は、展開したフォルダをPowerShellで開いて次を実行し、Codex Desktopを再起動します。CLIは `npm install -g @openai/codex` で入ります（PowerShellで「スクリプトの実行が無効」と出る場合は `npm.cmd install -g @openai/codex`）。

```powershell
codex plugin marketplace add .
codex plugin add skill-omakase@skill-omakase
```

</details>

### 以前の版から乗り換える（β版を入れていた場合）

1.0.0で配布元の名前を `skill-omakase` に変えました（β.10は `skill-omakase-preview`、β.9まではSkill Routerという名前で `skill-router-preview`）。古いものを外してから、上の手順で入れ直します。

- Claude Code：入れていたほうの2行を実行してから、上の2行を実行します。β.10の場合：

  ```text
  /plugin uninstall skill-omakase@skill-omakase-preview
  /plugin marketplace remove skill-omakase-preview
  ```

  β.9までの場合：

  ```text
  /plugin uninstall skill-router@skill-router-preview
  /plugin marketplace remove skill-router-preview
  ```

- Codex Desktop：**プラグイン** 画面で古いSkill Omakase（β.9まではSkill Router）をアンインストールしてから、上の手順で入れ直します。Codex CLIがある場合は、入れていたほうの1行で古い配布元も外せます。

  ```powershell
  codex plugin marketplace remove skill-omakase-preview   # β.10
  codex plugin marketplace remove skill-router-preview    # β.9まで
  ```

設定・索引・検索語・記録はそのまま引き継がれます。β.9までの `~/.skill-router-beta/` は、新しい版を最初に使ったときに `~/.skill-omakase/` に移ります。`SKILL_ROUTER_` で始まる環境変数も、そのまま読みます。

### 検索語は自動で作られます

日本語の依頼でも合うスキルを見つけやすくするため、スキルごとの日本語の検索語を作ります。導入後、自動選択をオンにしたフォルダで最初に依頼したときに、裏で自動的に作り始めます。コマンドを打つ必要はなく、作っている間もそのまま使えます。

- 進み具合は、依頼のたびに1行で表示されます（例：`Skill Omakase: 検索語を作成中 840/1,939件（あと約9分）`）。できた分から選び方に使い、終わると1回だけ知らせます。
- 作るのは、使っているほうのコマンドです。Claude Codeでは `claude`（haiku）、Codexでは `codex exec`（読み取り専用）を使います。送るのはスキル名と説明の一部だけで、依頼の内容は送りません。
- 利用枠を少し使います。スキルが2,000件ほどあると、終わるまで20分前後かかります。2回目からは、追加・変更されたスキルの分だけを作ります。
- 止めたいときは、Skill Omakase 設定で「検索語の自動作成をオフにして」と頼みます（`router.py auto-keywords off`）。作っている途中でも止まり、それまでに作った分は残ります。

設定・索引・検索語はClaude CodeとCodexで共通（`~/.skill-omakase/`）なので、1回作れば両方に効きます。スキルを追加・変更・削除しても、プラグインを更新しても、次の依頼のときに索引が自動で追従します。

## 2. 初回セットアップ（自動選択をオンにする）

**導入しただけでは何も起きません。** 自動選択は初期状態でオフになっていて、使う場所を自分で選んでオンにします。知らないうちに別のプロジェクトの作業に候補が入らないようにするためです。

1. 使いたい作業フォルダを開き、新しいチャット（セッション）を始めます。Codex Desktopで **Review hooks** が表示されたら、[同梱フック](https://learn.chatgpt.com/docs/hooks#plugin-bundled-hooks)の `UserPromptSubmit` の内容を確認し、使う場合は承認します。
2. **Skill Omakase 設定**（Claude Codeは `/skill-omakase:skill-omakase-settings`、Codexは `$skill-omakase-settings`）を呼び出し、次のどちらかを頼みます。

   > この作業フォルダだけ自動選択をオンにして。

   > すべてのプロジェクトで自動選択をオンにして。

3. Claude Codeでは、オンにしたときに「スキルのフォルダの読み取りと検索・評価保存コマンドを、確認なしで許可しますか？」と聞かれます。Claude Codeは標準では、作業フォルダの外にあるスキル（`~/.agents/skills` など）を読むときと、Skill Omakaseの検索コマンドを実行するときに、毎回確認を求めるためです。許可すると、`~/.claude/settings.json` にその読み取り、検索と評価保存の各コマンドに対する許可が加わります（書き込みや他のコマンドは許可しません）。断っても使えますが、そのたびに確認が出ます。外すときは設定で「許可を外して」と頼みます。Codexではこの手順はありません。

オンにしたあとの依頼から、返答の最後に `Skill Omakase: …` の1行が出るようになります。

## 3. 使ってみる

スキル名を指定せず、作業を頼みます。まずは次の依頼で試せます。

> READMEの説明文を初めて読む人にも自然な日本語に直して。

Skill OmakaseはREADME用のガイドを渡し、導入済みスキルに推敲向けの候補があれば参照先を添えます。どの候補を使うかはAIエージェントが作業内容に合わせて判断します。

返答の最後には、実際に使ったスキルが、依頼のどの作業に使ったかの一言つきで1行に出ます（例：`Skill Omakase: nihongo-polish（READMEの文体の整え）、readme（ガイド: 生成元の修正）`、使わなかったときは `Skill Omakase: 該当なし`）。括弧の中が依頼とずれていれば、選び違いに気づけます。この行は編集したファイルや作った文章には入らず、「本文だけ」と頼んだときは出ません。採用・参考・見送りの内訳まで見たいときは、依頼の末尾に「スキル判断を表示」と1行追加します。

## 4. 設定を変える

設定は **Skill Omakase 設定**（`$skill-omakase-settings`）で変更します。初期状態はオフです。

| 頼み方 | 設定 |
| --- | --- |
| この作業フォルダだけオン／オフ | 開いているフォルダを個別に設定。親・子・兄弟フォルダは別の作業場所として扱います |
| 全プロジェクトをオン／オフ | フォルダを開いているチャット全体を設定。オンの間は個別設定より優先します |
| フォルダなしのチャットをオン／オフ | フォルダなしと判定したチャットを設定 |
| 状態を教えて／全部オフ | 現在の設定を表示／すべての自動選択をオフにして個別登録を解除 |
| 索引を更新して | 導入済みスキルの追加・変更・削除をすぐ反映（通常は次の依頼で自動反映） |
| 使ったスキルの表示をオフ／オン | 返答の最後の `Skill Omakase:` の1行を出さない／出す（初期状態はオン） |
| 検索語の自動作成をオフ／オン | 日本語の検索語を裏で作るのを止める／再開する（初期状態はオン） |

## 5. 機能

- **自動選択**：依頼の目的と作業内容に合う候補を探します。例えば、動画制作と既存動画からの文字抽出は別の作業として扱います。手順を聞いただけなら説明が中心になり、制作向け候補の追加は見送ります。
- **内蔵ガイド**：README編集、原因調査、回帰テスト、応募文、Wordの変更履歴に短い作業ガイドが付属します。
- **スキルのおすすめ**：**Skill Suggest**（Claude Codeは `/skill-omakase:skill-suggest`、Codexは `$skill-suggest`）を呼び出すか、「おすすめのスキルを教えて」と頼むと、普段の依頼の傾向から、スキル設定の見直し（毎回名前で呼んでいるスキルの説明に足す語、使われていないスキル、重複、Claude Codeの一覧枠を圧迫しているスキルの移し先）と、合うスキルがない作業に向く公開スキルを提案します。「〜に使えるスキルは？」と聞けば、その作業に合う導入済み・公開スキルを探します。配布元の分類から分野ごとに見ることもでき、同梱の一覧で見つからないときは Find-skills（skills.sh）での検索を案内します。
- **スキルの健康診断**：Skill Suggestに「スキルを診断して」と頼むと、説明が短い・あいまいで選ばれにくいスキルと、役割が重なって見分けにくいスキルの組を挙げ、使い分けがはっきりする説明の直し案を出します。案はルーターと同じ採点で効果を確かめてから示し、SKILL.mdは書き換えません（コマンドは `router.py doctor`、1件だけなら `--skill <名前>`）。
- **手動専用のスキルは選ばない**：作者が自動では呼ばないよう設定したスキル（Claude Codeの `disable-model-invocation: true`、Codexの `allow_implicit_invocation: false`）は、候補に出しません。名前を指定して呼ぶことはできます。
- **ローカル索引**：`~/.agents/skills`・`~/.codex/skills`・`~/.claude/skills` から、スキル名・説明・ファイルの場所を登録します。別の保管フォルダは設定から追加できます。索引と設定の保存先は `~/.skill-omakase/` です。

おすすめの材料は、Claude CodeとCodexがもともとPCに残している依頼履歴とセッション記録（既定で直近60日）と、Skill Omakase自身の「合うスキルがなかった作業」の記録です。後者は、自動選択がオンのフォルダで、AIがどのスキルも使わずに終えた作業の依頼について、日付と内容の語（「契約書」「条項」など）だけを `~/.skill-omakase/no-fit.jsonl` に残すもので、依頼の本文は保存しません（180日を過ぎた分は、自動選択がオンのフォルダで次に作業を終えたときに消えます）。同じ種類の作業が3日以上続くと、週に1回まで、おすすめを見られることを1行で知らせます。あわせて、作業の依頼ごとに「渡した候補の名前・実際に使ったスキルの名前・結果・内容の語」を `~/.skill-omakase/usage.jsonl` に残し、候補にないスキルが使われたとき（説明に足す語を提案）、何度も候補に出るのに使われないとき（説明の見直しを提案）、続く作業に合うスキルがどこにもないとき（自分用のスキルを作ることを提案）に使います。「使われ方の記録を見せて」で集計を、「記録を書き出して」で共有用のファイル（内容の語は既定で含めない）を作れます。「さっきのスキル選びは外れ」と伝えると記録に残り、次のおすすめに反映されます。記録は「Skill Omakaseの記録をオフにして」（`router.py record off`）で止められ、それまでの記録と、会話ごとのメモに残る「使ったスキルとその作業」も消えます。どちらもPCの外へは送りません。結果には依頼の本文を出さず、語と件数だけを使います。公開スキルは同梱の一覧（名前・説明・リンクのみ）から選び、インストールはしません。外部スキルは各配布元から入手し、各ライセンスに従って利用してください。

「評価の履歴を見せて」で現在の会話の選択と評価を確認できます。訂正・取り消しは依頼IDを指定できます。自動選択をオンにすると、索引の準備件数と所要時間を表示します。複数プロファイルや両ホストを使う場合は、設定スキルに「利用環境を診断して」と頼むと、読み込んだ版とスキルフォルダを確認できます。

[MITライセンス](LICENSE) · [変更履歴](CHANGELOG.md)
