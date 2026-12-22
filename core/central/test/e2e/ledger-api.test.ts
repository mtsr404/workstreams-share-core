import assert from "node:assert/strict";
import { after, before, describe, test } from "node:test";
import { type Site, site } from "./harness.ts";

// 作業の記録を使う側が state.json を書く前に、作業の記録を中央の API に渡す (確かめる → state.json を書く → 確定する)。
// ws ledger で、タスク・出来事・放置・閉じ方の決まりを見る。

describe("作業の記録の API と ws ledger", () => {
  let here: Site;
  let front: string;
  const BOOK = "/tmp/dash";
  before(async () => {
    here = await site();
    front = here.enroll("front", "窓口");
  });
  after(() => here.close());

  const post = async (token: string, path: string, body: unknown) => {
    const response = await fetch(`${here.url}/api/ledger/${path}`, {
      method: "POST",
      headers: { authorization: `Bearer ${token}`, "content-type": "application/json" },
      body: JSON.stringify(body),
    });
    return { status: response.status, body: (await response.json()) as Record<string, unknown> };
  };
  const ledgerOf = (rows: unknown[]) => ({
    hasLedger: true,
    ledger: { found: rows },
    hasDone: true,
    ledgerDone: [],
  });
  const input = (rows: unknown[], extra: Record<string, unknown> = {}) => ({
    book: BOOK,
    actor: "coord.py ledger add",
    at: "2015-04-29 10:00",
    incoming: ledgerOf(rows),
    ownerItems: [],
    ...extra,
  });

  test("取り込む前は、書き換える前の作業の記録を求める。付ければ、確かめて確定できる", async () => {
    const first = await post(front, "prepare", input([{ id: "R-1" }, { id: "R-2" }]));
    assert.equal(first.status, 409);
    assert.equal(first.body.needsImport, true);
    const prepared = await post(
      front,
      "prepare",
      input([{ id: "R-1" }, { id: "R-2" }], { previous: ledgerOf([{ id: "R-1" }]) }),
    );
    assert.equal(prepared.status, 200);
    assert.deepEqual(prepared.body.ledger, { found: [{ id: "R-1" }, { id: "R-2" }] });
    // 確かめただけでは、中央に何も残らない
    assert.equal(here.app.store.allTasks().length, 0);
    const committed = await post(front, "commit", { token: prepared.body.token });
    assert.equal(committed.status, 200);
    assert.deepEqual(
      here.app.store.allTasks().map((task) => [task.id, task.kind]),
      [
        ["T1", "row"],
        ["T2", "row"],
      ],
    );
    const again = await post(front, "commit", { token: prepared.body.token });
    assert.equal(again.status, 409);
    assert.equal(again.body.reason, "unknown");
  });

  test("ws ledger rows・history で、タスクと出来事を見る", async () => {
    const rows = await here.wsWith({ WS_LEDGER_BOOK: BOOK }, front, "ledger", "rows");
    assert.equal(rows.code, 0, rows.err);
    assert.match(rows.out, /\[found\] 2 件\n {2}T1 R-1: \n {2}T2 R-2: /u);
    const history = await here.ws(front, "ledger", "history", "R-2", "--book", BOOK);
    assert.equal(history.code, 0, history.err);
    assert.match(history.out, /2015-04-29 10:00 added \(coord\.py ledger add\) found/u);
  });

  test("証拠の無い閉じ方は、API でも受け付けない。ws ledger check-close で決まりを確かめられる", async () => {
    const closed = await post(front, "sync", {
      ...input([{ id: "R-1" }]),
      incoming: {
        hasLedger: true,
        ledger: { found: [{ id: "R-1" }] },
        hasDone: true,
        ledgerDone: [
          {
            id: "R-2",
            section: "found",
            closed_at: "x",
            closed_how: "dropped",
            evidence: "窓口の読み",
          },
        ],
      },
    });
    assert.equal(closed.status, 200);
    assert.deepEqual(closed.body.ledger, { found: [{ id: "R-1" }, { id: "R-2" }] });
    assert.match(String((closed.body.warns as string[])[0]), /出典/u);
    const bad = await here.ws(
      front,
      "ledger",
      "check-close",
      "--way",
      "dropped",
      "--evidence",
      "窓口の読み",
    );
    assert.equal(bad.code, 1);
    assert.match(bad.err, /出典/u);
    const good = await here.ws(
      front,
      "ledger",
      "check-close",
      "--way",
      "dropped",
      "--evidence",
      "w-0000000001",
    );
    assert.equal(good.code, 0, good.err);
    // 作業の記録を使わないコマンドは --book を黙って受けず、何も送る前に拒む
    const withBook = await here.ws(
      front,
      "ledger",
      "check-close",
      "--way",
      "dropped",
      "--book",
      BOOK,
    );
    assert.equal(withBook.code, 2);
    assert.match(withBook.err, /--book を使わない/u);
  });

  test("放置は作業の記録を使う側の監視が数えさせ、ws ledger neglect で最後の結果を見る", async () => {
    const counted = await post(front, "neglect", {
      book: BOOK,
      alive: [],
      shown: [],
      now: "2015-04-29 12:00",
    });
    assert.equal(counted.status, 200);
    assert.deepEqual(
      (counted.body.fresh as { id: string }[]).map((row) => row.id),
      ["R-1", "R-2"],
    );
    const seen = await here.ws(front, "ledger", "neglect", "--book", BOOK);
    assert.equal(seen.code, 0, seen.err);
    assert.match(seen.out, /放置されているタスク: 2 件 \(2015-04-29 12:00 に数えた\)/u);
  });

  test("窓口と持ち主のほかは、作業の記録を読み書きできない。トークンの無い頼みは通らない", async () => {
    const worker = here.enroll("worker", "worker-1");
    const reply = await post(worker, "sync", input([]));
    assert.equal(reply.status, 403);
    const anonymous = await post("no-such-token", "sync", input([]));
    assert.equal(anonymous.status, 401);
    const owner = here.enroll("owner", "持ち主");
    const rows = await here.wsWith({ WS_LEDGER_BOOK: BOOK }, owner, "ledger", "rows");
    assert.equal(rows.code, 0, rows.err);
  });

  test("大きな作業の記録 (2 MB を超える) も受け取る", async () => {
    const big = Array.from({ length: 3000 }, (_, index) => ({
      id: `B-${index}`,
      what: "あ".repeat(300),
    }));
    const reply = await post(front, "prepare", {
      ...input(big),
      book: "/tmp/big",
      previous: ledgerOf([]),
    });
    assert.equal(reply.status, 200);
    assert.equal(((reply.body.ledger as Record<string, unknown[]>).found ?? []).length, 3000);
  });
});
