import type { ActorRecord } from "../domain/actor.ts";
import type { TaskId } from "../domain/ids.ts";
import type { LedgerBook } from "../domain/ledger.ts";
import type {
  LinkKind,
  RequestDoc,
  RequestLink,
  RequestNote,
  RequestResult,
} from "../domain/requests.ts";
import type { RowEvent, RowTask } from "../domain/row.ts";
import type { Step } from "../domain/steps.ts";

/** 分けた作業の絞り方。どれも無ければ作業の記録の全部。 */
export type StepFilter = {
  /** 根のタスクの id。 */
  readonly roots?: readonly string[];
  readonly ids?: readonly string[];
  readonly parents?: readonly string[];
  /** 分けた担当。 */
  readonly by?: string;
  /** 開いた作業だけ。 */
  readonly openOnly?: boolean;
};

/** 作業の記録の保存先。タスクの出来事と記録・作業の記録ごとの記録・主体を持つ。 */
export interface Store {
  /** まとまりの中で書く。例外が出たら、まとまりの中で書いた分を全部戻す。入れ子にしたら外のまとまりに入る。 */
  transaction<T>(work: () => T): T;
  /** 出来事を記録し、当てはめた後のタスクの記録を書く。当てはめられない出来事なら例外 (まとまりごと戻る)。 */
  append(events: readonly RowEvent[]): void;
  /** 出来事 (記録した順)。id を渡せば、そのタスクの記録の出来事だけ。 */
  events(id?: TaskId): readonly RowEvent[];
  /** タスクの記録の全部 (作った順)。 */
  allTasks(): readonly RowTask[];
  get(id: TaskId): RowTask | undefined;
  /** 記録の数。タスクでない記録 (前の版の記録に残るもの) も数える。新しい記録の ID (T<数+1>) に使う。 */
  taskCount(): number;
  ledgerBook(book: string): LedgerBook | undefined;
  saveLedgerBook(book: LedgerBook): void;
  saveActor(record: ActorRecord): void;
  /** 作業の記録 (book) の本人の要求。まだ受け取っていなければ undefined。 */
  requests(book: string): RequestDoc | undefined;
  /** 作業の記録の本人の要求を、結び付きと結果ごと書き換える (要求を消すかは呼ぶ側が決める。ここは渡された形にする)。 */
  saveRequests(
    book: string,
    doc: RequestDoc,
    links: readonly RequestLink[],
    results: readonly RequestResult[],
  ): void;
  /** 要求に結ばれたタスクか出典の番号 (種類 kind のもの)。 */
  linkedRefs(book: string, kind: LinkKind): readonly string[];
  /** 要求の出来事を足す。 */
  appendRequestNotes(book: string, at: string, by: string, notes: readonly RequestNote[]): void;
  /** 要求の出来事 (古い順)。id を渡せば、その要求の出来事だけ。 */
  requestNotes(book: string, id?: string): readonly { at: string; by: string; note: RequestNote }[];
  /** 分けた作業 (足した順)。 */
  steps(book: string, filter?: StepFilter): readonly Step[];
  /** 分けた作業を足すか、書き換える (同じ id なら状態と内容だけ)。 */
  saveStep(book: string, step: Step): void;
  /** 根のタスクごとの、開いた作業と全部の数。roots を渡せば、そのタスクだけ。 */
  stepCounts(
    book: string,
    roots?: readonly string[],
  ): ReadonlyMap<string, { open: number; all: number }>;
  actors(): readonly ActorRecord[];
  close(): void;
}
