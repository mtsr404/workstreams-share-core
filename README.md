# workstreams

大きな取り組みを、複数の AI の担当に分けて並行で進めるためのスキル。1 つの AI のセッションが**窓口**になり、担当の質問・計画・進捗を一か所に集め、持ち主の人 (**本人**) に判断が要るものだけをダッシュボードの一覧に出す。本人が一覧で答えると、窓口と窓口のスクリプトがその答えを原文のまま担当へ渡し、担当が作業を続ける。

- エントリーポイント: 議事録・メモ・会話から、やること・決めたこと・宿題を出典つきで拾い、地図 (目的地と決めること) にする
- 担当: 地図の決まったチケットごとに git worktree とエージェントのセッションを作り、取り決めの文を渡して働かせる
- 窓口: inbox を読み、地図と本人の過去の答えで決まるものは自分で答え、残る判断だけを一覧に出す。承認が出たら担当に実行させる
- 作業の記録: 誰かが動かすべきタスクを 1 か所 (中央の記録) に持ち、タスクが抜ける・放置される・閉じ忘れるのを監視する
- ダッシュボード: 本人が見る一覧 (「あなたがやること」)・担当の状態・作業の記録・スレッド・統計
- 監査役: 一覧のチケットが本人の指摘に沿っているかを監視、ずれを窓口に返す担当

窓口と担当が読む決まりは [core/SKILL.md](core/SKILL.md) と [core/references/](core/references/)。言葉の意味 (一覧・作業の記録・承認の要る操作・確認・窓口に頼むこと・手順・`.scratch/`) は core/SKILL.md の「用語」。

## 要るもの

- Python 3 (窓口のスクリプト・ダッシュボード・監視。標準のライブラリで動く)
- POSIX の OS (macOS・Linux)。監視が PC の負荷 (`os.getloadavg`)・シグナル (`SIGUSR1`)・`/` で始まる絶対パスを前提に動く
- git。コアの前提で、無いと動かない。担当ごとに git worktree を分け、閉じる前に未コミットと push していないコミットを確認、閉じる担当のブランチの跡を reflog で読む。コアは git のコマンドを直に流し、その出力 (`status --porcelain`・commit の 1 行目・reflog) を読む
- Node.js 24 以上 (中央の記録 `core/central/`。場所は環境変数 `COORD_CENTRAL_NODE` (中央を動かす node だけを替える。いちばん強い) > 環境変数 `COORD_TOOL_NODE` > レイヤーの値 `tools` の `node`)
- 入っていれば使うもの: ffmpeg・ffprobe (チケットに付けた動画が再生できる形かを確認、GIF にする。無ければそのチェックをしない)、Pillow (ダッシュボードでチケットのファイルを小さな絵にする。無ければ絵を出さない。コアのテストの一部も使う)
- 実行環境・エージェント・コードホスト・PC のアダプターが使うもの (例: 実行環境の CLI・エージェントの CLI・コードホストの CLI) は、各アダプターの README に書く

## 5 つのレイヤー

このリポジトリはコアと、外側の仕組み (実行環境・エージェント・コードホスト・PC) ごとのアダプター (adapter) を持つ。製品と持ち主のレイヤーは、使う人が自分で書き、このリポジトリの外に置く。

```
public/                         このリポジトリ
  core/                         1. コア: 窓口と担当と本人の間の仕事の渡し方
    SKILL.md  references/       一般の決まり (誰の・どの製品の・どの仕組みのものでもない)
    scripts/                    CLI と coord-template (窓口のフォルダに写すもの)
      tests/                    コアのテスト (scripts/tests/)。試しのアダプターは scripts/tests/fakes.py
      coord-template/           窓口のスクリプト・ダッシュボード・監視
        runtime.py machine.py codehost.py agent.py   インターフェース (ports)
        layers.py               レイヤーの値とアダプターを読むインターフェース
    central/                    中央の記録 (TypeScript)
  runtime/                      2. 実行環境 (と、その下の PC・コードホスト)
    orca/                       実行環境 Orca
    macos/                      PC macOS
    github/                     コードホスト GitHub
  agent/                        3. エージェント
    claude-code/                Claude Code
  tools/assemble.py             組み立て
(このリポジトリの外)
  <プロジェクトのレイヤー>/     4. プロジェクト: 製品の値と決まり
  <個人のレイヤー>/             5. 個人: 持ち主の値と好み・決まりの経緯
```

| 種類 (kind) | 置くもの | 置かないもの |
|---|---|---|
| core | どの持ち主・製品・実行環境・エージェントでも成り立つ渡し方 (作業の記録・一覧のチケット・答えの中継・担当の状態・チェックの枠構築・画面) | 特定の実行環境・エージェント・コードホスト・OS の名前・コマンド・記録の形、特定の人の好み、特定の製品の流れ |
| runtime | 担当の worktree ・セッション・メッセージ・inbox・本人の画面の、特定の実行環境でのやり方 | 人・製品の情報 |
| machine (runtime の下) | 常駐・PC の起動時刻・ブラウザ・ファイルの一覧・コンテナの、特定の OS でのやり方 | 人の好み |
| codehost (runtime の下) | PR・CI・既定のブランチの、特定のコードホストでのやり方 | 製品のリポジトリ名 |
| agent | 特定のエージェントの会話の記録の形・ツール名・フックの入出力・LLM の呼び方・モデル名 | 人・製品の情報 |
| project | 製品の値 (リポジトリ・リリースの流れ・承認の種類・社内の語)、その製品だけのチェックと決まり、どのアダプターを使うか | 持ち主個人の好み |
| personal | 持ち主の値 (使うプログラムの場所・時刻・画面の幅)、持ち主の好みから来たチェックと決まり、決まりの経緯、どのアダプターを使うか | — |

迷ったときの基準: そのコード・決まり・チェックは、別の実行環境・別のエージェント・別の製品・別の持ち主のどれでも、そのまま成り立つか。成り立たない部分は、それを成り立たなくさせているレイヤーへ、振る舞いごと移す。

## インターフェース (ports)

コアは外側を、`scripts/coord-template/` の直下のインターフェースのモジュールだけを通して呼ぶ。

| インターフェース | 頼むこと |
|---|---|
| `runtime.py` | 担当のセッションと worktree の一覧、inbox を読む・送る・返事する、本人の画面で開く、会話に実行環境が入れる文の見分け、アカウントの使用量と週の利用枠 (アカウントの切り替えを持つ実行環境) |
| `machine.py` | 常駐の仕組み、PC の起動時刻、ブラウザ・ファイルの一覧・既定のアプリで開く、クリップボード、コンテナ、プロセスの一覧と環境変数、PDF を絵にする、ページを撮る、毎日決まった時刻に流すコマンド (入れ方の `tools/install.py schedule`) |
| `codehost.py` | PR の一覧と内容、PR のチェック、ワークフローの回、既定のブランチ、ブランチの最近のコミット、PR の URL と番号の書き方、文を外へ送るコマンドの見分け |
| `agent.py` | LLM に 1 回答えさせる、モデルの強さの名前、会話の記録の保存先と読み方、動いているエージェントのプロセス、ツールの名前、セッションの始まりの種類、使用量の閾値、フックをエージェントの設定に足す (入れ方の `tools/install.py`) |
| `layers.py` | 値 (`value(鍵, 既定)`・`values(kind)`・`impl_value(名前)`・`note(名前)`・`scripts_word()`・`role_word(鍵)`・`heading_mark()`・`renamed_fields(種類, 記録)`)・アダプター (`impl(kind)`・`module(kind, name)`・`present(kind)`)・使うプログラムの場所 (`tool(name)`)・フォルダ (`registry_dir`・`registry_files`・`registry_path`・`skill_dir`・`skill_path`・`doc_dir`・`rule_files`・`pc_state`・`tool_roots`)・担当のブランチの頭 (`branch_prefix`) |

インターフェースの関数は、`layers.impl('<種類>')` に同じ名前の関数があればそれを呼び、無ければ一般の既定 (空・None・何もしない) を返す。何を渡し何が返るか、アダプターが無いときにどうなるかは、各関数の docstring に書いてある。

## 組み立て

動くスキルは、コアと選んだアダプターとレイヤーを 1 つのフォルダにまとめて作る。

```bash
python3 tools/assemble.py --out <フォルダ> \
  [--runtime orca] [--machine macos] [--codehost github] [--agent claude-code] \
  [--project <プロジェクトのレイヤーのパス>] [--personal <個人のレイヤーのパス>] [--clean]
```

- 名前 (例 `orca`) はこのリポジトリの中のアダプターを指す。パスを渡せば、そこにあるアダプター・レイヤーを使う
- どれも省ける。省いた種類があると、コアはその種類の無い一般の形で動く (その種類の機能は出ない)
- プロジェクトと個人のレイヤーの `layer.json` に `"adapters": {"runtime": "orca", ...}` を書けば、コマンドで指していない種類はそれを使う (コマンドの指定が優先)

組み立てたフォルダの形:

