import type { IncomingMessage } from "node:http";
import type { Ledger, SyncInput } from "../core/app/ledger.ts";
import type { ActorRecord } from "../core/domain/actor.ts";
import { mayUseLedger } from "../core/domain/actor.ts";
import type { IncomingLedger } from "../core/domain/ledger.ts";
import { isDict } from "../core/domain/ledger.ts";

// 作業の記録の API (/api/ledger/…)。窓口 (front) か持ち主 (owner) のトークンで頼む。
// 作業の記録は大きくなる (タスクが増えると何 MB にもなる。取り込みでは前と後の 2 つを送る) ので、本文の上限を大きくする。

type Json = Record<string, unknown>;
type Reply = { readonly status: number; readonly body: Json };

/** 作業の記録の API の本文の上限。取り込みでは、書き換えの前と後の作業の記録を 1 度に送る。 */
export const LEDGER_MAX_BODY_BYTES = 64_000_000;

const ok = (body: Json = {}): Reply => ({ status: 200, body: { ok: true, ...body } });
const fail = (status: number, detail: string, extra: Json = {}): Reply => ({
  status,
  body: { ok: false, detail, ...extra },
});

export async function readLedgerJson(request: IncomingMessage): Promise<Json> {
  const chunks: Buffer[] = [];
  let size = 0;
  for await (const chunk of request) {
    size += (chunk as Buffer).length;
    if (size > LEDGER_MAX_BODY_BYTES) throw new Error("本文が大きすぎる");
    chunks.push(chunk as Buffer);
  }
  if (chunks.length === 0) return {};
  const parsed: unknown = JSON.parse(Buffer.concat(chunks).toString("utf8"));
  if (!isDict(parsed)) throw new Error("本文が JSON のオブジェクトでない");
  return parsed as Json;
}

const text = (value: unknown): string => (typeof value === "string" ? value : "");
/** 文字列から文字列への表 (ほかの形のものは捨てる)。 */
const textMap = (value: unknown): ReadonlyMap<string, string> =>
  new Map(
    isDict(value)
      ? Object.entries(value).flatMap(([key, one]): [string, string][] =>
          typeof one === "string" ? [[key, one]] : [],
        )
      : [],
  );

const texts = (value: unknown): string[] =>
  Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];

function incomingOf(raw: unknown): IncomingLedger {
  const body = isDict(raw) ? raw : {};
  return {
    hasLedger: body.hasLedger === true,
    ledger: body.ledger,
    hasDone: body.hasDone === true,
    ledgerDone: body.ledgerDone,
  };
}

function syncInputOf(body: Json): SyncInput | string {
  const book = text(body.book);
  const at = text(body.at);
  if (book === "") return "book (どの作業の記録か) が要る";
  if (!/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}/u.test(at))
    return "at (作業の記録を使う側の時計の今、YYYY-MM-DD HH:MM) が要る";
  return {
    book,
    at,
    actor: text(body.actor) || "(書き手の名前なし)",
    incoming: incomingOf(body.incoming),
    previous:
      body.previous === undefined || body.previous === null ? null : incomingOf(body.previous),
    ownerItems: texts(body.ownerItems),
  };
}

/** 作業の記録の API。パスが作業の記録の API でなければ undefined。 */
export async function handleLedger(
  ledger: Ledger,
  actor: ActorRecord,
  request: IncomingMessage,
  url: URL,
): Promise<Reply | undefined> {
  if (!url.pathname.startsWith("/api/ledger/") && url.pathname !== "/api/ledger") return undefined;
  if (!mayUseLedger(actor)) {
    return fail(403, `${actor.kind} は作業の記録を読み書きできない (窓口か持ち主だけ)`);
  }
  const method = request.method ?? "GET";
  const action = url.pathname.slice("/api/ledger/".length);
  const body = method === "POST" ? await readLedgerJson(request) : {};
  const query = (key: string) => url.searchParams.get(key) ?? "";
  switch (`${method} ${action}`) {
    case "POST sync":
    case "POST prepare": {
      const input = syncInputOf(body);
      if (typeof input === "string") return fail(400, input);
      const outcome = action === "sync" ? ledger.sync(actor, input) : ledger.prepare(actor, input);
      if (!outcome.ok) {
        return fail(
          409,
          "作業の記録をまだ取り込んでいない。書き換える前の作業の記録 (previous) を付けて頼み直す",
          {
            needsImport: true,
          },
        );
      }
      return ok({ ...outcome });
    }
    case "POST commit": {
      const outcome = ledger.commit(text(body.token));
      if (!outcome.ok) {
        return fail(
          409,
          outcome.reason === "conflict"
            ? "確かめた後に作業の記録が書き換わった。確かめ直す"
            : "確かめた書き換えを覚えていない (時間切れか、中央を起動し直した)。確かめ直す",
          { reason: outcome.reason },
        );
      }
      return ok({ ...outcome });
    }
    case "GET copy": {
      const book = query("book");
      if (book === "") return fail(400, "book (どの作業の記録か) が要る");
      return ok({ ...ledger.copy(book), imported: ledger.book(book).importedAt !== null });
    }
    case "GET rows": {
      const book = query("book");
      if (book === "") return fail(400, "book (どの作業の記録か) が要る");
      return ok({ rows: ledger.rowsOf(book) });
    }
    case "GET history": {
      const book = query("book");
      const id = query("id");
      if (book === "" || id === "")
        return fail(400, "book (どの作業の記録か) と id (タスクの id) が要る");
      const limit = Number(query("limit") || "50");
      return ok({ events: ledger.history(book, id, Number.isFinite(limit) ? limit : 50) });
    }
    case "POST neglect": {
      const book = text(body.book);
      const now = text(body.now);
      if (book === "" || !/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}/u.test(now)) {
        return fail(
          400,
          "book (どの作業の記録か) と now (作業の記録を使う側の時計の今、YYYY-MM-DD HH:MM) が要る",
        );
      }
      return ok({
        ...ledger.neglect(book, {
          alive: texts(body.alive),
          shown: texts(body.shown),
          now,
          waiting: textMap(body.waiting),
          moved: textMap(body.moved),
        }),
        imported: ledger.book(book).importedAt !== null,
      });
    }
    case "GET neglect": {
      const book = query("book");
      if (book === "") return fail(400, "book (どの作業の記録か) が要る");
      return ok({ last: ledger.book(book).lastNeglect ?? null });
    }
    case "POST told": {
      const book = text(body.book);
      if (book === "") return fail(400, "book (どの作業の記録か) が要る");
      ledger.told(book, texts(body.ids), text(body.at));
      return ok();
    }
    case "POST check-close":
      return ok({
        errors: ledger.checkClose(
          body.way,
          body.evidence,
          texts(body.ownerItems),
          body.requested !== false,
        ),
      });
    default:
      return fail(404, "作業の記録の API に、そのパスは無い");
  }
}
