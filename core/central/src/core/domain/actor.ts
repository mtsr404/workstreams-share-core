import type { ActorId } from "./ids.ts";

/**
 * 作業の記録を頼む主体の種類。
 * - owner: 仕事の持ち主 (人)
 * - front: 窓口 (持ち主と話し、作業の記録を書く側)
 * - program: 中央のプログラム自身 (トークンを持たず、外からは名乗れない)
 * 作業の記録を読み書きできるのは owner と front だけ。今の中央が登録するのは front だけで、owner のトークンを作るエントリーポイントはまだ無い。記録に、ほかの種類の名前が残っていることがある (読み書きは拒む)。
 */
export type ActorKind = "owner" | "front" | "program";

export type Actor = {
  readonly id: ActorId;
  readonly kind: ActorKind | (string & {});
};

/** 登録された主体。トークンは、そのままでは保存せず、ハッシュだけを持つ。 */
export type ActorRecord = Actor & {
  readonly name: string;
  readonly tokenHash: string;
  readonly createdAt: string;
  /** 役目を終えた時刻。終えた主体のトークンは使えない。 */
  readonly retiredAt: string | null;
};

/** 作業の記録を読み書きできる主体か。 */
export const mayUseLedger = (actor: Actor): boolean =>
  actor.kind === "front" || actor.kind === "owner";
