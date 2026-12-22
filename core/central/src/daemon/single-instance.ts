import {
  closeSync,
  linkSync,
  openSync,
  readFileSync,
  renameSync,
  unlinkSync,
  writeSync,
} from "node:fs";
import { join } from "node:path";

// DB に書くのは、中央の記録 1 つだけ。同じフォルダで 2 つ目が起動したら、
// DB を開く前に止める。フォルダに、持ち主の pid を書いたロックのファイルを置く。

export type InstanceLock = {
  /** ロックを外す。自分が持っているときだけ消す。 */
  release(): void;
};

export type LockResult = { ok: true; lock: InstanceLock } | { ok: false; holder: number };

const LOCK_FILE = "daemon.lock";

/** その pid のプロセスが居るか。権限が無くて送れないときも、居るとみなす。 */
function alive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return (error as NodeJS.ErrnoException).code === "EPERM";
  }
}

function readPid(path: string): number | undefined {
  try {
    const pid = Number.parseInt(readFileSync(path, "utf8").trim(), 10);
    return Number.isInteger(pid) && pid > 0 ? pid : undefined;
  } catch {
    return undefined;
  }
}

/**
 * フォルダのロックを取る。生きている別のプロセスが持っていれば、取らずに持ち主を返す。
 * 持ち主が居ないロック (落ちた跡) は引き継ぐ。
 */
export function acquireInstanceLock(home: string, pid: number = process.pid): LockResult {
  const path = join(home, LOCK_FILE);
  for (let attempt = 0; attempt < 5; attempt++) {
    try {
      // 作るのと pid を書くのを、ほかのプロセスと取り合わない形 (無ければ作る) で行う。
      const fd = openSync(path, "wx", 0o600);
      try {
        writeSync(fd, `${pid}\n`);
      } finally {
        closeSync(fd);
      }
      return { ok: true, lock: { release: () => release(path, pid) } };
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
    }
    const holder = readPid(path);
    // 書きかけで読めなかったときは、取り直す。
    if (holder === undefined) {
      if (attempt > 0) removeStale(path, undefined);
      Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 20);
      continue;
    }
    if (holder !== pid && alive(holder)) return { ok: false, holder };
    removeStale(path, holder);
  }
  const holder = readPid(path);
  return { ok: false, holder: holder ?? 0 };
}

/**
 * 持ち主が居ないロックを消す。消す前に横へ動かして内容を読み直し、その間に別のプロセスが取り直していたら戻す。
 */
function removeStale(path: string, stale: number | undefined): void {
  const aside = `${path}.stale.${process.pid}`;
  try {
    renameSync(path, aside);
  } catch {
    return;
  }
  if (readPid(aside) === stale) {
    unlinkSync(aside);
    return;
  }
  // 戻す。その間に別のプロセスがロックを作っていたら、上書きしない。
  try {
    linkSync(aside, path);
    unlinkSync(aside);
  } catch {
    // 戻せなければ、次の取り直しで決まる。
  }
}

function release(path: string, pid: number): void {
  if (readPid(path) !== pid) return;
  try {
    unlinkSync(path);
  } catch {
    // すでに無い。
  }
}
