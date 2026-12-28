# 実行環境のアダプター: Orca

担当のセッション・worktree・メッセージ・inbox・タブを Orca で動かすときのやり方。コアの文書 (SKILL.md・references) は実行環境のコマンドを直に書かず、「実行環境の手順の「<節>」」としてこのファイルのセクションを指す。組み立てると `layers/runtime/README.md` に入る。

| ファイル | 組み立てたフォルダ | 役目 |
|---|---|---|
| `impl.py` | `scripts/coord-template/layers/runtime/impl.py` | インターフェース `runtime.py` の関数を、Orca の CLI・本体・記録の形で実装する |
| `layer.json` | `scripts/coord-template/layers/runtime/layer.json` | 値: CLI の名前・セッションの id の環境変数・コマンドの書き方・見分ける正規表現 (`patterns`)・会話に入る文の頭 (`injected_prefixes`・`transcript_injected`・`transcript_injected_anywhere`)・窓口とのやりとりで数えない文と本人以外からの連絡の頭 (`chat_ignored`・`chat_other`)・本人の発言を集めるときに外す頭 (`not_owner_prefixes`)・言葉 (`words`) |
| `impl.sh` | `scripts/coord-template/layers/runtime/impl.sh` | シェルのスクリプト (restart.sh・new-coord.sh) が `layers.sh` を通して読む同じ値と、Run を作る・読む関数 |
| `chat-answer.mjs`・`chat-tail.mjs` | `scripts/coord-template/layers/runtime/` | 担当のタブの選択肢に答える・担当のチャットを読む |
| `orca_rpc.mjs`・`orca-chat-send.mjs`・`orca-chat-cancel-question.mjs` | `scripts/coord-template/layers/runtime/` | 本体の RPC を呼ぶ (アカウントの使用量)・セッションの会話へ送る (`--command <clear|compact>` で会話のコマンドも。インターフェース `runtime.send_command` は今すぐ、`--when-idle <秒>` を付けると手が空くまで待つ)・タブの選択肢のウィンドウを取り消しの文で閉じる |
| `session-provider-id.mjs` | `scripts/coord-template/layers/runtime/` | セッションが今使っているエージェントの会話の id を、履歴の後ろ 50 チケットの id から読む (インターフェース `runtime.agent_conversation_id`。チケットを作ったモデルを、 worktree を共有する担当の会話だけで数える) |
| `hook_restart.py` | `scripts/coord-template/layers/runtime/` | worktree の設定の書くときのチェックが担当のプロセスの起動より後に入ったら、切れ目で止めて起動し直させる (下の「設定の書き換えの後の起動し直し」) |
| `orca_internal.mjs` | `scripts/coord-template/layers/runtime/` | 上の `.mjs` が共通に使う、本体の中のファイル (RuntimeClient・会話を書き換える内部のモジュール) の探し方と、選択肢への答えの指紋の作り方 |

`.mjs` はどれも Orca の本体を node として動かし (`ELECTRON_RUN_AS_NODE=1 <本体> <.mjs> …`)、本体の中の RuntimeClient を使う。本体の中のファイルのフォルダは、環境変数 `ORCA_APP_RESOURCES_DIR` (本体の resources のフォルダ) があればそこ、無ければ動かした本体の実行ファイルの場所からアプリのバンドルの形 (バンドルが `Contents/Resources` を持つ OS では実行ファイルの隣の `../Resources`、Electron のほかの形では隣の `resources`) で引き、ふつうの node で動かしたときは Orca がセッションに入れる環境変数 `ORCA_CLI_BIN_DIR` から引く。どれからも引けなければ止まる。内部のファイルは Orca のバージョンでフォルダが変わるので、並べたフォルダを新しい順に試し、無ければ `shared/` の下を同じ名前で探す。

別の実行環境で動かすときは、このフォルダと同じ形のアダプター (README・impl.py・layer.json・impl.sh) を作り、組み立てで `--runtime <パス>` に渡す。

CLI の場所の順: 窓口の config.json の `runtime_cli` (前のバージョンの `orca_cli`) > 環境変数 (layer.json の `cli_env`) > layer.json の `cli`。本体の場所: config の `runtime_app` (前のバージョンの `orca_app`) > `layers.tool('orca-app')` (環境変数 `COORD_TOOL_ORCA_APP`・config の `tools`・個人のレイヤーの `tools`) > PC のアダプターの既定のフォルダ (口 `machine.app_path('Orca')`。macOS では `/Applications/Orca.app/Contents/MacOS/Orca`)。シェルの側 (`impl.sh`) は環境変数 `COORD_TOOL_ORCA_APP` を読み、空なら窓口の `.py` が上の順で決める。

