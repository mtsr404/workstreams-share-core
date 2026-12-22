// 本人の要求 (窓口の requests.json) を中央で持つための決まり。どれも記録を読み書きしない、値だけの関数。
// 出典 (本人の言葉) → 要求 → タスク → 結果 の 4 段階のうち、要求と結果と、要求からタスク・出典への結び付きを持つ。
// 出典の原文は窓口の発言の記録 (owner-words.jsonl) のまま置き、ここは番号 (w-…) だけを持つ。
// 窓口のスクリプト (Python) は requests.json を今の形のまま書き続け、書く前に中央に渡す。中央は要求を消させない
// (前の版のスクリプトに戻しても、要求と結果が残る)。

import { isDict } from "./ledger.ts";

/** タスクの種類。本人の一覧のチケット・担当・タスク・PR。出典 (本人の言葉) も同じ表に word として結ぶ。 */
export const LINK_KINDS = ["word", "item", "child", "ledger", "pr"] as const;
export type LinkKind = (typeof LINK_KINDS)[number];

/** 要求 1 件 (requests.json の rows の 1 つ。形はそのまま持つ)。 */
export type RequestRow = { readonly id: string; readonly data: Readonly<Record<string, unknown>> };

/** 窓口の requests.json の、要求 1 件のほかの欄。 */
export type RequestMeta = {
  readonly since: string;
  /** 応える物が無い本人の言葉 (w-… → 理由)。 */
  readonly none: Readonly<Record<string, string>>;
  /** 本人の言葉が元でないタスク (ledger:… など → 理由)。 */
  readonly noRequest: Readonly<Record<string, string>>;
};

export type RequestDoc = { readonly meta: RequestMeta; readonly rows: readonly RequestRow[] };

/** 要求とタスク・出典の結び付き 1 つ。 */
export type RequestLink = {
  readonly requestId: string;
  readonly kind: LinkKind;
  readonly ref: string;
};

/** 要求の結果 (要求ごとに 1 件)。内容は窓口のスクリプトが記録から埋めた形のまま持つ。 */
export type RequestResult = {
  readonly requestId: string;
  readonly kind: string;
  readonly data: Readonly<Record<string, unknown>>;
};

/** 要求の出来事: 足した・状態が変わった・戻した・結果を埋めた。 */
export type RequestNote =
  | { readonly type: "request_added"; readonly id: string; readonly state: string }
  | {
      readonly type: "request_state";
      readonly id: string;
      readonly from: string;
      readonly to: string;
    }
  | { readonly type: "request_restored"; readonly id: string }
  | { readonly type: "result_filled"; readonly id: string; readonly kind: string }
  | {
      readonly type: "link_removed";
      readonly id: string;
      readonly ref: string;
      readonly why: string;
      readonly by: string;
    }
  | { readonly type: "link_relinked"; readonly id: string; readonly ref: string };

/**
 * 外したつながり 1 件 (要求の行の unlinked の 1 つ)。消さずに残す取り消しの記録で、合わせるときは両方の版の和を取る。
 * ref は言葉なら w-…、タスクなら ledger:… などタスクの書き方のまま。relinked があれば付け直した (外したのを取り消した)。
 */
export type Unlinked = {
  readonly ref: string;
  readonly at: string;
  readonly data: Readonly<Record<string, unknown>>;
  readonly relinked: boolean;
};

/** 要求の行の unlinked を読む。ref か at の無いものは捨てる。 */
export function unlinkedOf(data: Readonly<Record<string, unknown>>): Unlinked[] {
  const raw = Array.isArray(data.unlinked) ? data.unlinked : [];
  return raw.flatMap((entry): Unlinked[] =>
    isDict(entry) && text(entry.ref) !== "" && text(entry.at) !== ""
      ? [
          {
            ref: text(entry.ref),
            at: text(entry.at),
            data: entry,
            relinked: isDict(entry.relinked),
          },
        ]
      : [],
  );
}

/** 両方の版の外したつながりを合わせる。同じ (ref, at) は、付け直した方を残す (付け直しは後から足す記録なので)。 */
export function mergeUnlinked(first: readonly Unlinked[], second: readonly Unlinked[]): Unlinked[] {
  const out = new Map<string, Unlinked>();
  for (const entry of [...first, ...second]) {
    const key = `${entry.ref}\u0000${entry.at}`;
    const seen = out.get(key);
    if (seen === undefined || (!seen.relinked && entry.relinked)) out.set(key, entry);
  }
  return [...out.values()];
}

