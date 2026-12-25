# 中央の記録

窓口の作業の記録 (`state.json` の `ledger`・`ledger_done`) の正本を持つ常駐のプログラム。作業の記録を使う側 (`scripts/coord-template/ledger_central.py`) は、`state.json` を書く前に書き換えた作業の記録をここに渡し、ここが作り直した作業の記録を書く。

ここが守ること:

- タスクを消させない。開いたタスクが `state.json` から消えていたら戻す (閉じるのは `ledger_done` へ移すときだけ)
- 閉じ方と証拠の無い閉じ方を受け付けない。`verified` (何で確認したか)・`pr_merged` (PR の番号と入った日付)・`dropped` (本人の要求に結ばれたタスクは本人の発言の出典、ほかは窓口の理由) のどれか
- 本人の要求 (窓口の `requests.json`) を受け取り、要求・結果・要求からタスクと出典への結び付きを表に持つ。要求は消させない (書こうとした `requests.json` に無い要求は戻す)。結び付きは、外した記録 (要求の `unlinked`。理由・誰が・時刻を持つ) のあるものだけ外し、古いバージョンを書き戻されても付け直さない。要求の待つもの (`waits`) は id ごとに新しい方を残す。構造の図は `references/request-flow.svg` (組み立てたフォルダの `references/`)
- 開いたタスクの放置を数える (動いている証拠の無いタスク・見直しの時刻を延ばすだけのタスク・最後の動きから決まった日数 (既定 14 日。起動の引数 `--stale-days` か環境変数 `WS_STALE_DAYS` で替える) 動いていないタスク・子が全部閉じたのに閉じていない親)
- タスクごとに、足した・変えた・渡した・閉じた・取り下げた・戻したを、誰が何時にしたかを出来事として残す

決まりの本体は `src/core/domain/ledger.ts` (値だけの関数)。タスクの記録と出来事は `src/core/domain/row.ts`。要求の決まりは `src/core/domain/requests.ts`。

## 動かし方

Node.js 24 以上だけが要る (TypeScript をビルドせずに実行する。DB は Node の組み込みの SQLite)。

```
node src/daemon/main.ts --home <フォルダ> [--port 4795] [--stale-days 14] [--exit-with-parent]
```

フォルダは `--home` か環境変数 `WS_HOME`。放置に数える日数は `--stale-days` か環境変数 `WS_STALE_DAYS` (引数が勝つ。どちらも無ければ 14)。

フォルダに置くもの:

| ファイル | 内容 |
|---|---|
| `db.sqlite` | タスクの記録 (`tasks`)・出来事 (`events`)・作業の記録ごとの記録 (`ledger_books`)・主体 (`actors`)・本人の要求 (`request_books`・`requests`)・要求とタスクと出典の結び付き (`request_links`。種類 word・item・child・ledger・pr)・結果 (`results`)・要求の出来事 (`request_events`) |
| `ledger.token` | 窓口のトークン。無ければ起動のときに作る (持ち主だけが読める) |
| `daemon.json` | 待ち受けの場所 (`url`・`port`・`pid`) と起動した時刻 (`startedAt`) |
| `daemon.lock` | 同じフォルダで 2 つ目を起動させないロック |
| `daemon.log` | 中央の出力。中央は書かず、起動した側 (`ledger_central.py`) が標準出力と標準エラーをここへ向ける |

普段は作業の記録を使う側が、動いていなければ起動し、コードが変わっていれば起動し直す。`--exit-with-parent` は、起動した親が居なくなったら終わる (テストが立てる試しの中央に付ける)。

## API (HTTP、127.0.0.1 だけ)

どれも `Authorization: Bearer <トークン>` が要る。作業の記録を読み書きできるのは、窓口 (front) と持ち主 (owner) の主体だけ。今の中央が起動のときに登録するのは窓口のトークン (`ledger.token`) だけで、持ち主のトークンを作るエントリーポイントはまだ無い (主体の種類としてだけある)。`book` はどの作業の記録か (作業の記録を使う側のフォルダの場所)、時刻は作業の記録を使う側の時計の `YYYY-MM-DD HH:MM`。