エージェントのアカウントごとの設定の保存先: Orca はアカウントを切り替えられるよう、アカウントごとに設定の保存先を分ける。layer.json の `agent_profiles` (エージェントの `accounts_key` ごとの `homes`・`id_pattern`。`homes` の `{app_support}` は Orca の設定の保存先で、PC のアダプターのインターフェース `machine.app_support_dir` で埋める) をインターフェース `runtime.agent_profiles` で渡し、エージェントのアダプターが会話の記録の保存先とプロセスのアカウントの見分けに使う。

複数のアカウントの運用 (impl.py の末尾。Orca がエージェントのアカウントの切り替えを持つので、このアダプターに置く): アカウントの使用量の通知 (`account_usage_notice`・`account_usage_due`)・古いアカウントのまま動く担当の通知 (`stale_account_notice`) を `DUE_NOTICES` に、統計の画面のアカウントの欄 (`account_tile`) を `STATS_TILES` に足す。Orca の本体が持つアカウントの使用量は `orca_rpc.mjs` の `accounts.list` で読む。

どのレイヤーに置いてもよい値 (`layers.value` で使う時に読む。持ち主ごとに違うので、ふつうは個人のレイヤーに置く): `handoff` (本人の画面 (Orca のタブ) に開く引き渡しのスクリプトの `usage`・終わりの合図 `ok`・開いた跡 `marks`) と `runtime_words` (本人の画面の使い方から来た言葉。例 `dashboard_pane`)。`handoff` が無ければ、引き渡しのスクリプトを使わずタブを直に作り、合図の語を持たない。

どのレイヤーにも置ける値 (`layers.impl_value`): `CANCEL_QUESTION_TEXT` (担当のタブに出た選択肢のウィンドウを取り消すときに「その他」の欄へ書く文。どのレイヤーにも無ければ `orca-chat-cancel-question.mjs` の既定の文)。

インターフェースのうち、届いた連絡の形を構築する `delivered_text` と送りの 1 行を構築する `send_line` は、エージェントのアダプターのテストが実行環境の形の記録を作るのに使う。

## 設定の書き換えの後の起動し直し
- エージェントが worktree の設定ファイル (値 `agent_settings_file`) のフックをプロセスの起動時に読むとき、担当が基のブランチを取り込んで設定にチェックが入っても、今のプロセスには効かない。監視が 2 分ごとに (`hook_restart_notice`、登録 `DUE_NOTICES`)、設定にチェックを示す文字列 (値 `hook_restart_mark`) があり、設定がプロセスの起動 (インターフェース `machine.process_started_s`) より後に書き換わった担当を探す
- Orca の状態が待機の担当だけを、切り離したプロセス (`hook_restart.py`) で、5 秒あけて 2 回待機を確認してから止め、連絡 (値 `hook_restart_text`) を `--queue` で送る。Orca が会話を引き継いだまま起動し直す。結果は `dashboard/hook-restart.jsonl`、起動し直したら窓口へ `HOOK-RESTART`。同じ書き換えは 1 回、作業中で拾えなかったら 10 分後に見直す
- チェックを示す文字列か設定ファイルの値が無ければ何もしない

## 担当を作る

```bash
orca worktree create --repo path:<リポジトリ> --name <worktree 名> \
  --base-branch origin/<既定のブランチ> \
  --parent-worktree path:<窓口の worktree> \
  --agent <エージェント> --surface chat --run-hooks --json \
  --prompt "$(cat <取り決め + 依頼の本文のファイル>)"
```

- `--agent` に渡す名前はエージェントの手順 (`layers/agent/README.md`) にある
- Orca に出る表示名は `orca worktree set --worktree path:<path> --display-name "<表示名>"` で替える (どんな名前にするかはレイヤーの決まり)。パス・ブランチ・`config.json` の children のキーは替えない
- `--parent-worktree` を必ず付ける (`coord.py resume` が Orca の担当の worktree の一覧と `config.json` を突き合わせる)
- sessionId は `orca worktree ps --json` の `agents[].paneKey` (`structured-agent-session-<sessionId>:…`) から取り、`config.json` の `children` に足す

## 別の機械 (ペアリングした Orca のサーバー) に担当を作る

```bash
orca orchestration worker-start --on <サーバーの名前> --worktree new-top-level --repo id:<サーバーの側の repoId> \
  --agent <エージェント> --name <worktree 名> --display-name "<表示名>" --setup run \
  --spec-file <取り決め + 依頼の本文のファイル> --json
```

