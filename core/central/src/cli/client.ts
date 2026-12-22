import { readFileSync } from "node:fs";
import { join } from "node:path";

export type Env = Readonly<Record<string, string | undefined>>;

export type Connection = { readonly url: string; readonly token: string };

function readOptional(path: string): string | undefined {
  try {
    return readFileSync(path, "utf8").trim();
  } catch {
    return undefined;
  }
}

/** daemon.json の内容から、中央の場所を読む。壊れていれば undefined (場所が分からないのと同じ)。 */
function urlIn(info: string): string | undefined {
  try {
    const { url } = JSON.parse(info) as { url?: unknown };
    return typeof url === "string" && url !== "" ? url : undefined;
  } catch {
    return undefined;
  }
}

/**
 * 中央の場所とトークンを決める。
 * 場所は WS_URL か、WS_HOME (フォルダ) の daemon.json から読む。
 * トークンは WS_TOKEN か WS_TOKEN_FILE に書いたファイルから読み、どちらも無ければ WS_HOME の ledger.token を使う。
 */
export function connect(env: Env): Connection | { readonly error: string } {
  const home = env.WS_HOME;
  const info = home === undefined ? undefined : readOptional(join(home, "daemon.json"));
  const url = env.WS_URL ?? (info === undefined ? undefined : urlIn(info));
  if (url === undefined)
    return { error: "中央の場所が分からない (WS_URL か、WS_HOME の daemon.json が要る)" };
  const file = env.WS_TOKEN_FILE ?? (home === undefined ? undefined : join(home, "ledger.token"));
  const token = env.WS_TOKEN ?? (file === undefined ? undefined : readOptional(file));
  if (token === undefined || token === "") {
    return {
      error: `トークンが無い (WS_TOKEN か WS_TOKEN_FILE か、WS_HOME の ledger.token が要る${file === undefined ? "" : `。${file} を読めない`})`,
    };
  }
  return { url, token };
}

export type Reply = { readonly status: number; readonly body: Record<string, unknown> };

export async function call(
  connection: Connection,
  method: "GET" | "POST",
  path: string,
  body?: unknown,
): Promise<Reply> {
  const response = await fetch(`${connection.url}${path}`, {
    method,
    headers: {
      authorization: `Bearer ${connection.token}`,
      ...(body === undefined ? {} : { "content-type": "application/json" }),
    },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  return { status: response.status, body: (await response.json()) as Record<string, unknown> };
}
