import { createServer, type Server } from "node:http";
import type { App } from "./app.ts";
import { handleLedger } from "./ledger-routes.ts";
import { handleRequests } from "./request-routes.ts";
import { handleSteps } from "./step-routes.ts";

type Reply = { readonly status: number; readonly body: Record<string, unknown> };

const fail = (status: number, detail: string): Reply => ({
  status,
  body: { ok: false, detail },
});

/** 依頼を 1 つ受ける。トークン (Authorization: Bearer) で主体を引き、作業の記録の API に渡す。 */
async function handle(app: App, request: Parameters<typeof handleLedger>[2]): Promise<Reply> {
  const token = /^Bearer (.+)$/.exec(request.headers.authorization ?? "")?.[1];
  const actor = token === undefined ? undefined : app.actors.authenticate(token);
  if (actor === undefined) return fail(401, "トークンが無いか、通らない");
  const url = new URL(request.url ?? "/", "http://localhost");
  try {
    if (request.method === "GET" && url.pathname === "/api/whoami") {
      return {
        status: 200,
        body: { ok: true, actor: { id: actor.id, kind: actor.kind, name: actor.name } },
      };
    }
    const reply =
      (await handleLedger(app.ledger, actor, request, url)) ??
      (await handleRequests(app.requests, actor, request, url)) ??
      (await handleSteps(app.steps, actor, request, url));
    return reply ?? fail(404, "そのパスは無い");
  } catch (error) {
    return fail(400, error instanceof Error ? error.message : String(error));
  }
}

/** 待ち受けを始める (127.0.0.1 だけ)。port に 0 を渡すと、空いているポートが選ばれる。 */
export function serve(app: App, port: number): Promise<{ server: Server; port: number }> {
  const server = createServer((request, response) => {
    handle(app, request)
      .catch((error): Reply => fail(500, String(error)))
      .then((reply) => {
        response.writeHead(reply.status, { "content-type": "application/json; charset=utf-8" });
        response.end(JSON.stringify(reply.body));
      });
  });
  return new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(port, "127.0.0.1", () => {
      const address = server.address();
      resolve({
        server,
        port: typeof address === "object" && address !== null ? address.port : port,
      });
    });
  });
}
