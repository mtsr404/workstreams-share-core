import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { test } from "node:test";

// 中央の依存の向きと、特定のツールに結び付かないことを確かめる。

const ROOT = join(import.meta.dirname, "..");

function files(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    return entry.isDirectory() ? files(path) : [path];
  });
}

const importsOf = (source: string): string[] =>
  [...source.matchAll(/^import[^"]*"([^"]+)"/gmu)].map((match) => match[1] ?? "");

test("値の決まり (core/domain) は、ほかの層にも Node の部品にも依存しない", () => {
  for (const path of files(join(ROOT, "src", "core", "domain"))) {
    for (const spec of importsOf(readFileSync(path, "utf8"))) {
      assert.match(spec, /^\.\/[\w-]+\.ts$/u, `${relative(ROOT, path)} が ${spec} を読む`);
    }
  }
});

test("核 (core) は、待ち受け (daemon) と CLI (cli) を読まず、外のパッケージにも依存しない", () => {
  for (const path of files(join(ROOT, "src", "core"))) {
    for (const spec of importsOf(readFileSync(path, "utf8"))) {
      assert.ok(
        spec.startsWith("node:") || (spec.startsWith(".") && !/\/(daemon|cli)\//u.test(spec)),
        `${relative(ROOT, path)} が ${spec} を読む`,
      );
    }
  }
});

test("中央は、特定の実行環境・エージェント・OS・ツールの名前を持たない", () => {
  const names =
    /orca|claude|anthropic|launchd|launchctl|\bmise\b|homebrew|macos|darwin|\bgh\b|github/iu;
  const sources = ["src", "bin", "scripts"].flatMap((dir) => files(join(ROOT, dir)));
  // フォルダの根のファイル (設定のファイルも)。package-lock.json は外のパッケージの名前と URL を並べるだけなので見ない
  const rootFiles = readdirSync(ROOT, { withFileTypes: true })
    .filter((entry) => entry.isFile() && entry.name !== "package-lock.json")
    .map((entry) => join(ROOT, entry.name));
  for (const path of [...sources, ...rootFiles]) {
    const hit = names.exec(relative(ROOT, path)) ?? names.exec(readFileSync(path, "utf8"));
    assert.equal(hit, null, `${relative(ROOT, path)} に ${hit?.[0]}`);
  }
});