- サーバーの名前と repoId はレイヤーの値 `remote_hosts` (`orca host list`・`orca project setups --environment <名前> --json` の値)
- サーバーの側で、リポジトリのフック (`orca.yaml` などの共有のフック) を流してよいという確認が付いていない間は、`--setup run` でも setup のフックが流れない (確認は Orca の画面で付き、CLI では付けられない)。その間は、依頼の本文にレイヤーの決まりの「フックが流れないときの作業場所の用意」の 1 行を書く
- 担当は窓口の機械のスクリプト (`coord-report`・`coord-checkpoint`) を使えない。担当から窓口への送りは `--to` を付けない `orca orchestration send --type status|question …` で送らせる (担当の送りは宛先が無ければ窓口へ届く。`--to run:<run>` はサーバーの側の Orca が窓口の Run を知らず `run_not_found` になる)。依頼の結果は `worker_done` で窓口に届く
- `--base-branch` を付けないと、サーバーの側の既定のブランチから切られる。立てる前にサーバーの clone で `git fetch` し、`--base-branch origin/<既定のブランチ>` を付ける
- 立てたら `coord.py child add <名前> --session <担当の端末の名前 term_…> --dispatch <dispatchId> --host <サーバーの名前> --remote-path <サーバーの worktree のパス>` で載せる (レイヤーにまとめたコマンドがあればそれを使う)。worker-start の受け取りには `dispatchId`・`terminal`・`workspace` が入る。config の `children` の値は端末の名前 (担当の連絡はこの名前を送り手として窓口の inbox に届く)、`child_hosts` にサーバー・Dispatch・端末の名前 (`session`)・パスが入る。`--keep-open` で立てる (付けないと、担当が `worker_done` を送った後に Orca が担当を閉じる)
- 担当の形はサーバーの側の Orca の設定 `agentDefaultSurface` に従う (worker-start に形の引数は無い)。`chat` ならチャットの形 (受け取りの `mode` が `structured`。担当の名前は `structworker_…`)、`terminal` なら端末の形 (`term_…`)。本人が Orca でチャットの画面で見るには `chat` にしておく (設定は `settings.update` の `agentDefaultSurface`)。チャットの形の担当の会話の id は、サーバーの `worktree ps` の agents の `orcaSessionId` で、worktree のパスで引く
- 載せた担当へは、このアダプターが次のとおり振り分ける。Orca の手引き (orchestration の placement-and-remote) は「別の機械の担当は Dispatch の id だけで指す」
  - 送り (`coord.py send`・relay): `orca orchestration send --to dispatch:<id> --type handoff --run <窓口の run> --body-file …` (割り込みは `--interrupt`)。`--to <端末> --on <サーバー>` で送ると、担当の返事の送り手が「サーバーの上のエージェント」(名前なし) になり担当に引き当たらない
  - エージェントのコマンドの 1 行 (`/…`。振り返り・要約): 担当の手が空いているとき (state が working・blocked でない) に、チャットの形なら会話の入力として入れ (`orca agent send orca_session_id:<id> … --environment <サーバー>`)、端末の形なら端末へ打って Enter する (`orca terminal send --environment <サーバー> --terminal <端末の名前> --enter --wait-submit 15`)。メールで届けるとコマンドとして流れない (モデルから流せないスキルもある)
  - 開いているか・状態: `orca worktree ps --environment <サーバー> --json` の agents の、`address` が担当の端末の名前の行 (`state`・`stateStartedAt`・`toolName`・`toolInput`)。サーバーが答えないときは開いていると数え、状態は分からないで残す
  - 会話の終わり: `orca agent read orca_session_id:<id> --environment <サーバー> --json` (id は `agent list --environment` の worktree のパスが同じ行)。読めなければ worktree ps の `lastAssistantMessage` だけ。選択肢のウィンドウは読めない
  - 会話を空にして続けて入力を送るもの (`coord.py child reset`)・選択肢のウィンドウの取り消しは断る
