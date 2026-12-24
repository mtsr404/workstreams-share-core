import { openStepsError } from "./steps.ts";

// 作業の記録 (state.json の ledger・ledger_done) を中央で持つための決まり。どれも記録を読み書きしない、値だけの関数。
// 作業の記録のタスク 1 件は、中央の記録 1 件。タスクの全部の欄は、記録の row.data に state.json の形のまま持つ。
// 作業の記録を使う側 (窓口のスクリプト。Python) は state.json の ledger と ledger_done を読み書きし、書く前に中央に渡す。
// 中央は書き換えの前後の差を取り、タスクを消させず、証拠の無い閉じ方を受け付けず、放置されているタスクを数える。
// 値の比べ方と文字列にする仕方は、作業の記録を使う側の Python に合わせる (欄が無いのと None は同じ・str(None) は "None")。

/** タスクの閉じ方。窓口が確認した・PR が既定のブランチに入った・取り下げ (本人の要求に結ばれたタスクは本人の発言が出典。ほかは窓口の理由)。 */
export const CLOSE_WAYS = ["verified", "pr_merged", "dropped"] as const;
export type CloseWay = (typeof CLOSE_WAYS)[number];

/** 取り込んだ閉じたタスクで、閉じ方の決まりができる前に閉じたもの。閉じ方の欄が無い。 */
export type StoredCloseWay = CloseWay | "imported";

export const isCloseWay = (value: unknown): value is CloseWay =>
  (CLOSE_WAYS as readonly unknown[]).includes(value);

/**
 * 取り下げに要る、本人の発言の出典。発言の記録の w-…・本人の答え answers[n]・URL。
 * 本人のチケットの id は、作業の記録を使う側が今のチケットの一覧 (ownerItems) を渡して突き合わせる。
 */
export const OWNER_SOURCE = /(?<![\p{L}\p{N}_-])w-[\p{L}\p{N}_-]+|answers\[\d+\]|https?:\/\/\S+/u;

/** PR の番号 (#123・other#45) と、入った日付 (2015-03-10)。PR が入った閉じ方の証拠に要る。 */
const PR_NUMBER = /#\d+/u;
const MERGED_DATE = /\d{4}-\d{2}-\d{2}/u;

/**
 * 最後の動きからこの日数たった開いたタスクは、見直しの時刻・進める人に関係なく放置 (on_hold を除く)。既定。
 * 中央の起動の引数 --stale-days か環境変数 WS_STALE_DAYS で替える (作業の記録を使う側はレイヤーの値 ledger_stale_days を渡す)。
 */
export const STALE_DAYS = 14;

/** ほかの件 (別のタスク・別のタスクのチケット) を待つだけのタスクを、最後の動きから何日で放置に数えるか。 */
export const WAIT_DAYS = 3;

/** 作業の記録を使う側がタスクの文から読んだもの。waiting: タスクの id → 待っているほかの件 / moved: タスクの id → 文から分かる最後の動きの時刻。 */
export type RowHints = {
  readonly waiting?: ReadonlyMap<string, string>;
  readonly moved?: ReadonlyMap<string, string>;
};
/** 書き換えると「動き」になる欄。見直しの時刻だけの変更と、送り直しの記録 (mover の reminded・handed_at) は動きに数えない。 */
export const MOVE_KEYS = ["status", "what", "needs", "pr"] as const;
/** 見直しの時刻の欄。 */
export const REVISIT_KEYS = ["revisit_at", "show_at"] as const;
/** 本人の保留の区分。放置にしない。 */
export const ON_HOLD = "on_hold";

type Dict = { readonly [key: string]: unknown };

export const isDict = (value: unknown): value is Dict =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const field = (row: unknown, key: string): unknown => (isDict(row) ? row[key] : undefined);

/** Python の str() と同じ文字列。欄が無いのと None は "None"。 */
export function pyStr(value: unknown): string {
  if (value === undefined || value === null) return "None";
  if (value === true) return "True";
  if (value === false) return "False";
  if (typeof value === "string") return value;
  if (typeof value === "number") return String(value);
  return JSON.stringify(value);
}

/** Python の真偽 (None・False・0・空の文字列・空の列・空の辞書は偽)。 */
export function truthy(value: unknown): boolean {
  if (value === undefined || value === null || value === false || value === 0 || value === "")
    return false;
  if (Array.isArray(value)) return value.length > 0;
  if (isDict(value)) return Object.keys(value).length > 0;
  return true;
}

/** 内容が同じか (辞書は欄の並びを見ない)。 */
export function sameValue(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && a.every((item, index) => sameValue(item, b[index]));
  }
  if (isDict(a) && isDict(b)) {
    const keys = Object.keys(a);
    return (
      keys.length === Object.keys(b).length &&
      keys.every((key) => Object.hasOwn(b, key) && sameValue(a[key], b[key]))
    );
  }
  return false;
}

/** 欄の値が同じか。欄が無いのと None は同じとみなす (Python の dict.get)。 */
const sameField = (a: unknown, b: unknown): boolean => sameValue(a ?? null, b ?? null);

/** タスクの id。辞書でないタスクは、タスクの全体の JSON。 */
export const rowIdOf = (row: unknown): string =>
  isDict(row) ? pyStr(row.id) : JSON.stringify(row);

const cut = (text: string, length: number): string => Array.from(text).slice(0, length).join("");

/** タスクの進める人 (mover の kind と name)。 */
function moverOf(row: unknown): Dict {
  const mover = field(row, "mover");
  return isDict(mover) ? mover : {};
}

/** 進める人を本人の画面で読む言い方。決まっていなければ空。 */
function moverWords(mover: Dict): string {
  const name = typeof mover.name === "string" ? mover.name : "";
  switch (mover.kind) {
    case "child":
      return `担当 ${name} `;
    case "owner":
      return "あなた";
    case "coord":
      return "窓口";
    case "event":
      return `出来事 (${name}) `;
    case "person":
      return `${name} さん`;
    default:
      return "";
  }
}

