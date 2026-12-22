import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

// 標準出力がパイプのときも、CLI は出力を流し切ってから終わる。
// 流し切らずに終わると、パイプに流した大きな --json の出力が 64KB で切れ、JSON として読めなくなる。

const EXIT = fileURLToPath(new URL("../../src/cli/exit.ts", import.meta.url));

/** 子が書き終えたことを、標準エラーで知らせる合図。 */
const WRITTEN = "書き終えた";

/**
 * 子のプロセスで大きな出力を書いて終わらせ、パイプで受け取った出力と終了コードを返す。
 * 読み手が遅いとき (パイプの受け皿 64KB が埋まったとき) に、書き込みが後回しになる。その場面を作るため、
 * 子が書き終えた合図を受けるまで読み始めない。時間で遅らせると、マシンが混んで子の書き込みが遅れたとき、
 * 読み始めのほうが先に来て、読み手が遅くない場面になる。
 */
function runChild(exitCall: string): Promise<{ out: string; code: number | null }> {
  const script = [
    `import { exitWhenFlushed } from ${JSON.stringify(EXIT)};`,
    `const line = "あ".repeat(1000);`,
    `for (let index = 0; index < 300; index += 1) console.log(line);`,
    `console.log("最後の行");`,
    `process.stderr.write(${JSON.stringify(WRITTEN)});`,
    exitCall,
  ].join("\n");
  return new Promise((resolve, reject) => {
    const child = spawn(process.execPath, ["--input-type=module", "-e", script], {
      stdio: ["ignore", "pipe", "pipe"],
    });
    const chunks: Buffer[] = [];
    let errors = "";
    child.stdout.pause();
    child.stdout.on("data", (chunk: Buffer) => chunks.push(chunk));
    // 合図が 2 つの塊に分かれて届いても文字の途中で切らないよう、文字に直すのは流れに任せる。
    child.stderr.setEncoding("utf8");
    child.stderr.on("data", (chunk: string) => {
      errors += chunk;
      if (errors.includes(WRITTEN)) child.stdout.resume();
    });
    child.on("error", reject);
    child.on("close", (code) => {
      if (!errors.includes(WRITTEN)) reject(new Error(`子が書き終えずに終わった: ${errors}`));
      resolve({ out: Buffer.concat(chunks).toString("utf8"), code });
    });
  });
}

test("パイプに 64KB を超えて書いても、最後の行まで届き、終了コードもそのまま", async () => {
  const { out, code } = await runChild("await exitWhenFlushed(3);");
  const lines = out.trimEnd().split("\n");
  assert.equal(lines.length, 301);
  assert.equal(lines.at(-1), "最後の行");
  assert.equal(code, 3);
});

// macOS のパイプは書き込みが非同期なので切れる。Linux のパイプは同期で書くので切れない。
const ASYNC_PIPES = process.platform === "darwin";

test("流し切らずに process.exit で終えると、64KB を超えた分が消える (直す前の終わり方)", {
  skip: ASYNC_PIPES ? false : "パイプへの書き込みが同期の OS では切れない",
}, async () => {
  const { out } = await runChild("process.exit(3);");
  assert.ok(Buffer.byteLength(out) < 300 * 3000, `切れなかった: ${Buffer.byteLength(out)} バイト`);
});

/**
 * 子が短い出力を書いた後、読む側 (head など) がそれを読んで閉じてから、子を終わらせる。
 * 読む側が先に閉じると、exitWhenFlushed の流し切りの書き込み (src/cli/exit.ts) が write EPIPE
 * (標準入出力がソケットの組のときは ENOTCONN・ECONNRESET) で落ち、
 * Node の例外の長い文を標準エラーに出すことがある。読む側が閉じるのが、
 * 書き終えた後で、流し切りの前のときに起きる。その順を、子への合図で作る。
 */
function runClosedReader(afterClose: string): Promise<{ errors: string; code: number | null }> {
  const script = [
    `import { exitWhenFlushed } from ${JSON.stringify(EXIT)};`,
    `for (let index = 0; index < 10; index += 1) console.log("行 " + index);`,
    `process.stdin.once("data", async () => { ${afterClose} await exitWhenFlushed(3); });`,
  ].join("\n");
  return new Promise((resolve, reject) => {
    const child = spawn(process.execPath, ["--input-type=module", "-e", script], {
      stdio: ["pipe", "pipe", "pipe"],
    });
    let errors = "";
    child.stderr.setEncoding("utf8");
    child.stderr.on("data", (chunk: string) => {
      errors += chunk;
    });
    child.stdout.once("data", () => child.stdout.destroy());
    child.stdout.on("close", () => child.stdin.write("閉じた\n"));
    child.on("error", reject);
    child.on("close", (code) => resolve({ errors, code }));
  });
}