/** 今も外れている ref (付け直していない外した記録がある ref)。 */
export function removedRefs(entries: readonly Unlinked[]): Set<string> {
  return new Set(entries.filter((entry) => !entry.relinked).map((entry) => entry.ref));
}

/**
 * 待つもの 1 件 (要求の行の waits の 1 つ。タスクも同じ形を持つ)。内容は窓口のスクリプトが書いた形のまま。
 * 合わせるときは id ごとに updated_at の新しい方 (同じなら second) を使い、片方にしか無い待つものも消さない。
 */
export function mergeWaits(first: unknown, second: unknown): Record<string, unknown>[] {
  const out = new Map<string, Record<string, unknown>>();
  // 同じ時刻なら後の版 (second。窓口が書こうとしている方) を使う
  for (const [list, winsTie] of [
    [first, false],
    [second, true],
  ] as const) {
    for (const entry of Array.isArray(list) ? list : []) {
      if (!isDict(entry) || text(entry.id) === "") continue;
      const seen = out.get(text(entry.id));
      const newer = text(entry.updated_at) > text(seen?.updated_at);
      const tie = text(entry.updated_at) === text(seen?.updated_at);
      if (seen === undefined || newer || (winsTie && tie)) out.set(text(entry.id), entry);
    }
  }
  return [...out.values()];
}

/** 閉じた要求の状態: 済み・止めた (取り下げ)・本人の保留。 */
export const CLOSED: readonly string[] = ["done", "stopped", "hold"];

const text = (value: unknown): string => (typeof value === "string" ? value : "");

const texts = (value: unknown): string[] =>
  Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];

const textMap = (value: unknown): Record<string, string> =>
  isDict(value)
    ? Object.fromEntries(
        Object.entries(value).filter(
          (pair): pair is [string, string] => typeof pair[1] === "string",
        ),
      )
    : {};

/** requests.json の形 ({since, rows, none, no_request}) を読む。形の違う要求 (id の無い要求) は捨てる。 */
export function docOf(raw: unknown): RequestDoc {
  const body = isDict(raw) ? raw : {};
  const rows = (Array.isArray(body.rows) ? body.rows : []).flatMap((row): RequestRow[] =>
    isDict(row) && text(row.id) !== "" ? [{ id: text(row.id), data: row }] : [],
  );
  return {
    meta: {
      since: text(body.since),
      none: textMap(body.none),
      noRequest: textMap(body.no_request),
    },
    rows,
  };
}

/** 窓口の requests.json の形に戻す。 */
export function jsonOf(doc: RequestDoc): Record<string, unknown> {
  return {
    since: doc.meta.since,
    rows: doc.rows.map((row) => row.data),
    none: doc.meta.none,
    no_request: doc.meta.noRequest,
  };
}

/** タスクの書き方 (ledger:<タスク> / item:<チケット> / child:<担当> / pr:#<番号> / pr:<別名>#<番号>) を、種類と番号に。 */
export function taskLink(task: string): { kind: LinkKind; ref: string } | null {
  const match = /^(ledger|item|child|pr):(\S+)$/u.exec(task);
  if (match === null) return null;
  return { kind: match[1] as LinkKind, ref: match[2] ?? "" };
}

