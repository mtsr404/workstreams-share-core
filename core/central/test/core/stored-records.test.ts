import assert from "node:assert/strict";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";
import { Ledger } from "../../src/core/app/ledger.ts";
import { actorId } from "../../src/core/domain/ids.ts";
import { SqliteStore } from "../../src/core/store/sqlite.ts";

// 前の版の中央が書いた DB を、そのまま開いて続けられること。
// 前の版の記録は、タスクに要らない欄 (criteria・ask など) も持ち、タスクでない記録 (kind が row でない) も同じ表にある。

const BOOK = "/tmp/dash";

function oldDb(): string {
  const path = join(mkdtempSync(join(tmpdir(), "ledger-old-")), "db.sqlite");
  new SqliteStore(path).close(); // 表を作る
  const db = new DatabaseSync(path);
  const extra = {
    criteria: [],
    exclusions: [],
    handoffs: [],
    discoveredFrom: null,
    after: [],
    ask: null,
    recap: null,
    marks: [],
    reviewDue: false,
    flow: null,
    pendingWithdrawal: null,
    priority: null,
  };
  const row = (data: Record<string, unknown>) => ({
    book: BOOK,
    id: String(data.id),
    section: "found",
    data,
    movedAt: "2015-04-07 10:00",
    revisitSets: 0,
  });
  const tasks = [
    {
      id: "T1",
      parentId: null,
      kind: "row",
      title: "甲",
      source: null,
      createdBy: "front-1",
      ...extra,
      row: row({ id: "A", what: "甲" }),
      status: "ready",
    },
    {
      id: "T2",
      parentId: null,
      kind: "unit",
      title: "タスクでない記録",
      ...extra,
      status: "ready",
    },
    {
      id: "T3",
      parentId: null,
      kind: "row",
      title: "乙",
      source: null,
      createdBy: "front-1",
      ...extra,
      row: row({ id: "B", what: "乙", closed_how: "verified", evidence: "見た" }),
      status: "done",
      closure: { how: "row", way: "verified", evidence: "見た", note: null },
      acknowledged: true,
    },
  ];
  tasks.forEach((task, index) => {
    db.prepare(
      "INSERT INTO tasks (id, parent_id, status, assignee, seq, data) VALUES (?, NULL, ?, NULL, ?, ?)",
    ).run(task.id, task.status, index + 1, JSON.stringify(task));
  });
  const book = {
    book: BOOK,
    importedAt: "2015-04-07 10:00",
    sections: ["found"],
    hasLedger: true,
    hasDone: true,
    pos: { T1: 0, T3: 0 },
    version: 1,
    told: {},
  };
  db.prepare("INSERT INTO ledger_books (book, data) VALUES (?, ?)").run(BOOK, JSON.stringify(book));
  db.close();
  return path;
}

test("前の版の記録を読み、タスクでない記録は作業の記録に出さず、新しいタスクの ID はその後に続ける", () => {
  const store = new SqliteStore(oldDb());
  const ledger = new Ledger({ store, now: () => "2015-04-08T01:00:00Z", newId: () => "e1" });
  assert.deepEqual(ledger.copy(BOOK).ledger, { found: [{ id: "A", what: "甲" }] });
  assert.deepEqual(
    ledger.rowsOf(BOOK).map((row) => [row.task, row.id, row.status, row.closure?.way ?? null]),
    [
      ["T1", "A", "open", null],
      ["T3", "B", "closed", "verified"],
    ],
  );
  const result = ledger.sync(
    { id: actorId("front-1"), kind: "front" },
    {
      book: BOOK,
      actor: "test",
      at: "2015-04-08 10:00",
      incoming: {
        hasLedger: true,
        ledger: { found: [{ id: "A", what: "甲" }, { id: "C" }] },
        hasDone: true,
        ledgerDone: [{ id: "B", what: "乙", closed_how: "verified", evidence: "見た" }],
      },
      previous: null,
      ownerItems: [],
    },
  );
  assert.ok(result.ok);
  assert.equal(store.taskCount(), 4);
  assert.deepEqual(
    store.allTasks().map((task) => [task.id, task.row.id]),
    [
      ["T1", "A"],
      ["T3", "B"],
      ["T4", "C"],
    ],
  );
  store.close();
});
