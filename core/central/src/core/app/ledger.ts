import { randomUUID } from "node:crypto";
import type { Actor } from "../domain/actor.ts";
import { eventId, type TaskId, taskId } from "../domain/ids.ts";
import {
  ALL_REQUESTED,
  closeErrors,
  doneParts,
  emptyBook,
  hasRevisit,
  type IncomingLedger,
  isCloseWay,
  isDict,
  type LedgerBook,
  type NeglectRow,
  type NeglectSummary,
  neglected,
  neglectSummary,
  openParts,
  parentOf,
  planSync,
  pyStr,
  type RowMove,
  type RowNote,
  rowIdOf,
  type StoredOpen,
  truthy,
} from "../domain/ledger.ts";
import {
  type RowClosure,
  type RowEvent,
  type RowEventBody,
  type RowFields,
  type RowTask,
  rowOf,
} from "../domain/row.ts";
import type { Store } from "../store/store.ts";

export type LedgerDeps = {
  readonly store: Store;
  /** 中央の時計 (出来事の時刻)。タスクの動きの時刻は、作業の記録を使う側が渡す時刻 (at) を使う。 */
  readonly now: () => string;
  readonly newId: () => string;
  /** 書く前に確認した書き換えを、確定するまで覚えておく時間。過ぎたら確認し直す。 */
  readonly pendingMs?: number;
  readonly clock?: () => number;
  /** 最後の動きから何日で放置に数えるか (無ければ STALE_DAYS)。 */
  readonly staleDays?: number;
};

/** 作業の記録を使う側が state.json を書く前に渡すもの。 */
export type SyncInput = {
  /** どの作業の記録か (作業の記録を使う側のフォルダの場所)。 */
  readonly book: string;
  /** 作業の記録を使う側の書き手 (coord.py ledger add など)。タスクの出来事に残す。 */
  readonly actor: string;
  /** 作業の記録を使う側の時計の今 (YYYY-MM-DD HH:MM)。タスクの動きの時刻にする。 */
  readonly at: string;
  /** 書き換えた後の state の作業の記録。 */
  readonly incoming: IncomingLedger;
  /** 書き換える前の state.json の作業の記録。作業の記録をまだ取り込んでいないときだけ要る。 */
  readonly previous: IncomingLedger | null;
  /** 本人のチケットの id (一覧・質問・待ち・下書き)。取り下げの出典に使える。 */
  readonly ownerItems: readonly string[];
};

/** 中央から作り直した state の作業の記録 (state.json の形のまま)。 */
export type LedgerCopy = {
  readonly ledger: Record<string, unknown[]>;
  readonly ledgerDone: unknown[];
  /** state に ledger・ledger_done の欄を書くか (空でも、前に欄があったら書く)。 */
  readonly setLedger: boolean;
  readonly setDone: boolean;
  readonly version: number;
};

export type SyncResult = LedgerCopy & {
  /** 中央が受け付けなかった書き換えの文 (消えたタスクを戻した・証拠の無い閉じ方を開いたまま残した)。 */
  readonly warns: readonly string[];
};

export type SyncOutcome =
  | ({ readonly ok: true } & SyncResult)
  /** 作業の記録をまだ取り込んでいない。書き換える前の state.json の作業の記録 (previous) を付けて依頼し直す。 */
  | { readonly ok: false; readonly needsImport: true };

export type Prepared =
  | ({ readonly ok: true; readonly token: string } & SyncResult)
  | { readonly ok: false; readonly needsImport: true };

export type CommitOutcome =
  | ({ readonly ok: true } & SyncResult)
  /** 確認した後に作業の記録が書き換わったか、確認した書き換えを覚えていない (時間切れ・中央の起動し直し)。 */
  | { readonly ok: false; readonly reason: "conflict" | "unknown" };

/** タスク 1 件の、中央での姿。task はタスクの記録の ID、id はタスクの id。 */
export type LedgerRowView = {
  readonly task: TaskId;
  readonly id: string;
  readonly section: string;
  readonly status: "open" | "closed";
  readonly movedAt: string | null;
  readonly revisitSets: number;
  readonly closure: RowClosure | null;
  /** 親のタスクの id (タスクの parent の欄) と、親のタスクの記録の ID。親の無いタスクは null。 */
  readonly parent: string | null;
  readonly parentTask: TaskId | null;
};

