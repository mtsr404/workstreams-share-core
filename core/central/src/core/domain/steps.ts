// 分けた作業 (step): タスクを、担当がさらに細かく分けた作業。下位のエージェントに渡す作業ごとに 1 件、さらに分ければその下に 1 件。
// 深さの限りは無い。根 (root) はいちばん上のタスク。
// タスクより桁違いに多く増えるので、タスクとは別の表に持ち、窓口の state.json には入れない (作業の記録の書き換えのたびに全部を送らない)。
// 決まり: 閉じるには証拠 (取り下げは理由) が要る。開いた子がある作業は閉じない。開いた作業が残るタスクも閉じない (作業の記録の側で断る)。

export type StepState = "open" | "done" | "dropped";

export type Step = {
  /** <親の id>.<番号> (根のタスクの id から始まる)。 */
  readonly id: string;
  /** 親: タスクの id か、分けた作業の id。 */
  readonly parent: string;
  /** 根のタスクの id。 */
  readonly root: string;
  readonly state: StepState;
  /** 分けた担当の名前。 */
  readonly by: string;
  /** 何をするか (200 字まで)。 */
  readonly what: string;
  readonly addedAt: string;
  readonly closedAt: string | null;
  readonly closedBy: string | null;
  /** done は何で確認したか、dropped はやめた理由。 */
  readonly evidence: string | null;
};

export const WHAT_MAX = 200;
export const EVIDENCE_MAX = 400;
/** 証拠・理由の短すぎる文 (「済み」「OK」) は閉じた理由にならない。 */
export const EVIDENCE_MIN = 4;

const squeeze = (text: string, max: number): string =>
  text.split(/\s+/).join(" ").trim().slice(0, max);

/** 足す作業の内容の誤り。無ければ null。 */
export function addError(what: string, by: string): string | null {
  if (squeeze(by, 80) === "") return "分けた担当の名前 (by) が要る";
  if (squeeze(what, WHAT_MAX) === "") return "何をするか (what) が要る";
  return null;
}

/**
 * 作業を閉じられるか。閉じられなければ理由の文。
 * openChildren: この作業の開いた子の id。
 */
export function closeError(
  step: Step | undefined,
  state: "done" | "dropped",
  evidence: string,
  openChildren: readonly string[],
): string | null {
  if (step === undefined) return "その作業が無い";
  if (step.state !== "open") return `${step.id} はもう閉じている (${step.state})`;
  const text = squeeze(evidence, EVIDENCE_MAX);
  if ([...text].length < EVIDENCE_MIN) {
    return state === "done"
      ? `${step.id} を閉じるには、何で確かめたか (PR・コミット・テストの出力・画面・ログ) が要る`
      : `${step.id} をやめるには理由が要る`;
  }
  if (openChildren.length > 0) {
    return `${step.id} には開いた子がある (${openChildren.join(", ")})。子を先に閉じるか、やめる`;
  }
  return null;
}

/** タスクを閉じるときの断りの文 (開いた分けた作業が残る)。 */
export function openStepsError(rowId: string, steps: readonly string[]): string {
  const shown =
    steps.slice(0, 8).join(", ") + (steps.length > 8 ? ` ほか ${steps.length - 8} 件` : "");
  return (
    `担当が分けた作業が開いている (${shown})。担当が coord-report step done <id> --evidence … で閉じるか、` +
    `step drop <id> --why … でやめてから閉じる (${rowId} の分けた作業が全部閉じるまで、タスクは閉じない)`
  );
}

/** 次の作業の id。親の id に、親の下で使っていない番号を付ける。 */
export function nextId(parent: string, taken: (id: string) => boolean): string {
  for (let n = 1; ; n += 1) {
    const id = `${parent}.${n}`;
    if (!taken(id)) return id;
  }
}

export function newStep(
  id: string,
  parent: string,
  root: string,
  by: string,
  what: string,
  at: string,
): Step {
  return {
    id,
    parent,
    root,
    state: "open",
    by: squeeze(by, 80),
    what: squeeze(what, WHAT_MAX),
    addedAt: at,
    closedAt: null,
    closedBy: null,
    evidence: null,
  };
}

export function closedStep(
  step: Step,
  state: "done" | "dropped",
  evidence: string,
  by: string,
  at: string,
): Step {
  return {
    ...step,
    state,
    evidence: squeeze(evidence, EVIDENCE_MAX),
    closedAt: at,
    closedBy: squeeze(by, 80),
  };
}