| API | すること |
|---|---|
| `GET /api/whoami` | トークンの主体 |
| `POST /api/ledger/prepare` | 書き換えた作業の記録 (`incoming`) を確認し、作り直した作業の記録と、確定に使う `token` を返す。記録はしない。まだ取り込んでいない作業の記録なら 409 `needsImport` (書き換える前の作業の記録を `previous` に付けて依頼し直す) |
| `POST /api/ledger/commit` | 確認した書き換えを記録する。確認した後に作業の記録が変わっていれば 409 (`conflict`)、覚えていなければ 409 (`unknown`) |
| `POST /api/ledger/sync` | 確認して、すぐ記録する |
| `GET /api/ledger/copy?book=` | 中央にある作業の記録のコピー |
| `GET /api/ledger/rows?book=` | タスクと、記録の ID・開いているか・最後の動き・閉じ方・親 |
| `GET /api/ledger/history?book=&id=&limit=` | タスクの出来事 |
| `POST /api/ledger/check-close` | その閉じ方と証拠で閉じられるか (`requested`: 本人の要求に結ばれたタスクか。既定は結ばれたタスクとして見る) |
| `POST /api/ledger/neglect` | 放置を数える (`alive`: 生きている担当の名前、`shown`: 本人の一覧に出ているチケットの id) |
| `GET /api/ledger/neglect?book=` | 最後に数えた放置 |
| `POST /api/ledger/told` | 放置を窓口に通知したタスクに、通知した時刻を残す |
| `POST /api/requests/sync` | 窓口が書こうとしている `requests.json` (`requests`) を受け取り、中央と合わせた形を返す (消えた要求は戻す・結び付きは外した記録のあるものだけ外す・閉じた要求の結果は残す) |
| `GET /api/requests/copy?book=` | 中央にある `requests.json` のコピー |
| `GET /api/requests/linked?book=&kind=` | 要求に結ばれた番号 (kind: word・item・child・ledger・pr)。タスクなら、取り下げに本人の出典が要るタスク |
| `GET /api/requests/history?book=&id=` | 要求の出来事 (足した・状態が変わった・戻した・結果を埋めた) |
| `POST /api/steps/add` | 担当がタスクを分けた作業を足す (`parent` は開いたタスクか開いた作業・`by` は担当・`what`)。id は `<上の id>.<番号>`。ほかの担当が動かすタスクの下には足せない |
| `POST /api/steps/close` | 作業を閉じる (`state` done は `evidence` に何で確認したか、dropped はやめた理由)。開いた下の作業がある作業は閉じない |
| `GET /api/steps/list?book=&roots=&ids=&by=&open=1` | 分けた作業 (足した順)。roots は根のタスクの id |
| `GET /api/steps/counts?book=&roots=` | 根のタスクごとの、開いた作業と全部の数 |

作業の記録を使う側は「確かめる → `state.json` を書く → 確定する」の順に頼む。`state.json` を書けなければ確定しないので、中央と `state.json` がずれない。

## CLI

```
bin/ws whoami
bin/ws ledger rows|history <タスクの id>|neglect|check-close --way <閉じ方> --evidence <証拠>
bin/ws daemon --home <フォルダ> [--port <ポート>] [--stale-days <日数>] [--exit-with-parent]
```

中央の場所は `WS_URL` か `WS_HOME`、トークンは `WS_TOKEN`・`WS_TOKEN_FILE`・`WS_HOME` の `ledger.token` のどれか、作業の記録は `--book` か `WS_LEDGER_BOOK`。

## チェック

```
npm test          # テスト (Node.js だけで走る)
npm run check     # 書式・lint・型・テスト (npm install の後)
```

前のバージョンとの互換: 前のバージョンの中央が書いた DB は、そのまま開いて続けられる (`test/core/stored-records.test.ts`)。動いている窓口の作業の記録を、中央を今のバージョンに替えても途切れさせないため。表の名前と列 (作業の記録に使わない `assignee` などの列・タスクでない記録) を前のバージョンと同じに保ち、記録に残る前のバージョンの主体の種類 (`worker` など) は読み書きを拒む。

分けた作業 (steps) はタスクとは別の表に持つ (タスクより桁違いに多く増えるので、作業の記録のコピー state.json には入れない)。開いた作業が残るタスクは、同期で閉じるのを断る。
