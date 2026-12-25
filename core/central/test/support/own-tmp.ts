// テストの一時フォルダを、プロセスごとの 1 つにまとめて終わりに消す。node --import で、どのテストよりも先に読む。
// 名前は scripts/coord-template/own_tmp.py と同じ。強制終了で残った物は、次にスキルのテストを流したときに消える
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const own = mkdtempSync(join(tmpdir(), `ws-tmp-${process.pid}-`));
process.env.TMPDIR = own;
process.on("exit", () => rmSync(own, { recursive: true, force: true }));
