import { parseArgs } from "node:util";
import { type Connection, call, connect, type Env, type Reply } from "./client.ts";

export type Io = {
  readonly env: Env;
  readonly out: (line: string) => void;
  readonly err: (line: string) => void;
};

const USAGE = `使い方: ws <コマンド> [引数] [--json]
中央の場所は WS_URL か WS_HOME (フォルダ) で、トークンは WS_TOKEN・WS_TOKEN_FILE・WS_HOME の ledger.token のどれかで渡す。
作業の記録は、作業の記録を使う側のフォルダの場所 (--book か WS_LEDGER_BOOK)。

  whoami                                   自分が誰として扱われているか
  ledger rows [--book <作業の記録>]              作業の記録の開いたタスク (区分ごと、タスクの記録の ID 付き) と、閉じたタスクの数
  ledger history <タスクの id> [--book <作業の記録>] [--limit <件数>]
                                           タスクの出来事 (足した・変えた・渡した・閉じた・取り下げた・戻した) と、誰が何時に
  ledger neglect [--book <作業の記録>]           作業の記録を使う側の監視が最後に数えさせた放置されているタスク (長い順)
  ledger check-close --way <verified|pr_merged|dropped> --evidence <証拠>
                                           その閉じ方と証拠でタスクを閉じられるか (中央の閉じ方の決まり)

  ws daemon --home <フォルダ> [--port <ポート>] [--stale-days <日数>] [--exit-with-parent]
                                           中央を起動する (bin/ws から。--stale-days は放置に数える日数で、無ければ環境変数
                                           WS_STALE_DAYS。--exit-with-parent は起動した親が居なくなったら終わる)`;

const OPTIONS = {
  json: { type: "boolean" },
  help: { type: "boolean", short: "h" },
  book: { type: "string" },
  limit: { type: "string" },
  way: { type: "string" },
  evidence: { type: "string", multiple: true },
} as const;

type Flag = keyof typeof OPTIONS;

type Values = {
  readonly json?: boolean;
  readonly help?: boolean;
  readonly book?: string;
  readonly limit?: string;
  readonly way?: string;
  readonly evidence?: readonly string[];
};

type Context = {
  readonly connection: Connection;
  readonly io: Io;
  readonly values: Values;
  readonly args: readonly string[];
};

type Handler = {
  readonly flags: readonly Flag[];
  readonly run: (context: Context) => Promise<number>;
};

class UsageError extends Error {}

const need = (value: string | undefined, name: string): string => {
  if (value === undefined || value === "") throw new UsageError(`${name} が要る\n${USAGE}`);
  return value;
};

const bookOf = (context: Context): string => {
  const book = context.values.book ?? context.io.env.WS_LEDGER_BOOK;
  if (book === undefined || book === "") {
    throw new UsageError("--book (作業の記録を使う側のフォルダの場所) か WS_LEDGER_BOOK が要る");
  }
  return book;
};

/** --json なら返事をそのまま出す。失敗なら理由を出す。 */
function report({ io, values }: Context, reply: Reply): number {
  if (values.json) {
    io.out(JSON.stringify(reply.body));
    return reply.body.ok === true ? 0 : 1;
  }
  if (reply.body.ok === true) return 0;
  io.err(`できなかった: ${String(reply.body.detail)}`);
  return 1;
}

type RowView = Record<string, unknown> & { readonly id?: unknown; readonly what?: unknown };

type NeglectView = {
  readonly id: string;
  readonly section: string;
  readonly reason: string;
  readonly since: string;
  readonly mover: string;
  readonly what: string;
};

