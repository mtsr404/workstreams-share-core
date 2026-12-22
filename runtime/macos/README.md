# PC のアダプター: macOS

窓口のスクリプトが PC に頼むこと (常駐・PC の起動時刻・ブラウザで開く・ファイルの一覧で見せる・クリップボード・コンテナ) を macOS で行うやり方。組み立てでは `--machine macos` で選び、`scripts/coord-template/layers/machine/` (動くファイル) と `layers/machine/` (この README) に入る。コアは口 `scripts/coord-template/machine.py` を通してだけ呼ぶ。このアダプターが無いと、コアは常駐の仕組みもコンテナも無い一般の形で動く (restart.sh はふつうの裏のプロセスで再開させ、コンテナの使用量・止めてよいスタックは空)。

| ファイル | 組み立てたフォルダ | 役目 |
|---|---|---|
| `impl.py` | `scripts/coord-template/layers/machine/impl.py` | インターフェース `machine.py` の関数の実装 (下の表) |
| `impl.sh` | `scripts/coord-template/layers/machine/impl.sh` | `restart.sh` が読むシェルの関数 `service_launch`・`service_unlaunch`・`service_forget` (launchd に載せる・外す・設定を消す) |
| `lexicon.json` | `layers/machine/lexicon.json` | コアに出てはいけない macOS のパスの形 (`/Users/`・`/Applications/`・`~/Library/`)。組み立てたフォルダのコアのテスト (scripts/tests/test_layer_check.py) が集めて layer_check.py に渡す |
| `values.d/dashboard.json` | `scripts/coord-template/layers/machine/values.d/` | 画面の書体の並び `font_stack` (macOS の書体の名前) |

## 常駐 (launchd)

- `restart.sh` の server・sync (とレイヤーが足す常駐) を、`~/Library/LaunchAgents/local.coord.<run_id>.<名前>.plist` に `RunAtLoad` (ログインで起動) と `KeepAlive` (落ちたら再起動する) を付けて書き、`launchctl bootstrap` で載せる。フォルダは環境変数 `COORD_LAUNCH_AGENTS_DIR` で替えられる
- 止めるときは `bootout` (plist は残すので、ログインでまた立ち上がる)。run を終えたら `./restart.sh off` で止めて plist も消す (残すとログインのたびに終えた run が立ち上がる)
- `launchctl submit` で載せた仕事はメモリにだけあり、Mac の再起動で消える。そのため plist を書いて載せる
- 今の pid と終わりの値は `launchctl list local.coord.<run_id>.<名前>` の `PID` と `LastExitStatus` から読む
- 常駐のプロセスには環境変数 `COORD_SERVICE_LABEL` が渡る
- 毎日決まった時刻に流すコマンド (インターフェース machine.schedule_daily。`tools/install.py schedule` が使う) は、`~/Library/LaunchAgents/<ラベル>.plist` に `StartCalendarInterval` を付けて書いて載せる。Mac が眠っていて時刻を過ぎた分は、起きた後に launchd が 1 回流す。外すときは `unschedule_daily` が bootout して plist を消す

## そのほかの関数

