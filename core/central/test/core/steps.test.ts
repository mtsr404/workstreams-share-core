import assert from "node:assert/strict";
import { describe, test } from "node:test";
import { Ledger } from "../../src/core/app/ledger.ts";
import { Steps } from "../../src/core/app/steps.ts";
import type { Actor } from "../../src/core/domain/actor.ts";
import { actorId } from "../../src/core/domain/ids.ts";
import { SqliteStore } from "../../src/core/store/sqlite.ts";

// 担当がタスクを分けた作業 (step)。深さの限りは無く、閉じるには証拠が要り、開いた子がある作業も、開いた作業が残るタスクも閉じない。

const FRONT: Actor = { id: actorId("front-1"), kind: "front" };
const BOOK = "/tmp/dash-steps";

type Row = Record<string, unknown>;
type State = { ledger: Record<string, Row[]>; ledger_done: Row[] };

const row = (id: string, mover: Row): Row => ({
  id,
  what: id,
  added_at: "2015-04-08 09:00",
  revisit_at: "2015-04-09 09:00",
  mover,
});

function setup() {
  const store = new SqliteStore(":memory:");
  let tick = 0;
  let n = 0;
  const now = () => new Date(Date.UTC(2015, 3, 8, 0, 0, tick++)).toISOString();
  const ledger = new Ledger({ store, now, newId: () => `e${++n}` });
  const steps = new Steps({ store, now });
  let file: State = {
    ledger: {
      unassigned: [
        row("a", { kind: "child", name: "w1" }),
        row("b", { kind: "child", name: "w2" }),
        row("c", { kind: "coord" }),
      ],
    },
    ledger_done: [],
  };
  const write = (state: State): readonly string[] => {
    const outcome = ledger.sync(FRONT, {
      book: BOOK,
      actor: "テスト",
      at: "2015-04-08 10:00",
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
    file = { ledger: outcome.ledger as State["ledger"], ledger_done: outcome.ledgerDone as Row[] };
    return outcome.warns;
  };
  write(file);
  const closeRow = (id: string): readonly string[] => {
    const state = structuredClone(file);
    const rows = state.ledger.unassigned ?? [];
    const index = rows.findIndex((one) => one.id === id);
    const [taken] = rows.splice(index, 1);
    state.ledger_done.push({
      ...taken,
      section: "unassigned",
      closed_at: "2015-04-08 11:00",
      closed_how: "verified",
      evidence: "画面で確かめた",
    });
    return write(state);
  };
  const openIds = () => (file.ledger.unassigned ?? []).map((one) => String(one.id));
  return { store, steps, closeRow, openIds };
}

const added = (outcome: ReturnType<Steps["add"]>): string => {
  assert.ok(outcome.ok, outcome.ok ? "" : outcome.error);
  return outcome.step.id;
};

describe("分けた作業", () => {
  test("タスクの下に子・孫・ひ孫と好きな深さで足せ、id は親の id に番号を付けた形", () => {
    const { steps } = setup();
    const one = added(steps.add({ book: BOOK, parent: "a", by: "w1", what: "画面を直す" }));
    const two = added(steps.add({ book: BOOK, parent: "a", by: "w1", what: "テストを足す" }));
    const deep = added(steps.add({ book: BOOK, parent: one, by: "w1", what: "ボタンの色" }));
    const deeper = added(steps.add({ book: BOOK, parent: deep, by: "w1", what: "暗い色の時" }));
    assert.deepEqual([one, two, deep, deeper], ["a.1", "a.2", "a.1.1", "a.1.1.1"]);
    assert.ok(steps.list(BOOK, { roots: ["a"] }).every((step) => step.root === "a"));
    assert.deepEqual(steps.counts(BOOK), { a: { open: 4, all: 4 } });
  });

  test("ほかの担当が動かすタスク・無いタスク・閉じた作業の下には足せない", () => {
    const { steps } = setup();
    const other = steps.add({ book: BOOK, parent: "b", by: "w1", what: "x" });
    assert.ok(!other.ok && /w2/.test(other.error));
    const none = steps.add({ book: BOOK, parent: "zz", by: "w1", what: "x" });
    assert.ok(!none.ok && /zz/.test(none.error));
    const one = added(steps.add({ book: BOOK, parent: "a", by: "w1", what: "x" }));
    assert.ok(
      steps.close({
        book: BOOK,
        id: one,
        state: "done",
        evidence: "テストの出力 12 件通った",
        by: "w1",
      }).ok,
    );
    const under = steps.add({ book: BOOK, parent: one, by: "w1", what: "y" });
    assert.ok(!under.ok && /閉じている/.test(under.error));
    // 窓口が動かすタスクの下には、窓口でも担当でも足せる
    assert.ok(steps.add({ book: BOOK, parent: "c", by: "窓口", what: "z" }).ok);
  });

  test("閉じるには証拠が要り、開いた子がある作業は閉じない", () => {
    const { steps } = setup();
    const one = added(steps.add({ book: BOOK, parent: "a", by: "w1", what: "x" }));
    const kid = added(steps.add({ book: BOOK, parent: one, by: "w1", what: "y" }));
    const bare = steps.close({ book: BOOK, id: kid, state: "done", evidence: "済", by: "w1" });
    assert.ok(!bare.ok && /確かめた/.test(bare.error));
    const parentFirst = steps.close({
      book: BOOK,
      id: one,
      state: "done",
      evidence: "コミット 1a2b3c4",
      by: "w1",
    });
    assert.ok(!parentFirst.ok && parentFirst.error.includes(kid));
    assert.ok(
      steps.close({
        book: BOOK,
        id: kid,
        state: "dropped",
        evidence: "要らなくなった (仕様が変わった)",
        by: "w1",
      }).ok,
    );
    assert.ok(
      steps.close({ book: BOOK, id: one, state: "done", evidence: "コミット 1a2b3c4", by: "w1" })
        .ok,
    );
    const again = steps.close({
      book: BOOK,
      id: one,
      state: "done",
      evidence: "コミット 1a2b3c4",
      by: "w1",
    });
    assert.ok(!again.ok && /もう閉じている/.test(again.error));
  });

  test("開いた作業が残るタスクは閉じない。全部閉じれば閉じる", () => {
    const { steps, closeRow, openIds } = setup();
    const one = added(steps.add({ book: BOOK, parent: "a", by: "w1", what: "x" }));
    const deep = added(steps.add({ book: BOOK, parent: one, by: "w1", what: "y" }));
    const warns = closeRow("a");
    assert.ok(openIds().includes("a"));
    assert.ok(warns.some((warn) => warn.includes("a") && warn.includes(deep)));
    assert.ok(
      steps.close({ book: BOOK, id: deep, state: "done", evidence: "テストの出力", by: "w1" }).ok,
    );
    assert.ok(
      steps.close({ book: BOOK, id: one, state: "done", evidence: "テストの出力", by: "w1" }).ok,
    );
    closeRow("a");
    assert.ok(!openIds().includes("a"));
  });

  test("千件を足しても数と絞り込みが速い", () => {
    const { steps } = setup();
    const started = performance.now();
    let parent = "a";
    for (let index = 0; index < 1000; index += 1) {
      const id = added(
        steps.add({
          book: BOOK,
          parent: index % 10 === 0 ? "a" : parent,
          by: "w1",
          what: `作業 ${index}`,
        }),
      );
      if (index % 10 === 0) parent = id;
    }
    const counts = steps.counts(BOOK, ["a"]);
    const open = steps.list(BOOK, { roots: ["a"], openOnly: true });
    assert.equal(counts.a?.all, 1000);
    assert.equal(open.length, 1000);
    assert.ok(performance.now() - started < 5000, `${Math.round(performance.now() - started)}ms`);
  });
});
