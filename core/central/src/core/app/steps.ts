import { isDict } from "../domain/ledger.ts";
import { rowOf } from "../domain/row.ts";
import { addError, closedStep, closeError, newStep, nextId, type Step } from "../domain/steps.ts";
import type { StepFilter, Store } from "../store/store.ts";

export type StepsDeps = {
  readonly store: Store;
  /** 中央の時計。 */
  readonly now: () => string;
};

export type StepAdd = {
  readonly book: string;
  /** 親: 開いたタスクの id か、開いた作業の id。 */
  readonly parent: string;
  /** 分けた担当。 */
  readonly by: string;
  readonly what: string;
  /** 窓口の時計の時刻 (タスクと同じ YYYY-MM-DD HH:MM…)。無ければ中央の時計。 */
  readonly at?: string;
};

export type StepClose = {
  readonly book: string;
  readonly id: string;
  readonly state: "done" | "dropped";
  /** done は何で確認したか、dropped はやめた理由。 */
  readonly evidence: string;
  /** 閉じた者 (担当の名前か窓口)。 */
  readonly by: string;
  readonly at?: string;
};

const CLIENT_AT = /^\d{4}-\d\d-\d\d[ T]\d\d:\d\d/;

export type StepOutcome =
  | { readonly ok: true; readonly step: Step }
  | { readonly ok: false; readonly error: string };

/** 開いたタスク (id → 動かす人の種類と名前)。 */
type OpenRow = { readonly mover: { readonly kind: string; readonly name: string } };

/**
 * 担当がタスクを分けた作業。深さの限りは無い。
 * 担当は、自分が動かすタスクと、その下の作業の下にだけ足せる。閉じるには証拠 (やめるには理由) が要り、開いた子がある作業は閉じない。
 */
export class Steps {
  readonly #deps: StepsDeps;

  constructor(deps: StepsDeps) {
    this.#deps = deps;
  }

  add(input: StepAdd): StepOutcome {
    const { store } = this.#deps;
    return store.transaction(() => {
      const bad = addError(input.what, input.by);
      if (bad !== null) return { ok: false, error: bad };
      const rows = this.#openRows(input.book);
      const parentStep = store.steps(input.book, { ids: [input.parent] })[0];
      let root: string;
      if (parentStep !== undefined) {
        if (parentStep.state !== "open") {
          return { ok: false, error: `親の作業 ${parentStep.id} はもう閉じている` };
        }
        root = parentStep.root;
      } else {
        const row = rows.get(input.parent);
        if (row === undefined) {
          return {
            ok: false,
            error: `親 ${input.parent} が、開いたタスクにも開いた作業にも無い`,
          };
        }
        root = input.parent;
      }
      const owner = rows.get(root)?.mover;
      if (
        owner !== undefined &&
        owner.kind === "child" &&
        owner.name !== "" &&
        owner.name !== input.by
      ) {
        return {
          ok: false,
          error: `タスク ${root} を動かすのは ${owner.name}。${input.by} はこのタスクの下に作業を足せない`,
        };
      }
      const id = nextId(
        input.parent,
        (one) => rows.has(one) || store.steps(input.book, { ids: [one] }).length > 0,
      );
      const step = newStep(id, input.parent, root, input.by, input.what, this.#at(input.at));
      store.saveStep(input.book, step);
      return { ok: true, step };
    });
  }

  close(input: StepClose): StepOutcome {
    const { store } = this.#deps;
    return store.transaction(() => {
      const step = store.steps(input.book, { ids: [input.id] })[0];
      const children = store
        .steps(input.book, { parents: [input.id], openOnly: true })
        .map((one) => one.id);
      const error = closeError(step, input.state, input.evidence, children);
      if (error !== null || step === undefined)
        return { ok: false, error: error ?? "その作業が無い" };
      const closed = closedStep(step, input.state, input.evidence, input.by, this.#at(input.at));
      store.saveStep(input.book, closed);
      return { ok: true, step: closed };
    });
  }

  list(book: string, filter: StepFilter = {}): readonly Step[] {
    return this.#deps.store.steps(book, filter);
  }

  /** 根のタスクごとの、開いた作業と全部の数。 */
  counts(book: string, roots?: readonly string[]): Record<string, { open: number; all: number }> {
    return Object.fromEntries(this.#deps.store.stepCounts(book, roots));
  }

  /** 開いた作業が残るタスク (タスクの id → 開いた作業の id)。作業の記録がそのタスクを閉じるのを断る。 */
  openByRoot(book: string): ReadonlyMap<string, readonly string[]> {
    const out = new Map<string, string[]>();
    for (const step of this.#deps.store.steps(book, { openOnly: true })) {
      const list = out.get(step.root);
      if (list === undefined) out.set(step.root, [step.id]);
      else list.push(step.id);
    }
    return out;
  }

  #at(at: string | undefined): string {
    return at !== undefined && CLIENT_AT.test(at) ? at.slice(0, 19) : this.#deps.now();
  }

  #openRows(book: string): ReadonlyMap<string, OpenRow> {
    const out = new Map<string, OpenRow>();
    for (const task of this.#deps.store.allTasks()) {
      const row = rowOf(task);
      if (row === null || row.book !== book || task.status !== "ready") continue;
      const data = isDict(row.data) ? row.data : {};
      const mover = isDict(data.mover) ? data.mover : {};
      out.set(row.id, {
        mover: {
          kind: typeof mover.kind === "string" ? mover.kind : "",
          name: typeof mover.name === "string" ? mover.name : "",
        },
      });
    }
    return out;
  }
}
