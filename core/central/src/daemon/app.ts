import { randomUUID } from "node:crypto";
import { Actors } from "../core/app/actors.ts";
import { Ledger } from "../core/app/ledger.ts";
import { Requests } from "../core/app/requests.ts";
import { Steps } from "../core/app/steps.ts";
import type { Store } from "../core/store/store.ts";

/** 中央の部品。 */
export type App = {
  readonly store: Store;
  /** 作業の記録 (タスク 1 件が、記録 1 件)。 */
  readonly ledger: Ledger;
  /** 本人の要求と結果 (要求からタスク・出典への結び付き)。 */
  readonly requests: Requests;
  /** 担当がタスクを分けた作業 (深さの限りは無い)。 */
  readonly steps: Steps;
  /** 作業の記録を頼む主体とトークン。 */
  readonly actors: Actors;
};

export type AppOptions = {
  readonly store: Store;
  readonly now?: () => string;
  readonly newId?: () => string;
  /** 最後の動きから何日で放置に数えるか (無ければ既定の STALE_DAYS)。 */
  readonly staleDays?: number;
  /** 確認した書き換え (prepare が返すトークン) を確定できる間のミリ秒 (無ければ Ledger の既定)。 */
  readonly pendingMs?: number;
};

/** 中央の部品を組み立てる。 */
export function createApp(options: AppOptions): App {
  const { store } = options;
  const now = options.now ?? (() => new Date().toISOString());
  const newId = options.newId ?? randomUUID;
  return {
    store,
    ledger: new Ledger({
      store,
      now,
      newId,
      ...(options.staleDays === undefined ? {} : { staleDays: options.staleDays }),
      ...(options.pendingMs === undefined ? {} : { pendingMs: options.pendingMs }),
    }),
    requests: new Requests({ store, now }),
    steps: new Steps({ store, now }),
    actors: new Actors({ store, now }),
  };
}
