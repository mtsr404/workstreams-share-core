import { chmodSync, existsSync, mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { parseArgs } from "node:util";
import { SqliteStore } from "../core/store/sqlite.ts";
import { createApp } from "./app.ts";
import { writeFileAtomic } from "./daemon-info.ts";
import { serve } from "./server.ts";
import { acquireInstanceLock } from "./single-instance.ts";

// 中央の記録を起動する。usage: node src/daemon/main.ts --home <フォルダ> [--port <ポート>] [--stale-days <日数>] [--exit-with-parent]
// 放置に数える日数は --stale-days か環境変数 WS_STALE_DAYS (無ければ既定の STALE_DAYS)。
// フォルダ (--home か環境変数 WS_HOME) に、DB (db.sqlite)・窓口のトークン (ledger.token)・待ち受けの場所 (daemon.json) を置く。
// 出力のログ (daemon.log) は起動した側が書く。作業の記録を使う側 (coord の ledger_central.py) は、daemon.json と ledger.token を読んで頼む。

// 起動した親。--exit-with-parent で使う。起動の途中に親が落ちることがあるので、いちばん最初に覚える。
const startedParent = process.ppid;

const { values } = parseArgs({
  options: {
    home: { type: "string" },
    port: { type: "string", default: "4795" },
    // 最後の動きから何日で放置に数えるか。無ければ環境変数 WS_STALE_DAYS、それも無ければ既定 (STALE_DAYS)。
    "stale-days": { type: "string" },
    // 起動した親のプロセスが居なくなったら終わる。テストが立てる試しの中央に付ける。
    "exit-with-parent": { type: "boolean", default: false },
  },
});

/** 窓口のトークンを置くファイル。作業の記録の口は、これで頼む。 */
export const LEDGER_TOKEN_FILE = "ledger.token";

const home = values.home ?? process.env.WS_HOME;
if (home === undefined || home === "") {
  console.error("フォルダが要る (--home <フォルダ> か環境変数 WS_HOME)");
  process.exit(2);
}
mkdirSync(home, { recursive: true, mode: 0o700 });

// DB に書くのは、中央 1 つだけ。同じフォルダで別の中央が動いていれば、DB を開く前に終わる。
const instance = acquireInstanceLock(home);
if (!instance.ok) {
  console.error(
    `同じフォルダ (${home}) で中央の記録が動いている (pid ${instance.holder}) ので、起動しない`,
  );
  process.exit(1);
}
process.on("exit", () => instance.lock.release());

const staleText = values["stale-days"] ?? process.env.WS_STALE_DAYS;
const staleDays = staleText === undefined || staleText === "" ? undefined : Number(staleText);
if (staleDays !== undefined && !(Number.isInteger(staleDays) && staleDays > 0)) {
  console.error(`--stale-days (WS_STALE_DAYS) は 1 以上の整数 (今 '${staleText}')`);
  process.exit(2);
}

const store = new SqliteStore(join(home, "db.sqlite"));
const app = createApp({ store, ...(staleDays === undefined ? {} : { staleDays }) });

// 窓口のトークン。無ければ登録し、フォルダのファイルに置く (持ち主だけが読める)。ファイルが消えていたら、登録し直す。
const ledgerToken = join(home, LEDGER_TOKEN_FILE);
if (!existsSync(ledgerToken)) {
  const front = app.actors.register("front", app.actors.freeName("窓口"));
  writeFileSync(ledgerToken, `${front.token}\n`, { mode: 0o600 });
  chmodSync(ledgerToken, 0o600);
}

const { server, port } = await serve(app, Number(values.port));
const url = `http://127.0.0.1:${port}`;
writeFileAtomic(
  join(home, "daemon.json"),
  `${JSON.stringify({ url, port, pid: process.pid, startedAt: new Date().toISOString() }, null, 2)}\n`,
);
console.log(`中央の記録を起動した: ${url} (フォルダ: ${home})`);

let parentTimer: ReturnType<typeof setInterval> | undefined;
let stopping = false;
const stop = () => {
  if (stopping) return;
  stopping = true;
  clearInterval(parentTimer);
  server.close(() => {
    store.close();
    process.exit(0);
  });
  server.closeAllConnections();
};
process.on("SIGINT", stop);
process.on("SIGTERM", stop);

if (values["exit-with-parent"]) {
  // 親が居なくなると、子は別のプロセス (pid 1 など) に付け替わる。起動したときに、もう付け替わっていたら、すぐ終わる。
  const parentGone = () => startedParent === 1 || process.ppid !== startedParent;
  const leave = () => {
    console.log("起動した親のプロセスが居なくなったので終わる");
    stop();
  };
  if (parentGone()) leave();
  else
    parentTimer = setInterval(() => {
      if (parentGone()) leave();
    }, 500);
}
