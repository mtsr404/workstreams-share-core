// CLI の終わり方。
// 標準出力がパイプかファイルのとき、Node.js は書き込みを後で流す。すぐに process.exit を呼ぶと、
// 流し切る前に終わり、64KB を超えた分が消える (大きな --json の出力が途中で切れる)。
// 標準出力と標準エラーを流し切ってから終える。
//
// 読む側 (head など) が途中で閉じると、その後の書き込みは error になる。受ける者がいないと、
// Node は例外の長い文を出して落ちる (ws ledger rows | head のように読む側が先に閉じると起きる)。
// error の符号は、出力の先の作りで違う。パイプなら EPIPE。標準入出力をソケットの組でつなぐ OS で、
// CLI を別の Node のプログラムの子として読むとき、読む側が閉じるのと同時に書くと ENOTCONN か
// ECONNRESET になる。このモジュールを読み込んだ時点から、標準出力と標準エラーのこの 3 つを黙って
// 受ける。コマンドは処理 (記録の書き込みなど) を途中でやめずに最後まで進め、読まれない出力は捨てる。
// ほかの error は、今までどおり落とす。

/** 読む側が閉じたときの書き込みの error の符号。 */
const READER_CLOSED = new Set(["EPIPE", "ENOTCONN", "ECONNRESET"]);

/** 書き込みの error が、読む側が閉じたためのものか。 */
function readerClosed(error: NodeJS.ErrnoException): boolean {
  return error.code !== undefined && READER_CLOSED.has(error.code);
}

function quietWhenReaderCloses(stream: NodeJS.WriteStream): void {
  stream.on("error", (error: NodeJS.ErrnoException) => {
    if (readerClosed(error)) return;
    throw error;
  });
}

quietWhenReaderCloses(process.stdout);
quietWhenReaderCloses(process.stderr);

const flushed = (stream: NodeJS.WriteStream): Promise<void> =>
  new Promise((resolve) => {
    // 空の書き込みの完了は、それより前に書いたものが流れた後に来る。読む側が閉じていても、
    // 完了は error を付けて来る。
    stream.write("", () => resolve());
  });

export async function exitWhenFlushed(code: number): Promise<never> {
  await Promise.all([flushed(process.stdout), flushed(process.stderr)]);
  process.exit(code);
}
