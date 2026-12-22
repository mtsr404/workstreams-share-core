import { renameSync, rmSync, writeFileSync } from "node:fs";
import { basename, dirname, join } from "node:path";

// 常駐のプロセスの場所 (daemon.json) の書き込み。作業の記録を使う側と ws のコマンドが、いつでも読む。
// 内容をその場で書き換えると、書いている途中の、途切れた JSON が読まれる。
// 同じフォルダの一時ファイルに書き切ってから、名前を付け替える。付け替えは一瞬で済むので、読む側には、前の内容か新しい内容のどちらかしか見えない。

/** `path` を、書き換え途中が見えないように書く。 */
export function writeFileAtomic(path: string, content: string): void {
  const temporary = join(dirname(path), `.${basename(path)}.${process.pid}.tmp`);
  try {
    writeFileSync(temporary, content);
    renameSync(temporary, path);
  } catch (error) {
    rmSync(temporary, { force: true });
    throw error;
  }
}