```
<フォルダ>/SKILL.md  references/  scripts/  central/     コア
<フォルダ>/README.md                                       公開の README (登録できる名前の一覧。コアのテストも読む)
<フォルダ>/scripts/coord-template/layers/<種類>/          アダプターとレイヤーの動くファイル (impl.py・layer.json・values.d/ などの *.d/・*.sh・*.mjs・*.js)
<フォルダ>/SOURCE・layers/<種類>/SOURCE                    組み立てた元の場所とバージョン (commit の番号・commit していない変更の有無)
<フォルダ>/layers/<種類>/                                  アダプターとレイヤーの文書 (README.md・rules/・lexicon.json・tests/・hooks/ など)
```

フォルダをエージェントのスキルのフォルダに置くか、そこへのリンクを張って使う。窓口のスクリプトは `scripts/new-coord.sh` で窓口ごとにコピーして使う (core/SKILL.md の「3. 窓口のスクリプトを用意する」)。

中央の記録の依存を、組み立てた後に 1 回入れる。入れないと、作業の記録を書く所で中央が起動できずに落ちる (コアのテストも同じ):

```bash
cd <フォルダ>/central && npm ci
```

テスト:

```bash
cd <フォルダ> && python3 -m unittest discover -s scripts/tests -p 'test_*.py'              # コア
cd <フォルダ> && python3 -m unittest discover -s layers/<種類>/tests -p 'test_*.py'        # アダプター・レイヤー
```

コアのテストは試しの値と試しのアダプターで動くので、アダプターもレイヤーも無い組み立て (`--out` だけ) でも通る。

コアのテストの `scripts/tests/test_layer_check.py` は、組み立てたフォルダの `layers/<種類>/lexicon.json` を全部集めて、コア (レイヤーの文書・フック・見た目の比較の基準の画像・開発の記録 `refactor` と、同梱のアダプターを名前で並べて紹介する根の `README.md` を除く) とコアのテスト・中央のテストに `scripts/layer_check.py` を流す。組み立てたレイヤーの語がコアに出ていれば落ちる。語の一覧を持つレイヤーを 1 つも組み立てていなければ飛ばす。当たっても一般の行は `scripts/tests/layer_allow.json` に理由つきで並べる。

## 入れ方と更新 (受け取った人)

このリポジトリを clone した人は、`tools/install.py` で入れ、毎日新しいバージョンにそろえる。手で組み立てる (上の「組み立て」) 必要は無い。

```bash
git clone <このリポジトリ> ~/src/workstreams
git clone <プロジェクトのレイヤーのリポジトリ> ~/src/workstreams-project       # 渡されていれば
cd ~/src/workstreams
python3 tools/install.py init --personal ~/workstreams-personal [--project ~/src/workstreams-project]
#   個人のレイヤーのフォルダが無ければサンプル (examples/personal) が写る。layer.json を自分の値に直す (キーの意味は examples/personal/README.md)
python3 tools/install.py update            # することを並べる
python3 tools/install.py update --apply    # 入れる
python3 tools/install.py schedule          # 毎日 08:30 に update --apply を流す (--at HH:MM で時刻を替える)
```

- update --apply は、clone を取り直し (`git pull --ff-only`)、バージョンが変わっていれば別のフォルダに組み立て、中央の記録の依存を入れ、テストを流してから、スキルの場所 (個人のレイヤーの `skill_dir`) のリンクを付け替える。テストが落ちれば入れ替えず、今のバージョンが残る
- 付け替えた後に、フックをエージェントの設定に足し (無いものだけ。書く前の設定は記録する)、窓口の登録簿にある窓口のスクリプトを新しいバージョンにそろえて起動し直す
- スキルの場所に本物のフォルダがあれば上書きしない。clone をローカルで変えていれば取り直さない。どちらも止まって理由を出す
- 前のバージョンは 2 つまで残る。`python3 tools/install.py rollback` で 1 つ前へ戻す (次の update --apply で最新に戻る)。今のバージョンと設定は `python3 tools/install.py status`
- 毎日の実行の記録は `~/.workstreams-install/update.log`、最後のテストの記録は `last-test.log`。終わりの行が `UPDATE_FAILED` なら理由が同じ行にある
- 要るもの: 上の「要るもの」(Python 3・git・Node.js 24 以上)。毎日の実行は PC のアダプターの常駐の仕組みに載せる (無い PC では、crontab に足す 1 行を出す)
- Linux と Windows: 同梱の PC のアダプターは macOS 用だけ。Windows では WSL2 の Linux の中で clone して入れる (コアは POSIX の OS が要るので、Windows のままでは動かない)。init は macOS 以外ではサンプルから PC のアダプター (`machine`) を外す。外しても窓口のダッシュボードと監視は nohup で起動し、`schedule` は crontab に足す 1 行を出す (WSL2 では cron が動いているかを確認する)。PC のアダプターが受け持つこと (常駐の再起動・ブラウザで開く・プロセスの一覧) はコアの既定になる

## アダプターの書き方

アダプターは 1 つのディレクトリ。組み立てで `--<種類> <パス>` に渡す。

- `impl.py`: インターフェースの関数のうち、その仕組みでできるものを同じ名前で実装する。無い関数はコアの既定になる
- `layer.json`: その仕組みの値 (CLI の名前・コマンドの書き方・見分ける正規表現・言葉)。キーを読むのはそのアダプターの `impl.py` だけにし、コアにはインターフェースの関数で渡す
- シェルのスクリプトが読む値と関数 (`*.sh`)、そのほかのスクリプト (`*.mjs` など)
- `README.md`: その仕組みでのやり方。コアの文書は「実行環境の手順の「<節>」」のように、README のセクションの名前で指す。今あるセクションの名前は [runtime/orca/README.md](runtime/orca/README.md) と [agent/claude-code/README.md](agent/claude-code/README.md) を見る
- `rules/<コアの文書の名前>.md`: その仕組みに結び付いた決まり (下の「レイヤーの決まり」)
- `tests/`: アダプターのテスト

例は [runtime/orca/](runtime/orca/)・[runtime/macos/](runtime/macos/)・[runtime/github/](runtime/github/)・[agent/claude-code/](agent/claude-code/)。

## プロジェクトと個人のレイヤーの書き方

- `layer.json`: 値。プロジェクトならリポジトリ (`repos`)・本人の背景と知っている語・チケットに付ける動画の型、個人なら使うプログラムの場所 (`tools`)・ブランチの頭・登録簿のフォルダ、どちらも使うアダプター (`adapters`)
- `values.d/<コアのモジュール名>.json`: モジュールごとの値 (優先の種類・承認の種類・時刻・幅など)。同じキーは `layer.json` より勝つ
- `impl.py`: そのレイヤーのチェックとアダプター。関数を置き、下の「登録できる名前」に並べる。プロジェクトのブランチの名前 (`BASE_BRANCH`・`SHARED_BRANCHES`) などの値もここに置く (「登録できる名前」の後の値の一覧)。コアは自分のチェックとレイヤーのチェックの両方を流す
- `lexicon.json`: コアに出てはいけないそのレイヤーの語 (製品名・人の名前・お客さま・使う仕組みの名前)。組み立てると `layers/<種類>/lexicon.json` に入り、コアのテスト `scripts/tests/test_layer_check.py` が集めて `scripts/layer_check.py` に渡す。コアに出ればテストが落ちる (上の「組み立て」のテスト)。アダプターも同じ形で持つ (例 [runtime/github/lexicon.json](runtime/github/lexicon.json))。リポジトリに入れない語 (人や取引先の名前) は、隣の `lexicon.local.json` に同じ形で置くと合わせて読む
- `rules/<コアの文書の名前>.md`: レイヤーの決まり
- `history/`: 決まりができた経緯 (いつ・誰が・なぜ)。コアには一般の理由だけを書く
- ダッシュボードの画面を別のアプリに埋め込むときは、画面の読み込みより先に `window.coordExtensions` を置く (画面の拡張のインターフェース。内容は `dashboard/index.html` の `coordExt` の説明: 動画を GIF で出す `videoAsImage`・スレッドの答えをそろえる `threadView`・スマホの幅で上のバーの更新時刻を隠す `compactHeader`)。コアの画面はレイヤーの名前を知らず、このインターフェースだけを見る

### コアの設定のキー

コアが読む値のキー。プロジェクト・個人・アダプターのどのレイヤーの `layer.json`・`values.d/` に置いてもよい。長い文 (LLM へのプロンプトなど) は `values.d/<鍵>.txt` に、正規表現は `values.d/patterns.json` に分けて置ける。コアは全部の種類を順 (runtime・machine・codehost・agent・project・personal) に重ねて読み、同じキーは後の種類が勝つ (`layers.value`)。どれも無ければ一般の既定で動く。キーごとの細かい意味は、それを読むモジュールの頭か関数の docstring にある。

