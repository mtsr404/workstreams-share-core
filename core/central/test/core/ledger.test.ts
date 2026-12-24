import assert from "node:assert/strict";
import { describe, test } from "node:test";
import { Ledger, type SyncInput, type SyncResult } from "../../src/core/app/ledger.ts";
import type { Actor } from "../../src/core/domain/actor.ts";
import { actorId } from "../../src/core/domain/ids.ts";
import {
  closeErrors,
  daysBefore,
  type IncomingLedger,
  moveKind,
  neglected,
  neglectSummary,
  type RowMove,
} from "../../src/core/domain/ledger.ts";
import { rowOf } from "../../src/core/domain/row.ts";
import { SqliteStore } from "../../src/core/store/sqlite.ts";

// 作業の記録を中央のタスクの記録で持つ。目的は、タスクが抜けない・閉じられずに放置されない・放置に気づけること。

const FRONT: Actor = { id: actorId("front-1"), kind: "front" };
const BOOK = "/tmp/dash";

const ROW_A = {
  id: "A-1",
  what: "甲",
  from: "会議",
  needs: "乙",
  status: "着手",
  added_at: "2015-03-31 09:00",
  revisit_at: "2015-04-02 09:00",
  mover: { kind: "child", name: "child-p", at: "2015-03-31 09:00" },
};
const ROW_B = {
  id: "B-1",
  what: "丙",
  from: "x",
  needs: "y",
  status: "z",
  revisit_at: "2015-03-31 09:00",
};
const DONE_OLD = {
  id: "D-old",
  what: "前",
  section: "found",
  closed_at: "2015-03-20 10:00",
  closed_note: "済み",
};

type State = {
  ledger: Record<string, Record<string, unknown>[]>;
  ledger_done: Record<string, unknown>[];
};

const state0 = (): State =>
  structuredClone({
    ledger: { unassigned: [ROW_A], found: [ROW_B], on_hold: [] },
    ledger_done: [DONE_OLD, DONE_OLD],
  });

const incoming = (state: Partial<State>): IncomingLedger => ({
  hasLedger: "ledger" in state,
  ledger: state.ledger,
  hasDone: "ledger_done" in state,
  ledgerDone: state.ledger_done,
});

/** 作業の記録 1 つの、作業の記録を使う側の state.json に当たるもの。書くたびに中央を通す。 */
function bookOf(
  initial: Partial<State> = state0(),
  timing: { readonly clock?: () => number; readonly pendingMs?: number } = {},
) {
  const store = new SqliteStore(":memory:");
  let tick = 0;
  const ledger = new Ledger({
    ...timing,
    store,
    now: () => new Date(Date.UTC(2015, 11, 2, 0, 0, tick++)).toISOString(),
    newId: (() => {
      let n = 0;
      return () => `e${++n}`;
    })(),
  });
  let file: Partial<State> = structuredClone(initial);
  const input = (state: Partial<State>, actor: string, at: string): SyncInput => ({
    book: BOOK,
    actor,
    at,
    incoming: incoming(state),
    previous: incoming(file),
    ownerItems: ["q-graph"],
  });
  const apply = (state: Partial<State>, result: SyncResult): Partial<State> => {
    const next: Partial<State> = { ...state };
    if (result.setLedger) next.ledger = result.ledger as State["ledger"];
    if (result.setDone) next.ledger_done = result.ledgerDone as State["ledger_done"];
    return next;
  };
  return {
    store,
    ledger,
    read: () => structuredClone(file),
    write(state: Partial<State>, actor = "テスト", at = "2015-04-01 10:00"): readonly string[] {
      const outcome = ledger.sync(FRONT, input(state, actor, at));
      assert.ok(outcome.ok);
      file = apply(state, outcome);
      return outcome.warns;
    },
    edit(
      change: (state: State) => void,
      actor = "テスト",
      at = "2015-04-01 10:00",
    ): readonly string[] {
      const state = structuredClone(file) as State;
      change(state);
      return this.write(state, actor, at);
    },
    events(rowId?: string) {
      return store.allTasks().flatMap((task) => {
        const row = rowOf(task);
        if (row === null || (rowId !== undefined && row.id !== rowId)) return [];
        return ledger
          .history(BOOK, row.id)
          .map((entry) => [row.id, entry.kind, entry.actor, entry.detail]);
      });
    },
    moves(): Record<string, [string | null, number]> {
      return Object.fromEntries(
        store
          .allTasks()
          .filter((task) => task.status === "ready")
          .flatMap((task) => {
            const row = rowOf(task);
            return row === null ? [] : [[row.id, [row.movedAt, row.revisitSets]]];
          }),
      );
    },
    input,
  };
}