/**
 * 進める人が動いている状態の無いタスクの理由と、次に誰が何をすれば進むか (本人の画面に出る文)。
 * 担当: セッションが動いていない / 本人: 本人の一覧に出ていない / ほか: 見直す時刻が無い。
 */
function nobodyMoves(mover: Dict, passedAt: string): { reason: string; next: string } {
  const name = typeof mover.name === "string" ? mover.name : "";
  // 見直す日が過ぎただけのタスクに「時刻が無い」と書かない (時刻はあって、過ぎても進んでいない)
  const late =
    passedAt === ""
      ? ""
      : `見直す日 (${passedAt.slice(5, 10).replace("-", "/")}) を過ぎても進んでいない`;
  switch (name === "" && mover.kind !== "coord" && mover.kind !== "owner" ? "" : mover.kind) {
    case "child":
      return {
        reason: `担当 ${name} のセッションが終わっている`,
        next: "窓口が担当を立て直すか、別の担当に渡す",
      };
    case "owner":
      return {
        reason: "あなたが進めるタスクだが、あなたの一覧に出ていない",
        next: "窓口が、あなたに聞くことを一覧に出す",
      };
    case "coord":
      return late === ""
        ? {
            reason: "窓口が進めるタスクだが、進める予定の時刻が無い",
            next: "窓口が進めるか、見直す日を決める",
          }
        : { reason: `窓口が進めるタスクだが、${late}`, next: "窓口が進めるか、見直す日を決め直す" };
    case "event":
      return late === ""
        ? {
            reason: `出来事 (${name}) を待つタスクだが、見直す時刻が無い`,
            next: "窓口が、出来事を確かめる日を決める",
          }
        : {
            reason: `出来事 (${name}) を待つタスクだが、${late}`,
            next: "窓口が出来事を確かめ、見直す日を決め直す",
          };
    case "person":
      return late === ""
        ? {
            reason: `${name} さんが進めるタスクだが、見直す時刻が無い`,
            next: `窓口が、${name} さんの返事を確かめる日を決める`,
          }
        : {
            reason: `${name} さんが進めるタスクだが、${late}`,
            next: `窓口が ${name} さんの返事を確かめ、見直す日を決め直す`,
          };
    default:
      return { reason: "進める人が決まっていない", next: "窓口が進める人を決める" };
  }
}

/** 止まっているタスクの次: 進める人が進めるか、要らなければ窓口が閉じる。 */
function moveOrClose(mover: Dict): string {
  const who = moverWords(mover);
  return who === ""
    ? "窓口が進める人を決めるか、要らなければ閉じる"
    : `${who}が進めるか、要らなければ窓口が閉じる`;
}

/** タスクの依存の先 (blocked_by の on)。 */
function depsOf(row: unknown): readonly string[] {
  const blocked = field(row, "blocked_by");
  if (!Array.isArray(blocked)) return [];
  return blocked.filter(isDict).map((entry) => pyStr(entry.on));
}

/** 見直しの時刻が付いているか。 */
export const hasRevisit = (row: unknown): boolean =>
  isDict(row) && REVISIT_KEYS.some((key) => truthy(row[key]));

/** 動きの種類。move: 動き・revisit: 見直しの時刻だけの設定・null: どちらでもない。 */
export type MoveKind = { readonly kind: "move" | "revisit" | null; readonly revisit: boolean };

/** 書き換えが動きか、見直しの時刻だけの設定か。 */
export function moveKind(
  old: unknown,
  next: unknown,
  oldSection: string,
  newSection: string,
): MoveKind {
  const o = isDict(old) ? old : {};
  const n = isDict(next) ? next : {};
  const om = moverOf(o);
  const nm = moverOf(n);
  const revisit = REVISIT_KEYS.some((key) => !sameField(o[key], n[key]));
  const nextDeps = new Set(depsOf(n));
  const moved =
    oldSection !== newSection ||
    !sameField(om.kind, nm.kind) ||
    !sameField(om.name, nm.name) ||
    MOVE_KEYS.some((key) => !sameField(o[key], n[key])) ||
    depsOf(o).some((dep) => !nextDeps.has(dep)) ||
    // 担当の報告を取り込んだ
    (truthy(nm.reported_at) && !sameField(om.reported_at, nm.reported_at));
  return { kind: moved ? "move" : revisit ? "revisit" : null, revisit };
}

/** 書き換えで変わった欄の名前 (並べて)。どちらかが辞書でなければ、タスクの全体。 */
export function changedKeys(a: unknown, b: unknown): readonly string[] {
  if (!isDict(a) || !isDict(b)) return ["(タスクの全体)"];
  const keys = new Set([...Object.keys(a), ...Object.keys(b)]);
  return [...keys].filter((key) => !sameField(a[key], b[key])).sort(byCodePoint);
}

function byCodePoint(a: string, b: string): number {
  return a < b ? -1 : a > b ? 1 : 0;
}

/**
 * 閉じ方と証拠が、中央の決まりを満たすか。満たさなければ、足りないことの文。
 * - verified: 窓口が、何で確認したかを書いた
 * - pr_merged: PR の番号と、入った日付がある
 * - dropped: 本人の要求に結ばれたタスク (requested) は、本人の発言の出典 (w-…・answers[n]・URL・本人のチケットの id) がある。
 *   要求に結ばれていないタスクは、窓口の取り下げの理由がある (本人が頼んでいないタスクを、本人に聞かずに片付けられるように)
 */