- 作業の記録と担当: `decisions_checked_word` (本人の決定を決定の記録 (decisions.json) と突き合わせた一覧の言い方。既定「確認した」)・`child_load_max` (担当 1 つに持たせる仕事の数の上限。既定 1)・`ledger_id_pattern` (議事録の突き合わせの表でタスクの id と読む形)・`ledger_steward` (作業の記録の担当の名前。作業の記録の見直しと夜の整理を受ける)・`ledger_sections_without_mover` (動かす人を持たなくてよい作業の記録の区分)・`owner_banned_words`・`owner_banned_styles` (担当の coord-checkpoint check だけが使う、持ち主が過去に禁止した語 [{pattern, why}] と、読み手に渡す禁止の見せ方の文の並び。coord_child_checks)・`op_guard_model` (閉じる・済みにする・先へ送る操作の直前の確認に使うモデル。強さか名前。無ければモデルで判定しない)・`op_guard_model_2` (要求を済みにする操作で、1 段階目が止めると答えたときだけ読む 2 段階目のモデル。無ければ 1 段階目の答えで決める)・`op_guard_stop_ops` (要求の済みのほかで、判定が食い違いと言えば止める操作の並び。「ledger done」の形の 2 語。無ければ記録だけ)・`op_guard_log_only_types` (要求を済みにする操作で、判定が当てても止めずに記録だけにする型 (A・B・C) の並び。止めた後に書き直さずに通した回が多い型を下げる。無ければ全部止める)・`op_guard_done_example`・`op_guard_done_rules` (要求を済みにする操作の質問の、型 A の例の文と、この仕組みの決まりの行の並び。検証のブランチ・本番・端末の呼び名などプロジェクトに固有の行)・`self_limit_wait_words` (タスクの待つ相手「外の出来事・人」の名前に使わせない、AI の側の都合の語の正規表現。無ければ見ない)・`ledger_central_home` (中央の記録のデータの保存先。環境変数 `COORD_LEDGER_HOME` > config の同じキー > この値 > 既定 `~/.workstreams-central`。ポートはレイヤーの値でなく、環境変数 `COORD_LEDGER_PORT` > config の `ledger_central_port` > 4795)・`priority_order` (チケットの優先の種類と並び)・`important_tags` (重要さの向きの区分。先頭が「どの向きにも効く」)・`off_area_stages_extra`・`continuing_stages_extra`・`scope_stages` (製品の流れの段階。scope_stages は「変えないもの」を求める段階)・`scope_parts` (「変えないもの」のチェックで、本人の言葉が指す範囲として確認させるもの。既定「どの画面・画面のどの部分・誰のための話か」)・`stage_colors` (画面の段階の色。コアの既定の色 `dashboard/server.py` の `DEFAULT_STAGE_COLORS` に重ねる)・`approvals`・`approval_moments` (承認の種類 (`coord-checkpoint` の `--approval` に書ける種類) と、種類ごとの時点)・`ordered_approvals`・`ordered_item_words` (窓口が決めた順番の表 (`coord.py merge-order`) で、担当に順番を見せ、答えの後に順番が来たら通知する承認の種類と、題・決めること・選択肢の名前に当てる正規表現の並び。無ければ見せも通知もしない。`coord_ask_gates`)・`ordered_merge_unclear` (PR を入れるコマンドのうち、番号を読めない書き方に当てる正規表現の並び。当たれば番号を書かせる)・`ordered_merge_repo` ({name, origin, written, mark, command, prose}。順番の表のリポジトリの名前と、origin の URL・コマンドに書いた名前を読む正規表現、名前を書く欄に当てる正規表現、マージのコマンドの範囲と、その中の本文・題 (読まずに外す) の正規表現。別のリポジトリへのマージは順番を見ない。無ければ全部見る)・`merge_batch` ({command, max, runner}。順番の来た PR から、窓口が承認されたコミットを書いた PR を max 本まで 1 つの組にし、runner の担当 (無ければ先頭の PR の担当) に command を流させる。値が無ければ 1 本ずつ)・`ordered_base` (順番の表で守る、PR を入れる先のブランチ。無ければ全部)・`open_target_approvals` (本人が PR やページを開いて手を動かす承認の種類の並び。文にある PR・URL を開くボタンが無ければ止める。`coord_item_checks.open_target_missing_errors`)・`ordered_merge_commands` (順番の表で番が来るまで担当に打たせない、PR を入れるコマンドの正規表現の並び。最初の括弧が PR の番号。`coord_send_guard.merge_order_refusal`)・`ordered_refusal_words` (承認のチケットの選択のうち、入れてよいと読まない言葉の正規表現の並び。当たる PR は順番で飛ばす。`coord_ask_gates.approves`)・`merge_approval_words` (PR を入れることまで承認した答えかを、チケットの題・決めること・進め方・選んだ選択肢から見分ける正規表現の並び。この値があると、入れるコマンドの直前に、入れるコミットを本人の承認が指すコミットと照らす (coord_approved.py)。無ければ照らさない)・`self_service_work` (担当が自分でできるので、窓口に頼む連絡を止める作業の正規表現の並び。`coord_send_guard.self_service_refusal`)・`heavy_approvals` (本人の一覧の並びで、重い列に入れる承認の種類。既定 `design`。`coord_todo_cmd.lane`)・`repos` (リポジトリの別名 → リポジトリ)・`child_repo` (担当を作るコマンドの `--repo` の既定)・`project_name` (止まっている行の分けに渡すプロジェクトの名前)・`retro_command` (担当を閉じる前に流す振り返りのコマンド。空なら求めない)・`tools_fixer` (窓口のスクリプトの修正を受ける担当の呼び名)・`item_id_heads` (ほかの窓口がチケットの id に付ける頭)・`keep_reason_when`・`keep_reason_example` (チケットを並べて戻すときの `--keep-reason` の言い方)・`thread_generic_stems` (スレッドをつなぐときに見ない語)・`stack_up_command` (コンテナのまとまりを再開させる手順)・`load_high_ask` (PC の負荷が高いとき、重い処理を消す・止める前に聞く相手。既定「本人」)・`ci_watch_script`・`ci_watch_quiet` (プロジェクトの CI 待ちのスクリプトと、通知しない行。`scripts/coord-ci-watch` の頭)・`child_compact_lines` (担当の会話が要約された後の案内に足す行の並び。要約で抜けやすいプロジェクトの今の手順を書く)
- 承認の種類: コアが一般に持つのは `external_send`・`design`・`none` (`coord_checkpoints.GENERAL_APPROVALS`)。ほかの種類 (計画の承認など) はレイヤーの値 `approvals`・`approval_aliases` (1 つの承認に 2 通りの書き方があるとき → そろえる種類。同じ PR に、同じ種類の承認を聞く 1 枚がもう出ているかを見るとき)・`approval_moments` で足す。計画のチェックのような製品のチェックの値は、それを登録するレイヤーの決まりに書く (コアは読まない)
- エントリーポイント (議事録とチャット): `intake_times` (読み直す時刻。config が勝つ)・`intake_steward`・`intake_worker` (議事録の担当)・`intake_sources` (読むもの)・`minutes_place`・`doc_url_format` (議事録の保存先の呼び名と、文書の id から開く URL の形)・`minutes_table_example` (突き合わせの表のサンプル)・`minutes_next_steps_name` (会議の自動のメモの、やることのセクションの名前)・`chat_name`・`chat_words` (チャットの呼び名)・`outgoing_channels` (人に送る文の出典に数えるやりとりの場所)・`chat_search_example`・`origin_sources` (出所に数える会やサービスの名前。チャンネルの書き方 (例 `#\S+`) もここに置く)・`context_rule_since`・`pushback_pattern` (トピックに文脈の行を書かせる決まりを始めた時刻と、差し戻しのコメントの言い方)・`topic_research_format` (議事録のトピックの詳細調査の結果の書き方を、担当へ頼む文に埋める。既定「1 行目に要点を 1 文。続けて見出しごとの短い箇条」)・`topic_choice_labels` (議事録のトピックのボタンの呼び名。既定は「後で見る」「対応済みにする」「見送る」「自分で進めている」「自分の作業でない」)・`topic_assignee` (トピックを足す先・調査する先として窓口への通知に書く呼び名。既定「担当」)
- 本人の要求 (coord_requests): `request_skip_sections` (要求に数えない作業の記録の区分)・`later_release_paths` (ここを変える PR は、入っただけでは使う人に届かない道)・`request_go_extra` (作る・入れると決めた選択の言い方に足す正規表現)・`asked_again` (本人の聞き直しの言い回し)・`request_masks` (頼んだことの進みの画面で伏せる名前の型。[[正規表現, 置き換え], ...]。お客さまの名前など)
- PR とチケットの注意: `own_pr_authors` (作業の記録で持つ PR を作る人。無ければ全員。config が勝つ)・`page_url_patterns` (本人が触るページの URL の形の並び)・`handoff_urls` (実行環境の handoff スクリプトを経由して開く URL の形。正規表現。PR 環境など。当たる開く先はチケットの open の kind browser では足させず、どの担当のチケットからでも窓口の worktree のタブで開く)・`view_urls` (本人のブラウザでなく実行環境の画面で開く外のサイトの形。正規表現。PR のページなど。当たる開く先は kind browser では足させず、前から kind browser で載っているチケットも実行環境の画面で開き、画面には kind url として渡す)・`login_urls` (handoff スクリプトがログインを受け持つサイトの形。正規表現。この値があれば、どれにも当たらないサイトは handoff スクリプトなしで開く)
- 時刻: `morning_hour` (朝の始まり)・`night_tidy_at`・`night_report_at`・`night_until` (夜の整理。config が勝つ)・`request_daily_hour` (毎朝の要求の数)・`words_followup_hour`・`words_sample_weekday` (本人の言葉の送り直しと抜き取り)・`unowned_prs_hour` (担当の無い PR の通知)・`stall_sweep_slots` (止まっているタスクの見直しの時刻。無ければ自動では流さない)
- 本人の画面と言葉: `owner_view_px`・`owner_screen_px`・`visual_widths` (本人が見る幅と、見た目の比較の幅)・`browser_profile` (本人のブラウザの設定。config が勝つ)・`scripts_word` (窓口のスクリプトの呼び名。`layers.scripts_word()`)・`owner_relay_marks`・`owner_text_marks` (本人の文の頭に付く文字列)・`owner_asked_for_choices` (本人が選択肢で聞いてと頼む言い方)・`after_reboot_relays` (再起動の後に確認する、ダッシュボードの外から答えが届く道)
- 担当と窓口の呼び名・見出しの文字列: `role_words` (`{"child": <担当の呼び名>, "parent": <窓口の呼び名>}`。担当・窓口・本人に出す文の中の担当と窓口の呼び名と、フックや監視がその文を見分ける正規表現の語。`layers.role_word('child')`・`layers.role_word('parent')`。既定「担当」「窓口」)・`heading_mark` (コアが説明の頭に書き、読むときに飛ばす見出しの文字列。`layers.heading_mark()`。既定 `##`。画面は ダッシュボードのサーバーが渡すこの値で見出しを描く)
- 前のバージョンの記録の欄の名前: `old_field_names` (`{記録の種類: {前の名前: 今の名前}}`。記録の種類は `item` (一覧のチケットと担当の下書き)・`live` (`live.json` の担当ごとの状態)・`owner_words` (本人の言葉の記録 `owner-words.jsonl` の行)。コアはこの表で読み替える仕組み `layers.renamed_fields` だけを持ち、前の名前を知らない。前のバージョンの記録を持つ持ち主のレイヤーに置く)
- チェックと判定の文の材料: `ask_hold_words` (担当の質問に「まだ答えではない」とすぐ返す語を増やす正規表現の一覧。確認の環境の呼び名などを書く)・`reading_owner_role`・`reading_problems`・`reading_rename_example`・`reading_identifier_examples`・`reading_identifier_mistranslation`・`owner_context_and_words` (読みのチェック)・`note_check_owner_role`・`note_check_replace_example`・`note_check_house_rules` (本人の言葉を渡す補足の確認)・`outgoing_range_example` (人に送る文の読んだ範囲の例)・`owner_role`・`rejection_whats`・`rejection_reason_hints` (差し戻しの分け)・`outside_people`・`outside_people_key`・`outside_people_role` (止まっている行の分けで、窓口が動かさないほかの人)・`owner_words_judge_examples` (本人の言葉の判定の例)・`pc_screenshot_px` (画面のモックを撮るパソコンの幅)・`title_boilerplate`・`ship_now_pattern`・`attachment_exts`・`demo_recorder`・`owner_decision_ask` (送る文で本人の判断を求める言い方)・`urgent_anyway` (「窓口に頼むこと: なし」の status でも窓口の inbox に届ける言い方)・`asked_again` (本人が聞き直した言い方)・`night_item_why_owner` (夜の整理の結果のチケットの、本人に聞く理由)・`machine_words` (`{鍵: 言い方}`。PC の言葉 (`machine.word` のキー) をアダプターより優先して替える。製品の開発の環境で起きることなど)・`injected_prefixes_extra` (実行環境の外 (前のバージョンの窓口など) が担当の会話に入れる文の頭の並び。本人の発言に数えない)・`rejection_audit_kinds` (本人の差し戻しの理由 → 同じ意味の監査の種類。コアの既定 `coord_rejections.SAME_AUDIT_KIND` に重ねる)・`child_idle_reuse_rule` (手の空いた担当の通知に足す、別の作業を回すかの持ち主の決まりの文。無ければ言わない)
- コアの一般の既定を替える値 (無ければ括弧の中の既定): `intake_rows_per_hour` (議事録の突き合わせの表の、会議 1 時間あたりの行の下限。5)・`intake_not_needed_max_share` (表の「行は不要」の上限の割合。0.5)・`disk_clean_command`・`disk_clean_gib` (PC の空きがこの GiB を切ったら聞かずに流す片付けのコマンド (引数の並び) と、その線。無ければ流さない)・`load15_high`・`load15_high_for_s` (PC の負荷の 15 分平均の目安と、それを超えて続いたら通知する秒数。20・1800)・`main_branches` (git の既定のブランチの名前の並び。`main`・`master`)・`video_remake_command` (再生できない動画の作り直しの例として出すコマンド。入っていれば使う ffmpeg の書き方)・`retro_files` (振り返りの文書の保存先の形の並び。`{dash}` (dashboard/)・`{child}` (担当の名前)・`{above}` (窓口のフォルダの 2 つ上のフォルダ) を埋める。`{dash}/retro-{child}*.md`)・`retro_output` (振り返りの結果を残すフォルダの呼び名。無ければフォルダを言わない)・`coord_side_wait_extra` (担当の外の待ちと読む言い方に足す正規表現。窓口のスクリプトの直し待ちは、呼び名 `scripts_word` から「<呼び名>の直し」を作って読むので書かなくてよい)・`note_check_house_name`・`note_check_together_words` (本人の言葉を渡す補足の確認に渡す、製品の呼び名と、ひと続きの話だと分かる言い方の例)・`owner_words_place` (本人の発言を集める場所の呼び名。会話)・`child_worktree_parent` (担当の worktree を並べるフォルダ。窓口の worktree の隣で、そこに無ければ見つからない)・`queued_max` (作業中の担当へ実行環境の待ちに積む送りの数の上限。1。超えた分は窓口の側で送信キュー、手が空いたら監視がまとめて届ける。作業中の相手に積めない実行環境では 0)・`audit_kinds` (監査役が差し戻しを分ける種類の並び。`coord_common.AUDIT_KINDS`)・`rejection_reasons` (本人の差し戻しを分ける理由の並び。`coord_rejections.REASONS`)・`fix_check`・`fix_check_done`・`fix_check_short`・`fix_evidence` (修正の行の確認の仕方の言い方。`coord_common.fix_word`。既定「直ったかを確認」・「何で確認したかと結果」など)・`font_stack` (画面の書体の並び。無ければページの既定の system-ui)・`rejection_colors` (統計の画面の差し戻しの理由の色の並び。理由の並びの位置で塗る)・`dev_server_patterns` (本人の画面のポートで立てるのを止める開発のサーバーを見分ける文字列。正規表現の並びで、コアの一般の文字列に足す)・`shared_process_patterns` (kill の相手に入ったら止める、この PC の全員が使うアプリのプロセス。コマンドの行に当てる正規表現の並び。全部のレイヤーの分をつなぐ)・`container_command_names` (コンテナの中で流すコマンドの名前。後ろの kill を見ない)・`agent_temp_patterns` (エージェントの一時フォルダの形。1 つ目の括弧が、作業フォルダの道の英数字でない字を - に替えた名前)・`busy_load_per_cpu` (1 分平均が CPU の数のこの倍を超えたら PC が混んでいると見て、ダッシュボードを再起動しない。2.0)・`draft_due_s` (下書きに置いてからこの秒数で窓口の待ちに数えて通知する。1800)・`disk_low_gib`・`disk_critical_gib` (PC の空きの目安 (GiB)。下回ると DISK-LOW、下の目安でもうすぐ満杯と言う。30・10)・`container_idle_after_s`・`container_warn_ratio` (`coord-resources` がコンテナのまとまりを止めてよいと見る、動いていない秒数と、メモリの使用の割合の目安。7200・0.85)・`ledger_stale_days` (タスクを最後の動きから何日で放置に数えるか。中央の記録の起動の引数 `--stale-days` に渡す。14)・`minutes_words` (議事録と見る語に足す語の並び。コアの語は 議事録・ミーティング・会議・メモ)・`pr_waits_beyond` (途中のブランチに入っただけの PR を、その先へ届くのを待つと書いたカードの待ちを、まだ正しい待ちとする [{"base": ブランチ, "wait": 正規表現}]。担当の報告の「窓口に頼むこと」に書いた、その先へ届くのを待つ依頼も、報告から 24 時間は窓口の待ちに数えない。無ければ入った PR の待ちは全部古いと出し、報告の依頼も数える)・`queue_turn_wait_extra` (担当どうしの片側だけの待ちから外す順番待ちの言い方に足す正規表現。順番に並ぶ作業の名前を使う言い方。コアは「番 … の次・の後」だけを見る)・`backchannel_words` (出所のラベルから会議の文字起こしを開くとき、これらの語だけでできた発言を相づちとして出さない語の並び。`coord_origin_context.BACKCHANNEL_WORDS`)・`worktree_generated` (閉じた担当の worktree を消すとき、残っていても消してよい生成物の形 (fnmatch。リポジトリの一番上からの相対の道) の並び。`coord_worktree_gc.GENERATED` に足す)・`minutes_table_columns` (会議の文字起こしが読めないときに出す、議事録の要約の表の列の見出し {"at": 時刻, "who": 話し手, "said": 原文の要所}。`coord_origin_context.TABLE_COLUMNS` に足す)
- 試し: `test_home_links` (`scripts/run-tests.sh` が一時のホームに本物へのリンクで見せる、読むだけのフォルダのホームからの道の並び。無ければ何も見せない)
- 言語: `language` (担当の文の待ち・急ぎ・止める指示などを見分ける言い回しの表 `lang_<言語>.py`。既定 `ja`。`en` もある。ほかの言語はレイヤーのフォルダに同じ名前のファイルを足す)
- 試しのチェック: `check_trials`・`check_adopted`・`check_baseline` (試しのチェックの一覧。欄は references/tooling.md の「試しのチェック」)・`trial_max_days` (足した日から期限までの日数の上限。既定 14)
- チェックの強さ: `check_levels` (`{検査の名前: "block" か "warn" か "off"}`。一覧のチケットのチェックごとに、止める・注意だけ・出さないを選ぶ。チェックの名前は関数の名前。秘密の値のチェック `secret_errors` は替えられない)・`commit_permit_answers` (どの答えならコミット・push を許せるか。止める文に出す。既定「PR・配布」)
- 一覧のチケットの欄: `folded_item_fields` (チケットのカードで畳んで出す、行の並びの欄 `[{field, title, short}]`。`short` の語の後ろの 16 進の頭 6 字を見出しに添える。無ければ出さない)
- 一覧のチケットの差し戻し: `reject_presets` (チケットのカードの差し戻しのボタンを押すと出る、理由の行の並び。持ち主の言い方で書き、先頭を目立たせる。理由を押すと「差し戻し: <理由>」をコメントとして送る。無ければ差し戻しのボタンを出さない)。`reject_guides` (`{理由: 文}`。その理由で差し戻したコメントを担当へ渡すとき、文の後ろに読み方として添える。無ければ添えない)
- CI の費用: `ci_cost` (`{owner, name, label, rate, unit, round, show_rate}`。組織 `owner` の CI の費用を、ダッシュボードの上のバーに小さく出す。`name` は説明に書く名前、`label` はバーに出す短い名前、`rate` は 1 ドルの換算、`unit` は額の後ろの単位、`round` は丸めの単位、`show_rate` は換算を説明に書くか。無ければ出さない。`coord_ci_cost`)
- 一覧が空のときの絵: `empty_art` (画像の URL。`http(s):`・`data:image/`・`/` で始まるもの。無ければ線の汎用の形 (丸の中のチェック))
- チケットの題の頭の名前: `title_places` (題を書く AI が選ぶ、画面・機能・仕事の名前の並び。無ければ AI が本文から付ける)
- チケットの平文の塊の線: `item_block_max_chars` (担当がチケットを出す前に止める、本文・確認したこと・灰色の欄で、太字の頭・空行・箇条書きで区切られない塊の字数の上限。既定 200)
- 変更の行数の数え方: `line_counts` (`{base, test, tool, skip}`。base は比べるブランチ、ほかは、テスト・スクリプト・数えないファイルに当てる正規表現の並び。この値があると、コミットを見せているチケットの本文の下に、変更 1 本ごとの足した行・消した行を出す。`coord_lines`)
- 人の入力を待つ画面の見分け方: `human_wait_kinds` (`{name, pattern, how}` の並び。画面の文に pattern が当たれば、通知 HUMAN-WAIT にその名前と片付け方 how を書く。無くても通知は出る)
- 灰色の字の欄の線: `gray_text_limits` (`{how_chars, how_sentences, option_chars, option_sentences}`。how と選択肢の説明が超えると一覧に出す前に止める線。既定は `coord_item_checks.GRAY_TEXT_LIMITS` の 60 字・1 文・60 字・2 文)・`how_old_tail_heads` (以前のスクリプトが how の末尾に書き足した段階の見出しの並び。その見出しから後ろは線に数えない)
- 本人の言葉の引用の見分け: `owner_quote_allow` (`coord_owner_quotes` が引用と見なさない決まった言い回しの正規表現の並び。`coord-decision mark --in` の行の見分けに使う)
- 使用量: `account_daily_limit_pct` (1 日で 1 アカウントが使ってよい割合。無ければ鳴らさない)
- 文を AI に読ませるチェックを、書いた側の下書きのチェックで流す: `draft_readings` (`PUBLISH_ERRORS` のうち、`coord-checkpoint check` で読ませて注意として返す物の名前の一覧。無ければ、一覧に出すときにだけ読ませる)
- チェックの順と注: `child_warnings` (通知するだけの注意 (`ITEM_WARNINGS`) の中から、担当の `coord-checkpoint check`・`ask` にも見せる物の名前の一覧。無ければ見せない)・`check_order` (`{登録の一覧の名前: [検査の名前, ...]}`。コアとレイヤーのチェックを流す順。`coord_item_checks.check_order`)・`<関数の名前>_note` (チェックと通知の文の決まった所に足す注。`layers.note`。例 `minutes_unread_notification_note`・`done_pr_gate_note`・`approvals_find_caller_note`・PC の空きが無くなったときの通知の `host_alerts_disk_full_note`)・`ask_ui_words`・`stop_words` (`[[一般の言い方, そのレイヤーの言い方], ...]`。エージェントのフックの止める文を、そのレイヤーの言い方に置き換える。フックの `_hook.reword`)
- フォルダ (個人のレイヤーから読む): `tools` (使うプログラムの場所)・`registry_dir` (窓口の登録簿のフォルダ)・`pc_state_dir` (窓口どうしで共有する PC 全体の記録の保存先)・`skill_dir` (スキルのフォルダ)・`branch_prefix` (担当のブランチの頭)・`tool_roots` (持ち主のスキル・フックのフォルダ)
- 見た目の比較の基準のフォルダ: どの種類のレイヤーも `visual-baseline/` (`<幅>.png`) を持てる。後ろの種類 (personal・project・agent…) から順に探し、どこにも無い幅はコアの `scripts/visual-baseline/`。`coord_visual.py accept` はある中で最も後ろの種類のレイヤーへ書く

