import assert from "node:assert/strict";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, test } from "node:test";
import { Ledger } from "../../src/core/app/ledger.ts";
import { Requests } from "../../src/core/app/requests.ts";
import type { Actor } from "../../src/core/domain/actor.ts";
import { actorId } from "../../src/core/domain/ids.ts";
import { closeErrors } from "../../src/core/domain/ledger.ts";
import { docOf, linksOf, mergeRequests } from "../../src/core/domain/requests.ts";
import { SqliteStore } from "../../src/core/store/sqlite.ts";

// 本人の要求 (出典 → 要求 → タスク → 結果) を中央で持つ。目的は、要求と結果が消えないこと・
// 要求からタスクと出典への結び付きを記録に持つこと・要求に結ばれていないタスクを窓口の理由で取り下げられること。

const FRONT: Actor = { id: actorId("front-1"), kind: "front" };
const BOOK = "/tmp/dash";

const req = (id: string, extra: Record<string, unknown> = {}) => ({
  id,
  what: `要求 ${id}`,
  kind: "頼み",
  words: [`w-${id}`],
  tasks: [],
  state: "open",
  opened_at: "2015-04-01 10:00:01",
  touched_at: "2015-04-01 10:00:01",
  ...extra,
});

const file = (rows: unknown[], extra: Record<string, unknown> = {}) => ({
  since: "2015-04-01 09:00:01",
  rows,
  none: {},
  no_request: {},
  ...extra,
});

function site(path = ":memory:") {
  const store = new SqliteStore(path);
  let tick = 0;
  const now = () => new Date(Date.UTC(2015, 3, 1, 0, 0, tick++)).toISOString();
  return {
    store,
    requests: new Requests({ store, now }),
    ledger: new Ledger({
      store,
      now,
      newId: (() => {
        let n = 0;
        return () => `e${++n}`;
      })(),
    }),
  };
}

