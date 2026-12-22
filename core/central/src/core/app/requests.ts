import type { Actor } from "../domain/actor.ts";
import {
  docOf,
  jsonOf,
  type LinkKind,
  linksOf,
  mergeRequests,
  type RequestNote,
  type RequestResult,
  resultOf,
} from "../domain/requests.ts";
import type { Store } from "../store/store.ts";

export type RequestsDeps = {
  readonly store: Store;
  /** 中央の時計 (出来事の時刻)。 */
  readonly now: () => string;
};

/** 窓口が requests.json を書く前に渡すもの。 */
export type RequestsInput = {
  /** どの作業の記録か (窓口のフォルダの場所。作業の記録と同じ)。 */
  readonly book: string;
  /** 窓口の書き手 (coord.py request new など)。 */
  readonly actor: string;
  /** 書こうとしている requests.json ({since, rows, none, no_request})。 */
  readonly incoming: unknown;
};

export type RequestsOutcome = {
  /** 中央と合わせた requests.json。窓口はこれを書く。 */
  readonly requests: Record<string, unknown>;
  /** 書こうとした requests.json に無かったので、中央から戻した要求の id。 */
  readonly restored: readonly string[];
  readonly warns: readonly string[];
};

/**
 * 本人の要求と、その結果・タスクと出典への結び付きを持つ。
 * 窓口のスクリプトは requests.json を書く前に渡し、中央が合わせた形を書く。要求は消させない。
 * 数える・結ぶ・閉じたかを確認するのは窓口のスクリプトと中央のプログラムで、断らずに記録する (抜けは窓口が数えて定期チェックに出す)。
 */
export class Requests {
  readonly #deps: RequestsDeps;

  constructor(deps: RequestsDeps) {
    this.#deps = deps;
  }

  sync(actor: Actor, input: RequestsInput): RequestsOutcome {
    const { store } = this.#deps;
    return store.transaction(() => {
      const stored = store.requests(input.book) ?? null;
      const { doc, restored, notes } = mergeRequests(stored, docOf(input.incoming));
      const links = doc.rows.flatMap(linksOf);
      const results = doc.rows.flatMap((row): RequestResult[] => {
        const result = resultOf(row);
        return result === null ? [] : [result];
      });
      store.saveRequests(input.book, doc, links, results);
      if (notes.length > 0) {
        store.appendRequestNotes(input.book, this.#deps.now(), `${actor.id} ${input.actor}`, notes);
      }
      const warns = restored.map(
        (id) =>
          `要求 ${id} が requests.json から消えていたので戻した (要求は消さない。閉じるなら request done・hold・stop)`,
      );
      return { requests: jsonOf(doc), restored, warns };
    });
  }

  /** 中央にある requests.json のコピー。まだ受け取っていなければ null。 */
  copy(book: string): Record<string, unknown> | null {
    const doc = this.#deps.store.requests(book);
    return doc === undefined ? null : jsonOf(doc);
  }

  /** 要求に結ばれた番号 (種類 kind)。タスクなら、取り下げに本人の出典が要るタスク。 */
  linked(book: string, kind: LinkKind): readonly string[] {
    return this.#deps.store.linkedRefs(book, kind);
  }

  /** 要求の出来事 (古い順)。 */
  history(book: string, id?: string): readonly { at: string; by: string; note: RequestNote }[] {
    return this.#deps.store.requestNotes(book, id);
  }
}