| インターフェースの関数 | macOS でのやり方 |
|---|---|
| `service_pid(cfg, name)`・`service_last_exit(cfg, name)` | `launchctl list local.coord.<run_id>.<name>` の `PID`・`LastExitStatus` |
| `boot_time_s` | `sysctl -n kern.boottime` |
| `open_url(url, profile)` | `open -na "Google Chrome" --args --profile-directory=<profile> <url>` (Chrome が閉じていても立ち上げる。profile は config の `browser_profile`、無ければレイヤーの値 `browser_profile` (どのレイヤーに置いてもよい)、どちらも無ければ Default) |
| `reveal(path)` | `open -R` (Finder でファイルを選んだ状態で開く) |
| `open_file(path)` | `open` (既定のアプリ。`x-apple.systempreferences:` の URL はシステム設定の画面) |
| `listen_pids(port)` | `lsof -tiTCP:<port> -sTCP:LISTEN` |
| `copy_to_clipboard(data)` | `pbcopy` |
| 画面を撮るブラウザ | `/Applications/Google Chrome.app/Contents/MacOS/Google Chrome` |
| 重いプロセスを見るコマンド (`WORDS['process_list']`) | `ps -axo pcpu,etime,command` |
| `pdf_to_png(path, out, width)` | `sips -s format png --resampleWidth <width>` (PDF の 1 枚目) |
| `screenshot(url, out, width, height, profile_dir)` | Google Chrome の headless (`--headless=new`) を `--remote-debugging-pipe` で立て、DevTools の `Emulation.setDeviceMetricsOverride` で画面の幅と高さを決めてから `Page.captureScreenshot` で撮る。`--screenshot` と `--window-size` は headless でも幅を 500 より狭くできず、幅 390 では幅 500 で描いた左の 390 が残って右が切れるため。読み込みの後、ページの仮の時計を 4 秒 (`SCREENSHOT_WAIT_MS`) 進めてから撮る (取りに行く通信が残る間は時計を止める)。`--use-mock-keychain` と `--password-store=basic` を付け、本物のキーチェーンを読まない (読むと、許可を求めるウィンドウが持ち主の画面に出ることがある) |
| `app_path(name)` | `/Applications/<name>.app/Contents/MacOS/<name>` (実行環境のアダプターが本体の既定のフォルダに使う) |
| `app_support_dir(name)` | `~/Library/Application Support/<name>` (実行環境のアダプターが、アプリの中の設定の保存先を作る根に使う) |
| 文の中の絶対パスの根 (`ABS_PATH_ROOTS`) | `Users`・`private`・`tmp`・`var` |
| キーのフォルダの呼び名 (`WORDS['secret_store']`) | キーチェーン |
| `process_commands(run)`・`process_environ(run, pid)` | `ps -axo pid=,command=` と `ps eww -o command= -p <pid>` (BSD の ps。環境変数を付けて出す) |
| `process_ages(run)` | `ps -axo etime=,command=` (動いている秒とコマンドの行) |
| `process_cwd(pid)` | `lsof -a -p <pid> -d cwd -Fn` (プロセスの作業ディレクトリ) |

開く先の種類の古い名前 `chrome` は、一般の `browser` と同じに読む (前のバージョンで作ったチケットのため)。

## コンテナ (Docker Desktop)

- 「スタック」は docker compose の project。動いているコンテナは `docker ps` のラベル `com.docker.compose.project`・`com.docker.compose.project.working_dir` でスタックとその worktree に分ける
- 使用量は `docker stats --no-stream`、全体のメモリは `docker info` の `MemTotal`、ディスクは `docker system df`
- `docker ps`・`docker stats` の出力は `container_ps_rows`・`container_stats_rows` (インターフェース `machine.container_ps_rows`・`container_stats_rows`) が一般の形 (ポート・使用量のバイト数) にする。`1.5GiB` などの量は `parse_size` で読む。ディスクが満ちたときの呼び名は `WORDS['disk_full']`
- `container_cmd(kind)` の kind と argv: `status` (`docker version --format {{.Server.Version}}`。応答するか)・`ps` (`docker ps` の名前・スタック・スタックの worktree ・公開ポート)・`stats` (`docker stats --no-stream` の名前とメモリ)・`mem_total` (`docker info` の `MemTotal`)・`disk` (`docker system df`)・`stop_group`・`start_group` (下)
- 止めるのは `docker compose -p <project> stop` だけ (インターフェース `container_cmd('stop_group')`) (データの volume は消さない)。戻すのは `docker compose -p <project> start` (`start_group`)
- コンテナの通知の件名の頭は `WORDS['container_alert']` (= docker)。このアダプターがあると、急ぎの通知はコアの一般の `CONTAINER-DOWN` でなく `DOCKER-DOWN` で届く
- `DISK-LOW` を受けたら `docker system df` と大きい場所を測る
