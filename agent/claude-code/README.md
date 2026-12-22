# エージェントのアダプター: Claude Code

担当と窓口を動かすエージェントが Claude Code のときのアダプター。コアはインターフェース `scripts/coord-template/agent.py` を通してだけここを読み、
エージェントの名前・ツール名・会話の記録の形・フォルダを直に書かない。

- `impl.py`: インターフェース agent.py の関数の実装 (LLM に 1 回答えさせる `claude -p`・会話の記録 jsonl の読み方・ツールの取り消しの見分け・プロセスの見分け)
- `layer.json`: 値 (会話の記録の保存先・設定の保存先の環境変数 `config_dir_env`・モデルの名前・選択肢のウィンドウのツール名・フックのフォルダ)。claude の場所は `layers.tool('claude')`。実行環境がアカウントごとに分ける設定の保存先はインターフェース `runtime.agent_profiles` から足し、プロセスの一覧と環境変数はインターフェース `machine.process_commands`・`process_environ` で読む
- 統計の閾値 `USAGE_LIMITS` (インターフェース `agent.usage_limits`) は impl.py にある
- `rules/`: Claude Code で動かすときの決まり (担当への取り決めの埋め方・ツールの名前・担当を閉じるときの振り返りのコマンドの送り方)
- `hooks/`: 窓口の決まりを機械で確認するフック

## 選択肢のウィンドウ
- 窓口はチャットの選択肢のウィンドウ (AskUserQuestion) を使わない。本人に聞くことは一覧に載せる
- 担当は、本人がそのセッションで「選択肢で聞いて」と言ったときだけ使う (出すとセッションが止まり、窓口の連絡も届かない)。フック coord-no-ask-ui.py が止める

## 担当を作るときのエージェント
- 担当を作るときにエージェントの名前を求める実行環境には `claude` を渡す

## LLM に 1 回読ませる
- 止まっているタスクの推定などは、材料だけを `claude -p` に読ませて作る (インターフェース agent.py の ask。設定・MCP・ツールは読み込まない)

## フック
フックは Claude Code のフックの入出力 (stdin の JSON・終了コード・出力の形) だけを受け持つ。何を止め、何を足すかの判断はコアのモジュールにある:
`coord_roles` (このセッションが窓口・担当・監査役のどれか)・`coord_send_guard` (シェルのコマンドを流す前の確認)・`coord_turn_rules` (届いた文・応答の終わり・会話の始め・選択肢のウィンドウ)。
決まりのうち持ち主・製品から来たものは、個人・プロジェクトのレイヤーの `impl.py` と値にある。

| フック | 節目 | すること |
|---|---|---|
| coord-delivery-ack.py | UserPromptSubmit | 受け取りの番号が末尾に付いた連絡が届いたときだけ記録し、2 度目・取り消された連絡を通知する (前のバージョンとの互換。今の窓口は付けない) |
| coord-interrupt-not-stop.py | UserPromptSubmit | レイヤーの決まりで、割り込みを止める指示と読み違えさせない |
| coord-answers-context.py | UserPromptSubmit・PreToolUse (Bash) | 本人の答えの話に、そのチケットの今の答えを添える |
| coord-idle-children.py | UserPromptSubmit | 仕事の無い担当 (開いたタスク 0・本人の答え待ちのチケット 0・開いた PR 0) がいれば、担当の数と名前を窓口に毎回出す。止めない。数えるのは常駐の監視 (コアの `coord_idle_children`) |
| coord-queue-stop.py | Stop | 窓口・担当・監査役が、続けるべき件を残して応答を終えないようにする |
| coord-owner-reply-gate.py | Stop | 窓口が本人の言葉に答えないまま応答を終えないようにする |
| coord-after-compact.py | SessionStart (compact・clear・startup) | 圧縮・始め直しの後に、窓口の決まりの要点と要約を戻す |
| coord-child-status-guard.py | PreToolUse・PostToolUse (Bash) | 担当と窓口の打つコマンドを流す前に確認、流れ終えた送り文を数える |
| coord-self-reply-guard.py | PreToolUse (Bash) | 窓口が自分への自動の通知に返すのを止める |
| coord-pr-ready-guard.py | PreToolUse (Bash) | PR を ready にする前に、プロジェクトが ready の前に済ませると決めた手順の抜けを止める (レイヤーの登録 `PR_READY_CHECKS`) |
| coord-no-ask-ui.py | PreToolUse (AskUserQuestion) | 窓口・担当・監査役のセッションに選択肢のウィンドウを出させない |
| coord-step-guard.py | PreToolUse (Agent・Task) | 担当がサブエージェントに渡す作業を、分けた作業 (coord-report step add) として記録してから渡させる (依頼の文の「step: <id>」がその担当の開いた作業か) |
| coord-ci-watch-guard.py | PreToolUse (Monitor) | 裏の監視にプロジェクトの CI 待ちのスクリプト (値 ci_watch_script) を直に渡したら、止めずに coord-ci-watch を通す形に書き換える (通った回の行で担当を起こさない) |
| is-coordination-session.py | (スキルの外のフックから呼ぶ) | 窓口か担当のセッションなら終了コード 0。持ち主が自分の設定に足したフックが、今のセッションが窓口か担当かで振る舞いを変えるときに呼ぶ |

- 入れ方: `hooks/settings-hooks.json` を Claude Code の settings.json の hooks に足す。`WORKSTREAMS_HOOKS` にこのフォルダの場所、`WORKSTREAMS_PYTHON` に使う python を入れる。`tools/install.py` で入れると、`install_hooks` (インターフェース agent.install_hooks) が `~/.claude/settings.json` と、実行環境がアカウントごとに分けた設定の保存先の settings.json に、まだ無いフックだけを場面ごとに足す (フォルダはスキルの場所の `layers/agent/hooks`、python は python3。書く前の設定は `<設定>.before-workstreams-<時刻>` に記録する)
- スキルのフォルダ: フックは環境変数 `WORKSTREAMS_SKILL` > フックの隣のファイル `workstreams-skill` の 1 行 > 自分のフォルダの 3 つ上 (組み立てたフォルダの `layers/agent/hooks/` にあるとき) の順に探す。フックを別の場所へコピーするときは、`WORKSTREAMS_SKILL` を入れるか、隣の `workstreams-skill` にスキルのフォルダを 1 行で書く。見つからなければ何もしない
- 入出力の部品は `hooks/_hook.py`。流したコマンドの成否は、終わりの値と、出力が実行環境の失敗の書き方 (インターフェース `runtime.pattern('command_failed')`) で始まるかで読む (`_hook.ran_ok`)。止める文の言い方は、レイヤーの値 `ask_ui_words`・`stop_words` で置き換える (`_hook.reword`)
- テスト: `hooks/tests/` (組み立てたフォルダで `python3 layers/agent/hooks/tests/test_<名前>.py`)。フックの入出力 (test_hook_io.py)・会話の記録を読む判断 (test_transcripts.py)・言い方の置き換え (test_reword.py)・スキルのフォルダの探し方 (test_skill_file.py)。会話の記録の読み方とプロセスの見分けは `tests/`。
  実行環境のコマンドの読み方と合わせた確認は実行環境のレイヤーのテスト、コアの判断はコアの scripts/tests/test_coord_turn_rules.py
