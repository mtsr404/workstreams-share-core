import assert from "node:assert/strict";
import { describe, test } from "node:test";
import { Ledger, type SyncResult } from "../../src/core/app/ledger.ts";
import type { Actor } from "../../src/core/domain/actor.ts";
import { actorId } from "../../src/core/domain/ids.ts";
import { neglected, parentOf, withParent } from "../../src/core/domain/ledger.ts";
import { rowOf } from "../../src/core/domain/row.ts";
import { SqliteStore } from "../../src/core/store/sqlite.ts";

// タスクの親子。タスクの parent の欄に親のタスクの id を書くと、中央はタスクの記録の親 (parentId) として持つ。
// 目的は、親子のどのタスクも抜けない・放置されないこと。

const FRONT: Actor = { id: actorId("front-1"), kind: "front" };
const BOOK = "/tmp/dash-tree";
const NOW = "2015-04-08 12:00";

type Row = Record<string, unknown>;
type State = { ledger: Record<string, Row[]>; ledger_done: Row[] };

const row = (id: string, extra: Row = {}): Row => ({
  id,
  what: id,
  added_at: "2015-04-08 09:00",
  revisit_at: "2015-04-07 09:00",
  ...extra,
});

const DROPPED = { closed_how: "dropped", evidence: "w-0000000001" };
const VERIFIED = { closed_how: "verified", evidence: "画面で確かめた" };

/** 作業の記録 1 つ。書くたびに中央を通し、中央から作り直した作業の記録を持つ。 */
function bookOf(ledger: Record<string, Row[]>) {
  const store = new SqliteStore(":memory:");
  let tick = 0;
  let n = 0;
  const center = new Ledger({
    store,
    now: () => new Date(Date.UTC(2015, 3, 8, 0, 0, tick++)).toISOString(),
    newId: () => `e${++n}`,
  });
  let file: State = { ledger: structuredClone(ledger), ledger_done: [] };
  const write = (state: State, at = "2015-04-08 10:00"): readonly string[] => {
    const outcome = center.sync(FRONT, {
      book: BOOK,
      actor: "テスト",
      at,
      incoming: {
        hasLedger: true,
        ledger: state.ledger,
        hasDone: true,
        ledgerDone: state.ledger_done,
      },
      previous: {
        hasLedger: true,
        ledger: file.ledger,
        hasDone: true,
        ledgerDone: file.ledger_done,
      },
      ownerItems: [],
    });
    assert.ok(outcome.ok);
    const result: SyncResult = outcome;
    file = {
      ledger: result.ledger as State["ledger"],
      ledger_done: result.ledgerDone as State["ledger_done"],
    };
    return outcome.warns;
  };
  write(file);
  return {
    store,
    center,
    read: () => structuredClone(file),
    edit(change: (state: State) => void, at?: string): readonly string[] {
      const state = structuredClone(file);
      change(state);
      return write(state, at);
    },
    /** 開いたタスクの id と、そのタスクの記録の親のタスクの id。 */
    tree(): Record<string, string | null> {
      const tasks = store.allTasks();
      const idOf = new Map(tasks.map((task) => [task.id, rowOf(task)?.id ?? null]));
      return Object.fromEntries(
        tasks
          .filter((task) => task.status === "ready")
          .map((task) => [
            rowOf(task)?.id,
            task.parentId === null ? null : (idOf.get(task.parentId) ?? null),
          ]),
      );
    },
    open(): string[] {
      return Object.values(file.ledger).flatMap((rows) => rows.map((one) => String(one.id)));
    },
    done(): string[] {
      return file.ledger_done.map((one) => String(one.id));
    },
  };
}

/** 開いたタスク id を閉じたタスクへ移す (state の書き換えだけ。中央が受け付けるかは別)。 */
function close(state: State, id: string, how: Row): void {
  for (const [section, rows] of Object.entries(state.ledger)) {
    const index = rows.findIndex((one) => one.id === id);
    if (index < 0) continue;
    const [taken] = rows.splice(index, 1);
    state.ledger_done.push({ ...taken, section, closed_at: "2015-04-08 11:00", ...how });
    return;
  }
  throw new Error(`開いたタスクに ${id} が無い`);
}

