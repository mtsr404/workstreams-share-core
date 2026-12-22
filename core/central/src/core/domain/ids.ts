// 種類の違う ID を取り違えないための型。内容はどれも文字列だが、型の上では混ぜられない。

declare const brand: unique symbol;
type Brand<T, Name extends string> = T & { readonly [brand]: Name };

/** タスクの記録の ID (T1・T2 …、作った順)。 */
export type TaskId = Brand<string, "TaskId">;
export type ActorId = Brand<string, "ActorId">;
export type EventId = Brand<string, "EventId">;

export const taskId = (value: string): TaskId => value as TaskId;
export const actorId = (value: string): ActorId => value as ActorId;
export const eventId = (value: string): EventId => value as EventId;
