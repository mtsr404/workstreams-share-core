import { setTimeout as sleep } from "node:timers/promises";

/**
 * 条件が満ちるまで、時間を決めずに問い合わせ続ける。マシンが混んでいると、いつ満ちるかが決まらないため。
 * 上限は、テストの timeout に任せる。テストが打ち切られたら (`signal`)、待つのをやめて落とす。
 * 打ち切りを見ないと、上限を過ぎてもループが回り続け、テストのプロセスが終わらない。
 */
export async function until(
  signal: AbortSignal,
  check: () => boolean,
  what: string,
  everyMs = 20,
): Promise<void> {
  while (!check()) {
    if (signal.aborted) throw new Error(`待ちきれなかった: ${what}`);
    await sleep(everyMs, undefined, { signal }).catch(() => undefined);
  }
}