export function closeErrors(
  way: unknown,
  evidence: unknown,
  ownerItems: ReadonlySet<string> = new Set(),
  requested = true,
): readonly string[] {
  if (!isCloseWay(way)) {
    return [
      `閉じ方 closed_how が ${CLOSE_WAYS.join(" / ")} のどれでもない (${pythonRepr(way)})。` +
        'coord.py ledger done <タスク> --note … --verified "<何で確かめたか>" か、PR が入って監視が閉じるか、' +
        'ledger drop <タスク> --source "<本人の発言の出典>" で閉じる',
    ];
  }
  const text = (truthy(evidence) ? pyStr(evidence) : "").trim();
  if (text === "" && way !== "dropped") return [`閉じ方 ${way} の証拠 evidence が空`];
  if (way === "pr_merged" && !(PR_NUMBER.test(text) && MERGED_DATE.test(text))) {
    return [`閉じ方 pr_merged の証拠に、PR の番号 (#123 の形) と入った日付が要る (今 ${text})`];
  }
  if (way === "dropped" && !requested) {
    return [...text].length >= 4
      ? []
      : [
          `取り下げの理由が要る (今 '${text}')。本人の要求に結ばれていないタスクは、窓口の理由で取り下げられる`,
        ];
  }
  if (way === "dropped" && !(OWNER_SOURCE.test(text) || ownerItems.has(text))) {
    return [
      `取り下げには本人の発言の出典が要る (今 '${text}')。--source に 発言の記録 w-… / 本人の答え answers[n] / 本人の書いた URL / 本人の項目の id を書く。` +
        "本人にまだ聞いていなければ、聞く項目を一覧に出して答えを待つ (本人の要求に結ばれたタスクなので、窓口の理由だけでは取り下げない)",
    ];
  }
  return [];
}

function pythonRepr(value: unknown): string {
  if (value === undefined || value === null) return "None";
  return typeof value === "string" ? `'${value}'` : pyStr(value);
}

/** 要求に結ばれたタスクの集まりを渡さないとき: 全部のタスクを、要求に結ばれたタスクとして扱う (前からの決まりのまま)。 */
export const ALL_REQUESTED: ReadonlySet<string> = new Set<string>();

// ---- 放置 ----

/** 開いたタスク 1 件と、その動きの跡。 */
export type OpenRow = {
  readonly section: string;
  readonly data: unknown;
};

/** タスクごとの動きの跡。movedAt: 最後の動きの時刻 / revisitSets: 最後の動きの後に見直しの時刻を設定した回数。 */
export type RowMove = { readonly movedAt: string | null; readonly revisitSets: number };

/** 放置されているタスク 1 件。state.json の ledger_neglect と、窓口への通知に出す形。 */
export type NeglectRow = {
  readonly id: string;
  readonly section: string;
  readonly what: string;
  readonly since: string;
  readonly reason: string;
  /** 次に誰が何をすれば進むか (本人の画面に出す文。id は書かない)。 */
  readonly next: string;
  /** 待っているほかのタスク・チケットの id (窓口への通知に出す。本人の画面には出さない)。無ければ空。 */
  readonly waitingOn: string;
  readonly mover: string;
  /**
   * この時刻までは、放置のままでも窓口を起こし直さない (最初の 1 回だけ通知する)。無ければ空。
   * ほかの件を待つだけのタスクが WAIT_DAYS 日動かず、見直しの時刻 (1 回目の設定) がまだ先のとき、その見直しの時刻。
   */
  readonly rewakeAfter: string;
};

/** 時刻 (YYYY-MM-DD HH:MM) の days 日前。夏時間の無い時刻として計る。 */
export function daysBefore(now: string, days: number): string {
  const match = /^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2})/u.exec(now.slice(0, 16));
  if (match === null) throw new Error(`時刻が YYYY-MM-DD HH:MM の形でない: ${now}`);
  const [, y, mo, d, h, mi] = match.map(Number) as [number, number, number, number, number, number];
  const at = new Date(Date.UTC(y, mo - 1, d, h, mi) - days * 86_400_000);
  const two = (value: number) => String(value).padStart(2, "0");
  return `${at.getUTCFullYear()}-${two(at.getUTCMonth() + 1)}-${two(at.getUTCDate())} ${two(at.getUTCHours())}:${two(at.getUTCMinutes())}`;
}

/** 2 つの時刻の文字列の、遅い方 (文字列の大小で比べる)。 */
const laterOf = (a: string, b: string): string => (byCodePoint(a, b) < 0 ? b : a);

const after = (time: unknown, now: string): boolean => truthy(time) && pyStr(time) > now;

/** 相手の名前にならない言い方。聞きに行く相手が決まらないので、名前が無いのと同じに扱う。 */
const NOBODY = /^(全員|みんな|皆さん|各自|だれか|誰か|未定|不明)(さん)?$/u;
/** 待つ物にならない言い方 (「〇〇さんの進み」だけ)。何が起きたら進めるかが分からないので、書いていないのと同じに扱う。 */
const ONLY_PROGRESS = /の\s*進み(\s*[(（][^)）]*[)）])?$/u;

const namesThing = (text: unknown): boolean => {
  const first =
    (typeof text === "string" ? text : "")
      .trim()
      .split(/[。\n]/u, 1)[0]
      ?.trim() ?? "";
  return first !== "" && !ONLY_PROGRESS.test(first);
};

/**
 * 人を待つタスク (進める人が person) で、「待つ相手の名前・何を待つか・次に見る時刻」のうち欠けているもの。人を待つタスクでなければ null。
 * 何を待つかは needs か、待っている最中の waits の what。次に見る時刻は revisit_at が now より先。
 */
export function personWaitGaps(data: unknown, now: string): readonly string[] | null {
  const mover = moverOf(data);
  if (mover.kind !== "person") return null;
  const name = typeof mover.name === "string" ? mover.name.trim() : "";
  const waits = field(data, "waits");
  const things = [
    field(data, "needs"),
    ...(Array.isArray(waits) ? waits : [])
      .filter((wait) => isDict(wait) && wait.state === "waiting")
      .map((wait) => field(wait, "what")),
  ];
  return [
    ...(name === "" || NOBODY.test(name) ? ["待つ相手の名前"] : []),
    ...(things.some(namesThing) ? [] : ["何を待つか"]),
    ...(after(field(data, "revisit_at"), now) ? [] : ["次に見る時刻"]),
  ];
}