- `resume` は、サーバーの worktree のうち親が窓口の worktree のもの (`worktree ps --environment` の `parent.selector`。`--worktree new-child` で立てたときだけ付く) も窓口の担当に数え、config に無ければ要対応に出す。この機械の `childWorktreeIds` には入らない。見るサーバーは config の `child_hosts` と、値 `remote_hosts` の `orca_env`
- 別の機械の担当は窓口の機械のスクリプト (カードを直す `coord-report`) を使えないので、監視が、その担当から窓口へ届いたいちばん新しい連絡 (status・question・worker_done) の頭の 1 行をカードの now にコピーする (`sync_watches.remote_card_now`)
- つながっていないサーバーへの送り: `--to dispatch:<id>` の送りは、サーバーにつながらなくても受け付けられて (`accepted`) この機械に残り、つながった後に届く。送りの失敗にはならないので、失敗を見てほかの道で送り直す形は作れない (2 回届く)。ほかの道で届けるなら、レイヤーのアダプターに登録 `REMOTE_SEND_FIRST` (関数の並び) を置く。関数は (config, 担当 `{child, host, dispatch, terminal, path}`, 本文, `queue`, `reachable` (サーバーにつながるか)) を受け、(終わりの値, 文) を返せばその送りは Orca に渡さない。None なら次の関数、どれも None なら Orca で送る。例外を出した関数は飛ばす。読むのは `impl.remote_send`
- サーバーの上の Orca で直に送るとき: 差出人に窓口のアドレス (`peer:…`) は付けられない (`forbidden`。ペアリングした Orca だけが名乗れる)。差出人は端末の名前になり、自動で付く Reply の宛先は窓口に届かない。`orca agent send` は差出人の行が付かず、本人が打った文と見分けられないので使わない
- `coord.py child archive` は `child_hosts` も外し、記録のカードの `host` に残す。サーバーの worktree は、レイヤーの登録 `REMOTE_WORKTREE_RM` があればそれで消す (無ければ消さずに 1 行出す)
- 担当の起動の画面 (プロジェクトの MCP の選択・権限を聞かない形の受け入れ) は、サーバーの側のエージェントの設定で出ないようにしておく (エージェントの手順)。ほかのエージェントの画面に窓口が端末の入力で答えない
- 消すのはレイヤーのコマンド (`coord.py remote rm <サーバーの名前> <worktree のパス>`)。サーバーの側で流したスタックが root で書いたファイルが残ると、`orca worktree rm` は消しきれない

## 窓口に聞く (question)
```bash
orca orchestration send --to run:<run> --type question --subject "<worktree 名>: <件名>" --body "<前提・選択肢・それぞれの得失を、他の文書を見なくても判断できる形で>" --json
```

## 区切りを送る (status)
```bash
orca orchestration send --to run:<run> --type status --subject "<worktree 名>: <区切り>" --body "<何をした・次に何をする・本人の手が要ること>" --json
```

## 返事する
- 担当の question への返事は `orca orchestration reply --id <msg> --body …`
- `--id` に渡せるのはメッセージの id (`msg_…`) だけ。担当の名前を渡すと `Message not found` で落ちる (一覧のチケットの `--reply-to` も同じ)

## 窓口の受信箱を読む
- 1 つのセッションが窓口になれる Run は 1 つ。読むのは `orca orchestration check --run <run> --json` → 処理 → `--ack <deliveryId>`
- 監査役が数えるときは `orca orchestration inbox --limit 1500 --full --json`
- 担当は窓口の連絡を `orca orchestration check --wait` で待たない
- ほかの窓口へ送るときは `orca orchestration send --to run:<run_id> --subject "<件名>" --body "<本文>"` (件名が無いと送れない)

## 担当を消す
- `orca worktree rm --run-hooks`

## 親を付け直す
- `orca worktree set --worktree path:<担当> --parent-worktree path:<窓口>`

## 本人の画面で開く
- 本人の画面は Orca のタブ。`orca tab create --worktree path:<作業場所> --url <URL>` で開く。ログインの要るページを開く引き渡しのスクリプトがレイヤーにあれば (`tools.handoff` と値 `handoff`)、その書き方 (`handoff.usage`) で開き、終わりの合図 (`handoff.ok`) を確認する
- 開くボタンは、いつも `orca worktree activate --worktree <作業場所>` で本人の画面をその worktree へ移してから `orca tab switch --page <browserPageId> --worktree <作業場所> --focus` でタブを切り替える (タブの切り替えだけでは worktree が移らない)。activate が失敗したら、画面のサーバーが窓口へ通知 `OPEN-NOT-MOVED` を送る (タブは切り替えたが、本人の画面がその worktree へ移っていない。窓口は本人の画面がどこを出しているかを確認、 worktree を移して開き直す)
- Orca のタブでは .md からコピーできない。人に貼る文はチケットのコピーのボタン (acts の copy) で渡す
- 本人が Orca のどの幅でダッシュボードを見るかは、個人のレイヤーの決まり

## 担当の選択肢に答える
- 担当のタブに選択肢のウィンドウが出て止まっていると、send は届かない。窓口から `node layers/runtime/chat-answer.mjs <sessionId> '<answers JSON>'` で答える (窓口の coord のフォルダで。Orca のセッションの中なら本体の場所は自分で引く)
- answers の形: `[{"questionId":"q1","optionIds":["q1:choice-1"]}, {"questionId":"q2","optionIds":[],"other":"自由記述"}]`
- 許可の確認のウィンドウには答えない。本人にタブで答えてもらう

## 担当のチャットを読む
- `layers/runtime/chat-tail.mjs <sessionId> <件数>` (読み取りだけ)

ダッシュボードの画像を Orca のウィンドウいっぱいに出す (`orca_image.py`・`image_window.d/`、macOS だけ): `python3 orca_image.py build` で組み立てる (swiftc)。組み立てていなければ、画像はページの中で広がる。