describe("要求を合わせる決まり", () => {
  test("書こうとした requests.json に無い要求は、中央から戻す", () => {
    const stored = docOf(file([req("r-1"), req("r-2")]));
    const { doc, restored } = mergeRequests(stored, docOf(file([req("r-2")])));
    assert.deepEqual(restored, ["r-1"]);
    assert.deepEqual(
      doc.rows.map((row) => row.id),
      ["r-2", "r-1"],
    );
  });

  test("言葉とタスクの結び付きは外さない。中身 (状態など) は書こうとした方を使う", () => {
    const stored = docOf(file([req("r-1", { tasks: ["ledger:A-1"] })]));
    const incoming = docOf(file([req("r-1", { tasks: ["pr:#7"], words: ["w-x"], state: "done" })]));
    const row = mergeRequests(stored, incoming).doc.rows[0];
    assert.deepEqual(row?.data.tasks, ["pr:#7", "ledger:A-1"]);
    assert.deepEqual(row?.data.words, ["w-x", "w-r-1"]);
    assert.equal(row?.data.state, "done");
  });

  test("閉じた要求の結果は、結果の無い書き戻しで落とさない。開き直した要求には戻さない", () => {
    const result = { kind: "出した", evidence: ["#7 2015-04-02"] };
    const stored = docOf(
      file([req("r-1", { state: "done", result }), req("r-2", { state: "done", result })]),
    );
    const incoming = docOf(file([req("r-1", { state: "done" }), req("r-2", { state: "open" })]));
    const rows = mergeRequests(stored, incoming).doc.rows;
    assert.deepEqual(rows[0]?.data.result, result);
    assert.equal(rows[1]?.data.result, undefined);
  });

  test("要求に結んだ言葉は「応える物が無い」から外し、ほかの理由は消さずに合わせる", () => {
    const stored = docOf(
      file([], { none: { "w-a": "挨拶", "w-b": "礼" }, no_request: { "ledger:X": "前から" } }),
    );
    const incoming = docOf(file([req("r-1", { words: ["w-a"] })], { none: {}, no_request: {} }));
    const { meta } = mergeRequests(stored, incoming).doc;
    assert.deepEqual(meta.none, { "w-b": "礼" });
    assert.deepEqual(meta.noRequest, { "ledger:X": "前から" });
  });

  test("外したつながりは、外す前の版を書き戻されても付け直さない。外した記録は残る", () => {
    const gone = { ref: "child:wrong", at: "2015-04-02 10:00:00", why: "別件", by: "front" };
    const stored = docOf(file([req("r-1", { tasks: ["child:wrong", "pr:#7"], unlinked: [gone] })]));
    // 外す前の控えから書き戻した版 (unlinked が無く、タスクに child:wrong が残っている)
    const incoming = docOf(file([req("r-1", { tasks: ["child:wrong", "pr:#7"] })]));
    const { doc, notes } = mergeRequests(stored, incoming);
    const row = doc.rows[0];
    assert.deepEqual(row?.data.tasks, ["pr:#7"]);
    assert.deepEqual(row?.data.unlinked, [gone]);
    assert.deepEqual(
      linksOf(row ?? { id: "", data: {} }).map((link) => `${link.kind}:${link.ref}`),
      ["word:w-r-1", "pr:#7"],
    );
    assert.equal(notes.filter((note) => note.type === "link_removed").length, 0);
  });

  test("新しく外した言葉とタスクを除き、外した出来事を残す", () => {
    const stored = docOf(file([req("r-1", { words: ["w-a", "w-b"], tasks: ["item:q-1"] })]));
    const unlinked = [
      { ref: "w-b", at: "2015-04-02 10:00:00", why: "別の要求の言葉", by: "front", to: "r-2" },
      { ref: "item:q-1", at: "2015-04-02 10:00:01", why: "別件", by: "front" },
    ];
    const incoming = docOf(file([req("r-1", { words: ["w-a"], tasks: [], unlinked })]));
    const { doc, notes } = mergeRequests(stored, incoming);
    assert.deepEqual(doc.rows[0]?.data.words, ["w-a"]);
    assert.deepEqual(doc.rows[0]?.data.tasks, []);
    assert.deepEqual(
      notes.filter((note) => note.type === "link_removed").map((note) => note.ref),
      ["w-b", "item:q-1"],
    );
  });

  test("付け直したつながりは戻し、付け直しの記録は古い版の外した記録より勝つ", () => {
    const gone = { ref: "child:c", at: "2015-04-02 10:00:00", why: "誤り", by: "front" };
    const back = { ...gone, relinked: { at: "2015-04-03 09:00:00", by: "front" } };
    const stored = docOf(file([req("r-1", { tasks: [], unlinked: [gone] })]));
    const incoming = docOf(file([req("r-1", { tasks: ["child:c"], unlinked: [back] })]));
    const { doc, notes } = mergeRequests(stored, incoming);
    assert.deepEqual(doc.rows[0]?.data.tasks, ["child:c"]);
    assert.deepEqual(doc.rows[0]?.data.unlinked, [back]);
    assert.deepEqual(
      notes.filter((note) => note.type === "link_relinked").map((note) => note.ref),
      ["child:c"],
    );
    // 付け直した後に、外したままの古い版を書き戻しても、付け直しは消えない
    const again = mergeRequests(doc, docOf(file([req("r-1", { tasks: [], unlinked: [gone] })])));
    assert.deepEqual(again.doc.rows[0]?.data.tasks, ["child:c"]);
  });

  test("待つものは id ごとに新しい方を使い、片方にしか無いものも残す", () => {
    const waiting = { id: "wt-1", what: "承認", state: "waiting", updated_at: "2015-04-02 10:00" };
    const arrived = { ...waiting, state: "arrived", updated_at: "2015-04-02 12:00" };
    const other = { id: "wt-2", what: "CI", state: "waiting", updated_at: "2015-04-02 11:00" };
    const stored = docOf(file([req("r-1", { waits: [arrived, other] })]));
    const incoming = docOf(file([req("r-1", { waits: [waiting] })]));
    const row = mergeRequests(stored, incoming).doc.rows[0];
    assert.deepEqual(row?.data.waits, [arrived, other]);
    // 同じ時刻に書き換えたら、書こうとした方を使う
    const dropped = { ...waiting, state: "dropped" };
    const tie = mergeRequests(
      docOf(file([req("r-1", { waits: [waiting] })])),
      docOf(file([req("r-1", { waits: [dropped] })])),
    );
    assert.deepEqual(tie.doc.rows[0]?.data.waits, [dropped]);
  });

  test("結び付きは、出典の言葉と 4 種類のタスクに分ける。形の違うタスクは結ばない", () => {
    const links = linksOf({
      id: "r-1",
      data: req("r-1", {
        tasks: ["ledger:A-1", "item:q-1", "child:c-1", "pr:#3", "pr:other#4", "なにか"],
      }),
    });
    assert.deepEqual(
      links.map((link) => `${link.kind}:${link.ref}`),
      ["word:w-r-1", "ledger:A-1", "item:q-1", "child:c-1", "pr:#3", "pr:other#4"],
    );
  });
});