/**
 * 開いたタスクのうち放置されているタスクを、長い順に返す。
 * - on_hold (本人の保留) は放置にしない
 * - 人を待つタスクは、「待つ相手の名前・何を待つか・次に見る時刻」がそろい、その時刻が先の間は放置にしない (AI の番でない。
 *   見直しを延ばした回数・動いていない日数・待っているほかの件・閉じた子は見ない)。どれか欠けるか時刻を過ぎれば、見直しの時刻を証拠に数えない
 * - 最後の動きから staleDays 日 (既定 STALE_DAYS) たったタスクは、見直しの時刻・進める人に関係なく放置 (「<staleDays> 日動いていない」)
 * - それ以外は、動いている証拠が何も無ければ放置。動いている証拠: 担当 (child) が生きている / 本人 (owner) のチケットが一覧に出ている /
 *   見直しの時刻 (revisit_at・show_at) が先で、それが最後の動きの後の 1 回目の設定 (2 回目以降の延ばしは証拠にしない) /
 *   依存の先 (blocked_by のタスク) が開いていて放置でない
 * 親子 (タスクの parent):
 * - 開いた子のどれかが放置でなければ、親は放置でない (staleDays 日動いていなくても。親は子が動かす)
 * - 子があったのに開いた子がもう無く、親が閉じていなければ、staleDays 日を待たずに放置 (「子が全部閉じたのに閉じていない」。on_hold を除く)
 * ほかの件を待つだけのタスク (hints.waiting):
 * - 最後の動きから WAIT_DAYS 日たったら、担当が生きていても待つ相手が開いていても、見直しの時刻がまだ先でも放置。
 *   待つ相手はこのタスクを知らないので、ほかの証拠だけで見送ると誰も見ない (見直しの日の前に待ちが止まっていたのを見逃した)。
 *   見直しの時刻がまだ先の 1 回目の設定なら、rewakeAfter にその時刻を入れる (窓口へは最初の 1 回だけ通知し、起こし直しは見直しの時刻まで待つ)
 * moves: タスクの id ごとの動きの跡。跡の無いタスクは、最後の動きを added_at、設定は 1 回目とみなす。
 * hints.moved の方が遅ければ、最後の動きはそちら (取り込んだタスクの跡は足した日でしかない)。
 * closed: 閉じたタスク (子が全部閉じたかを見る)。
 * staleDays: 最後の動きから何日で放置に数えるか (既定 STALE_DAYS)。
 */
