import { DatabaseSync, type StatementSync } from "node:sqlite";
import type { ActorRecord } from "../domain/actor.ts";
import { actorId, eventId, type TaskId, taskId } from "../domain/ids.ts";
import type { LedgerBook } from "../domain/ledger.ts";
import type {
  LinkKind,
  RequestDoc,
  RequestLink,
  RequestMeta,
  RequestNote,
  RequestResult,
} from "../domain/requests.ts";
import {
  applyRowEvent,
  fromStoredRow,
  type RowEvent,
  type RowEventBody,
  type RowTask,
} from "../domain/row.ts";
import type { Step } from "../domain/steps.ts";
import type { StepFilter, Store } from "./store.ts";

// 表の名前と列は、前の版の記録と同じ。前の版が作った DB を、そのまま開ける (前の版の、作業の記録に使わない表は読まずに残す)。
const SCHEMA = `
  CREATE TABLE IF NOT EXISTS events (
    seq      INTEGER PRIMARY KEY AUTOINCREMENT,
    id       TEXT NOT NULL UNIQUE,
    task_id  TEXT NOT NULL,
    at       TEXT NOT NULL,
    by       TEXT NOT NULL,
    body     TEXT NOT NULL
  ) STRICT;
  CREATE INDEX IF NOT EXISTS events_task ON events (task_id, seq);

  CREATE TABLE IF NOT EXISTS tasks (
    id         TEXT PRIMARY KEY,
    parent_id  TEXT REFERENCES tasks (id),
    status     TEXT NOT NULL,
    assignee   TEXT,
    seq        INTEGER NOT NULL,
    data       TEXT NOT NULL
  ) STRICT;
  CREATE INDEX IF NOT EXISTS tasks_parent ON tasks (parent_id);
  CREATE INDEX IF NOT EXISTS tasks_assignee ON tasks (assignee);

  CREATE TABLE IF NOT EXISTS ledger_books (
    book  TEXT PRIMARY KEY,
    data  TEXT NOT NULL
  ) STRICT;

  CREATE TABLE IF NOT EXISTS actors (
    id    TEXT PRIMARY KEY,
    seq   INTEGER NOT NULL,
    data  TEXT NOT NULL
  ) STRICT;

  -- 本人の要求 (出典 → 要求 → タスク → 結果)。前のバージョンの中央はこの表を読まずに残す
  CREATE TABLE IF NOT EXISTS request_books (
    book  TEXT PRIMARY KEY,
    data  TEXT NOT NULL
  ) STRICT;

  CREATE TABLE IF NOT EXISTS requests (
    book   TEXT NOT NULL,
    id     TEXT NOT NULL,
    seq    INTEGER NOT NULL,
    state  TEXT NOT NULL,
    data   TEXT NOT NULL,
    PRIMARY KEY (book, id)
  ) STRICT;

  CREATE TABLE IF NOT EXISTS request_links (
    book        TEXT NOT NULL,
    request_id  TEXT NOT NULL,
    kind        TEXT NOT NULL,
    ref         TEXT NOT NULL,
    PRIMARY KEY (book, request_id, kind, ref)
  ) STRICT;
  CREATE INDEX IF NOT EXISTS request_links_ref ON request_links (book, kind, ref);

  CREATE TABLE IF NOT EXISTS results (
    book        TEXT NOT NULL,
    request_id  TEXT NOT NULL,
    kind        TEXT NOT NULL,
    data        TEXT NOT NULL,
    PRIMARY KEY (book, request_id)
  ) STRICT;

  -- 担当がタスクを分けた作業 (深さの限りは無い)。タスクより桁違いに多く増えるので、タスク (tasks) とは分けて持つ
  CREATE TABLE IF NOT EXISTS steps (
    book    TEXT NOT NULL,
    id      TEXT NOT NULL,
    parent  TEXT NOT NULL,
    root    TEXT NOT NULL,
    state   TEXT NOT NULL,
    by      TEXT NOT NULL,
    seq     INTEGER NOT NULL,
    data    TEXT NOT NULL,
    PRIMARY KEY (book, id)
  ) STRICT;
  CREATE INDEX IF NOT EXISTS steps_root ON steps (book, root, state);
  CREATE INDEX IF NOT EXISTS steps_parent ON steps (book, parent);
  CREATE INDEX IF NOT EXISTS steps_open ON steps (book, state, by);

  CREATE TABLE IF NOT EXISTS request_events (
    seq   INTEGER PRIMARY KEY AUTOINCREMENT,
    book  TEXT NOT NULL,
    at    TEXT NOT NULL,
    by    TEXT NOT NULL,
    body  TEXT NOT NULL
  ) STRICT;
`;