#### 窓口の設定 (config.json) のキー

窓口ごとの設定。窓口のフォルダの `config.json` に置き、`scripts/new-coord.sh` が作り、窓口のスクリプトが書き足す。上の「コアの設定のキー」と同じ名前のキー (`intake_times`・`night_tidy_at` など) は、config の方を先に読む。

- 窓口: `title` (取り組みの題。画面の見出し)・`coordinator_label` (画面に出す窓口のセッションの呼び名)・`coordinator_worktree` (窓口の worktree)・`run_id` (実行環境で窓口の inbox を指す id。窓口の宛先 `run:<run_id>` と登録簿のファイルの名前)・`port` (ダッシュボードのポート)・`runtime_cli`・`runtime_app` (実行環境の CLI とアプリの場所。実行環境のアダプターが読む)・`owner_names` (画面と文に出さない本人の名前の並び)・`archived_coords` (前に同じ取り組みを受け持った窓口のフォルダの並び。担当の持ち主を引くときに一緒に見る)
- 担当: `children` (まだ閉じていない担当 → worktree とセッション)・`child_areas` (担当 → 受け持つ範囲。`send --area` の確認)・`child_reports` (true なら担当の進捗を inbox でなく `coord-report` で受ける)・`auditor` (監査役の担当の名前)・`script_fixers` (窓口のスクリプトを直す担当の名前の並び。前の名前 `tool_children` も読む)・`status_children` (区切りの通知を「窓口に頼むこと」の行なしで受ける担当の名前の並び)・`child_hosts` (別の機械で動く担当 → `{host: 実行環境で機械を選ぶ名前, dispatch: 立てたときの担当の id (窓口はこの id 宛てに送る), session: 担当の端末・セッションの名前 (children の値と同じ。担当が窓口へ送る連絡はこの名前で届く), path: その機械の worktree のパス}`。`child add --host --dispatch --remote-path` が書き、`child archive` が外して、外したカードの `host` に残す。実行環境のアダプターが、送り・様子・会話の読みをその機械へ振り分ける)・`tool_worktrees` (窓口の下にあるが担当ではない worktree の名前の並び。`resume` の担当の突き合わせから外す。例: 順番の確保専用の worktree)・`token_due` (担当の会話の大きさの目安を、エージェントのアダプターの既定 `agent.usage_limits` に重ねて替える)
- フォルダ: `skill_dir` (スキルのフォルダ。new-coord.sh が書き、担当に渡すコマンドと文書の道の元になる)
- 作業の記録: `ledger_sections` (作業の記録の区分 → 呼び名)・`ledger_steward` (作業の記録の担当)・`fix_section` (修正のタスクを入れる区分)・`told_since` (伝わっていない結果を数える起点の日 YYYY-MM-DD。これより前に閉じた要求は `request gaps` と REQUEST-GAPS で数えない。無ければ全部数える)・`ledger_central_home`・`ledger_central_port`・`ledger_central_root` (中央の記録のデータの保存先・ポート・コードの場所。`new-coord.sh` が `ledger_central_root` を書く)
- エントリーポイントと夜の整理: `intake_times`・`intake_steward`・`intake_sources`・`topics_dir` (議事録のトピックのフォルダ)・`night_tidy_at`・`night_report_at`
- 一覧とチェック: `priority_order` (優先の種類と並び)・`reading_check` (true なら読みのチェックを流す)・`note_check` (true なら本人の言葉を渡す補足を確認する)・`domain_docs` (担当の応答の終わりの確認に抜き書きして添える文書 `[{path, heading, git_ref?, file?}]`)・`browser_profile` (本人のブラウザの設定。レイヤーの値より先に読む)
- フォルダとスクリプト: `tools` (使うプログラムの場所。個人のレイヤーの `tools` より先に読む)・`branch_prefix` (担当のブランチの頭。同じく先に読む)・`coord_resources` (窓口どうしでメモリを融通するスクリプトの場所)
- 受け方 (前のバージョンとの互換。下のセクション): `flow`・`route`・`coord_queue`