describe("タスクを中央の記録で持つ", () => {
  test("取り込みは一度だけで、コピーは取り込む前と同じ形 (並び・欄の順まで)", () => {
    const book = bookOf();
    const before = JSON.stringify(book.read());
    assert.deepEqual(book.write(book.read()), []);
    assert.equal(JSON.stringify(book.read()), before);
    const imported = () => book.events().filter((event) => event[1] === "imported").length;
    // 同じ id の閉じたタスク 2 件は、タスクごとに 1 件 (history は id で引くので、2 件とも 2 回ずつ出る)
    assert.equal(new Set(book.store.allTasks().map((task) => task.id)).size, 4);
    const first = imported();
    book.write(book.read());
    assert.equal(imported(), first);
    assert.equal(book.store.allTasks().length, 4);
  });

  test("作業の記録のタスク 1 件は中央の記録 1 件。中央の ID とタスクの id が結ばれ、開いたタスクは未着手、閉じたタスクは完了", () => {
    const book = bookOf();
    book.write(book.read());
    const rows = book.store
      .allTasks()
      .map((task) => [task.id, task.kind, rowOf(task)?.id, task.status]);
    assert.deepEqual(rows, [
      ["T1", "row", "A-1", "ready"],
      ["T2", "row", "B-1", "ready"],
      ["T3", "row", "D-old", "done"],
      ["T4", "row", "D-old", "done"],
    ]);
    const a = book.store.allTasks()[0];
    assert.equal(a?.title, "甲");
    assert.equal(a?.source, "会議");
  });

  test("取り込みは書き換える前の state.json から", () => {
    const book = bookOf();
    const state = book.read() as State;
    state.ledger.found?.push({ id: "C-new", what: "新" });
    book.write(state, "coord.py ledger add");
    assert.deepEqual(book.events("C-new"), [["C-new", "added", "coord.py ledger add", "found"]]);
  });

  test("足す・変える・動かす・渡すは、誰がしたかと一緒に残る", () => {
    const book = bookOf();
    book.write(book.read());
    book.edit((s) => {
      const a = s.ledger.unassigned?.[0] as Record<string, unknown>;
      a.status = "進んだ";
      a.mover = { kind: "coord", at: "x" };
      s.ledger.on_hold?.push(s.ledger.found?.pop() as Record<string, unknown>);
    }, "coord.py ledger set");
    const kinds = new Set(book.events().map((event) => `${event[0]} ${event[1]}`));
    for (const expected of ["A-1 changed", "A-1 handed", "B-1 moved"])
      assert.ok(kinds.has(expected), expected);
    assert.equal(book.read().ledger?.on_hold?.[0]?.id, "B-1");
    assert.ok(book.events("A-1").some((event) => event[2] === "coord.py ledger set"));
  });

  test("state から消えたタスクは戻す", () => {
    const book = bookOf();
    book.write(book.read());
    const warns = book.edit((s) => {
      s.ledger.found = [];
    });
    assert.ok(warns.some((warn) => warn.includes("B-1") && warn.includes("戻した")));
    assert.deepEqual(
      book.read().ledger?.found?.map((row) => row.id),
      ["B-1"],
    );
    assert.ok(book.events("B-1").some((event) => event[1] === "restored"));
  });

  test("消えた閉じたタスクも戻る", () => {
    const book = bookOf();
    book.write(book.read());
    book.edit((s) => {
      s.ledger_done = [];
    });
    assert.equal(book.read().ledger_done?.length, 2);
  });

  test("閉じ方と証拠の無い閉じ方は受け付けず、開いたまま残す", () => {
    const book = bookOf();
    book.write(book.read());
    const state = book.read() as State;
    const r = state.ledger.found?.pop() as Record<string, unknown>;
    state.ledger_done.push({ ...r, section: "found", closed_at: "x", closed_note: "済み" });
    const warns = book.write(state);
    assert.ok(warns.some((warn) => warn.includes("B-1") && warn.includes("閉じなかった")));
    assert.deepEqual(
      book.read().ledger?.found?.map((row) => row.id),
      ["B-1"],
    );
    assert.equal(book.read().ledger_done?.length, 2);
    assert.ok(book.events("B-1").some((event) => event[1] === "close_refused"));
  });

  test("閉じ方と証拠があれば閉じる。タスクは消えず、閉じ方と証拠が残る", () => {
    const book = bookOf();
    book.write(book.read());
    const state = book.read() as State;
    const r = state.ledger.found?.pop() as Record<string, unknown>;
    state.ledger_done.push({
      ...r,
      section: "found",
      closed_at: "x",
      closed_note: "済み",
      closed_how: "verified",
      evidence: "画面で確かめた",
    });
    assert.deepEqual(book.write(state), []);
    assert.deepEqual(book.read().ledger?.found, []);
    assert.equal(book.read().ledger_done?.at(-1)?.evidence, "画面で確かめた");
    assert.ok(book.events("B-1").some((event) => event[1] === "closed"));
    const task = book.store.allTasks().find((one) => rowOf(one)?.id === "B-1");
    assert.equal(task?.status, "done");
    assert.deepEqual(task?.status === "done" ? task.closure : null, {
      how: "row",
      way: "verified",
      evidence: "画面で確かめた",
      note: "済み",
    });
  });

  test("閉じた id をまた足すと開き直し、閉じたタスクも残る", () => {
    const book = bookOf();
    book.write(book.read());
    book.edit((s) => {
      s.ledger.found?.push({ id: "D-old", what: "戻す" });
    });
    assert.deepEqual(
      book.read().ledger_done?.map((row) => row.id),
      ["D-old", "D-old"],
    );
    assert.ok(book.events("D-old").some((event) => event[1] === "reopened"));
  });

  test("作業の記録の無い state には作業の記録を書き足さない", () => {
    const book = bookOf({});
    const outcome = book.ledger.sync(FRONT, book.input({}, "t", "2015-04-01 10:00"));
    assert.ok(outcome.ok);
    assert.equal(outcome.setLedger, false);
    assert.equal(outcome.setDone, false);
  });

  test("取り込む前で、書き換える前の作業の記録が無ければ、頼み直してもらう", () => {
    const book = bookOf();
    const outcome = book.ledger.sync(FRONT, {
      ...book.input(book.read(), "t", "2015-04-01 10:00"),
      previous: null,
    });
    assert.deepEqual(outcome, { ok: false, needsImport: true });
  });

  test("確かめるだけ (prepare) では何も残らず、確定 (commit) で同じ結果が残る", () => {
    const book = bookOf();
    const state = book.read() as State;
    state.ledger.found?.push({ id: "C-new" });
    const prepared = book.ledger.prepare(FRONT, book.input(state, "t", "2015-04-01 10:00"));
    assert.ok(prepared.ok);
    assert.equal(book.store.allTasks().length, 0);
    assert.equal(book.ledger.book(BOOK).importedAt, null);
    const committed = book.ledger.commit(prepared.token);
    assert.ok(committed.ok);
    assert.deepEqual(committed.ledger, prepared.ledger);
    assert.equal(book.store.allTasks().length, 5);
    assert.deepEqual(book.ledger.commit(prepared.token), { ok: false, reason: "unknown" });
  });

  test("確かめてから期限を過ぎたトークンは確定せず、期限の中なら確定する", () => {
    let nowMs = 0;
    const book = bookOf(state0(), { clock: () => nowMs, pendingMs: 1000 });
    const late = book.ledger.prepare(FRONT, book.input(book.read(), "t", "2015-04-01 10:00"));
    assert.ok(late.ok);
    nowMs = 1001;
    assert.deepEqual(book.ledger.commit(late.token), { ok: false, reason: "unknown" });
    assert.equal(book.store.allTasks().length, 0);
    const inTime = book.ledger.prepare(FRONT, book.input(book.read(), "t", "2015-04-01 10:00"));
    assert.ok(inTime.ok);
    nowMs = 2001;
    assert.ok(book.ledger.commit(inTime.token).ok);
  });

  test("確かめた後にほかの書き換えが入ったら、確定しない", () => {
    const book = bookOf();
    book.write(book.read());
    const prepared = book.ledger.prepare(FRONT, book.input(book.read(), "t", "2015-04-01 10:00"));
    book.edit((s) => {
      s.ledger.found?.push({ id: "C-2" });
    });
    assert.ok(prepared.ok);
    assert.deepEqual(book.ledger.commit(prepared.token), { ok: false, reason: "conflict" });
  });

  test("作業の記録ごとに分かれる", () => {
    const book = bookOf();
    book.write(book.read());
    const other = book.ledger.sync(FRONT, {
      ...book.input({ ledger: { found: [{ id: "Z" }] } }, "t", "2015-04-01 10:00"),
      book: "/tmp/other",
      previous: incoming({}),
    });
    assert.ok(other.ok);
    assert.deepEqual(other.ledger, { found: [{ id: "Z" }] });
    assert.deepEqual(
      book.ledger.copy(BOOK).ledger.found?.map((row) => (row as { id: string }).id),
      ["B-1"],
    );
  });
});

