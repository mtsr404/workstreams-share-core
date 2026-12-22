import type { ActorId, EventId, TaskId } from "./ids.ts";
import type { RowNote, StoredCloseWay } from "./ledger.ts";

// タスクの記録と、タスクに起きた出来事。
// 作業の記録のタスク 1 件は、記録 1 件 (ID は T1・T2 …)。記録は出来事を順に当てはめて作り、出来事は消さずに全部残す。
// 記録は DB の tasks の表に、出来事は events の表に、JSON で持つ (表の名前と JSON の形は、前の版の記録と同じ)。

/**
 * タスクの内容。タスクの全部の欄は data に state.json の形のまま持ち、記録の ID とタスクの id を結ぶ。
 * - book: どの作業の記録か (作業の記録を使う側のフォルダの場所)。1 つの中央が、作業の記録をいくつも持てる
 * - section: 開いたタスクは区分 (unassigned・found・on_hold など)、閉じたタスクは閉じたときの区分
 * - movedAt: 最後の動きの時刻 (作業の記録を使う側の時計の YYYY-MM-DD HH:MM)。放置の判定に使う
 * - revisitSets: 最後の動きの後に、見直しの時刻を設定した回数
 */
export type RowFields = {
  readonly book: string;
  readonly id: string;
  readonly section: string;
  readonly data: unknown;
  readonly movedAt: string | null;
  readonly revisitSets: number;
};

/**
 * タスクを閉じた理由。way は閉じ方 (verified・pr_merged・dropped)、evidence はその証拠
 * (何で確認したか・PR と入った日付・持ち主の発言の出典)。
 * imported は、閉じ方の決まりができる前に閉じて取り込んだタスク (証拠が無いことがある)。
 */
export type RowClosure = {
  readonly how: "row";
  readonly way: StoredCloseWay;
  readonly evidence: string | null;
  readonly note: string | null;
};

type RowBase = {
  readonly id: TaskId;
  /** 親のタスクの記録。タスクの parent の欄から決まる。親の無いタスクは null。 */
  readonly parentId: TaskId | null;
  readonly kind: "row";
  /** タスクの what (無ければタスクの id)。200 字まで。 */
  readonly title: string;
  /** タスクの from。 */
  readonly source: string | null;
  readonly createdBy: ActorId;
  readonly row: RowFields;
};

/** タスクの記録。status は ready (開いている) か done (閉じた)。 */
export type RowTask =
  | (RowBase & { readonly status: "ready" })
  | (RowBase & { readonly status: "done"; readonly closure: RowClosure });

/** タスクの記録の内容 (タスクでない記録は null)。 */
export function rowOf(task: { readonly row?: RowFields | null }): RowFields | null {
  return task.row ?? null;
}

/** 出来事の内容。actor は作業の記録を使う側の書き手 (coord.py ledger add など)、clientAt は作業の記録を使う側の時計の時刻。 */
export type RowEventBody =
  /** タスクを足した (取り込み・足した・閉じた id を開き直した)。closure があれば、閉じたタスクとして足した。 */
  | {
      readonly type: "row_added";
      readonly title: string;
      readonly source: string | null;
      readonly row: RowFields;
      readonly closure: RowClosure | null;
      readonly notes: readonly RowNote[];
      readonly actor: string;
      readonly clientAt: string;
    }
  /** タスクの内容・区分・動きの跡を書き換えた。閉じたタスクの書き換え (答えの直しなど) も、これで残す。 */
  | {
      readonly type: "row_changed";
      readonly title: string;
      readonly row: RowFields;
      readonly notes: readonly RowNote[];
      readonly actor: string;
      readonly clientAt: string;
    }
  /** タスクを閉じた。閉じ方と証拠を必ず持つ。タスクは消えず、閉じたタスクとして残る。 */
  | {
      readonly type: "row_closed";
      readonly row: RowFields;
      readonly closure: RowClosure;
      readonly notes: readonly RowNote[];
      readonly actor: string;
      readonly clientAt: string;
    }
  /** 出来事だけを残した (消えたタスクを戻した・閉じ方を受け付けなかった)。記録は変えない。 */
  | {
      readonly type: "row_noted";
      readonly notes: readonly RowNote[];
      readonly actor: string;
      readonly clientAt: string;
    }
  /** 親を付け替えた。null は親の無いこと。 */
  | {
      readonly type: "moved";
      readonly from: TaskId | null;
      readonly to: TaskId | null;
      readonly reason: string;
    };

export type RowEvent = {
  readonly id: EventId;
  readonly at: string;
  readonly taskId: TaskId;
  readonly by: ActorId;
  readonly body: RowEventBody;
};

export class InvalidTransition extends Error {
  constructor(id: TaskId, from: string, type: string) {
    super(`タスクの記録 ${id} の状態 ${from} に、出来事 ${type} は当てはめられない`);
  }
}

/** 出来事を 1 つ当てはめた後の記録。当てはめられない出来事なら例外を投げる。 */
export function applyRowEvent(task: RowTask | undefined, event: RowEvent): RowTask {
  const { body } = event;
  const invalid = () => new InvalidTransition(event.taskId, task?.status ?? "none", body.type);
  if (body.type === "row_added") {
    if (task !== undefined) throw invalid();
    const base: RowBase = {
      id: event.taskId,
      parentId: null,
      kind: "row",
      title: body.title,
      source: body.source,
      createdBy: event.by,
      row: body.row,
    };
    return body.closure === null
      ? { ...base, status: "ready" }
      : { ...base, status: "done", closure: body.closure };
  }
  if (task === undefined) throw invalid();
  switch (body.type) {
    case "row_changed":
      return { ...task, title: body.title, row: body.row };
    case "row_closed":
      if (task.status !== "ready") throw invalid();
      return { ...baseOf(task), row: body.row, status: "done", closure: body.closure };
    case "row_noted":
      return task;
    case "moved":
      // 記録の状態は変えない。親だけを替える。
      if (task.parentId !== body.from) throw invalid();
      return { ...task, parentId: body.to };
  }
}

function baseOf(task: RowTask): RowBase {
  const { id, parentId, kind, title, source, createdBy, row } = task;
  return { id, parentId, kind, title, source, createdBy, row };
}

/**
 * 保存してある記録を、タスクの記録として読む。タスクでない記録 (kind が row でない) は null。
 * 前の版の記録には、タスクに要らない欄も入っている。タスクに要る欄だけを取る。
 */
export function fromStoredRow(raw: unknown): RowTask | null {
  if (typeof raw !== "object" || raw === null) return null;
  const stored = raw as Partial<RowBase> & {
    readonly kind?: unknown;
    readonly status?: unknown;
    readonly closure?: RowClosure;
  };
  if (stored.kind !== "row" || stored.row === undefined || stored.id === undefined) return null;
  const base: RowBase = {
    id: stored.id,
    parentId: stored.parentId ?? null,
    kind: "row",
    title: stored.title ?? "",
    source: stored.source ?? null,
    createdBy: stored.createdBy as ActorId,
    row: stored.row,
  };
  return stored.status === "done" && stored.closure !== undefined
    ? { ...base, status: "done", closure: stored.closure }
    : { ...base, status: "ready" };
}
