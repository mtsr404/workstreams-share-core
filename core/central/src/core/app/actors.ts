import { createHash, randomBytes } from "node:crypto";
import type { ActorKind, ActorRecord } from "../domain/actor.ts";
import { actorId } from "../domain/ids.ts";
import type { Store } from "../store/store.ts";

export type ActorDeps = {
  readonly store: Store;
  readonly now: () => string;
};

export type Registered = { readonly actor: ActorRecord; readonly token: string };

const hash = (token: string): string => createHash("sha256").update(token).digest("hex");

/**
 * 主体の登録と、トークンのチェック。
 * トークンは、登録のときに 1 度だけ返す。保存するのはハッシュだけなので、後から読み出せない。
 */
export class Actors {
  readonly #deps: ActorDeps;

  constructor(deps: ActorDeps) {
    this.#deps = deps;
  }

  /** 主体を登録し、トークンを返す。名前は、役目を終えていない主体の名前と重ならないものにする。 */
  register(kind: Exclude<ActorKind, "program">, name: string): Registered {
    if (name.trim() === "") throw new Error("名前が空");
    if (this.#taken().has(name)) throw new Error(`名前 ${name} は既に使われている`);
    const token = randomBytes(24).toString("base64url");
    const actor: ActorRecord = {
      id: actorId(`${kind}-${randomBytes(4).toString("hex")}`),
      kind,
      name,
      tokenHash: hash(token),
      createdAt: this.#deps.now(),
      retiredAt: null,
    };
    this.#deps.store.saveActor(actor);
    return { actor, token };
  }

  /** name が空いていればそれを、使われていれば name-2・name-3 … の空いている名前を返す。 */
  freeName(name: string): string {
    const taken = this.#taken();
    if (!taken.has(name)) return name;
    for (let index = 2; ; index += 1) if (!taken.has(`${name}-${index}`)) return `${name}-${index}`;
  }

  /** トークンから主体を引く。役目を終えた主体のトークンは通らない。 */
  authenticate(token: string): ActorRecord | undefined {
    const tokenHash = hash(token);
    return this.#deps.store
      .actors()
      .find((record) => record.tokenHash === tokenHash && record.retiredAt === null);
  }

  list(): readonly ActorRecord[] {
    return this.#deps.store.actors();
  }

  #taken(): Set<string> {
    return new Set(
      this.#deps.store
        .actors()
        .filter((record) => record.retiredAt === null)
        .map((record) => record.name),
    );
  }
}