describe("閉じ方の決まり (中央の決まり)", () => {
  test("窓口が確かめた: 何で確かめたかが要る", () => {
    assert.deepEqual(closeErrors("verified", "確認の環境の画面で確かめた"), []);
    assert.match(closeErrors("verified", " ")[0] ?? "", /証拠 evidence が空/);
  });

  test("PR が入った: PR の番号と入った時刻が要る", () => {
    assert.deepEqual(closeErrors("pr_merged", "#123 → develop 2015-04-01T10:00:01Z"), []);
    assert.deepEqual(closeErrors("pr_merged", "other#7 → main 2015-04-01T10:00:02Z"), []);
    assert.match(closeErrors("pr_merged", "#123 → develop (時刻不明)")[0] ?? "", /入った日付/);
    assert.match(closeErrors("pr_merged", "入った")[0] ?? "", /PR の番号/);
  });

  test("取り下げ: 本人の発言の出典 (w-…・answers[n]・URL・本人の項目の id) が要る", () => {
    for (const source of ["w-0000000001", "answers[3]", "https://example.com/x"]) {
      assert.deepEqual(closeErrors("dropped", source), [], source);
    }
    assert.deepEqual(closeErrors("dropped", "q-graph", new Set(["q-graph"])), []);
    assert.match(closeErrors("dropped", "窓口の読み")[0] ?? "", /出典/);
    assert.match(closeErrors("dropped", "")[0] ?? "", /出典が要る \(今 ''\)/);
    assert.match(closeErrors("dropped", "q-graph")[0] ?? "", /出典/);
    assert.match(closeErrors("dropped", "neww-1")[0] ?? "", /出典/);
  });

  test("閉じ方が無いか知らない閉じ方は受け付けない", () => {
    assert.match(closeErrors(undefined, "x")[0] ?? "", /どれでもない \(None\)/);
    assert.match(closeErrors("done", "x")[0] ?? "", /どれでもない \('done'\)/);
  });
});

