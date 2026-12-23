# コードホストのアダプター: GitHub

窓口のスクリプトがコードホストに頼むこと (PR の一覧と内容・PR のチェック・ワークフローの回・既定のブランチ・PR の URL) を GitHub と `gh` の CLI で行うやり方。組み立てでは `--codehost github` で選び、`scripts/coord-template/layers/codehost/` (動くファイル) と `layers/codehost/` (この README) に入る。コアは口 `scripts/coord-template/codehost.py` を通してだけ呼ぶ。このアダプターが無いと、PR の機能は空 (None) を返し、PR を待つタスクの監視・閉じる候補の PR の確認・CI の監視は働かない。

`gh` は、窓口を動かす人のアカウントでログイン済み (`gh auth status`) であること。

| ファイル | 組み立てたフォルダ | 役目 |
|---|---|---|
| `impl.py` | `scripts/coord-template/layers/codehost/impl.py` | インターフェース `codehost.py` の関数の実装 (下の「問い合わせ」「そのほか」) |
| `impl.sh` | `scripts/coord-template/layers/codehost/impl.sh` | `scripts/coord-ci-watch` が読むシェルの関数 `codehost_checks_watch` (`gh pr checks <PR> --watch --fail-fast`)・`codehost_checks` (`gh pr checks <PR>`) |
| `values.d/coord_send_guard.json` | `scripts/coord-template/layers/codehost/values.d/` | 担当の送る文の確認 (コアの coord_send_guard) の値 `owner_decision_ask`: 本人の判断が要る質問の言い方のうち PR の言い方 (PR を出す・作る、マージする、Ready にする) |
| `rules/child-protocol.md` | `layers/codehost/rules/` | コアの取り決めの穴を GitHub の言葉で埋める (下書きの PR = draft、レビューに出す = ready for review、重い CI = GitHub Actions) |

## 問い合わせ (`cmd(kind, ...)`)

| kind | コマンド |
|---|---|
| `pr_list` | `gh pr list` |
| `pr_view` | `gh pr view <番号>` |
| `pr_checks` | `gh pr checks <番号>` |
| `run_list` | `gh run list` |
| `ci_cost` | `gh api /organizations/<組織>/settings/billing/usage` (Actions の `netAmount` を日で足す。組織の管理者の権限が要る) |
| `ci_budget` | `gh api /organizations/<組織>/settings/billing/budgets` (Actions の組織の上限) |
| `run_view` | `gh run view <id>` |
| `default_branch` | `gh repo view --json defaultBranchRef --jq .defaultBranchRef.name` |

opts は `--<鍵> <値>` にする (fields は `--json`)。値が None のキーは付けない。

## そのほか

- `repo_of_remote(url)`: リモートの URL (`github.com:<持ち主>/<リポジトリ>` か `github.com/…`) から「持ち主/リポジトリ」
- `pr_url(repo, number)`: `https://github.com/<repo>/pull/<number>`。`PR_URL` はその正規表現
- `pr_command(command)`: コマンドの文が `gh pr create|ready|merge` なら (動き, 番号)。draft に戻す `gh pr ready --undo` は数えない。承認の要る操作と ready の前のチェック (フック coord-pr-ready-guard) をフックが見分けるのに使う
- `ready_gate(number)` (インターフェース `codehost.ready_gate`): PR を ready にした後の CI の回が立つまで待つ。最後の ready の 60 秒以内前にその head を push していれば、同じワークフローの 2 つ目の回 (ready で流れる回) を待つ。push の回は draft のときの内容で流れるので、ready の時刻より後に立っても外せない。5 分待っても立たなければ、draft に戻して ready にし直す手順の文を返す。push の時刻は `repos/<持ち主>/<リポジトリ>/activity`、ready の時刻は PR の timeline から読む。`scripts/coord-ci-watch` が監視の前に呼ぶ
- `TEXT_COMMAND`: コードホストへ文を書くコマンド (`gh pr|issue create|edit|comment`)。二重引用符の中のバッククォートのチェックに使う
- `PR_REF` (インターフェース `codehost.pr_ref_pattern`): 担当の文の中の PR の番号の書き方 (`#<番号>`)。CI の結果を待つ担当の PR を引く
- `RUN_ID` (インターフェース `codehost.run_id_pattern`): ワークフローの回の番号。回の URL (`/actions/runs/<番号>`) の番号と、文に書いた 11 桁以上の数 (PR・課題の番号や時刻の数と分けるため、URL の外では短い数を拾わない)
- `branch_commits(path, branch)` (インターフェース `codehost.branch_commits`): リモート (origin) のブランチの最近のコミット (マージを除く)。ローカルの git のコピーを読む
- `WORDS` (インターフェース `codehost.word`): `code_host` (= GitHub)・`read_failed` (= gh が読めなかった)・`pr_merged`・`pr_open`・`pr_closed` (文に出す PR の状態。gh の state の書き方のまま MERGED・OPEN・CLOSED)
- `RUN_FIELDS` などの欄の表: 一般の欄の名前 → `gh --json` の欄の名前。`event` はワークフローの回を再開させた出来事 (PR の回をブランチの健康の判定から外す)
- どのリポジトリを主とし、ほかに何を別名で持つかは、プロジェクトのレイヤーの値 `repos`