/** タスクの出来事 1 件。coord の ledger history の形。 */
export type RowHistory = {
  readonly at: string;
  readonly kind: string;
  readonly actor: string;
  readonly detail: string;
};

export type NeglectOutcome = {
  readonly rows: readonly NeglectRow[];
  readonly summary: NeglectSummary;
  /** 放置されているタスクのうち、まだ窓口に通知していないタスク。 */
  readonly fresh: readonly NeglectRow[];
};

/** 確認するだけの実行で、まとまりを戻すために投げる。 */
class Rollback extends Error {
  readonly result: SyncResult;
  constructor(result: SyncResult) {
    super("確かめるだけなので戻す");
    this.result = result;
  }
}

type Row = { readonly task: RowTask; readonly row: RowFields; readonly seq: number };

const seqOf = (id: TaskId): number => Number(String(id).replace(/^T/u, ""));

const evidenceText = (value: unknown): string | null =>
  value === undefined || value === null || value === ""
    ? null
    : typeof value === "string"
      ? value
      : JSON.stringify(value);

const titleOf = (data: unknown): string => {
  const what = isDict(data) ? data.what : undefined;
  return Array.from(truthy(what) ? pyStr(what) : rowIdOf(data))
    .slice(0, 200)
    .join("");
};

const sourceOf = (data: unknown): string | null =>
  isDict(data) && truthy(data.from) ? pyStr(data.from) : null;

const closureOf = (entry: unknown): RowClosure => {
  const way = isDict(entry) ? entry.closed_how : undefined;
  const note = isDict(entry) ? entry.closed_note : undefined;
  return {
    how: "row",
    way: isCloseWay(way) ? way : "imported",
    evidence: evidenceText(isDict(entry) ? entry.evidence : undefined),
    note: truthy(note) ? pyStr(note) : null,
  };
};

/**
 * 作業の記録を、タスクの記録で持つ。作業の記録のタスク 1 件が、記録 1 件。
 * 作業の記録を使う側は state.json を書く前に、書き換えた後の作業の記録を渡す。中央は前後の差を取ってタスクに移し、
 * 中央から作り直した作業の記録を返す。作業の記録を使う側は、それを state.json に書く。
 */
export class Ledger {
  readonly #deps: LedgerDeps;
  readonly #pending = new Map<
    string,
    { input: SyncInput; actor: Actor; version: number; expires: number }
  >();

  constructor(deps: LedgerDeps) {
    this.#deps = deps;
  }

