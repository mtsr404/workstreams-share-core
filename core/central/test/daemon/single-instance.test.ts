import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, test } from "node:test";
import { fileURLToPath } from "node:url";
import { acquireInstanceLock } from "../../src/daemon/single-instance.ts";
import { until } from "../support/wait.ts";

const ENTRY = fileURLToPath(new URL("../../src/daemon/main.ts", import.meta.url));

/**
 * 居ないことが確かな pid。終わった子の pid は、混んだマシンでは別のプロセスにすぐ使い回されることがあるので
 * 使わない。OS が普段配る範囲より大きい数から、kill(pid, 0) が ESRCH (そのプロセスは無い) になるものを探す。
 */
function deadPid(): number {
  for (let pid = 2 ** 22 + 1; pid < 2 ** 31; pid += 7919) {
    try {
      process.kill(pid, 0);
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ESRCH") return pid;
    }
  }
  throw new Error("居ない pid が見つからない");
}

describe("中央の記録の 2 つ目を止めるロック", () => {
  test("ロックが無ければ取れ、生きている持ち主が居れば 2 つ目は取れない", () => {
    const home = mkdtempSync(join(tmpdir(), "ws-lock-"));
    const first = acquireInstanceLock(home, process.pid);
    assert.ok(first.ok);
    assert.equal(readFileSync(join(home, "daemon.lock"), "utf8").trim(), String(process.pid));
    const second = acquireInstanceLock(home, process.pid + 1_000_000);
    assert.deepEqual(second, { ok: false, holder: process.pid });
  });

  test("持ち主のプロセスが居ないロックは、引き継ぐ", () => {
    const home = mkdtempSync(join(tmpdir(), "ws-lock-"));
    writeFileSync(join(home, "daemon.lock"), `${deadPid()}\n`);
    const taken = acquireInstanceLock(home, process.pid);
    assert.ok(taken.ok);
    assert.equal(readFileSync(join(home, "daemon.lock"), "utf8").trim(), String(process.pid));
  });

  test("外すとロックが消え、次の起動が取れる。他人のロックは外さない", () => {
    const home = mkdtempSync(join(tmpdir(), "ws-lock-"));
    const first = acquireInstanceLock(home, process.pid);
    assert.ok(first.ok);
    first.lock.release();
    assert.ok(!existsSync(join(home, "daemon.lock")));

    const stale = acquireInstanceLock(home, deadPid());
    assert.ok(stale.ok);
    const mine = acquireInstanceLock(home, process.pid);
    assert.ok(mine.ok, "持ち主の居ないロックを引き継いだ");
    stale.lock.release();
    assert.equal(
      readFileSync(join(home, "daemon.lock"), "utf8").trim(),
      String(process.pid),
      "引き継がれたあとの古い持ち主は、今の持ち主のロックを消さない",
    );
  });

  test("生きている中央の記録が居れば、2 つ目は DB を作らずに終了コード 1 で終わる", () => {
    const home = mkdtempSync(join(tmpdir(), "ws-lock-"));
    // このテストのプロセスを、動いている 1 つ目とみなす。
    writeFileSync(join(home, "daemon.lock"), `${process.pid}\n`);
    const run = spawnSync(process.execPath, [ENTRY, "--home", home, "--port", "0"], {
      encoding: "utf8",
      // ハング避け。混んだマシンでは、node の起動だけで 20 秒を超えることがある。
      timeout: 120_000,
    });
    assert.equal(run.status, 1, run.stderr);
    assert.match(run.stderr, /中央の記録が動いている/);
    assert.ok(!existsSync(join(home, "db.sqlite")), "DB を開いていない");
    assert.ok(!existsSync(join(home, "daemon.json")), "待ち受けを始めていない");
    assert.equal(
      readFileSync(join(home, "daemon.lock"), "utf8").trim(),
      String(process.pid),
      "1 つ目のロックを消していない",
    );
  });

  test("1 つ目が動いている間の 2 つ目は止まり、1 つ目が終わるとロックが外れる", {
    timeout: 120_000,
  }, async (t) => {
    const home = mkdtempSync(join(tmpdir(), "ws-lock-"));
    const env = process.env;
    const args = [ENTRY, "--home", home, "--port", "0", "--exit-with-parent"];
    const first = spawn(process.execPath, args, { env, stdio: ["ignore", "pipe", "pipe"] });
    let stdout = "";
    let stderr = "";
    first.stdout.on("data", (chunk) => (stdout += chunk));
    first.stderr.on("data", (chunk) => (stderr += chunk));
    try {
      // 起動するまで、時間を決めずに待つ。起動せずに終わったら、下で落とす。
      await until(
        t.signal,
        () => stdout.includes("中央の記録を起動した") || first.exitCode !== null,
        "中央が起動する",
        100,
      );
      assert.match(stdout, /中央の記録を起動した/, stderr);

      const second = spawnSync(process.execPath, args, { encoding: "utf8", env, timeout: 120_000 });
      assert.equal(second.status, 1, second.stderr);
      assert.match(second.stderr, new RegExp(`pid ${first.pid}`));
    } finally {
      // 起動できずにもう終わっていたら、exit はもう来ないので待たない (待つと上の本当の理由が出ずに時間切れになる)。
      if (first.exitCode === null && first.signalCode === null) {
        const exited = new Promise((resolve) => first.once("exit", resolve));
        first.kill("SIGTERM");
        await exited;
      }
    }
    assert.ok(!existsSync(join(home, "daemon.lock")), "終わるときにロックを外した");
  });
});