describe("タスクの動き (見直しの時刻を延ばすだけのタスクも、放置に数える)", () => {
  test("取り込みは added_at (無ければ取り込んだ時刻) を最後の動きにし、今の見直しの時刻を 1 回目とみなす", () => {
    const book = bookOf();
    book.write(book.read(), "t", "2015-04-01 15:49");
    assert.deepEqual(book.moves()["A-1"], ["2015-03-31 09:00", 1]);
    assert.deepEqual(book.moves()["B-1"], ["2015-04-01 15:49", 1]);
  });

  test("見直しの時刻だけの変更は動きでなく、回数が増える。送り直しの記録は動きでも設定でもない", () => {
    const book = bookOf();
    book.write(book.read());
    book.edit((s) => {
      (s.ledger.unassigned?.[0] as Record<string, unknown>).revisit_at = "2015-04-08 09:00";
    });
    assert.deepEqual(book.moves()["A-1"], ["2015-03-31 09:00", 2]);
    book.edit((s) => {
      const a = s.ledger.unassigned?.[0] as Record<string, unknown>;
      const mover = a.mover as Record<string, unknown>;
      mover.reminded = 1;
      mover.handed_at = "x";
    });
    assert.deepEqual(book.moves()["A-1"], ["2015-03-31 09:00", 2]);
  });

  test("status の変更は動きで、回数を戻す。動きと一緒の設定が 1 回目", () => {
    const book = bookOf();
    book.write(book.read());
    const a = (s: State) => s.ledger.unassigned?.[0] as Record<string, unknown>;
    book.edit((s) => {
      a(s).revisit_at = "2015-04-08 09:00";
    });
    book.edit(
      (s) => {
        a(s).status = "進んだ";
      },
      "t",
      "2015-04-01 11:00",
    );
    assert.deepEqual(book.moves()["A-1"], ["2015-04-01 11:00", 0]);
    book.edit((s) => {
      a(s).revisit_at = "2015-04-09 09:00";
    });
    assert.equal(book.moves()["A-1"]?.[1], 1);
    book.edit((s) => {
      a(s).status = "また進んだ";
      a(s).revisit_at = "2015-04-10 09:00";
    });
    assert.equal(book.moves()["A-1"]?.[1], 1);
  });

  test("進める人・PR・担当の報告の取り込みも動き", () => {
    const changes: ((row: Record<string, unknown>) => void)[] = [
      (row) => {
        row.mover = { kind: "coord" };
      },
      (row) => {
        row.pr = "#1";
      },
      (row) => {
        (row.mover as Record<string, unknown>).reported_at = "2015-04-01 10:00";
      },
    ];
    for (const change of changes) {
      const book = bookOf();
      book.write(book.read());
      book.edit((s) => {
        (s.ledger.unassigned?.[0] as Record<string, unknown>).revisit_at = "2015-04-19 09:00";
      });
      assert.ok((book.moves()["A-1"]?.[1] ?? 0) >= 1);
      book.edit((s) => change(s.ledger.unassigned?.[0] as Record<string, unknown>));
      assert.equal(book.moves()["A-1"]?.[1], 0);
    }
  });

  test("依存が外れたのは動きで、足したのは動きでない", () => {
    const book = bookOf();
    const b = (s: State) => s.ledger.found?.[0] as Record<string, unknown>;
    book.edit((s) => {
      b(s).blocked_by = [{ on: "A-1" }];
    });
    book.edit((s) => {
      b(s).revisit_at = "2015-04-08 09:00";
    });
    assert.equal(book.moves()["B-1"]?.[1], 2);
    book.edit((s) => {
      b(s).blocked_by = [];
    });
    assert.equal(book.moves()["B-1"]?.[1], 0);
  });

  test("区分を移したのは動き", () => {
    const book = bookOf();
    book.write(book.read());
    book.edit((s) => {
      (s.ledger.found?.[0] as Record<string, unknown>).revisit_at = "2015-04-08 09:00";
    });
    book.edit((s) => {
      s.ledger.unassigned?.push(s.ledger.found?.pop() as Record<string, unknown>);
    });
    assert.equal(book.moves()["B-1"]?.[1], 0);
  });

  test("動きの判定 (欄が無いのと None は同じ)", () => {
    assert.deepEqual(moveKind({ a: 1 }, { a: 1, status: null }, "x", "x"), {
      kind: null,
      revisit: false,
    });
    assert.deepEqual(moveKind({}, { show_at: "t" }, "x", "x"), { kind: "revisit", revisit: true });
  });
});