const find = (state: State, id: string): Row => {
  for (const rows of Object.values(state.ledger)) {
    const hit = rows.find((one) => one.id === id);
    if (hit !== undefined) return hit;
  }
  throw new Error(`開いたタスクに ${id} が無い`);
};

describe("タスクの親子 (タスクの記録の親として持つ)", () => {
  test("parent の欄のタスクが、中央ではタスクの記録の親になる。深さに制限は無い", () => {
    const book = bookOf({
      found: [
        row("P"),
        row("C", { parent: "P" }),
        row("G", { parent: "C" }),
        row("GG", { parent: "G" }),
      ],
      unassigned: [row("X")],
    });
    assert.deepEqual(book.tree(), { P: null, C: "P", G: "C", GG: "G", X: null });
    const rows = book.center.rowsOf(BOOK);
    assert.deepEqual(
      rows.map((one) => [one.id, one.parent]),
      [
        ["P", null],
        ["C", "P"],
        ["G", "C"],
        ["GG", "G"],
        ["X", null],
      ],
    );
    // コピーのタスクは、parent の欄がそのまま (読む側の形は欄が増えるだけ)
    assert.equal(find(book.read(), "G").parent, "C");
    assert.equal("parent" in find(book.read(), "P"), false);
  });

  test("足したタスクに親を付け、付け替え、外せる。区分が違っても親子になる", () => {
    const book = bookOf({ found: [row("P"), row("Q")], unassigned: [] });
    book.edit((s) => s.ledger.unassigned?.push(row("C", { parent: "P" })));
    assert.equal(book.tree().C, "P");
    book.edit((s) => {
      find(s, "C").parent = "Q";
    });
    assert.equal(book.tree().C, "Q");
    book.edit((s) => {
      delete find(s, "C").parent;
    });
    assert.equal(book.tree().C, null);
  });

  test("親の無いタスクは今のまま (欄も足さない)", () => {
    const book = bookOf({ found: [row("A"), row("B")] });
    const before = JSON.stringify(book.read());
    assert.deepEqual(
      book.edit(() => {}),
      [],
    );
    assert.equal(JSON.stringify(book.read()), before);
    assert.deepEqual(book.tree(), { A: null, B: null });
  });

  test("輪を作る付け替えは止め、前の親に戻す", () => {
    const book = bookOf({
      found: [row("P"), row("C", { parent: "P" }), row("G", { parent: "C" })],
    });
    const warns = book.edit((s) => {
      find(s, "P").parent = "G";
    });
    assert.ok(
      warns.some((warn) => warn.includes("P") && warn.includes("輪")),
      warns.join("\n"),
    );
    assert.equal("parent" in find(book.read(), "P"), false);
    assert.deepEqual(book.tree(), { P: null, C: "P", G: "C" });
    // 自分を親にするのも輪
    const self = book.edit((s) => {
      find(s, "G").parent = "G";
    });
    assert.ok(self.some((warn) => warn.includes("自分")));
    assert.equal(find(book.read(), "G").parent, "C");
  });

  test("同じ書き換えで 2 行が互いを親にしても、輪にしない", () => {
    const book = bookOf({ found: [row("A"), row("B")] });
    const warns = book.edit((s) => {
      find(s, "A").parent = "B";
      find(s, "B").parent = "A";
    });
    // 先に確かめた A を戻す (B の親 A はそのまま)
    assert.equal(warns.length, 1);
    assert.deepEqual(book.tree(), { A: null, B: "A" });
  });

  test("開いたタスクに無い親 (閉じたタスク・無いタスク) は付けない", () => {
    const book = bookOf({ found: [row("A"), row("Gone")] });
    book.edit((s) => close(s, "Gone", VERIFIED));
    const warns = book.edit((s) => {
      s.ledger.found?.push(row("N", { parent: "Gone" }), row("M", { parent: "nothing" }));
    });
    assert.equal(warns.length, 2);
    assert.equal("parent" in find(book.read(), "N"), false);
    assert.deepEqual(book.tree(), { A: null, N: null, M: null });
  });
});