export function neglected(
  rows: readonly OpenRow[],
  alive: ReadonlySet<string>,
  shown: ReadonlySet<string>,
  now: string,
  moves: ReadonlyMap<string, RowMove> = new Map(),
  closed: readonly unknown[] = [],
  staleDays: number = STALE_DAYS,
  hints: RowHints = {},
): NeglectRow[] {
  const open = rows.filter((row) => isDict(row.data));
  const byId = new Map<string, OpenRow>();
  for (const row of open) {
    const id = pyStr(field(row.data, "id"));
    if (!byId.has(id)) byId.set(id, row);
  }
  // 開いた子 (親が開いたタスクにある子だけ) と、閉じた子の閉じた時刻の遅い方
  const openChildren = new Map<string, string[]>();
  for (const row of open) {
    const parent = parentOf(row.data);
    if (parent === null || !byId.has(parent)) continue;
    const list = openChildren.get(parent);
    const id = pyStr(field(row.data, "id"));
    if (list === undefined) openChildren.set(parent, [id]);
    else list.push(id);
  }
  const closedChildAt = new Map<string, string>();
  for (const data of closed) {
    const parent = parentOf(data);
    if (parent === null || !byId.has(parent)) continue;
    const at = field(data, "closed_at");
    const time = truthy(at) ? pyStr(at) : "";
    closedChildAt.set(parent, laterOf(closedChildAt.get(parent) ?? "", time));
  }
  const childrenAllClosed = (row: OpenRow): boolean => {
    const id = pyStr(field(row.data, "id"));
    return row.section !== ON_HOLD && closedChildAt.has(id) && !openChildren.has(id);
  };
  const staleBefore = daysBefore(now, staleDays);

  const moveOf = (data: unknown): { movedAt: string; sets: number } => {
    const move = moves.get(pyStr(field(data, "id")));
    const movedAt = move?.movedAt ?? null;
    const sets = move === undefined ? (hasRevisit(data) ? 1 : 0) : move.revisitSets;
    const added = field(data, "added_at");
    const hinted = hints.moved?.get(pyStr(field(data, "id"))) ?? "";
    return {
      movedAt:
        laterOf(truthy(movedAt) ? pyStr(movedAt) : truthy(added) ? pyStr(added) : "", hinted) ||
        now,
      sets,
    };
  };
  const stale = (row: OpenRow): boolean =>
    row.section !== ON_HOLD && moveOf(row.data).movedAt < staleBefore;
  const comesUp = (row: OpenRow): boolean =>
    (after(field(row.data, "revisit_at"), now) || after(field(row.data, "show_at"), now)) &&
    moveOf(row.data).sets <= 1;
  const waitBefore = daysBefore(now, WAIT_DAYS);
  const waitedLong = (row: OpenRow): boolean =>
    row.section !== ON_HOLD &&
    hints.waiting?.has(pyStr(field(row.data, "id"))) === true &&
    moveOf(row.data).movedAt < waitBefore;
  const held = (row: OpenRow): boolean => {
    const mover = moverOf(row.data);
    const later = mover.kind !== "person" && comesUp(row); // 人を待つタスクは awaited が先に見る
    const name = typeof mover.name === "string" ? mover.name : undefined;
    return (
      row.section === ON_HOLD ||
      (mover.kind === "child" && name !== undefined && alive.has(name)) ||
      (mover.kind === "owner" && name !== undefined && shown.has(name)) ||
      later
    );
  };

  const awaited = (row: OpenRow): boolean => personWaitGaps(row.data, now)?.length === 0;

  const memo = new Map<string, boolean>();
  // 見直しの時刻が先の 1 回目の設定のまま、待ちが WAIT_DAYS 日を超えたタスク。このタスク自身は放置に出すが (rewakeAfter 付き)、
  // 親と、これを待つタスクにとっては今までどおり動いている証拠に数える (連鎖して rewakeAfter の無い放置を増やさない)
  const quiet = new Set<string>();
  const kept = (id: string, stack: ReadonlySet<string>): boolean => {
    const known = memo.get(id);
    if (known !== undefined) return known;
    const row = byId.get(id) as OpenRow;
    if (awaited(row)) {
      memo.set(id, true);
      return true;
    }
    memo.set(id, false); // 親子の輪 (取り込んだ記録) で止まらないように、調査している間は放置とみなす
    if (childrenAllClosed(row)) return false;
    const liveChild = (openChildren.get(id) ?? []).some(
      (child) => !stack.has(child) && kept(child, new Set([...stack, id])),
    );
    const stuck = stale(row) || waitedLong(row);
    if (!liveChild && !stale(row) && waitedLong(row) && comesUp(row)) {
      quiet.add(id);
      memo.set(id, true);
      return true;
    }
    let ok = liveChild || (!stuck && held(row));
    if (!ok && !stuck) {
      const blocked = field(row.data, "blocked_by");
      for (const entry of Array.isArray(blocked) ? blocked : []) {
        const on = isDict(entry) ? pyStr(entry.on) : undefined;
        if (
          on !== undefined &&
          byId.has(on) &&
          !stack.has(on) &&
          kept(on, new Set([...stack, id]))
        ) {
          ok = true;
          break;
        }
      }
    }
    memo.set(id, ok);
    return ok;
  };

  const out: NeglectRow[] = [];
  for (const row of open) {
    const id = pyStr(field(row.data, "id"));
    if (kept(id, new Set()) && !quiet.has(id)) continue;
    const { movedAt, sets } = moveOf(row.data);
    const gaps = personWaitGaps(row.data, now) ?? [];
    const revisitAt = field(row.data, "revisit_at");
    const showAt = field(row.data, "show_at");
    const passed = [revisitAt, showAt]
      .filter((time) => truthy(time) && pyStr(time) <= now)
      .map((time) => pyStr(time));
    let reason: string;
    let since: string;
    const mover = moverOf(row.data);
    let next: string;
    let rewakeAfter = "";
    const waitingOn = cut(hints.waiting?.get(id) ?? "", 60);
    if (childrenAllClosed(row)) {
      reason = "分けた作業は全部終わったのに、このタスクが閉じていない";
      next = "窓口が、分けた作業の結果を確かめてこのタスクを閉じる";
      since = closedChildAt.get(id) || movedAt;
    } else if (stale(row)) {
      reason = `${staleDays} 日だれも進めていない`;
      next = moveOrClose(mover);
      since = movedAt;
    } else if (waitedLong(row)) {
      reason = `ほかのタスクを待ったまま ${WAIT_DAYS} 日進んでいない`;
      next = "窓口が、待っている先を進めるか、待つのをやめる";
      since = movedAt;
      if (comesUp(row)) {
        rewakeAfter = [revisitAt, showAt]
          .filter((time) => after(time, now))
          .map((time) => pyStr(time))
          .reduce((a, b) => (byCodePoint(a, b) <= 0 ? a : b)); // 早い方の見直しの時刻で起こし直しに戻す
      }
    } else if (after(revisitAt, now) && gaps.length > 0) {
      reason = `人を待っているが、${gaps.join("・")}が書かれていない`;
      next = "窓口が、足りない所を書くか、待つのをやめる";
      since = movedAt;
    } else if (sets >= 2 && (after(revisitAt, now) || after(showAt, now))) {
      reason = `見直す日を ${sets - 1} 回延ばしただけで、進んでいない`;
      next = moveOrClose(mover);
      since = movedAt;
    } else {
      const passedAt = passed.length > 0 ? passed.reduce(laterOf) : "";
      ({ reason, next } = nobodyMoves(mover, passedAt));
      since = passedAt || movedAt;
    }
    const what = field(row.data, "what");
    out.push({
      id,
      section: row.section,
      what: cut(truthy(what) ? pyStr(what) : "", 120),
      since,
      reason,
      next,
      waitingOn,
      rewakeAfter,
      mover:
        `${truthy(mover.kind) ? pyStr(mover.kind) : "なし"}:${truthy(mover.name) ? pyStr(mover.name) : ""}`.replace(
          /:+$/u,
          "",
        ),
    });
  }
  return out.sort(
    (a, b) => byCodePoint(a.since || "9999", b.since || "9999") || byCodePoint(a.id, b.id),
  );
}

/** state.json の ledger_neglect に書く形 (件数といちばん長いタスク)。 */
export type NeglectSummary = {
  readonly count: number;
  readonly oldest: NeglectRow | null;
  readonly ids: readonly string[];
  readonly at: string;
};

export const neglectSummary = (rows: readonly NeglectRow[], at: string): NeglectSummary => ({
  count: rows.length,
  oldest: rows[0] ?? null,
  ids: rows.slice(0, 300).map((row) => row.id),
  at,
});

// ---- 書き換えの前後の差 ----

/** 中央にある開いたタスク。key はタスクの記録の ID、seq は作った順。 */
export type StoredOpen = {
  readonly key: string;
  readonly seq: number;
  readonly id: string;
  readonly section: string;
  readonly pos: number;
  readonly data: unknown;
};

/** 中央にある閉じたタスク。pos は閉じた順。 */
export type StoredClosed = StoredOpen;

/** 作業の記録を使う側が書こうとしている state.json の作業の記録。 */
export type IncomingLedger = {
  readonly hasLedger: boolean;
  readonly ledger: unknown;
  readonly hasDone: boolean;
  readonly ledgerDone: unknown;
};

/** タスクの出来事 1 件。coord の ledger history に出す。 */
export type RowNote = { readonly kind: string; readonly detail: string };