/** 要求 1 件の結び付き (出典の言葉と、タスク)。 */
export function linksOf(row: RequestRow): RequestLink[] {
  const out: RequestLink[] = [];
  for (const word of texts(row.data.words))
    out.push({ requestId: row.id, kind: "word", ref: word });
  for (const task of texts(row.data.tasks)) {
    const link = taskLink(task);
    if (link !== null) out.push({ requestId: row.id, ...link });
  }
  const seen = new Set<string>();
  return out.filter((link) => {
    const key = `${link.kind}\u0000${link.ref}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

/** 要求 1 件の結果。窓口のスクリプトが埋めていなければ null。 */
export function resultOf(row: RequestRow): RequestResult | null {
  const result = row.data.result;
  if (!isDict(result)) return null;
  return { requestId: row.id, kind: text(result.kind), data: result };
}

/** 外したつながりを、言葉とタスクの並びから除く (どちらの版から来ても付け直さない)。 */
function withoutRemoved(
  data: Record<string, unknown>,
  unlinked: readonly Unlinked[],
  id: string,
): { id: string; data: Record<string, unknown> } {
  const removed = removedRefs(unlinked);
  if (removed.size > 0) {
    data.words = texts(data.words).filter((word) => !removed.has(word));
    data.tasks = texts(data.tasks).filter((task) => !removed.has(task));
  }
  return { id, data };
}

const union = (first: readonly string[], second: readonly string[]): string[] => [
  ...first,
  ...second.filter((item) => !first.includes(item)),
];

/**
 * 中央にある要求 (stored) と、窓口が書こうとしている要求 (incoming) を合わせる。
 * - 要求は消さない。incoming に無い要求は、中央から戻す (前の版に戻しても、古い記録から書き直しても残る)
 * - 両方にある要求は incoming の内容を使う。ただし言葉とタスクの結び付きは両方を合わせる
 * - 外したつながり (unlinked) は両方の版の和を取り、付け直していないものは言葉とタスクから除く
 *   (古い版を書き戻されても付け直さない。外すのは request unlink だけで、理由と誰が外したかを残す)
 * - 待つもの (waits) は id ごとに updated_at の新しい方を使い、片方にしか無いものも残す
 * - incoming の要求に結果が無く、中央にあれば、中央の結果を残す
 * - 応える物が無い言葉と、要求が元でないタスクの理由も、消さずに合わせる
 */
export function mergeRequests(
  stored: RequestDoc | null,
  incoming: RequestDoc,
): { doc: RequestDoc; restored: string[]; notes: RequestNote[] } {
  const notes: RequestNote[] = [];
  const before = new Map((stored?.rows ?? []).map((row) => [row.id, row]));
  const rows: RequestRow[] = [];
  const seen = new Set<string>();
  for (const row of incoming.rows) {
    if (seen.has(row.id)) continue;
    seen.add(row.id);
    const old = before.get(row.id);
    if (old === undefined) {
      notes.push({ type: "request_added", id: row.id, state: text(row.data.state) });
      rows.push(withoutRemoved({ ...row.data }, unlinkedOf(row.data), row.id));
      continue;
    }
    const data: Record<string, unknown> = { ...row.data };
    data.words = union(texts(row.data.words), texts(old.data.words));
    data.tasks = union(texts(row.data.tasks), texts(old.data.tasks));
    const oldUnlinked = unlinkedOf(old.data);
    const unlinked = mergeUnlinked(oldUnlinked, unlinkedOf(row.data));
    const oldRemoved = removedRefs(oldUnlinked);
    for (const entry of unlinked) {
      const was = oldUnlinked.find((item) => item.ref === entry.ref && item.at === entry.at);
      if (!entry.relinked && was === undefined) {
        notes.push({
          type: "link_removed",
          id: row.id,
          ref: entry.ref,
          why: text(entry.data.why),
          by: text(entry.data.by),
        });
      }
      if (entry.relinked && oldRemoved.has(entry.ref) && was !== undefined && !was.relinked) {
        notes.push({ type: "link_relinked", id: row.id, ref: entry.ref });
      }
    }
    if (Array.isArray(row.data.waits) || Array.isArray(old.data.waits)) {
      data.waits = mergeWaits(old.data.waits, row.data.waits);
    }
    if (unlinked.length > 0) data.unlinked = unlinked.map((entry) => entry.data);
    const merged = withoutRemoved(data, unlinked, row.id);
    // 閉じた要求の結果を、書き戻しで落とさない (開き直した要求は、結果を外したまま)
    if (
      !isDict(merged.data.result) &&
      isDict(old.data.result) &&
      CLOSED.includes(text(data.state))
    ) {
      merged.data.result = old.data.result;
    }
    const from = text(old.data.state);
    const to = text(data.state);
    if (from !== to) notes.push({ type: "request_state", id: row.id, from, to });
    rows.push(merged);
  }
  const restored: string[] = [];
  for (const row of stored?.rows ?? []) {
    if (seen.has(row.id)) continue;
    restored.push(row.id);
    notes.push({ type: "request_restored", id: row.id });
    rows.push(row);
  }
  for (const row of rows) {
    const result = resultOf(row);
    const old = before.get(row.id);
    const oldResult = old === undefined ? null : resultOf(old);
    if (result !== null && (oldResult === null || oldResult.kind !== result.kind)) {
      notes.push({ type: "result_filled", id: row.id, kind: result.kind });
    }
  }
  // 要求に結んだ言葉は「応える物が無い」から外す (窓口のスクリプトが外した理由を、合わせ直して戻さない)
  const linked = new Set(rows.flatMap((row) => texts(row.data.words)));
  const none = Object.fromEntries(
    Object.entries({ ...stored?.meta.none, ...incoming.meta.none }).filter(
      ([word]) => !linked.has(word),
    ),
  );
  const meta: RequestMeta = {
    since: incoming.meta.since || stored?.meta.since || "",
    none,
    noRequest: { ...stored?.meta.noRequest, ...incoming.meta.noRequest },
  };
  return { doc: { meta, rows }, restored, notes };
}