describe("閉じ方 (開いた子があるタスクは閉じない)", () => {
  test("開いた子があるタスクは閉じず、理由と開いた子の id を出す", () => {
    const book = bookOf({
      found: [row("P"), row("C1", { parent: "P" }), row("C2", { parent: "P" })],
    });
    const warns = book.edit((s) => close(s, "P", VERIFIED));
    const warn = warns.find((one) => one.includes("P は閉じなかった"));
    assert.ok(warn !== undefined, warns.join("\n"));
    assert.ok(warn.includes("開いた子がある (C1, C2)"));
    assert.ok(warn.includes("--parent"));
    assert.deepEqual(book.done(), []);
    assert.deepEqual(book.open(), ["P", "C1", "C2"]);
  });

  test("子を閉じてからなら閉じられる。同じ書き換えで子と一緒に閉じてもよい", () => {
    const book = bookOf({
      found: [row("P"), row("C", { parent: "P" }), row("Q"), row("D", { parent: "Q" })],
    });
    book.edit((s) => close(s, "C", VERIFIED));
    assert.deepEqual(
      book.edit((s) => close(s, "P", VERIFIED)),
      [],
    );
    assert.deepEqual(
      book.edit((s) => {
        close(s, "D", DROPPED);
        close(s, "Q", DROPPED);
      }),
      [],
    );
    assert.deepEqual(book.done(), ["C", "P", "Q", "D"]);
  });

  test("一緒に閉じようとした子が閉じられなければ、親も閉じない (孫まで)", () => {
    const book = bookOf({
      found: [row("P"), row("C", { parent: "P" }), row("G", { parent: "C" })],
    });
    const warns = book.edit((s) => {
      close(s, "G", { closed_how: "verified", evidence: "" });
      close(s, "C", VERIFIED);
      close(s, "P", VERIFIED);
    });
    assert.equal(warns.length, 3, warns.join("\n"));
    assert.deepEqual(book.open(), ["P", "C", "G"]);
  });

  test("取り下げも同じ。子を付け替えれば親を取り下げられる", () => {
    const book = bookOf({ found: [row("P"), row("C", { parent: "P" }), row("Q")] });
    const warns = book.edit((s) => close(s, "P", DROPPED));
    assert.ok(warns.some((one) => one.includes("ledger drop P --with-children")));
    book.edit((s) => {
      find(s, "C").parent = "Q";
    });
    assert.deepEqual(
      book.edit((s) => close(s, "P", DROPPED)),
      [],
    );
    assert.deepEqual(book.tree(), { C: "Q", Q: null });
  });

  test("閉じたタスクは、閉じたときの親を中央に残す", () => {
    const book = bookOf({ found: [row("P"), row("C", { parent: "P" })] });
    book.edit((s) => close(s, "C", VERIFIED));
    const closed = book.store.allTasks().find((task) => rowOf(task)?.id === "C");
    const parent = book.store.allTasks().find((task) => rowOf(task)?.id === "P");
    assert.equal(closed?.parentId, parent?.id);
    assert.equal(book.read().ledger_done[0]?.parent, "P");
  });
});