type DataRow = { data: string };
type EventRow = { id: string; task_id: string; at: string; by: string; body: string };
/** 読んだタスクの記録の記録。並びは DB の seq の順 (作った順)。 */
type TaskMemo = { readonly list: readonly RowTask[]; readonly index: ReadonlyMap<string, number> };

/**
 * SQLite のファイル 1 つに持つ実装。`:memory:` を渡すと、メモリの中の DB になる。
 *
 * 読んだタスクの記録と主体は、解いた形で記録しておき、次からは DB を読み直さない。書いたら記録を差し替えるか捨てる。
 * DB に書くのは、このストアを開いた中央 1 つだけ (同じフォルダで 2 つ目は起動しない) なので、記録が DB とずれることは無い。
 * 書き換えを 1 度確認するたびにタスクの全部を何度もたどるので、記録が無いと、大きな作業の記録で JSON を解き直す時間が嵩む。
 * 記録は凍結して返す。呼んだ側が書き換えると、ほかの呼び手の見る値まで変わるため。
 */
export class SqliteStore implements Store {
  readonly #db: DatabaseSync;
  #depth = 0;
  readonly #memo = new Map<string, unknown>();
  readonly #statements = new Map<string, StatementSync>();

  constructor(path: string) {
    this.#db = new DatabaseSync(path);
    this.#db.exec("PRAGMA journal_mode = WAL; PRAGMA foreign_keys = ON;");
    this.#db.exec(SCHEMA);
  }

  #cached<T>(table: string, load: () => T): T {
    if (this.#memo.has(table)) return this.#memo.get(table) as T;
    const value = freeze(load());
    this.#memo.set(table, value);
    return value;
  }