const HANDLERS: Record<string, Handler> = {
  "ledger rows": {
    flags: ["book"],
    run: async (context) => {
      const book = encodeURIComponent(bookOf(context));
      const reply = await call(context.connection, "GET", `/api/ledger/copy?book=${book}`);
      if (context.values.json || reply.body.ok !== true) return report(context, reply);
      if (reply.body.imported !== true) {
        context.io.out(
          "この作業の記録は、まだ取り込んでいない (作業の記録を使う側が state.json を 1 度書くと取り込む)",
        );
        return 0;
      }
      const ledger = reply.body.ledger as Record<string, RowView[]>;
      const done = reply.body.ledgerDone as unknown[];
      // タスクの id ごとの、タスクの記録の ID (開いたタスク)
      const mapped = await call(context.connection, "GET", `/api/ledger/rows?book=${book}`);
      if (mapped.body.ok !== true) return report(context, mapped);
      const taskOf = new Map(
        ((mapped.body.rows ?? []) as { task: string; id: string; status: string }[])
          .filter((row) => row.status === "open")
          .map((row) => [row.id, row.task]),
      );
      for (const [section, rows] of Object.entries(ledger)) {
        context.io.out(`[${section}] ${rows.length} 件`);
        for (const row of rows) {
          context.io.out(
            `  ${taskOf.get(String(row.id)) ?? "?"} ${String(row.id)}: ${String(row.what ?? "")}`,
          );
        }
      }
      context.io.out(`閉じたタスク: ${done.length} 件`);
      return 0;
    },
  },

  "ledger history": {
    flags: ["book", "limit"],
    run: async (context) => {
      const id = need(context.args[0], "タスクの id");
      const query = `book=${encodeURIComponent(bookOf(context))}&id=${encodeURIComponent(id)}&limit=${encodeURIComponent(context.values.limit ?? "50")}`;
      const reply = await call(context.connection, "GET", `/api/ledger/history?${query}`);
      if (context.values.json || reply.body.ok !== true) return report(context, reply);
      const events = reply.body.events as {
        at: string;
        kind: string;
        actor: string;
        detail: string;
      }[];
      context.io.out(`${id} の出来事: ${events.length} 件`);
      for (const event of events) {
        context.io.out(`  ${event.at} ${event.kind} (${event.actor}) ${event.detail}`);
      }
      return 0;
    },
  },

  "ledger neglect": {
    flags: ["book"],
    run: async (context) => {
      const book = encodeURIComponent(bookOf(context));
      const reply = await call(context.connection, "GET", `/api/ledger/neglect?book=${book}`);
      if (context.values.json || reply.body.ok !== true) return report(context, reply);
      const last = reply.body.last as { at: string; rows: NeglectView[] } | null;
      if (last === null) {
        context.io.out("作業の記録を使う側の監視が、まだ放置を数えさせていない");
        return 0;
      }
      context.io.out(`放置されているタスク: ${last.rows.length} 件 (${last.at} に数えた)`);
      for (const row of last.rows) {
        context.io.out(
          `  ${row.id} [${row.section}] ${row.reason} / 進める人 ${row.mover} / ${row.since} から / ${row.what.slice(0, 60)}`,
        );
      }
      return 0;
    },
  },

  "ledger check-close": {
    flags: ["way", "evidence"],
    run: async (context) => {
      const reply = await call(context.connection, "POST", "/api/ledger/check-close", {
        way: need(context.values.way, "--way"),
        evidence: (context.values.evidence ?? []).join(" "),
        ownerItems: [],
      });
      if (context.values.json || reply.body.ok !== true) return report(context, reply);
      const errors = reply.body.errors as string[];
      if (errors.length === 0) {
        context.io.out("閉じられる");
        return 0;
      }
      for (const error of errors) context.io.err(`閉じられない: ${error}`);
      return 1;
    },
  },

  whoami: {
    flags: [],
    run: async (context) => {
      const reply = await call(context.connection, "GET", "/api/whoami");
      const actor = reply.body.actor as { id: string; kind: string; name: string } | undefined;
      if (context.values.json || actor === undefined) return report(context, reply);
      context.io.out(`${actor.name} (${actor.kind}, ${actor.id})`);
      return 0;
    },
  },
};

const COMMON_FLAGS: readonly Flag[] = ["json", "help"];

export async function main(argv: readonly string[], io: Io): Promise<number> {
  let parsed: ReturnType<typeof parseArgs<{ options: typeof OPTIONS; allowPositionals: true }>>;
  try {
    parsed = parseArgs({ args: [...argv], options: OPTIONS, allowPositionals: true });
  } catch (error) {
    io.err(error instanceof Error ? error.message : String(error));
    io.err(USAGE);
    return 2;
  }
  const [first, second, ...rest] = parsed.positionals;
  if (parsed.values.help || first === "help" || first === undefined) {
    io.out(USAGE);
    return 0;
  }
  const two = `${first} ${second}`;
  const name = two in HANDLERS ? two : first;
  const handler = HANDLERS[name];
  if (handler === undefined) {
    io.err(USAGE);
    return 2;
  }
  // 使わないフラグは、黙って無視せずに、何も送る前に拒む。
  const allowed = new Set<string>([...COMMON_FLAGS, ...handler.flags]);
  const unused = Object.keys(parsed.values).filter((flag) => !allowed.has(flag));
  if (unused.length > 0) {
    io.err(
      `ws ${name} は ${unused.map((flag) => `--${flag}`).join("・")} を使わない (何も送っていない)`,
    );
    return 2;
  }
  const connection = connect(io.env);
  if ("error" in connection) {
    io.err(connection.error);
    return 2;
  }
  const args = name === two ? rest : parsed.positionals.slice(1);
  try {
    return await handler.run({ connection, io, values: parsed.values, args });
  } catch (error) {
    if (error instanceof UsageError) {
      io.err(error.message);
      return 2;
    }
    io.err(`中央に届かなかった: ${error instanceof Error ? error.message : String(error)}`);
    return 2;
  }
}