  /** 書き換えを中央に移し、作り直した作業の記録を返す。 */
  sync(actor: Actor, input: SyncInput): SyncOutcome {
    const { store } = this.#deps;
    if (this.#needsImport(input)) return { ok: false, needsImport: true };
    return { ok: true, ...store.transaction(() => this.#apply(actor, input)) };
  }

  /**
   * 書き換えを確認するだけで、記録しない。返す作業の記録は、確定 (commit) したときと同じもの。
   * 作業の記録を使う側は、これを state.json に書けてから確定する。書けなければ確定しないので、中央も変わらない。
   */
  prepare(actor: Actor, input: SyncInput): Prepared {
    const { store } = this.#deps;
    if (this.#needsImport(input)) return { ok: false, needsImport: true };
    const version = this.#book(input.book).version;
    let result: SyncResult | undefined;
    try {
      store.transaction(() => {
        throw new Rollback(this.#apply(actor, input));
      });
    } catch (error) {
      if (!(error instanceof Rollback)) throw error;
      result = error.result;
    }
    if (result === undefined) throw new Error("確かめた結果が無い");
    const clock = this.#deps.clock ?? Date.now;
    for (const [token, entry] of this.#pending) {
      if (entry.expires < clock()) this.#pending.delete(token);
    }
    const token = randomUUID();
    this.#pending.set(token, {
      input,
      actor,
      version,
      expires: clock() + (this.#deps.pendingMs ?? 120_000),
    });
    return { ok: true, token, ...result };
  }

  /** 確認した書き換えを確定する。確認した後に作業の記録が書き換わっていたら、確定しない。 */
  commit(token: string): CommitOutcome {
    const entry = this.#pending.get(token);
    this.#pending.delete(token);
    const clock = this.#deps.clock ?? Date.now;
    if (entry === undefined || entry.expires < clock()) return { ok: false, reason: "unknown" };
    const { store } = this.#deps;
    return store.transaction(() => {
      if (this.#book(entry.input.book).version !== entry.version) {
        return { ok: false, reason: "conflict" } as const;
      }
      return { ok: true, ...this.#apply(entry.actor, entry.input) } as const;
    });
  }

  /** 中央にある作業の記録から作った、state.json の形のコピー。 */
  copy(book: string): LedgerCopy {
    return this.#copy(this.#book(book), this.#rows(book), false, false);
  }

  /** タスクと、タスクの記録の ID・状態・動きの跡・閉じ方 (作った順)。 */
  rowsOf(book: string): readonly LedgerRowView[] {
    return this.#rows(book)
      .sort((a, b) => a.seq - b.seq)
      .map(({ task, row }) => ({
        task: task.id,
        id: row.id,
        section: row.section,
        status: task.status === "ready" ? "open" : "closed",
        movedAt: row.movedAt,
        revisitSets: row.revisitSets,
        closure: task.status === "done" ? task.closure : null,
        parent: parentOf(row.data),
        parentTask: task.parentId,
      }));
  }

  /** 作業の記録の記録。取り込む前なら空の記録。 */
  book(book: string): LedgerBook {
    return this.#book(book);
  }

  /** 閉じ方と証拠が、中央の決まりを満たすか。満たさなければ、足りないことの文。 */
  /** 閉じ方と証拠で閉じられるか。requested: 本人の要求に結ばれたタスクか (取り下げに本人の出典が要るか)。 */
  checkClose(
    way: unknown,
    evidence: unknown,
    ownerItems: readonly string[],
    requested = true,
  ): readonly string[] {
    return closeErrors(way, evidence, new Set(ownerItems), requested);
  }

  /** タスクの出来事 (古い順、後ろから limit 件)。 */
  history(book: string, rowId: string, limit = 50): readonly RowHistory[] {
    const { store } = this.#deps;
    const tasks = this.#rows(book).filter((row) => row.row.id === rowId);
    const out: RowHistory[] = [];
    for (const { task } of tasks.sort((a, b) => a.seq - b.seq)) {
      for (const event of store.events(task.id)) out.push(...historyOf(event));
    }
    const sorted = out
      .map((entry, index) => ({ entry, index }))
      .sort((a, b) =>
        a.entry.at < b.entry.at ? -1 : a.entry.at > b.entry.at ? 1 : a.index - b.index,
      )
      .map(({ entry }) => entry);
    return sorted.slice(Math.max(0, sorted.length - limit));
  }

  /**
   * 開いたタスクの放置を数える。alive は生きている担当の名前、shown は本人の一覧に今出ているチケットの id (作業の記録を使う側の監視が渡す)。
   * 放置でなくなったタスクは、通知した記録を外す (また放置になれば通知する)。
   */
  neglect(
    book: string,
    input: {
      readonly alive: readonly string[];
      readonly shown: readonly string[];
      readonly now: string;
      /** タスクの id → 待っているほかの件。タスクの id → 文から分かる最後の動きの時刻 (どちらも作業の記録を使う側が読む)。 */
      readonly waiting?: ReadonlyMap<string, string>;
      readonly moved?: ReadonlyMap<string, string>;
    },
  ): NeglectOutcome {
    const { store } = this.#deps;
    return store.transaction(() => {
      const current = this.#book(book);
      const rows = this.#rows(book);
      const open = rows.filter((row) => row.task.status === "ready");
      const moves = new Map<string, RowMove>();
      for (const row of [...open].sort((a, b) => a.seq - b.seq)) {
        moves.set(row.row.id, { movedAt: row.row.movedAt, revisitSets: row.row.revisitSets });
      }
      const ordered = this.#ordered(current, open);
      const found = neglected(
        ordered.map((row) => ({ section: row.row.section, data: row.row.data })),
        new Set(input.alive),
        new Set(input.shown),
        input.now,
        moves,
        rows.filter((row) => row.task.status === "done").map((row) => row.row.data),
        this.#deps.staleDays,
        { waiting: input.waiting ?? new Map(), moved: input.moved ?? new Map() },
      );
      const ids = new Set(found.map((row) => row.id));
      const told = Object.fromEntries(Object.entries(current.told).filter(([id]) => ids.has(id)));
      store.saveLedgerBook({ ...current, told, lastNeglect: { at: input.now, rows: found } });
      return {
        rows: found,
        summary: neglectSummary(found, input.now),
        fresh: found.filter((row) => !Object.hasOwn(told, row.id)),
      };
    });
  }

  /** 放置を窓口に通知したタスクに、通知した時刻を残す。 */
  told(book: string, rowIds: readonly string[], at: string): void {
    const { store } = this.#deps;
    store.transaction(() => {
      const current = this.#book(book);
      store.saveLedgerBook({
        ...current,
        told: { ...current.told, ...Object.fromEntries(rowIds.map((id) => [id, at])) },
      });
    });
  }

  /**
   * 本人の要求に結ばれたタスク (取り下げに本人の出典が要るタスク)。要求をまだ受け取っていない作業の記録は、
   * どのタスクが結ばれているか分からないので、前からの決まりのまま全部のタスクに出典を要る。
   */
  #requestedRows(book: string): ReadonlySet<string> {
    const { store } = this.#deps;
    if (store.requests(book) === undefined) return ALL_REQUESTED;
    return new Set(store.linkedRefs(book, "ledger"));
  }

  /** 担当が分けた作業が開いているタスク (タスクの id → 開いた作業の id)。そのタスクは閉じない。 */
  #openSteps(book: string): ReadonlyMap<string, readonly string[]> {
    const out = new Map<string, string[]>();
    for (const step of this.#deps.store.steps(book, { openOnly: true })) {
      const list = out.get(step.root);
      if (list === undefined) out.set(step.root, [step.id]);
      else list.push(step.id);
    }
    return out;
  }

  #needsImport(input: SyncInput): boolean {
    return this.#book(input.book).importedAt === null && input.previous === null;
  }

  #book(book: string): LedgerBook {
    return this.#deps.store.ledgerBook(book) ?? emptyBook(book);
  }

  #rows(book: string): Row[] {
    return this.#deps.store.allTasks().flatMap((task) => {
      const row = task.kind === "row" ? rowOf(task) : null;
      return row !== null && row.book === book ? [{ task, row, seq: seqOf(task.id) }] : [];
    });
  }

  /** 開いたタスクを、state の並び (区分の並び → 区分の中の位置 → 作った順) に。 */
  #ordered(book: LedgerBook, open: readonly Row[]): Row[] {
    const sections = [...book.sections];
    for (const row of open) if (!sections.includes(row.row.section)) sections.push(row.row.section);
    const posOf = (row: Row) => book.pos[row.task.id] ?? 0;
    return sections.flatMap((section) =>
      open
        .filter((row) => row.row.section === section)
        .sort((a, b) => posOf(a) - posOf(b) || a.seq - b.seq),
    );
  }

  #copy(book: LedgerBook, rows: readonly Row[], hasLedger: boolean, hasDone: boolean): LedgerCopy {
    const ledger: Record<string, unknown[]> = {};
    for (const section of book.sections) ledger[section] = [];
    const posOf = (row: Row) => book.pos[row.task.id] ?? 0;
    const byPos = (a: Row, b: Row) => posOf(a) - posOf(b) || a.seq - b.seq;
    for (const row of rows.filter((one) => one.task.status === "ready").sort(byPos)) {
      const list = ledger[row.row.section];
      if (list === undefined) ledger[row.row.section] = [row.row.data];
      else list.push(row.row.data);
    }
    const ledgerDone = rows
      .filter((one) => one.task.status === "done")
      .sort(byPos)
      .map((row) => row.row.data);
    return {
      ledger,
      ledgerDone,
      setLedger: Object.keys(ledger).length > 0 || book.hasLedger || hasLedger,
      setDone: ledgerDone.length > 0 || book.hasDone || hasDone,
      version: book.version,
    };
  }

  /** 取り込みと書き換えを、今のまとまりの中で記録する。 */
  #apply(actor: Actor, input: SyncInput): SyncResult {
    const { store } = this.#deps;
    let book = this.#book(input.book);
    const events: RowEvent[] = [];
    const pos: Record<string, number> = { ...book.pos };
    const record = (id: TaskId, body: RowEventBody) => {
      const event: RowEvent = {
        id: eventId(this.#deps.newId()),
        at: this.#deps.now(),
        taskId: id,
        by: actor.id,
        body,
      };
      store.append([event]);
      events.push(event);
    };
    const newId = () => taskId(`T${store.taskCount() + 1}`);
    const tags = { actor: input.actor, clientAt: input.at };
    const fields = (
      data: unknown,
      section: string,
      movedAt: string | null,
      revisitSets: number,
    ): RowFields => ({ book: input.book, id: rowIdOf(data), section, data, movedAt, revisitSets });

    if (book.importedAt === null) {
      // state.json の作業の記録を、空の作業の記録へ一度だけ取り込む
      const previous = input.previous ?? {
        hasLedger: false,
        ledger: undefined,
        hasDone: false,
        ledgerDone: undefined,
      };
      for (const [section, index, data] of openParts(previous.ledger)) {
        const id = newId();
        const added = isDict(data) && truthy(data.added_at) ? pyStr(data.added_at) : input.at;
        record(id, {
          type: "row_added",
          title: titleOf(data),
          source: sourceOf(data),
          row: fields(data, section, added, hasRevisit(data) ? 1 : 0),
          closure: null,
          notes: [{ kind: "imported", detail: section }],
          ...tags,
          actor: "取り込み",
        });
        pos[id] = index;
      }
      doneParts(previous.ledgerDone).forEach((data, index) => {
        const id = newId();
        const section = isDict(data) && truthy(data.section) ? pyStr(data.section) : "";
        record(id, {
          type: "row_added",
          title: titleOf(data),
          source: sourceOf(data),
          row: fields(data, section, null, 0),
          closure: closureOf(data),
          notes: [{ kind: "imported", detail: "closed" }],
          ...tags,
          actor: "取り込み",
        });
        pos[id] = index;
      });
      book = {
        ...book,
        importedAt: input.at,
        sections: isDict(previous.ledger) ? Object.keys(previous.ledger) : [],
        hasLedger: previous.hasLedger,
        hasDone: previous.hasDone,
      };
    }

    const rows = this.#rows(input.book);
    const stored = (row: Row): StoredOpen => ({
      key: row.task.id,
      seq: row.seq,
      id: row.row.id,
      section: row.row.section,
      pos: pos[row.task.id] ?? 0,
      data: row.row.data,
    });
    const byKey = new Map(rows.map((row) => [String(row.task.id), row]));
    const plan = planSync(
      rows.filter((row) => row.task.status === "ready").map(stored),
      rows.filter((row) => row.task.status === "done").map(stored),
      input.incoming,
      new Set(input.ownerItems),
      this.#requestedRows(input.book),
      this.#openSteps(input.book),
    );
    for (const op of plan.ops) {
      const current =
        op.op === "add" || op.op === "addClosed" ? undefined : byKey.get(op.key ?? "");
      switch (op.op) {
        case "pos":
          pos[op.key] = op.pos;
          break;
        case "update": {
          if (current === undefined) break;
          const { movedAt, revisitSets } = current.row;
          const moved =
            op.move?.kind === "move"
              ? { movedAt: input.at, revisitSets: op.move.revisit ? 1 : 0 }
              : op.move?.kind === "revisit"
                ? { movedAt, revisitSets: revisitSets + 1 }
                : { movedAt, revisitSets };
          record(current.task.id, {
            type: "row_changed",
            title: titleOf(op.data),
            row: fields(op.data, op.section, moved.movedAt, moved.revisitSets),
            notes: op.notes,
            ...tags,
          });
          pos[op.key] = op.pos;
          break;
        }
        case "restore":
          if (current === undefined) break;
          record(current.task.id, {
            type: "row_noted",
            notes: [{ kind: "restored", detail: "開いたタスクが state から消えていた" }],
            ...tags,
          });
          break;
        case "refuse":
          // 開いたタスクに無い閉じたタスクの拒否は、タスクが無いので出来事に残さない (受け付けなかった文だけを返す)
          if (current === undefined) break;
          record(current.task.id, {
            type: "row_noted",
            notes: [{ kind: "close_refused", detail: op.errors.join(" / ") }],
            ...tags,
          });
          break;
        case "close": {
          if (current === undefined) break;
          const closure = closureOf(op.entry);
          record(current.task.id, {
            type: "row_closed",
            row: fields(op.entry, op.section, current.row.movedAt, current.row.revisitSets),
            closure,
            notes: [closedNote(op.way, closure)],
            ...tags,
          });
          pos[op.key] = op.pos;
          break;
        }
        case "addClosed": {
          const id = newId();
          const closure = closureOf(op.entry);
          record(id, {
            type: "row_added",
            title: titleOf(op.entry),
            source: sourceOf(op.entry),
            row: fields(op.entry, op.section, null, 0),
            closure,
            notes: [{ ...closedNote(op.way, closure), kind: "closed" }],
            ...tags,
          });
          pos[id] = op.pos;
          break;
        }
        case "updateClosed":
          if (current === undefined) break;
          record(current.task.id, {
            type: "row_changed",
            title: titleOf(op.data),
            row: fields(op.data, current.row.section, current.row.movedAt, current.row.revisitSets),
            notes:
              op.changed === null
                ? []
                : [{ kind: "changed", detail: `closed ${op.changed.join(" ")}` }],
            ...tags,
          });
          break;
        case "add": {
          const id = newId();
          record(id, {
            type: "row_added",
            title: titleOf(op.data),
            source: sourceOf(op.data),
            // 足した・開き直したのは動き。そのときの見直しの時刻が 1 回目
            row: fields(op.data, op.section, input.at, hasRevisit(op.data) ? 1 : 0),
            closure: null,
            notes: [{ kind: op.reopened ? "reopened" : "added", detail: op.section }],
            ...tags,
          });
          pos[id] = op.pos;
          break;
        }
      }
    }

    // タスクの親子を、タスクの記録の親 (parentId) に移す。開いたタスクだけ (閉じたタスクは、閉じたときの親のまま)
    const after = this.#rows(input.book);
    const openTask = new Map<string, TaskId>();
    for (const row of after
      .filter((one) => one.task.status === "ready")
      .sort((a, b) => a.seq - b.seq)) {
      if (!openTask.has(row.row.id)) openTask.set(row.row.id, row.task.id);
    }
    // 取り込んだ記録に輪があっても、記録の親は輪にしない (親をたどる item_reader が止まらなくなる)
    const parentNow = new Map(after.map(({ task }) => [task.id, task.parentId]));
    const loops = (id: TaskId, to: TaskId): boolean => {
      const seen = new Set<TaskId>();
      for (
        let at: TaskId | null = to;
        at !== null && !seen.has(at);
        at = parentNow.get(at) ?? null
      ) {
        if (at === id) return true;
        seen.add(at);
      }
      return false;
    };
    for (const { task, row } of after) {
      if (task.status !== "ready") continue;
      const parent = parentOf(row.data);
      const found = parent === null ? null : (openTask.get(parent) ?? null);
      const to = found !== null && loops(task.id, found) ? null : found;
      if (to === task.parentId) continue;
      parentNow.set(task.id, to);
      record(task.id, {
        type: "moved",
        from: task.parentId,
        to,
        reason: to === null ? "タスクの親を外した" : `タスクの親を ${parent} にした`,
      });
    }

    const order = isDict(input.incoming.ledger) ? Object.keys(input.incoming.ledger) : [];
    book = {
      ...book,
      sections: [...order, ...book.sections.filter((section) => !order.includes(section))],
      hasLedger: book.hasLedger || input.incoming.hasLedger,
      hasDone: book.hasDone || input.incoming.hasDone,
      pos,
      version: book.version + 1,
    };
    store.saveLedgerBook(book);
    return {
      ...this.#copy(book, this.#rows(input.book), input.incoming.hasLedger, input.incoming.hasDone),
      warns: plan.warns,
    };
  }
}

function closedNote(way: string, closure: RowClosure): RowNote {
  return {
    kind: way === "dropped" ? "dropped" : "closed",
    detail: JSON.stringify({ how: way, evidence: closure.evidence, note: closure.note }),
  };
}

/** 出来事を、タスクの出来事の形に。 */
function historyOf(event: RowEvent): RowHistory[] {
  const { body } = event;
  switch (body.type) {
    case "row_added":
    case "row_changed":
    case "row_closed":
    case "row_noted":
      return body.notes.map((note) => ({
        at: body.clientAt,
        kind: note.kind,
        actor: body.actor,
        detail: note.detail,
      }));
    default:
      return [];
  }
}