  /** SQL の文を、1 度だけコンパイルして使い回す。 */
  #sql(sql: string): StatementSync {
    let statement = this.#statements.get(sql);
    if (statement === undefined) {
      statement = this.#db.prepare(sql);
      this.#statements.set(sql, statement);
    }
    return statement;
  }

  transaction<T>(work: () => T): T {
    if (this.#depth > 0) return work();
    this.#db.exec("BEGIN IMMEDIATE");
    this.#depth += 1;
    try {
      const result = work();
      this.#db.exec("COMMIT");
      return result;
    } catch (error) {
      this.#db.exec("ROLLBACK");
      // まとまりの中で書いた分の記録は、戻した DB と合わない。全部捨てて、読み直させる。
      this.#memo.clear();
      throw error;
    } finally {
      this.#depth -= 1;
    }
  }

  append(events: readonly RowEvent[]): void {
    const insertEvent = this.#sql(
      "INSERT INTO events (id, task_id, at, by, body) VALUES (?, ?, ?, ?, ?)",
    );
    const upsertTask = this.#sql(
      `INSERT INTO tasks (id, parent_id, status, assignee, seq, data) VALUES (?, ?, ?, NULL, ?, ?)
       ON CONFLICT (id) DO UPDATE SET
         parent_id = excluded.parent_id, status = excluded.status, data = excluded.data`,
    );
    this.transaction(() => {
      for (const event of events) {
        const next = applyRowEvent(this.get(event.taskId), event);
        const { lastInsertRowid } = insertEvent.run(
          event.id,
          event.taskId,
          event.at,
          event.by,
          JSON.stringify(event.body),
        );
        upsertTask.run(next.id, next.parentId, next.status, lastInsertRowid, JSON.stringify(next));
        this.#remember(next);
      }
    });
  }

  /** 書いた記録を、記録に入れる。新しい記録は末尾 (seq が最大)。記録が無ければ、次に読むときに作る。 */
  #remember(task: RowTask): void {
    this.#memo.delete("count");
    const memo = this.#memo.get("tasks") as TaskMemo | undefined;
    if (memo === undefined) return;
    const at = memo.index.get(task.id);
    const list = [...memo.list];
    const index = new Map(memo.index);
    if (at === undefined) {
      index.set(task.id, list.length);
      list.push(freeze(task));
    } else {
      list[at] = freeze(task);
    }
    this.#memo.set("tasks", Object.freeze({ list: Object.freeze(list), index }));
  }

  #taskMemo(): TaskMemo {
    return this.#cached("tasks", () => {
      const rows = this.#sql("SELECT data FROM tasks ORDER BY seq").all() as DataRow[];
      const list = rows.flatMap((row) => {
        const task = fromStoredRow(JSON.parse(row.data));
        return task === null ? [] : [task];
      });
      return { list, index: new Map(list.map((task, at) => [task.id as string, at])) };
    });
  }

  events(id?: TaskId): readonly RowEvent[] {
    const rows =
      id === undefined
        ? this.#sql("SELECT id, task_id, at, by, body FROM events ORDER BY seq").all()
        : this.#sql(
            "SELECT id, task_id, at, by, body FROM events WHERE task_id = ? ORDER BY seq",
          ).all(id);
    return (rows as EventRow[]).map((row) => ({
      id: eventId(row.id),
      taskId: taskId(row.task_id),
      at: row.at,
      by: actorId(row.by),
      body: JSON.parse(row.body) as RowEventBody,
    }));
  }

  allTasks(): readonly RowTask[] {
    return this.#taskMemo().list;
  }

  get(id: TaskId): RowTask | undefined {
    const { list, index } = this.#taskMemo();
    const at = index.get(id);
    return at === undefined ? undefined : list[at];
  }

  taskCount(): number {
    return this.#cached("count", () => {
      const row = this.#sql("SELECT COUNT(*) AS n FROM tasks").get() as { n: number };
      return Number(row.n);
    });
  }

  ledgerBook(book: string): LedgerBook | undefined {
    const row = this.#sql("SELECT data FROM ledger_books WHERE book = ?").get(book) as
      | DataRow
      | undefined;
    return row === undefined ? undefined : (JSON.parse(row.data) as LedgerBook);
  }

  saveLedgerBook(book: LedgerBook): void {
    this.#sql(
      `INSERT INTO ledger_books (book, data) VALUES (?, ?)
         ON CONFLICT (book) DO UPDATE SET data = excluded.data`,
    ).run(book.book, JSON.stringify(book));
  }

  saveActor(record: ActorRecord): void {
    this.#sql(
      `INSERT INTO actors (id, seq, data)
         VALUES (?, (SELECT COALESCE(MAX(seq), 0) + 1 FROM actors), ?)
         ON CONFLICT (id) DO UPDATE SET data = excluded.data`,
    ).run(record.id, JSON.stringify(record));
    this.#memo.delete("actors");
  }

  actors(): readonly ActorRecord[] {
    return this.#cached("actors", () => {
      const rows = this.#sql("SELECT data FROM actors ORDER BY seq").all() as DataRow[];
      return rows.map((row) => JSON.parse(row.data) as ActorRecord);
    });
  }

  requests(book: string): RequestDoc | undefined {
    const meta = this.#sql("SELECT data FROM request_books WHERE book = ?").get(book) as
      | DataRow
      | undefined;
    if (meta === undefined) return undefined;
    const rows = this.#sql("SELECT id, data FROM requests WHERE book = ? ORDER BY seq").all(
      book,
    ) as { id: string; data: string }[];
    return {
      meta: JSON.parse(meta.data) as RequestMeta,
      rows: rows.map((row) => ({ id: row.id, data: JSON.parse(row.data) })),
    };
  }

  saveRequests(
    book: string,
    doc: RequestDoc,
    links: readonly RequestLink[],
    results: readonly RequestResult[],
  ): void {
    this.transaction(() => {
      this.#sql(
        `INSERT INTO request_books (book, data) VALUES (?, ?)
           ON CONFLICT (book) DO UPDATE SET data = excluded.data`,
      ).run(book, JSON.stringify(doc.meta));
      for (const table of ["requests", "request_links", "results"]) {
        this.#sql(`DELETE FROM ${table} WHERE book = ?`).run(book);
      }
      const insertRow = this.#sql(
        "INSERT INTO requests (book, id, seq, state, data) VALUES (?, ?, ?, ?, ?)",
      );
      doc.rows.forEach((row, seq) => {
        const state = typeof row.data.state === "string" ? row.data.state : "";
        insertRow.run(book, row.id, seq, state, JSON.stringify(row.data));
      });
      const insertLink = this.#sql(
        "INSERT OR IGNORE INTO request_links (book, request_id, kind, ref) VALUES (?, ?, ?, ?)",
      );
      for (const link of links) insertLink.run(book, link.requestId, link.kind, link.ref);
      const insertResult = this.#sql(
        "INSERT INTO results (book, request_id, kind, data) VALUES (?, ?, ?, ?)",
      );
      for (const result of results) {
        insertResult.run(book, result.requestId, result.kind, JSON.stringify(result.data));
      }
    });
  }

  linkedRefs(book: string, kind: LinkKind): readonly string[] {
    const rows = this.#sql(
      "SELECT DISTINCT ref FROM request_links WHERE book = ? AND kind = ? ORDER BY ref",
    ).all(book, kind) as { ref: string }[];
    return rows.map((row) => row.ref);
  }

  appendRequestNotes(book: string, at: string, by: string, notes: readonly RequestNote[]): void {
    const insert = this.#sql("INSERT INTO request_events (book, at, by, body) VALUES (?, ?, ?, ?)");
    this.transaction(() => {
      for (const note of notes) insert.run(book, at, by, JSON.stringify(note));
    });
  }

  requestNotes(
    book: string,
    id?: string,
  ): readonly { at: string; by: string; note: RequestNote }[] {
    const rows = this.#sql(
      "SELECT at, by, body FROM request_events WHERE book = ? ORDER BY seq",
    ).all(book) as { at: string; by: string; body: string }[];
    return rows
      .map((row) => ({ at: row.at, by: row.by, note: JSON.parse(row.body) as RequestNote }))
      .filter((row) => id === undefined || row.note.id === id);
  }

  steps(book: string, filter: StepFilter = {}): readonly Step[] {
    const where = ["book = ?"];
    const args: string[] = [book];
    const among = (column: string, values: readonly string[] | undefined) => {
      if (values === undefined) return;
      where.push(values.length === 0 ? "0" : `${column} IN (${values.map(() => "?").join(", ")})`);
      args.push(...values);
    };
    among("root", filter.roots);
    among("id", filter.ids);
    among("parent", filter.parents);
    if (filter.by !== undefined) {
      where.push("by = ?");
      args.push(filter.by);
    }
    if (filter.openOnly === true) where.push("state = 'open'");
    const rows = this.#db
      .prepare(`SELECT data FROM steps WHERE ${where.join(" AND ")} ORDER BY seq`)
      .all(...args) as DataRow[];
    return rows.map((row) => JSON.parse(row.data) as Step);
  }

  saveStep(book: string, step: Step): void {
    this.#sql(
      `INSERT INTO steps (book, id, parent, root, state, by, seq, data)
         VALUES (?, ?, ?, ?, ?, ?, (SELECT COALESCE(MAX(seq), 0) + 1 FROM steps), ?)
         ON CONFLICT (book, id) DO UPDATE SET state = excluded.state, data = excluded.data`,
    ).run(book, step.id, step.parent, step.root, step.state, step.by, JSON.stringify(step));
  }

  stepCounts(
    book: string,
    roots?: readonly string[],
  ): ReadonlyMap<string, { open: number; all: number }> {
    const where =
      roots === undefined
        ? ""
        : roots.length === 0
          ? " AND 0"
          : ` AND root IN (${roots.map(() => "?").join(", ")})`;
    const rows = this.#db
      .prepare(
        `SELECT root, SUM(state = 'open') AS open, COUNT(*) AS n FROM steps WHERE book = ?${where} GROUP BY root`,
      )
      .all(book, ...(roots ?? [])) as { root: string; open: number; n: number }[];
    return new Map(rows.map((row) => [row.root, { open: Number(row.open), all: Number(row.n) }]));
  }

  close(): void {
    this.#db.close();
  }
}

/** 中まで凍結する。記録を、呼んだ側が書き換えられないようにする。 */
function freeze<T>(value: T): T {
  if (typeof value !== "object" || value === null || Object.isFrozen(value)) return value;
  // Map の内容は凍結できない。記録の Map は、このストアの外に出さない。
  if (!(value instanceof Map)) for (const inner of Object.values(value)) freeze(inner);
  return Object.freeze(value);
}