export type SyncOp =
  /** 開いたままのタスクの書き換え。並びだけが変わったなら notes は空で move は null。 */
  | {
      readonly op: "update";
      readonly key: string;
      readonly section: string;
      readonly pos: number;
      readonly data: unknown;
      readonly move: MoveKind | null;
      readonly notes: readonly RowNote[];
    }
  /** 並びだけが変わった (内容も区分も同じ)。 */
  | { readonly op: "pos"; readonly key: string; readonly pos: number }
  /** state から消えた開いたタスク。消さずに戻す。 */
  | { readonly op: "restore"; readonly key: string; readonly id: string }
  /** 閉じようとしたが、閉じ方か証拠が決まりを満たさない。開いたまま残す。 */
  | {
      readonly op: "refuse";
      readonly key: string | null;
      readonly id: string;
      readonly errors: readonly string[];
    }
  | {
      readonly op: "close";
      readonly key: string;
      readonly entry: unknown;
      readonly section: string;
      readonly pos: number;
      readonly way: CloseWay;
    }
  /** 開いたタスクに無かった閉じたタスクを、閉じたタスクとして足す。 */
  | {
      readonly op: "addClosed";
      readonly entry: unknown;
      readonly section: string;
      readonly pos: number;
      readonly way: CloseWay;
    }
  /** 閉じたタスクの書き換え (答えの直しなど)。 */
  | {
      readonly op: "updateClosed";
      readonly key: string;
      readonly data: unknown;
      readonly changed: readonly string[] | null;
    }
  /** 新しい開いたタスク。前に閉じた id なら開き直し。 */
  | {
      readonly op: "add";
      readonly section: string;
      readonly pos: number;
      readonly data: unknown;
      readonly reopened: boolean;
    };

export type SyncPlan = {
  readonly ops: readonly SyncOp[];
  /** 中央が受け付けなかった書き換えの文 (消えたタスクを戻した・証拠の無い閉じ方を開いたまま残した)。 */
  readonly warns: readonly string[];
};

/** state の開いたタスクを (区分, 区分の中の位置, タスク) で、state の並びのまま。 */
export function openParts(ledger: unknown): readonly [string, number, unknown][] {
  if (!isDict(ledger)) return [];
  const out: [string, number, unknown][] = [];
  for (const [section, rows] of Object.entries(ledger)) {
    if (!Array.isArray(rows)) continue;
    for (const [index, row] of rows.entries()) out.push([section, index, row]);
  }
  return out;
}

export const doneParts = (done: unknown): readonly unknown[] => (Array.isArray(done) ? done : []);

const dump = (value: unknown): string => JSON.stringify(value) ?? "null";

// ---- 親子 ----

/** タスクの親の欄。親のタスクの id を持つ。欄が無いか空なら、親の無いタスク。 */
export const PARENT_KEY = "parent";

/** タスクの親 (親のタスクの id)。親の無いタスクは null。 */
export function parentOf(row: unknown): string | null {
  const parent = field(row, PARENT_KEY);
  return truthy(parent) ? pyStr(parent) : null;
}

/** タスクの親を替えたコピー。null なら親の欄を外す。 */
export function withParent(row: unknown, parent: string | null): unknown {
  if (!isDict(row)) return row;
  if (parent !== null) return { ...row, [PARENT_KEY]: parent };
  const { [PARENT_KEY]: _, ...rest } = row;
  return rest;
}

/** 開いた子があるタスクを閉じようとしたときの文。子の扱い方を案内する。 */
export function openChildrenError(id: string, children: readonly string[]): string {
  return (
    `開いた子がある (${children.join(", ")})。子を先に閉じるか、` +
    `ledger set <子> --parent <別のタスク|none> で付け替えてから閉じる。` +
    `取り下げるなら ledger drop ${id} --with-children --source "<本人の発言の出典>" で子もまとめて取り下げる`
  );
}

/**
 * 親 parent をタスク id に付けられるか。付けられなければ理由。
 * parents は、書き換えた後の開いたタスクの id ごとの親。
 */
function parentError(
  id: string,
  parent: string,
  parents: ReadonlyMap<string, string | null>,
): string | null {
  if (parent === id) return "自分を親にはできない";
  if (!parents.has(parent)) return `親 ${parent} が開いたタスクに無い`;
  const seen = new Set<string>();
  for (let at: string | null = parent; at !== null; at = parents.get(at) ?? null) {
    if (at === id) return `${parent} は ${id} の子孫なので、輪になる`;
    if (seen.has(at)) break;
    seen.add(at);
  }
  return null;
}

/**
 * 書き換えた後の作業の記録の親子を確認する。
 * - 閉じようとしたタスクに、書き換えた後も開いている子があれば、閉じない (refused に理由を足す。子が閉じられずに残ると、また子を見る)
 * - 親を替えたタスク・新しいタスクの親が、開いたタスクに無いか輪になるなら、前の親に戻す (前の親も付けられなければ親を外す)
 * 戻したタスクの内容は fixed に、タスクの組 (区分, 位置, タスク) ごとに返す。
 */
