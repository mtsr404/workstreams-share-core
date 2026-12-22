import type { IncomingMessage } from "node:http";
import type { Requests } from "../core/app/requests.ts";
import type { ActorRecord } from "../core/domain/actor.ts";
import { mayUseLedger } from "../core/domain/actor.ts";
import { LINK_KINDS, type LinkKind } from "../core/domain/requests.ts";
import { readLedgerJson } from "./ledger-routes.ts";

// 本人の要求の API (/api/requests/…)。作業の記録と同じく、窓口 (front) か持ち主 (owner) のトークンで頼む。

type Json = Record<string, unknown>;
type Reply = { readonly status: number; readonly body: Json };

const ok = (body: Json = {}): Reply => ({ status: 200, body: { ok: true, ...body } });
const fail = (status: number, detail: string): Reply => ({ status, body: { ok: false, detail } });
const text = (value: unknown): string => (typeof value === "string" ? value : "");

/** 要求の API。パスが要求の API でなければ undefined。 */
export async function handleRequests(
  requests: Requests,
  actor: ActorRecord,
  request: IncomingMessage,
  url: URL,
): Promise<Reply | undefined> {
  if (!url.pathname.startsWith("/api/requests/")) return undefined;
  if (!mayUseLedger(actor)) {
    return fail(403, `${actor.kind} は要求を読み書きできない (窓口か持ち主だけ)`);
  }
  const method = request.method ?? "GET";
  const action = url.pathname.slice("/api/requests/".length);
  const body = method === "POST" ? await readLedgerJson(request) : {};
  const book = method === "POST" ? text(body.book) : (url.searchParams.get("book") ?? "");
  if (book === "") return fail(400, "book (どの作業の記録か) が要る");
  switch (`${method} ${action}`) {
    case "POST sync":
      return ok({
        ...requests.sync(actor, {
          book,
          actor: text(body.actor) || "(書き手の名前なし)",
          incoming: body.requests,
        }),
      });
    case "GET copy":
      return ok({ requests: requests.copy(book) });
    case "GET linked": {
      const kind = url.searchParams.get("kind") ?? "";
      if (!(LINK_KINDS as readonly string[]).includes(kind)) {
        return fail(400, `kind は ${LINK_KINDS.join(" / ")} のどれか`);
      }
      return ok({ refs: requests.linked(book, kind as LinkKind) });
    }
    case "GET history":
      return ok({ events: requests.history(book, url.searchParams.get("id") ?? undefined) });
    default:
      return fail(404, "要求の API に、そのパスは無い");
  }
}
