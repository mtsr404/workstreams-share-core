import type { IncomingMessage } from "node:http";
import type { Steps } from "../core/app/steps.ts";
import type { ActorRecord } from "../core/domain/actor.ts";
import { mayUseLedger } from "../core/domain/actor.ts";
import { readLedgerJson } from "./ledger-routes.ts";

// 担当がタスクを分けた作業の API (/api/steps/…)。作業の記録と同じく、窓口 (front) か持ち主 (owner) のトークンで頼む
// (担当は窓口のスクリプト coord.py step を通して頼む)。

type Json = Record<string, unknown>;
type Reply = { readonly status: number; readonly body: Json };

const ok = (body: Json = {}): Reply => ({ status: 200, body: { ok: true, ...body } });
const fail = (status: number, detail: string): Reply => ({ status, body: { ok: false, detail } });
const text = (value: unknown): string => (typeof value === "string" ? value : "");
/** カンマ区切りの並び (無ければ undefined)。 */
const listOf = (value: string | null): string[] | undefined =>
  value === null ? undefined : value.split(",").filter((one) => one !== "");

/** 分けた作業の API。パスがこの API でなければ undefined。 */
export async function handleSteps(
  steps: Steps,
  actor: ActorRecord,
  request: IncomingMessage,
  url: URL,
): Promise<Reply | undefined> {
  if (!url.pathname.startsWith("/api/steps/")) return undefined;
  if (!mayUseLedger(actor)) {
    return fail(403, `${actor.kind} は分けた作業を読み書きできない (窓口か持ち主だけ)`);
  }
  const method = request.method ?? "GET";
  const action = url.pathname.slice("/api/steps/".length);
  const body = method === "POST" ? await readLedgerJson(request) : {};
  const book = method === "POST" ? text(body.book) : (url.searchParams.get("book") ?? "");
  if (book === "") return fail(400, "book (どの作業の記録か) が要る");
  switch (`${method} ${action}`) {
    case "POST add": {
      const done = steps.add({
        book,
        parent: text(body.parent),
        by: text(body.by),
        what: text(body.what),
        at: text(body.at),
      });
      return done.ok ? ok({ step: done.step }) : fail(409, done.error);
    }
    case "POST close": {
      const state = text(body.state);
      if (state !== "done" && state !== "dropped") return fail(400, "state は done か dropped");
      const done = steps.close({
        book,
        id: text(body.id),
        state,
        evidence: text(body.evidence),
        by: text(body.by),
        at: text(body.at),
      });
      return done.ok ? ok({ step: done.step }) : fail(409, done.error);
    }
    case "GET list": {
      const by = url.searchParams.get("by");
      const roots = listOf(url.searchParams.get("roots"));
      const ids = listOf(url.searchParams.get("ids"));
      return ok({
        steps: steps.list(book, {
          ...(roots === undefined ? {} : { roots }),
          ...(ids === undefined ? {} : { ids }),
          ...(by === null ? {} : { by }),
          openOnly: url.searchParams.get("open") === "1",
        }),
      });
    }
    case "GET counts": {
      const roots = listOf(url.searchParams.get("roots"));
      return ok({ counts: steps.counts(book, roots) });
    }
    default:
      return fail(404, "分けた作業の API に、そのパスは無い");
  }
}