function settleTree(
  open: readonly StoredOpen[],
  pairs: ReadonlyMap<string, readonly [string, number, unknown]>,
  adds: readonly (readonly [string, number, unknown])[],
  closing: ReadonlyMap<string, unknown>,
  refused: Map<string, readonly string[]>,
): { warns: string[]; fixed: Map<readonly [string, number, unknown], unknown> } {
  const warns: string[] = [];
  const fixed = new Map<readonly [string, number, unknown], unknown>();
  const stays = (row: StoredOpen) => !closing.has(row.key) || refused.has(row.key);
  // 書き換えた後の開いたタスクの id と親 (同じ id が 2 つあれば先の方)
  const afterParents = (): Map<string, string | null> => {
    const parents = new Map<string, string | null>();
    const put = (id: string, data: unknown) => {
      if (!parents.has(id)) parents.set(id, parentOf(data));
    };
    for (const row of open) {
      const pair = pairs.get(row.key);
      if (pair !== undefined) put(rowIdOf(pair[2]), fixed.get(pair) ?? pair[2]);
      else if (stays(row)) put(row.id, row.data);
    }
    for (const item of adds) put(rowIdOf(item[2]), fixed.get(item) ?? item[2]);
    return parents;
  };

  // 開いた子が残るタスクは閉じない。閉じなかった子の親も閉じないので、変わらなくなるまで繰り返す
  for (let changed = true; changed; ) {
    changed = false;
    const parents = afterParents();
    for (const row of open) {
      if (!closing.has(row.key) || refused.has(row.key)) continue;
      const children = [...parents].filter(([, parent]) => parent === row.id).map(([id]) => id);
      if (children.length === 0) continue;
      refused.set(row.key, [openChildrenError(row.id, children)]);
      changed = true;
    }
  }

  // 親を替えたタスク・新しいタスクの親を確認する
  const parents = afterParents();
  const storedParent = new Map(open.map((row) => [row.key, parentOf(row.data)]));
  const check = (item: readonly [string, number, unknown], before: string | null) => {
    const id = rowIdOf(item[2]);
    const want = parentOf(item[2]);
    if (want === null || want === before) return;
    const error = parentError(id, want, parents);
    if (error === null) return;
    const back = before !== null && parentError(id, before, parents) === null ? before : null;
    fixed.set(item, withParent(item[2], back));
    parents.set(id, back);
    warns.push(
      `タスク ${id} の親を ${want} にしなかった (${error})。` +
        (back === null ? "親の無いタスクのまま" : `親は ${back} のまま`),
    );
  };
  for (const row of open) {
    const pair = pairs.get(row.key);
    if (pair !== undefined) check(pair, storedParent.get(row.key) ?? null);
  }
  for (const item of adds) check(item, null);
  return { warns, fixed };
}

/**
 * 書き換えた後の state の作業の記録と、中央にあるタスクを突き合わせ、中央に移す操作を決める。記録はしない。
 */
