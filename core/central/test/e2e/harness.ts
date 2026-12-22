import type { Server } from "node:http";
import { main } from "../../src/cli/main.ts";
import type { ActorKind } from "../../src/core/domain/actor.ts";
import { SqliteStore } from "../../src/core/store/sqlite.ts";
import { type App, createApp } from "../../src/daemon/app.ts";
import { serve } from "../../src/daemon/server.ts";

export type Run = { code: number; out: string; err: string };

export type Site = {
  app: App;
  url: string;
  /** CLI を、指定したトークンで実行する。 */
  ws(token: string, ...argv: string[]): Promise<Run>;
  /** CLI を、環境変数を足して実行する。 */
  wsWith(env: Readonly<Record<string, string>>, token: string, ...argv: string[]): Promise<Run>;
  /** 主体を登録して、そのトークンを返す。作業の記録を読み書きできない種類 (記録に残る古い種類) も登録できる。 */
  enroll(kind: Exclude<ActorKind, "program"> | "worker", name: string): string;
  close(): Promise<void>;
};

/** 中央を、テストの中で起動する (DB はメモリの中)。 */
export async function site(): Promise<Site> {
  const store = new SqliteStore(":memory:");
  // 確認のトークンの期限は実時間で切れる。混んだマシンで prepare から commit までが止まっても切れないよう、
  // テストの中では切れない長さにする (期限で切れることは core/ledger.test.ts が時計を差し替えて確かめる)。
  const app = createApp({ store, pendingMs: 24 * 60 * 60 * 1000 });
  const started: { server: Server; port: number } = await serve(app, 0);
  const url = `http://127.0.0.1:${started.port}`;

  const wsWith = async (
    env: Readonly<Record<string, string>>,
    token: string,
    ...argv: string[]
  ): Promise<Run> => {
    const out: string[] = [];
    const err: string[] = [];
    const code = await main(argv, {
      env: { ...env, WS_URL: url, WS_TOKEN: token },
      out: (line) => out.push(line),
      err: (line) => err.push(line),
    });
    return { code, out: out.join("\n"), err: err.join("\n") };
  };

  return {
    app,
    url,
    ws: (token, ...argv) => wsWith({}, token, ...argv),
    wsWith,
    enroll: (kind, name) => app.actors.register(kind as Exclude<ActorKind, "program">, name).token,
    close: () =>
      new Promise((resolve) => {
        started.server.close(() => {
          store.close();
          resolve();
        });
      }),
  };
}