describe("要求の記録", () => {
  test("受け取った要求・結び付き・結果を表に持ち、出来事を残す", () => {
    const here = site();
    const out = here.requests.sync(FRONT, {
      book: BOOK,
      actor: "coord.py request new",
      incoming: file([
        req("r-1", {
          tasks: ["ledger:A-1"],
          state: "done",
          result: { kind: "出した", evidence: ["#7"] },
        }),
      ]),
    });
    assert.deepEqual(out.restored, []);
    assert.deepEqual(here.requests.linked(BOOK, "ledger"), ["A-1"]);
    assert.deepEqual(here.requests.linked(BOOK, "word"), ["w-r-1"]);
    assert.deepEqual(
      here.requests.history(BOOK).map((entry) => entry.note.type),
      ["request_added", "result_filled"],
    );
    // 書き戻しで要求が抜けても戻す
    const again = here.requests.sync(FRONT, { book: BOOK, actor: "前の版", incoming: file([]) });
    assert.deepEqual(again.restored, ["r-1"]);
    assert.deepEqual(
      (again.requests.rows as { id: string }[]).map((row) => row.id),
      ["r-1"],
    );
  });

  test("ファイルの DB を開き直しても、要求と結果が残る", () => {
    const path = join(mkdtempSync(join(tmpdir(), "requests-")), "db.sqlite");
    const first = site(path);
    first.requests.sync(FRONT, {
      book: BOOK,
      actor: "t",
      incoming: file([
        req("r-1", { state: "hold", result: { kind: "保留", evidence: ["w-r-1"] } }),
      ]),
    });
    first.store.close();
    const second = site(path);
    const copy = second.requests.copy(BOOK) as { rows: { result: { kind: string } }[] };
    assert.equal(copy.rows[0]?.result.kind, "保留");
    second.store.close();
  });
});

describe("タスクの取り下げの決まり", () => {
  test("要求に結ばれたタスクだけ本人の出典が要る。ほかは窓口の理由で取り下げられる", () => {
    assert.match(closeErrors("dropped", "窓口の読み", new Set(), true)[0] ?? "", /出典/);
    assert.deepEqual(
      closeErrors("dropped", "窓口の読み: 前の PR で済んでいた", new Set(), false),
      [],
    );
    assert.match(closeErrors("dropped", "", new Set(), false)[0] ?? "", /理由が要る/);
  });

  const ledgerOf = (open: unknown[], done: unknown[] = []) => ({
    hasLedger: true,
    ledger: { found: open },
    hasDone: true,
    ledgerDone: done,
  });
  const write = (here: ReturnType<typeof site>, open: unknown[], done: unknown[] = []) => {
    const outcome = here.ledger.sync(FRONT, {
      book: BOOK,
      actor: "t",
      at: "2015-04-01 10:00",
      incoming: ledgerOf(open, done),
      previous: ledgerOf([]),
      ownerItems: [],
    });
    assert.ok(outcome.ok);
    return outcome;
  };
  const drop = (id: string, evidence: string, extra: Record<string, unknown> = {}) => ({
    id,
    section: "found",
    closed_at: "2015-04-01 10:05",
    closed_how: "dropped",
    evidence,
    ...extra,
  });

  test("作業の記録では、結ばれたタスクとその子孫に本人の出典を要り、結ばれていないタスクは窓口の理由で閉じる", () => {
    const here = site();
    write(here, [{ id: "A-1" }, { id: "A-2", parent: "A-1" }, { id: "B-1" }]);
    here.requests.sync(FRONT, {
      book: BOOK,
      actor: "t",
      incoming: file([req("r-1", { tasks: ["ledger:A-1"] })]),
    });
    const out = write(
      here,
      [],
      [
        drop("A-2", "窓口の理由: 重なり"),
        drop("A-1", "窓口の理由: 重なり"),
        drop("B-1", "窓口の理由: 重なり"),
      ],
    );
    assert.deepEqual(
      Object.values(out.ledger)
        .flat()
        .map((row) => (row as { id: string }).id),
      ["A-1", "A-2"],
    );
    assert.deepEqual(
      out.ledgerDone.map((row) => (row as { id: string }).id),
      ["B-1"],
    );
  });

  test("要求をまだ受け取っていない作業の記録は、前からの決まりのまま全部のタスクに出典を要る", () => {
    const here = site();
    write(here, [{ id: "B-1" }]);
    const out = write(here, [], [drop("B-1", "窓口の理由: 重なり")]);
    assert.deepEqual(out.ledgerDone, []);
  });
});