describe("放置の検出 (親子)", () => {
  const rowsOf = (ledger: Record<string, readonly unknown[]>) =>
    Object.entries(ledger).flatMap(([section, rows]) => rows.map((data) => ({ section, data })));
  const run = (
    ledger: Record<string, readonly unknown[]>,
    closed: readonly unknown[] = [],
    alive: readonly string[] = [],
  ) =>
    neglected(rowsOf(ledger), new Set(alive), new Set(), NOW, new Map(), closed).map((one) => [
      one.id,
      one.reason,
    ]);

  test("子のどれかが動いていれば、親は放置に数えない (14 日動いていない親も)", () => {
    const mover = { kind: "child", name: "kid" };
    assert.deepEqual(
      run(
        {
          found: [
            row("P", { added_at: "2015-03-08 09:00" }),
            row("C-dead", { parent: "P" }),
            row("C-live", { parent: "P", mover }),
          ],
        },
        [],
        ["kid"],
      ),
      [["C-dead", "進める人が決まっていない"]],
    );
  });

  test("孫が動いていれば、祖父も放置でない", () => {
    assert.deepEqual(
      run(
        {
          found: [
            row("P"),
            row("C", { parent: "P" }),
            row("G", { parent: "C", revisit_at: "2015-04-11 09:00" }),
          ],
        },
        [],
      ),
      [],
    );
  });

  test("子が全部放置なら、親は自分の動いている証拠で決まる", () => {
    assert.deepEqual(
      run({ found: [row("P"), row("C", { parent: "P" })] }).map(([id]) => id),
      ["C", "P"],
    );
  });

  test("開いた子がもう無いのに閉じていない親は、14 日を待たずに放置 (on_hold を除く)", () => {
    const closed = [
      { ...row("C1", { parent: "P" }), closed_at: "2015-04-08 10:00" },
      { ...row("C2", { parent: "P" }), closed_at: "2015-04-08 11:30" },
      { ...row("H1", { parent: "H" }), closed_at: "2015-04-08 11:00" },
    ];
    const got = neglected(
      rowsOf({
        found: [
          row("P", { revisit_at: "2015-04-15 09:00", mover: { kind: "child", name: "kid" } }),
        ],
        on_hold: [row("H")],
      }),
      new Set(["kid"]),
      new Set(),
      NOW,
      new Map(),
      closed,
    );
    assert.deepEqual(
      got.map((one) => [one.id, one.reason, one.since]),
      [["P", "分けた作業は全部終わったのに、このタスクが閉じていない", "2015-04-08 11:30"]],
    );
  });

  test("子を 1 つでも開いたまま持つ親は、子の閉じた分では放置にしない", () => {
    const closed = [{ ...row("C1", { parent: "P" }), closed_at: "2015-04-08 10:00" }];
    assert.deepEqual(
      run(
        { found: [row("P"), row("C2", { parent: "P", revisit_at: "2015-04-11 09:00" })] },
        closed,
      ),
      [],
    );
  });

  test("取り込んだ記録に親子の輪があっても止まらない", () => {
    assert.deepEqual(
      run({ found: [row("A", { parent: "B" }), row("B", { parent: "A" })] }).map(([id]) => id),
      ["A", "B"],
    );
  });

  test("中央の放置の数えは、閉じた子を見る", () => {
    const book = bookOf({
      found: [row("P", { revisit_at: "2015-04-15 09:00" }), row("C", { parent: "P" })],
    });
    book.edit((s) => close(s, "C", VERIFIED));
    const out = book.center.neglect(BOOK, { alive: [], shown: [], now: NOW });
    assert.deepEqual(
      out.rows.map((one) => [one.id, one.reason]),
      [["P", "分けた作業は全部終わったのに、このタスクが閉じていない"]],
    );
  });
});

describe("親の欄の読み書き", () => {
  test("parentOf と withParent", () => {
    assert.equal(parentOf({ parent: "P" }), "P");
    assert.equal(parentOf({ parent: "" }), null);
    assert.equal(parentOf({}), null);
    assert.equal(parentOf("x"), null);
    assert.deepEqual(withParent({ id: "A", parent: "P", what: "w" }, null), { id: "A", what: "w" });
    assert.deepEqual(withParent({ id: "A", parent: "P" }, "Q"), { id: "A", parent: "Q" });
  });

  test("取り込んだ記録の輪は、記録の親にしない", () => {
    const book = bookOf({ found: [row("A", { parent: "B" }), row("B", { parent: "A" })] });
    const tree = book.tree();
    assert.ok(tree.A === null || tree.B === null, JSON.stringify(tree));
  });
});