#### 環境変数

窓口のスクリプト・監視・テストが読む環境変数。どれも省ける。中央の記録の CLI と起動が読む環境変数 (`WS_HOME`・`WS_URL`・`WS_TOKEN` など) は [core/central/README.md](core/central/README.md)。

| 変数 | 内容 |
|---|---|
| `COORD_CENTRAL_NODE`・`COORD_TOOL_NODE` | 中央の記録を動かす node の場所 (上の「要るもの」) |
| `COORD_CENTRAL_ROOT` | 中央の記録のコードの場所。config の `ledger_central_root` より先に読み、どちらも無ければスキルのフォルダの `central/` |
| `COORD_LEDGER_HOME`・`COORD_LEDGER_PORT` | 中央の記録のデータの保存先とポート (「コアの設定のキー」の `ledger_central_home`) |
| `COORD_REGISTRY_DIR` | 窓口の登録簿のフォルダ。個人のレイヤーの `registry_dir` より先に読む |
| `COORD_LAYERS_DIR` | レイヤーのフォルダ (既定は `coord-template/layers/`)。テストで試しのレイヤーを差すとき (`layers.py`・`layers.sh`) |
| `COORD_DASH_DIR`・`COORD_HOOK_STATE_DIR` | 窓口の `dashboard/` と、フックの状態のフォルダ。テストで仮のフォルダを差すとき |
| `COORD_PYTHON` | この PC で使う python。窓口にコピーする .py の 1 行目 (#!) になる (`new-coord.sh`・`update-coord.sh`)。レイヤーのシェルでも決められる (`layers.sh`) |
| `COORD_SESSION_ID` | 担当・窓口のセッションの id を入れる環境変数の既定の名前 (インターフェース `runtime.session_env`。実行環境のアダプターが自分の名前に替える) |
| `COORD_AUTO_SEND` | 監視とダッシュボードが立てる。この間に流れる `coord.py send` は自動の送りで、窓口の返事に数えない (手で立てない) |
| `COORD_VISUAL_SKIP` | 空でなければ、`update-coord.sh --apply` が見た目の比較を流さない |
| `COORD_SERVICE_LABEL` | PC のアダプターが、常駐に載せたプロセスに渡す載せた名前。常駐から起きたかの見分けに使う (`machine.launched_by_service`) |

#### 前のバージョンとの互換

前のバージョンの窓口のスクリプトで作った窓口が、今のバージョンのスクリプトでも動くように残している値。新しく作る窓口では書かなくてよい。

- config の `flow` (`legacy` か `events`。既定 `legacy`): `events` は、担当の question・status を inbox でなく受付の記録 (events.jsonl) で受ける前のバージョンの窓口。その窓口では担当の送りのフックが、inbox への送りを記録に残る道へ振り替える
- config の `route` (`shadow` か `live`。既定 `shadow`): 担当の質問を窓口のスクリプトが自分で一覧に出すかどうか。`shadow` は振り分けを記録するだけで今の流れのまま、`live` は振り分けどおりに出す (core/references/coordinator-rules.md の「受け方 (config の route)」)
- config の `coord_queue` (`live` のときだけ): 窓口が応答を終えるたびに、キューの先頭を 1 件渡す
- config に `coordinator_worktree` が無い古い窓口: 窓口のフォルダの場所 (worktree の `.scratch/` の下) から worktree を見つける
- PC のアダプターの `KIND_ALIASES`: 前のバージョンのチケットの開く先の種類を今の名前で読む
- `scripts/coord-flag`: 前のバージョンの窓口の担当が打つエントリーポイント (作業列に積む書き方)。何も読まず、今の送り方 (区切りの通知) を標準エラーに案内して止める (終わりの値 1)
- スクリプトの外から使われる名前: `scripts/coord_report.py` の `REGISTRY` (登録簿の `*.json` の glob。使う時に構築する)・`find_child`、`coord-template` の `coord_common.file_lock`・`read_json`・`write_json_atomic`。窓口の外のフック (応答の終わりを確認するフック・約束を拾うフックなど) が窓口のフォルダから読み込むので、名前と引数を変えない
- `coord.py` が受けて何もしない引数: `todo add --base`、`todo publish --answer`・`--after-reread`・`--urgent`、`broadcast --all-reason`、`send --queue`、`send` と `relay` の `--about`・`--not-merge`・`--point`・`--points-of`・`--now`、`send --direction-ok`・`--design-approved`。前のバージョンの窓口が打つ引数で、打っても落ちないように受けて捨てる
- `scripts/coord-checkpoint` が受けて何もしない引数: `list` の `--moment`・`--base`・`--owner-load-now`・`--owner-load-after`・`--decides-on`・`--area`・`--approval-reason`、`check` と `ask` の `--prior-ok`。前のバージョンの窓口が担当に案内した書き方のままでも止めないため
- 前のバージョンの記録の欄の名前と前のバージョンの引数の名前 (実行環境の言葉の入った名前): コアは知らない。前のバージョンの記録を持つ持ち主のレイヤーが、値 `old_field_names` (読み替えの表。上の「コアの設定のキー」) と登録 `COORD_COMMANDS` (前のバージョンの引数を今の引数と同じ送信先で足す) で読む
- config の `tool_children` (今は `script_fixers`。両方読む。`coord_roles.script_fixers`)
- 前のバージョンの窓口のフォルダのために残す道: `restart.sh` が pidfile を書かない前のバージョンの監視 (`sync_live`) を探して止める道、`dashboard/server.py` が前のバージョンの `stats.json` (`tiles` の無いもの) でもレイヤーの欄を出す道、`coord_wake` が `coord_movers` の無い古いフォルダで持っているタスクの確認を飛ばす道
- `scripts/update-coord.sh` が古い config に `ledger_sections` を補う: 作業の記録の区分がコードに書いてあった頃の窓口の config には区分の並びが無いので、入れ替えのときに今の `state.json` の作業の記録の区分の名前から書き足す
- 画面のサーバーの `/api/chat` (窓口とのやりとりの組。`coord_chat.view()` と、組ごとの差し戻しのラベル `flags` (`coord_chat_flags.view()`)): 画面の「窓口とのやりとり」のタブと、レイヤーのスクリプト (画面のコピーを外へ送るものなど) が読む。レイヤーが読む `/api/<名前>` が画面のサーバーか中央の記録にあることは `scripts/tests/test_layer_api_routes.py` で確認する
- `coord-resources status --json` のキー (`stacks`・`project`): 各窓口にコピーした前のバージョンの `coord_common` が読むので変えない

`coord_common` と `coord.py` は、分けたモジュールの名前も `coord_common.<名前>`・`coord.<名前>` で引ける。窓口のスクリプトとテストの共通のエントリーポイントなので、互換ではなく今の形として残す。

### 登録できる名前

レイヤーの `impl.py` は、次の名前に関数や値を並べる。コアは、どのレイヤーの同じ名前も種類の順 (runtime・machine・codehost・agent・project・personal) につないで使う。どれも省ける。1 つのレイヤーの関数が落ちても、ほかの登録とコアの流れは止まらない (コアは登録の関数を `layers.guarded` で包んで呼び、落ちた登録は飛ばして標準エラーに 1 行出す。コアのテストが全部の名前で確認する)。

| 名前 | 内容 | 読むコア |
|---|---|---|
| `ITEM_ERRORS` | チケットだけを受け取る、止めるチェック | `coord_item_checks.item_errors` |
| `PUBLISH_ERRORS` | 一覧に出す・出し直すときの止めるチェック (チケットと、名前で受け取る文脈 `CTX_KEYS`) | `coord_item_checks.publish_errors` |
| `ITEM_WARNINGS` | 止めない注意 | `coord_item_checks.item_warnings` |
| `CHECK_MARKS` | `((止めた文の頭の文字列, 理由の名前), ...)`。止めた回数を数える見分け | `coord_item_checks.check_marks` |
| `CHECK_LEVELS` | `{検査の名前: 'block' か 'warn' か 'off'}`。登録したチェックの強さの既定 (書かなければ注意)。持ち主は値 `check_levels` で替えられる | `coord_findings.level` |
| `PHRASES` | レイヤーの `lang_<言語>.py` に置く言い回しの表 `{鍵: 正規表現}`。コアの同じ言語の表のキーを置き換える | `coord_lang.phrases` |
| `REMAKE_ERRORS` | 本人がコメントを返したチケットを一覧へ戻すときに求めるもの ((チケット, 本人のコメント, 答えの番号) → 文の並び) | `coord_item_checks.remake_after_comment_errors` |
| `DRAFT_FIELDS` | 担当の下書きに足す欄 `((欄の名前, 説明), ...)`。`coord-checkpoint list` が `--<欄>` (下線はハイフン) の引数を足し、チケットのその欄に入れる。コアの欄と同じ名前は足さない。例: 製品の計画のチェックが読む計画の宣言の道 | `coord_checkpoint.py` (`coord-checkpoint list`) |
| `DRAFT_FILLS` | 担当の下書きを残す前にチケットを書き足す関数 (チケット → 書き足したなら通知の文、無ければ None)。例: 製品のチェッカーの要約を how に入れる | `coord_checkpoint.py` (`coord-checkpoint list`・`check`) |
| `ASK_FILLS` | 担当の下書きがチェックを通り、一覧に出る直前に 1 回だけ流す書き足しの関数 ((チケット, 名前付きの path・root・dash・child・name) → 担当へ伝える文か None)。時間や費用のかかる物はこちらに置く。例: AI に読ませて、題のすぐ下の枠 (欄 `callout` = `{title, rows}`) を付ける | `coord_checkpoint.py` (`coord-checkpoint ask`) |
| `EDIT_RULES` | `{検査の名前: (関わる欄, 前からの欠けでも返す欄)}`。書き換えのときの掛け方 | `coord_item_checks.edit_errors` |
| `WRITTEN_TEXT_ERRORS` | 窓口・担当が書いて残す文 (タスク・カード・チケットの文・応答の終わり・窓口へ送る文) の止めるチェック。引数は文 | `coord_item_checks.written_text_errors` |
| `RELAY_TEXT_ERRORS` | 窓口が担当へ送る文の止めるチェック。引数は文と、本人の答えを渡すか | `coord_item_checks.relay_text_errors` |
| `REJECTED_ITEM_ERRORS` | 本人の差し戻しが続いた担当のチケットのチェック | `coord_item_checks.rejected_item_errors` |
| `OPEN_QUESTION_ERRORS` | 同じ担当のほかの開いた質問と並べて出すときのチェック | `coord_item_checks.open_question_errors` |
| `CHILD_DRAFT_ERRORS` | 担当の下書きだけに掛けるチェック | `coord_item_checks.child_draft_errors` |
| `REASON_LABELS` | `{理由の名前: 画面に出す言葉}` | `coord_todo_cmd` (publish-blocks) |
| `COORD_COMMANDS` | `coord.py` にコマンドを足す関数 (引数はコマンドの部品 `sub`。コアのコマンドの既定は `coord.subcommand_parser` で引いて替えられる) | `coord.py` |
| `ON_ANSWERS_PROCESSED` | 本人の答えを処理した後に呼ぶ関数 | `coord_relay_cmd` |
| `ITEM_PINNED` | 一覧の先頭に置くチケットを選ぶ関数 | `coord_todo_cmd`・ダッシュボード |
| `REMOTE_WORKTREE_RM` | 外した別の機械の担当の worktree を消す関数 ((担当, `{host, dispatch, path}`) → (消したか, 文))。最初の 1 つだけを使う。無ければ消さずに 1 行出す | `coord.remove_remote_worktrees` (`child archive`) |
| `WORKTREE_IN_USE` | 片付ける前に、その worktree の作業がほかの所で続いているかを見る関数 (worktree の道 → 残す理由か空)。落ちたときも消さない | `coord_worktree_gc.in_use` |
| `WORKSPACE_PLACEMENT` | 窓口が、この機械に worktree を増やす前に流す判定 ((`{name, repo, elsewhere}`, 窓口のフォルダ, cwd) → 止める理由か None)。別の機械に増やすものと、窓口でないセッションには掛けない | `coord_send_guard.workspace_placement_refusal` |
| `REMOTE_MODEL_COUNTS` | 窓口の PC に会話の記録が無い別の機械の担当のチケットについて、使ったモデルを数える関数 ((config, 担当, since, until) → (本体, 下請け) か None)。本体が空でない最初の答えを使う | `coord_models.remote_counts` (一覧のモデルの欄) |
| `PATROL_FINDINGS` | 定期チェック (`coord.py patrol`) に足す見出しと行。属性 `after` に見出しの頭を置くと、その見出しのすぐ後ろ (コアの見出しを全部並べた後に差し込むので、どのコアの見出しも指せる。無ければ末尾) | `coord.py` |
| `DUE_NOTICES` | 監視が毎分流す通知。関数は `(state, notified, now_s)` → `(件名, 本文)` か None。属性 `receiver` (受ける担当の窓口の設定のキー。例 `'auditor'`) と `after` (コアの通知の名前。その通知のすぐ後ろに送る) を置ける | `sync_notices.layer_notices`・`place_layer_notices` |
| `WATCH_STEPS` | 監視の 1 周の手順に足す、引数なしの関数 (通知は自分で `notify_coordinator` へ送る)。属性 `after` にコアの手順の名前 (`notify_due`・`watch_comments`・`watch_neglect`・`notify_unowned_prs`・`watch_folded`・`audit_watch`) を置くと、そのすぐ後ろで流れる (無ければ 1 周の終わり)。会話や記録を読んで数えるだけの手順は、属性 `apart = True` を付けると別のプロセス (`sync_counts`) で流れ、監視を待たせない | `sync_live.run_watch_steps` |
| `OWNER_TEXT_FIXES` | 本人に見せる文を直す関数 | `coord_common` |
| `ROW_KEEPS_WAITING` | タスクを PR が入っても閉じずに待たせる判定 | `coord_common` |
| `CHECK_SOURCES` | 入っている全部のチェックのページ (checks.html) に行を足す関数 ((続きの記録, 数え始めの日, 今日) → {places, rows, rules}) | `coord_checks.build` |
| `STATS_TILES` | 統計のページに足す欄を作る関数 | `coord_stats.layer_tiles` |
| `EVENT_KINDS` | 受付の記録 (events.jsonl) に足す出来事の種類 | `coord_events` |
| `APPROVAL_MOMENT_GUESSES` | 承認の欄の無いチケットの、承認の時点を見分ける関数 | `coord_checkpoints` |
| `SHOWN_TEXT_SCRUBS` | 本人に見せる文を直す関数 (文 → 直した文) | `coord_turn_rules.scrub` |
| `INTERRUPT_NOTES` | 窓口・担当のセッションに本人の文が届いたときに添える文を作る関数 (届いた文 → 添える文か None)。何を止める指示と読むかを足す | `coord_turn_rules.interrupt_note` |
| `STOP_MISREAD_CHECKS` | 応答の最後の文が「止められた」と読み違えて終えようとしているのを差し戻す関数 ((最後の文, 本人の文の一覧) → 差し戻す文か None) | `coord_turn_rules.stop_misread` |
| `WORD_CLOSE_CHECKS` | 本人の発言を片付いた状態にする前のチェック ((発言の文, 片付いたと記録するときのメモ) → 止める理由の文か空)。`coord.py words mark --state handled` が止める | `coord_owner_words.close_errors` |
| `WORKSPACE_SHAPE_CHECKS` | 担当の worktree の崩れ (製品の流れに固有のもの) を足す関数 ((worktree の行 (`runtime.workspace_rows` の形), ブランチの PR [{number, state, base}], `default_of(path)`) → [崩れの文]) | `coord_wake.shape_problems` |

値 (`layers.impl_value(名前)` で読む。後のレイヤーが勝つ): `approval_carries` (関数 (PR の番号, 本人の見たコミット, 新しいコミット) → 真なら承認を引き継ぐ、偽なら聞き直す、None なら比べられない。無ければ、見せたコミットと同じ物だけを通す。`coord_approved`)・`approval_covers_docs` (関数 (PR の番号, コミット, 承認のチケット) → 真なら、コミットの記録が無い承認でも、テストと文書だけの変更として入れてよい。無ければ通さない。`coord_approved`)・`no_ask_refusal` (関数 (ルールの名前, PR の番号, コミット) → 聞かずに入れるルールに当たらない理由。当たれば None。無ければ名前だけを見る。`coord_ask_gates`)・`MOMENT_NAMES` (承認の時点の名前 → 文)・`WORK_STAGES` (作業の段階のタグ)・`SHARED_BRANCHES` (みんなで使うブランチ)・`BASE_BRANCH` (担当がブランチを切る元のブランチ。担当へ回す前に、済んでいそうなコミットを探すブランチでもある。無ければリポジトリの既定のブランチ)・`PR_WAIT_EXTRA` (タスクが PR を待つ言い方に足す正規表現)・`UNWRAPPED_LINE_HEADS` (本人に見せる文で折らない行の頭の正規表現)・`MERGE_HOLD` (PR の番号 → 入れる先が今締められている理由の文か空、の関数。理由がある間、監視は PR の順番の通知を送らず、担当のマージと `merge-order --state go` も断る)・`WRITTEN_TEXT_REWRITE` (文 → (言い換えを替えた文, [(前, 後)])、の関数。担当と窓口がやり取りする文を送る前に `coord_rewrite.rewrite` が使う。数字・コミット・承認の言葉が変わる替え方は、使わずに元の文を送る)・`WRITTEN_WORDS_HELP` (引数なし → 書くと止まる語の言い換えの表、の関数。`coord-report --help` と `coord-checkpoint --help` の最後に出る)・`PR_CREATE_ERRORS` ((worktree の中の場所, 題, 本文のファイル, 別の PR にする理由) → ([(チェックの呼び名, 直すこと)], 見られなかったチェックの呼び名の並び)、の関数。`coord-report check-pr` が、PR を作る前に呼ぶ)。

アダプターの関数 (`sync_notices` が `layers.impl_value` で読むので、どのレイヤーに置いてもよい。後のレイヤーが勝ち、無ければその通知を出さない): `minutes_documents` (引数なし。議事録の保存先にある会議の議事録 [(日付, 題, 文書の id)]。読まれていない議事録の通知)・`today_calendar` (引数は日。その日の予定の題と時刻。材料の読み直しの通知に添える)。

議事録を読むアダプターの関数 (`coord_intake` が `coord.py intake done --minutes` で読む。無ければ議事録を読まずに突き合わせの表だけを確認する): `minutes_doc_id` (議事録の URL か id → 文書の id か None)・`read_minutes` (文書の id → 本文か None)・`find_minutes` (語 → 題か本文にその語を含む議事録の文書 [(日付, 題, URL)] か None。ショートカットなどのコピーは返さない。カードの出所のラベルで、コピーの頭に URL の無い議事録の元を題で探すのに使う)・`minutes_read_error` (引数なし。読めなかったときの文)・`minutes_next_steps` (本文 → 本文にある次の作業の箇条)・`minutes_hours` (本文 → 会議の長さ。時間)。

インターフェースのモジュール (`runtime.py`・`machine.py`・`codehost.py`・`agent.py`) がアダプターから読む関数と定数 (`WORDS` など) は、各インターフェースの docstring に書いてある。主なもの:

- `runtime.py`: 関数 `pattern(key)` (アダプターの `pattern`) のキー `message_id` (受信箱のメッセージの id の形)・`message_id_issued` (受信箱が付けた id の狭い形。担当の質問を片付けるときに id を確認する)・`message_id_written` (担当が文に書いた id。文の中から探すので、ほかの語に当たらない形)・`command_failed` (コマンドの出力が失敗を表す書き方。フックの `_hook.ran_ok` が読む)・`ask_sent`・`send_or_reply`・`handed_to_owner`・`owner_view_checked`・`notice_line` (送った・引き渡したの跡の見分け)・`mock_shown` (画面を本人の画面に開いて見せる話。見せるのに画像が要るチケットの見分け)。関数 `word(key)` のキー (`message_id`・`ask_kind` など。既定はインターフェースの表 `runtime.WORD_DEFAULTS` の 1 か所に置き、呼ぶ側は既定を書かない)。関数 `agent_conversation_id(cfg, sid)` (実行環境のセッションが今使っているエージェントの会話の id。 worktree を共有する担当の会話の記録を絞る)。関数 `send_command(cfg, sid, command, timeout)` (セッションのエージェントにコマンドを今すぐ送る。本人の答え待ちに入った担当へ会話の要約を送る `coord_compact`)。関数 `delivered_message(text)` の返す `is_reply` (前の連絡への返事か。アダプターが件名などの形で決める)・`worktree_path_pattern` (担当の worktree の道を見つける正規表現。アダプターに無ければ空で、 worktree を道から見分けない)。関数 `image_window(user_agent)`・`start_images()`・`show_images(base, frames, at, item, save_dir)`・`image_notes()` (ダッシュボードの画像を実行環境のウィンドウいっぱいに出す。アダプターに無ければページの中で広げる。item はウィンドウで付けた注釈の行き先のチケットの id で、ウィンドウを閉じると `image_notes` が注釈を返し、ページがそのチケットのコメント欄に足す。save_dir はマークを付けた画像を置く場所)。関数 `remote_worktrees(cfg)` (別の機械の worktree の一覧 [{host, path, parent, has_session}]。`resume` が、parent が窓口の worktree のものを窓口の担当に数える)。関数 `remote_session_keys(cfg)` (別の機械で動く担当 (config の `child_hosts`) のうち開いているものの集合。`read_open_session_keys` が足す。送り・様子・会話の読みは、アダプターの `send_to_session` などがセッションの id で見分けてその機械へ振り分ける)。関数 `hold_question(cfg, message, body, sender, timeout, runner)` (担当の質問に、答えではない保留の文を返す。後から本当の答えを返せる送り方で送る。アダプターに無ければ返さない)・`auto_answers(cfg, message)` (その質問に、実行環境が窓口の名前で「自分で決めてよい」の文を出し、`hold_question` で止められるか。偽なら保留の文を返さない。アダプターに無ければ偽)・`not_answer_prefixes()` (実行環境が窓口の名前で質問の返事として自動で出す文の頭。アダプターの `NOT_ANSWER_PREFIXES`。窓口の答えと数えない)。エージェントのアダプターのテストが使う関数 `delivered_text`・`send_line`
- `machine.py`: 関数 `process_ages(run)` (動いているプロセスの [(動いている秒, コマンド)])・`process_started_s(pid, run)` (プロセスの起動の時刻)、定数 `WORDS` の `container_alert` (コンテナが応答しないときの通知の名前。件名 `<大文字>-DOWN` と、PC 全体の通知の記録のキーの頭)・`disk_full`・`service_boot_when` (再起動の通知で常駐の仕組みの前に置く、立ち上げたきっかけの言い方。既定は空) など
- `codehost.py`: 定数 `PR_MARK` (文の中で PR の番号の前に付ける記号。インターフェース `pr_mark`。無ければ「#」。文から PR を拾うときと、担当に書かせる・本人に見せる PR の書き方に使う。作業の記録の中の PR の形はコアの内部の形「#<番号>」で、この記号によらない)、関数 `branch_commits(path, branch, limit=, run=, timeout=)` (worktree のリポジトリで、フォルダのブランチの最近のコミット [{sha, day, subject}]。担当へ回す前に済んでいそうな作業を探すときに読む。無ければコミットは見ない)、PR の欄 `body` (本文)、関数 `word(key)` のキー `pr_merged`・`pr_open`・`pr_closed` (PR の状態の呼び名)
- `agent.py`: 関数 `ask` (LLM に 1 回答えさせる)・`model_counts` (worktree の会話の記録で、ある間に応答したモデルの数。チケットの上に出すモデル `coord_models`)・`model_label` (モデルの短い呼び名)・`lite_models` (軽いモデルの呼び名の正規表現)・`context_size` (会話の記録の最後の応答が読んだ文脈の大きさ)・`session_transcripts` (worktree を共有する担当の会話の記録を会話の id で探す)・定数 `COMPACT_COMMAND` (会話を要約にするコマンド。インターフェース `compact_command`。無ければ要約を送らない)・`subprocess_env` (常駐の監視からエージェントの CLI を呼ぶときの環境)、定数 `WORDS` の `usage_window` (アカウントの利用枠の期間の呼び名) など

### レイヤーの決まり

コアの文書 `<名前>.md` (SKILL.md・references/*.md) に、レイヤーは `rules/<名前>.md` で決まりを足す。組み立てると `layers/<種類>/rules/<名前>.md` に入る。

- コアの文書と同じセクションの見出し (`## …`) で書く。窓口と担当は、コアのセクションを読むときに同じ見出しのレイヤーのセクションを一緒に読む
- コアの文の「(レイヤーの決まり)」「レイヤーの値 <名前>」は、レイヤーが値や使うものを決める所。取り決めの文 (references/child-protocol.md) の「(レイヤーの決まり)」は、窓口が担当に渡すときに `rules/child-protocol.md` の同じ番号の行で埋める
- レイヤーだけの機能の手順は、コアの文書に無い名前のファイルで rules/ に置いてよい
- 読み方の全体は [core/SKILL.md](core/SKILL.md) の「手順と決まりの読み方」

## このリポジトリに入らないもの

- プロジェクトのレイヤー (製品の名前・リポジトリ・社内の人・お客さま・リリースの流れ・製品のチェックと決まり)
- 個人のレイヤー (持ち主の名前・PC のプログラムの場所・好み・決まりの経緯)
- 窓口ごとのフォルダ (`config.json`・`dashboard/` の記録・本人の答え)。窓口の worktree の `.scratch/` (作業メモの保存先。git に入れず、チケットの証拠にしない) に作られる
- 中央の記録のデータ (フォルダは個人のレイヤーか config で決める)
- キー・トークン・パスワード

`public/` のどのファイルも、外側のレイヤーを名前で指さない。人・会社・製品の情報がコアに入っていないかは `scripts/layer_check.py` が補助で見る (語の一覧は組み立てたレイヤーの `lexicon.json` をコアのテストが集めて渡すので、コアには語を置かない)。