export function planSync(
  storeOpen: readonly StoredOpen[],
  storeClosed: readonly StoredClosed[],
  incoming: IncomingLedger,
  ownerItems: ReadonlySet<string>,
  requestedRows: ReadonlySet<string> = ALL_REQUESTED,
  openSteps: ReadonlyMap<string, readonly string[]> = new Map(),
): SyncPlan {
  const ops: SyncOp[] = [];
  const warns: string[] = [];
  const open = [...storeOpen].sort((a, b) => a.seq - b.seq);
  const closed = [...storeClosed].sort((a, b) => a.pos - b.pos || a.seq - b.seq);
  const closedIds = new Set(closed.map((row) => row.id));

  // 開いたタスクの突き合わせ: 同じ区分の同じ id → 違う区分の同じ id の順に組む
  const pairs = new Map<string, readonly [string, number, unknown]>();
  let unmatched = openParts(incoming.ledger);
  for (const strict of [true, false]) {
    const free = new Map<string, StoredOpen[]>();
    for (const row of open) {
      if (pairs.has(row.key)) continue;
      const key = strict ? dump([row.id, row.section]) : row.id;
      const bucket = free.get(key);
      if (bucket === undefined) free.set(key, [row]);
      else bucket.push(row);
    }
    const rest: [string, number, unknown][] = [];
    for (const item of unmatched) {
      const [section, , data] = item;
      const bucket = free.get(strict ? dump([rowIdOf(data), section]) : rowIdOf(data));
      const hit = bucket?.shift();
      if (hit !== undefined) pairs.set(hit.key, item);
      else rest.push(item);
    }
    unmatched = rest;
  }

  // 閉じたタスクの突き合わせ: (id, closed_at) の組で古い順に組む。組めない新しい閉じたタスクは、今回閉じたタスク
  const doneFree = new Map<string, StoredClosed[]>();
  for (const row of closed) {
    const key = dump([row.id, field(row.data, "closed_at") ?? null]);
    const bucket = doneFree.get(key);
    if (bucket === undefined) doneFree.set(key, [row]);
    else bucket.push(row);
  }
  const donePairs: [StoredClosed, unknown][] = [];
  const newClosed: unknown[] = [];
  for (const entry of doneParts(incoming.ledgerDone)) {
    const hit = doneFree.get(dump([rowIdOf(entry), field(entry, "closed_at") ?? null]))?.shift();
    if (hit !== undefined) donePairs.push([hit, entry]);
    else newClosed.push(entry);
  }
  let nextPos = Math.max(-1, ...closed.map((row) => row.pos)) + 1;

  // state から消えた開いたタスクと、閉じたタスクとして現れたタスクを組む (開いたタスクの作った順に、同じ id の古い方から)
  const closing = new Map<string, unknown>();
  for (const row of open) {
    if (pairs.has(row.key)) continue;
    const index = newClosed.findIndex((entry) => rowIdOf(entry) === row.id);
    if (index >= 0) closing.set(row.key, newClosed.splice(index, 1)[0]);
  }
  // 本人の要求に結ばれたタスクか (タスクか、その先祖のタスクが要求のタスク)。結ばれたタスクの取り下げだけ、本人の出典が要る
  const parentById = new Map(open.map((row) => [row.id, parentOf(row.data)]));
  const requested = (id: string): boolean => {
    if (requestedRows === ALL_REQUESTED) return true;
    const seen = new Set<string>();
    for (
      let at: string | null = id;
      at !== null && !seen.has(at);
      at = parentById.get(at) ?? null
    ) {
      if (requestedRows.has(at)) return true;
      seen.add(at);
    }
    return false;
  };
  const refused = new Map<string, readonly string[]>();
  for (const [key, entry] of closing) {
    const errors = closeErrors(
      field(entry, "closed_how"),
      field(entry, "evidence"),
      ownerItems,
      requested(rowIdOf(entry)),
    );
    const steps = openSteps.get(rowIdOf(entry)) ?? [];
    const all = steps.length > 0 ? [...errors, openStepsError(rowIdOf(entry), steps)] : errors;
    if (all.length > 0) refused.set(key, all);
  }
  // 親子: 開いた子が残るタスクは閉じない。付けられない親 (開いたタスクに無い・輪になる) は前の親に戻す
  const tree = settleTree(open, pairs, unmatched, closing, refused);
  warns.push(...tree.warns);
  const fixed = (item: readonly [string, number, unknown]): [string, number, unknown] => {
    const data = tree.fixed.get(item);
    return data === undefined ? [...item] : [item[0], item[1], data];
  };
  for (const [key, item] of pairs) pairs.set(key, fixed(item));
  unmatched = unmatched.map(fixed);

  // 開いたままのタスクの書き換え
  for (const row of open) {
    const pair = pairs.get(row.key);
    if (pair === undefined) continue;
    const [section, pos, data] = pair;
    const sameText = dump(data) === dump(row.data);
    if (sameText && section === row.section && pos === row.pos) continue;
    if (sameValue(row.data, data) && section === row.section) {
      // 並びだけが変わった
      ops.push(
        sameText
          ? { op: "pos", key: row.key, pos }
          : { op: "update", key: row.key, section, pos, data, move: null, notes: [] },
      );
      continue;
    }
    const move = moveKind(row.data, data, row.section, section);
    const notes: RowNote[] = [];
    if (section !== row.section)
      notes.push({ kind: "moved", detail: `${row.section} → ${section}` });
    const om = moverOf(row.data);
    const nm = moverOf(data);
    if (!sameField(om.kind, nm.kind) || !sameField(om.name, nm.name)) {
      const label = (mover: Dict) =>
        `${pyStr(mover.kind)}:${truthy(mover.name) ? pyStr(mover.name) : ""}`;
      notes.push({ kind: "handed", detail: `${label(om)} → ${label(nm)}` });
    }
    const keys = changedKeys(row.data, data).filter((key) => key !== "mover");
    if (keys.length > 0) notes.push({ kind: "changed", detail: keys.join(" ") });
    ops.push({ op: "update", key: row.key, section, pos, data, move, notes });
  }

  // state から消えた開いたタスク: 閉じたタスクとして現れたら閉じる (閉じ方と証拠が要る)。現れなければ戻す
  for (const row of open) {
    if (pairs.has(row.key)) continue;
    const entry = closing.get(row.key);
    if (entry === undefined) {
      warns.push(
        `タスク ${row.id} が state から消えていたので戻した (タスクは消さない。閉じるなら ledger done)`,
      );
      ops.push({ op: "restore", key: row.key, id: row.id });
      continue;
    }
    const errors = refused.get(row.key) ?? [];
    if (errors.length > 0) {
      warns.push(`タスク ${row.id} は閉じなかった (開いたまま): ${errors.join(" / ")}`);
      ops.push({ op: "refuse", key: row.key, id: row.id, errors });
      continue;
    }
    const section = field(entry, "section");
    ops.push({
      op: "close",
      key: row.key,
      entry,
      section: truthy(section) ? pyStr(section) : row.section,
      pos: nextPos,
      way: field(entry, "closed_how") as CloseWay,
    });
    nextPos += 1;
  }

  // 開いたタスクに無かった閉じたタスク (閉じたタスクだけを書き足した): 閉じ方と証拠があれば閉じたタスクとして足す
  for (const entry of newClosed) {
    const errors = closeErrors(
      field(entry, "closed_how"),
      field(entry, "evidence"),
      ownerItems,
      requested(rowIdOf(entry)),
    );
    if (errors.length > 0) {
      warns.push(`閉じたタスク ${rowIdOf(entry)} を足さなかった: ${errors.join(" / ")}`);
      ops.push({ op: "refuse", key: null, id: rowIdOf(entry), errors });
      continue;
    }
    const section = field(entry, "section");
    ops.push({
      op: "addClosed",
      entry,
      section: truthy(section) ? pyStr(section) : "",
      pos: nextPos,
      way: field(entry, "closed_how") as CloseWay,
    });
    nextPos += 1;
  }

  // 閉じたタスクの書き換え (答えの直しなど)。消えた閉じたタスクは中央に残る (次のコピーで戻る)
  for (const [row, entry] of donePairs) {
    if (dump(entry) === dump(row.data)) continue;
    ops.push({
      op: "updateClosed",
      key: row.key,
      data: entry,
      changed: sameValue(row.data, entry) ? null : changedKeys(row.data, entry),
    });
  }

  // 新しい開いたタスク (前に閉じた id なら開き直し)
  for (const [section, pos, data] of unmatched) {
    ops.push({ op: "add", section, pos, data, reopened: closedIds.has(rowIdOf(data)) });
  }
  return { ops, warns };
}

// ---- 作業の記録ごとの記録 ----

/**
 * 作業の記録 1 つ (作業の記録を使う側のフォルダ 1 つ) ごとに、タスクのほかに持つもの。
 * - importedAt: state.json から取り込んだ時刻 (作業の記録を使う側の時計)。取り込む前は null
 * - sections: 区分の並び (state.json の ledger の欄の順)
 * - hasLedger・hasDone: state.json に ledger・ledger_done の欄があったか (空でも欄を書き戻す)
 * - pos: タスク (タスクの記録の ID) ごとの並び。開いたタスクは区分の中の位置、閉じたタスクは閉じた順
 * - version: 書き換えのたびに 1 つ増える。書く前に見た版と違えば、書き換えを確認し直す
 * - told: 放置を窓口に通知したタスクの id と、通知した時刻。放置でなくなったら外す
 * - lastNeglect: 作業の記録を使う側の監視が最後に数えさせた放置 (ws ledger neglect で見る)
 */
export type LedgerBook = {
  readonly book: string;
  readonly importedAt: string | null;
  readonly sections: readonly string[];
  readonly hasLedger: boolean;
  readonly hasDone: boolean;
  readonly pos: Readonly<Record<string, number>>;
  readonly version: number;
  readonly told: Readonly<Record<string, string>>;
  readonly lastNeglect?: { readonly at: string; readonly rows: readonly NeglectRow[] } | null;
};

export const emptyBook = (book: string): LedgerBook => ({
  book,
  importedAt: null,
  sections: [],
  hasLedger: false,
  hasDone: false,
  pos: {},
  version: 0,
  told: {},
});