test("読む側が途中で閉じても、流し切りで例外を出さずに終わり、終了コードもそのまま", async () => {
  const { errors, code } = await runClosedReader("");
  assert.equal(errors, "");
  assert.equal(code, 3);
});

test("読む側が閉じた後にコマンドがさらに書いても、例外を出さずに最後まで進む", async () => {
  // コマンドは、出力を読まれなくなっても処理 (記録の書き込みなど) を途中でやめない。出せない出力は捨てる。
  const { errors, code } = await runClosedReader(
    `console.log("閉じた後の行"); console.error("標準エラーの行");`,
  );
  assert.equal(errors, "標準エラーの行\n");
  assert.equal(code, 3);
});

/** 子で、標準出力に書き込みの error を再開させてから終わらせ、標準エラーと終了コードを返す。 */
function runWithWriteError(code: string): Promise<{ errors: string; code: number | null }> {
  const script = [
    `import { exitWhenFlushed } from ${JSON.stringify(EXIT)};`,
    `const error = Object.assign(new Error("write ${code}"), { code: ${JSON.stringify(code)} });`,
    `process.stdout.emit("error", error);`,
    `await exitWhenFlushed(3);`,
  ].join("\n");
  return new Promise((resolve, reject) => {
    const child = spawn(process.execPath, ["--input-type=module", "-e", script], {
      stdio: ["ignore", "pipe", "pipe"],
    });
    let errors = "";
    child.stderr.setEncoding("utf8");
    child.stderr.on("data", (chunk: string) => {
      errors += chunk;
    });
    child.on("error", reject);
    child.on("close", (exitCode) => resolve({ errors, code: exitCode }));
  });
}

test("読む側が閉じたときの error は、どの符号でも黙って受ける (読む側との前後に頼らずに確かめる)", async () => {
  // 読む側が閉じた瞬間に書くと、標準入出力がソケットの組の OS では EPIPE でなく ENOTCONN・ECONNRESET が来る。
  // 上の 2 つのテストは閉じる時刻と書く時刻の前後でどの符号になるかが決まるので、符号ごとに再開させて確かめる。
  for (const code of ["EPIPE", "ENOTCONN", "ECONNRESET"]) {
    const run = await runWithWriteError(code);
    assert.equal(run.errors, "", code);
    assert.equal(run.code, 3, code);
  }
});

test("読む側が閉じたため以外の書き込みの error は、今までどおり落とす", async () => {
  const run = await runWithWriteError("EIO");
  assert.match(run.errors, /write EIO/);
  assert.notEqual(run.code, 3);
});

test("標準エラーの読む側が閉じても (2>&1 | head など)、例外を出さずに最後まで進む", async () => {
  // 標準エラーを閉じるので、落ちたかどうかは終了コードで見る。落ちると 1 になる。
  // 閉じた後に標準エラーへ書くと、その書き込みが EPIPE を受けて流れを閉じ、流し切りでは落ちない場面になる。
  // 閉じた後は標準エラーに書かずに、流し切りの書き込みを最初に EPIPE に当てる。
  const script = [
    `import { exitWhenFlushed } from ${JSON.stringify(EXIT)};`,
    `console.error("閉じる前の行");`,
    `process.stdin.once("data", async () => { console.log("出力"); await exitWhenFlushed(3); });`,
  ].join("\n");
  const { out, code } = await new Promise<{ out: string; code: number | null }>(
    (resolve, reject) => {
      const child = spawn(process.execPath, ["--input-type=module", "-e", script], {
        stdio: ["pipe", "pipe", "pipe"],
      });
      let out = "";
      child.stdout.on("data", (chunk: Buffer) => {
        out += chunk.toString("utf8");
      });
      child.stderr.once("data", () => child.stderr.destroy());
      child.stderr.on("close", () => child.stdin.write("閉じた\n"));
      child.on("error", reject);
      child.on("close", (exitCode) => resolve({ out, code: exitCode }));
    },
  );
  assert.equal(out, "出力\n");
  assert.equal(code, 3);
});