const NOW = "2015-04-01 12:00";
const row = (id: string, extra: Record<string, unknown> = {}) => ({
  id,
  what: id,
  revisit_at: "2015-03-31 09:00",
  ...extra,
});
const rowsOf = (ledger: Record<string, readonly unknown[]>) =>
  Object.entries(ledger).flatMap(([section, rows]) => rows.map((data) => ({ section, data })));
const ids = (
  ledger: Record<string, readonly unknown[]>,
  alive: readonly string[] = [],
  shown: readonly string[] = [],
  moves?: Record<string, [string, number]>,
) =>
  neglected(
    rowsOf(ledger),
    new Set(alive),
    new Set(shown),
    NOW,
    new Map(
      Object.entries(moves ?? {}).map(([id, [movedAt, revisitSets]]): [string, RowMove] => [
        id,
        { movedAt, revisitSets },
      ]),
    ),
  );

describe("放置の検出 (中央が数える)", () => {
  test("進める人が動いている証拠のどれかがあれば、放置でない", () => {
    const ledger = {
      unassigned: [
        row("child-alive", { mover: { kind: "child", name: "child-p" } }),
        row("child-dead", { mover: { kind: "child", name: "child-z" } }),
        row("owner-shown", { mover: { kind: "owner", name: "item-a" } }),
        row("owner-hidden", { mover: { kind: "owner", name: "item-b" } }),
        row("revisit-later", { revisit_at: "2015-04-02 09:00" }),
        row("show-later", { show_at: "2015-04-01 18:00" }),
        row("coord-past", { mover: { kind: "coord" } }),
      ],
      on_hold: [row("hold")],
    };
    assert.deepEqual(
      ids(ledger, ["child-p"], ["item-a"])
        .map((one) => one.id)
        .sort(),
      ["child-dead", "coord-past", "owner-hidden"],
    );
  });

  test("依存の先が開いていて放置でなければ、動いている証拠になる", () => {
    const ledger = {
      found: [
        row("waits-held", { blocked_by: [{ on: "held" }] }),
        row("held", { revisit_at: "2015-04-08 09:00" }),
        row("waits-dead", { blocked_by: [{ on: "dead" }] }),
        row("dead"),
        row("waits-worker", { blocked_by: [{ on: "some-worker" }] }),
        row("loop-a", { blocked_by: [{ on: "loop-b" }] }),
        row("loop-b", { blocked_by: [{ on: "loop-a" }] }),
      ],
    };
    assert.deepEqual(
      ids(ledger)
        .map((one) => one.id)
        .sort(),
      ["dead", "loop-a", "loop-b", "waits-dead", "waits-worker"],
    );
  });

  test("長い順に並べ、件数といちばん長いタスクをまとめる", () => {
    const found = ids({
      found: [
        row("new", { revisit_at: "2015-04-01 09:00" }),
        row("old", { revisit_at: "2015-03-20 09:00" }),
      ],
    });
    assert.deepEqual(
      found.map((one) => one.id),
      ["old", "new"],
    );
    const summary = neglectSummary(found, NOW);
    assert.deepEqual(
      [summary.count, summary.oldest?.id, summary.oldest?.since],
      [2, "old", "2015-03-20 09:00"],
    );
    assert.deepEqual(found[0], {
      id: "old",
      section: "found",
      what: "old",
      since: "2015-03-20 09:00",
      reason: "進める人が決まっていない",
      next: "窓口が進める人を決める",
      waitingOn: "",
      mover: "なし",
      rewakeAfter: "",
    });
  });

  test("進める人が動いている様子の無い理由は、進める人の種類ごとに何が無いかを書く", () => {
    const found = ids({
      found: [
        row("by-child", { mover: { kind: "child", name: "api-fix" } }),
        row("by-owner", { mover: { kind: "owner", name: "plan-q" } }),
        row("by-coord", { mover: { kind: "coord" }, revisit_at: "" }),
        row("by-event", { mover: { kind: "event", name: "release" }, revisit_at: "" }),
        row("by-person", { mover: { kind: "person", name: "A" }, revisit_at: "" }),
        row("by-none"),
      ],
    });
    assert.deepEqual(Object.fromEntries(found.map((one) => [one.id, one.reason])), {
      "by-child": "担当 api-fix のセッションが終わっている",
      "by-owner": "あなたが進めるタスクだが、あなたの一覧に出ていない",
      "by-coord": "窓口が進めるタスクだが、進める予定の時刻が無い",
      "by-event": "出来事 (release) を待つタスクだが、見直す時刻が無い",
      "by-person": "A さんが進めるタスクだが、見直す時刻が無い",
      "by-none": "進める人が決まっていない",
    });
    assert.deepEqual(Object.fromEntries(found.map((one) => [one.id, one.next])), {
      "by-child": "窓口が担当を立て直すか、別の担当に渡す",
      "by-owner": "窓口が、あなたに聞くことを一覧に出す",
      "by-coord": "窓口が進めるか、見直す日を決める",
      "by-event": "窓口が、出来事を確かめる日を決める",
      "by-person": "窓口が、A さんの返事を確かめる日を決める",
      "by-none": "窓口が進める人を決める",
    });
    // 見直す日を過ぎただけのタスクは「時刻が無い」でなく、過ぎても進んでいないと書く。名前の無い担当は、進める人が決まっていない
    const late = ids({
      found: [
        row("late-coord", { mover: { kind: "coord" }, revisit_at: "2015-03-30 09:00" }),
        row("no-name", { mover: { kind: "child" } }),
      ],
    });
    assert.deepEqual(Object.fromEntries(late.map((one) => [one.id, one.reason])), {
      "late-coord": "窓口が進めるタスクだが、見直す日 (03/30) を過ぎても進んでいない",
      "no-name": "進める人が決まっていない",
    });
    // 理由と次の文には、タスクの id・待っている先の id を書かない (本人の画面に出る)
    for (const one of found) assert.ok(!one.reason.includes(one.id) && !one.next.includes(one.id));
  });

  test("動かずに見直しの時刻を 2 回以上延ばしたら放置 (担当のタスクは、担当が生きていることが動いている証拠)", () => {
    const ledger = {
      found: [
        row("once", { revisit_at: "2015-04-04 09:00" }),
        row("twice", { revisit_at: "2015-04-04 09:00" }),
        row("thrice-child", {
          revisit_at: "2015-04-04 09:00",
          mover: { kind: "child", name: "child-p" },
        }),
      ],
    };
    const got = ids(ledger, ["child-p"], [], {
      once: ["2015-03-31 09:00", 1],
      twice: ["2015-03-31 09:00", 3],
      "thrice-child": ["2015-03-31 09:00", 3],
    });
    assert.deepEqual(
      got.map((one) => [one.id, one.reason]),
      [["twice", "見直す日を 2 回延ばしただけで、進んでいない"]],
    );
  });

  test("14 日動いていなければ放置 (on_hold を除く)", () => {
    const old: [string, number] = ["2015-03-17 09:00", 1];
    const ledger = {
      found: [
        row("old-child", {
          revisit_at: "2015-04-04 09:00",
          mover: { kind: "child", name: "child-p" },
        }),
        row("young", { revisit_at: "2015-04-04 09:00" }),
        row("waits-old", { blocked_by: [{ on: "young" }] }),
      ],
      on_hold: [row("held-old")],
    };
    const got = ids(ledger, ["child-p"], [], {
      "old-child": old,
      "held-old": old,
      young: ["2015-03-19 09:00", 1],
      "waits-old": old,
    });
    assert.deepEqual(Object.fromEntries(got.map((one) => [one.id, one.reason])), {
      "old-child": "14 日だれも進めていない",
      "waits-old": "14 日だれも進めていない",
    });
  });

  test("動きの跡が無いタスクは added_at を最後の動きにする", () => {
    const ledger = {
      found: [
        row("added-old", { added_at: "2015-03-01 09:00", revisit_at: "2015-04-04 09:00" }),
        row("no-added", { revisit_at: "2015-04-04 09:00" }),
      ],
    };
    assert.deepEqual(
      ids(ledger).map((one) => [one.id, one.reason]),
      [["added-old", "14 日だれも進めていない"]],
    );
  });

  test("放置に数える日数は、引数 staleDays で替えられる (中央の --stale-days)", () => {
    const rows = rowsOf({
      found: [row("added-old", { added_at: "2015-03-01 09:00", revisit_at: "2015-04-04 09:00" })],
    });
    const found = neglected(rows, new Set(), new Set(), NOW, new Map(), [], 60);
    assert.deepEqual(found, []);
    const short = neglected(rows, new Set(), new Set(), NOW, new Map(), [], 7);
    assert.deepEqual(
      short.map((one) => one.reason),
      ["7 日だれも進めていない"],
    );
  });

  test("ほかの件を待つだけのタスクは、担当が生きていても 3 日で放置", () => {
    const data = row("waits", {
      mover: { kind: "child", name: "child-p" },
      revisit_at: "2015-03-20 09:00",
    });
    const of = (movedAt: string, revisit = data.revisit_at) =>
      neglected(
        rowsOf({ found: [{ ...data, revisit_at: revisit }] }),
        new Set(["child-p"]),
        new Set(),
        NOW,
        new Map([["waits", { movedAt, revisitSets: 1 }]]),
        [],
        14,
        { waiting: new Map([["waits", "ask-x"]]) },
      ).map((one) => one.reason);
    assert.deepEqual(of("2015-03-26 09:00"), ["ほかのタスクを待ったまま 3 日進んでいない"]);
    assert.deepEqual(of("2015-03-31 08:00"), []);
    // 見直しの時刻がまだ先でも、待ちが 3 日を超えたら放置 (見直しの日の前に待ちが止まっていたのを見逃した)
    assert.deepEqual(of("2015-03-26 09:00", "2015-04-04 09:00"), [
      "ほかのタスクを待ったまま 3 日進んでいない",
    ]);
  });

  test("見直しの時刻が先の待ちの放置は、起こし直しをその時刻まで止める (rewakeAfter)", () => {
    const of = (revisit: string, sets = 1, show?: string) =>
      neglected(
        rowsOf({
          found: [row("waits", { revisit_at: revisit, ...(show ? { show_at: show } : {}) })],
        }),
        new Set(),
        new Set(),
        NOW,
        new Map([["waits", { movedAt: "2015-03-26 09:00", revisitSets: sets }]]),
        [],
        14,
        { waiting: new Map([["waits", "ask-x"]]) },
      ).map((one) => [one.reason, one.rewakeAfter]);
    assert.deepEqual(of("2015-04-04 09:00"), [
      ["ほかのタスクを待ったまま 3 日進んでいない", "2015-04-04 09:00"],
    ]);
    assert.deepEqual(of("2015-04-04 09:00", 1, "2015-04-02 09:00"), [
      ["ほかのタスクを待ったまま 3 日進んでいない", "2015-04-02 09:00"],
    ]);
    // 見直しの時刻を過ぎた・2 回目以降の延ばしは、いつもどおり起こし直す
    assert.deepEqual(of("2015-03-31 09:00"), [["ほかのタスクを待ったまま 3 日進んでいない", ""]]);
    assert.deepEqual(of("2015-04-04 09:00", 2), [
      ["ほかのタスクを待ったまま 3 日進んでいない", ""],
    ]);
  });

  test("見直しの時刻が先の待ちの放置は、親とそれを待つタスクを連鎖して放置にしない", () => {
    const found = neglected(
      rowsOf({
        found: [
          row("parent", {}),
          row("waits", { parent: "parent", revisit_at: "2015-04-04 09:00" }),
          row("after", { blocked_by: [{ on: "waits" }] }),
        ],
      }),
      new Set(),
      new Set(),
      NOW,
      new Map([
        ["parent", { movedAt: "2015-03-30 09:00", revisitSets: 0 }],
        ["waits", { movedAt: "2015-03-26 09:00", revisitSets: 1 }],
        ["after", { movedAt: "2015-03-30 09:00", revisitSets: 0 }],
      ]),
      [],
      14,
      { waiting: new Map([["waits", "ask-x"]]) },
    );
    assert.deepEqual(
      found.map((one) => [one.id, one.rewakeAfter]),
      [["waits", "2015-04-04 09:00"]],
    );
  });

  test("人を待つタスクは、相手の名前・待つ物・次に見る時刻がそろい、時刻が先の間だけ放置に数えない", () => {
    const person = (extra: Record<string, unknown>, name = "棚の担当") =>
      row("p", {
        mover: { kind: "person", name },
        needs: "棚の寸法の返事",
        revisit_at: "2015-04-04 09:00",
        ...extra,
      });
    // 延ばした回数・動いていない日数・待っているほかの件に関係なく、そろっていれば数えない
    const reasons = (data: unknown, sets = 5) =>
      neglected(
        [{ section: "found", data }],
        new Set(),
        new Set(),
        NOW,
        new Map([["p", { movedAt: "2015-03-01 09:00", revisitSets: sets }]]),
        [],
        60,
        { waiting: new Map() },
      ).map((one) => one.reason);
    assert.deepEqual(reasons(person({})), []);
    const wait = { state: "waiting", what: "寸法の返事" };
    assert.deepEqual(reasons(person({ needs: "", waits: [wait] })), []);
    assert.deepEqual(reasons(person({ needs: "棚の担当さんの進み", waits: [wait] })), []);
    // どれか 1 つでも欠ければ、1 回目の設定でも数える
    const missing = (parts: string) => [`人を待っているが、${parts}が書かれていない`];
    for (const needs of [
      undefined,
      " ",
      "棚の担当さんの進み。作業は無い",
      "担当の人の進み (続報)",
    ]) {
      assert.deepEqual(reasons(person({ needs }), 1), missing("何を待つか"));
    }
    assert.deepEqual(
      reasons(person({ needs: "", waits: [{ ...wait, state: "arrived" }] })),
      missing("何を待つか"),
    );
    assert.deepEqual(reasons(person({}, "全員"), 1), missing("待つ相手の名前"));
    assert.deepEqual(reasons(person({}, ""), 1), missing("待つ相手の名前"));
    assert.equal(reasons(person({ revisit_at: null })).length, 1);
    // 時刻を過ぎて見ていなければ、また数える
    assert.equal(reasons(person({ revisit_at: "2015-04-01 11:59" })).length, 1);
    // 人を待つのでないタスクの数え方は変えない
    assert.equal(reasons(person({ mover: { kind: "event", name: "棚の入荷" } })).length, 1);
  });

  test("動きの跡の無いタスクは、文から分かる動きの時刻で数える", () => {
    const rows = rowsOf({
      found: [
        row("imported", {
          added_at: "2015-03-01 09:00",
          mover: { kind: "child", name: "child-p" },
        }),
      ],
    });
    const of = (moved: Map<string, string>) =>
      neglected(rows, new Set(["child-p"]), new Set(), NOW, new Map(), [], 14, { moved });
    assert.equal(of(new Map()).length, 1);
    assert.deepEqual(of(new Map([["imported", "2015-03-30 09:00"]])), []);
  });

  test("14 日前は、夏時間の無い時刻の引き算", () => {
    assert.equal(daysBefore("2015-04-01 12:00", 14), "2015-03-18 12:00");
    assert.equal(daysBefore("2015-04-01 00:30", 1), "2015-03-31 00:30");
  });

  test("知らせたタスクは放置でなくなるまで重ねず、放置でなくなったら知らせた記録を外す", () => {
    const book = bookOf({
      ledger: { found: [row("dead", { mover: { kind: "child", name: "child-p" } })] },
      ledger_done: [],
    });
    book.write(book.read());
    const first = book.ledger.neglect(BOOK, { alive: [], shown: [], now: NOW });
    assert.deepEqual(
      first.fresh.map((one) => one.id),
      ["dead"],
    );
    book.ledger.told(BOOK, ["dead"], NOW);
    assert.deepEqual(book.ledger.neglect(BOOK, { alive: [], shown: [], now: NOW }).fresh, []);
    assert.equal(
      book.ledger.neglect(BOOK, { alive: ["child-p"], shown: [], now: NOW }).rows.length,
      0,
    );
    assert.deepEqual(
      book.ledger.neglect(BOOK, { alive: [], shown: [], now: NOW }).fresh.map((one) => one.id),
      ["dead"],
    );
  });
});
