// Orca の本体の中のファイル (CLI と同じ RuntimeClient・会話を書き換える内部のモジュール) を探す。
// 補助のスクリプト (orca_rpc・chat-tail・chat-answer・orca-chat-send・orca-chat-cancel-question) が共通に使う
import { createRequire } from 'node:module';
import { existsSync, readdirSync } from 'node:fs';
import { dirname, resolve } from 'node:path';

const require = createRequire(import.meta.url);

function stop(message) {
  process.stderr.write(`${message}\n`);
  process.exit(2);
}

// 本体の中の out のフォルダ。このスクリプトを動かしている本体 (ELECTRON_RUN_AS_NODE=1 で動かした本体の実行ファイル) から引く。
// アプリのバンドルの形は OS ごとに違う: 実行ファイルの隣の ../Resources (バンドルが Contents/MacOS と Contents/Resources を持つ OS) か、
// 隣の resources (Electron のほかの形)。環境変数 ORCA_APP_RESOURCES_DIR があればそれを先に見る。
// 本体の外 (ふつうの node) で動かしたときは、Orca がセッションに入れる環境変数 ORCA_CLI_BIN_DIR (本体の中の CLI のフォルダ) から引く。
// どれからも引けなければ止まる
const here = dirname(process.execPath);
const candidates = [
  ...(process.env.ORCA_APP_RESOURCES_DIR ? [resolve(process.env.ORCA_APP_RESOURCES_DIR, 'app.asar.unpacked', 'out')] : []),
  resolve(here, '..', 'Resources', 'app.asar.unpacked', 'out'),
  resolve(here, 'resources', 'app.asar.unpacked', 'out'),
];
if (process.env.ORCA_CLI_BIN_DIR) candidates.push(resolve(process.env.ORCA_CLI_BIN_DIR, '..', 'app.asar.unpacked', 'out'));
export const OUT = candidates.find((p) => existsSync(p));
if (!OUT) stop('Orca の本体が見つからない。ELECTRON_RUN_AS_NODE=1 で Orca の本体の実行ファイルから動かすか、環境変数 ORCA_CLI_BIN_DIR に本体の中の CLI のフォルダを入れる');

// CLI と同じ RuntimeClient。Orca の版によってフォルダが違う (cli/runtime/client.js か cli/runtime-client.js)。新しいフォルダから順に探す
export async function runtimeClient() {
  const path = ['cli/runtime/client.js', 'cli/runtime-client.js'].map((rel) => `${OUT}/${rel}`).find((p) => existsSync(p));
  if (!path) stop('Orca の RuntimeClient が見つからない (Orca の版でフォルダが変わった)');
  const mod = await import(path);
  const RuntimeClient = mod.RuntimeClient ?? mod.default?.RuntimeClient;
  return new RuntimeClient(undefined, undefined, null, null);
}

// shared/ の下を同じ名前のファイルで探す (試しのデータのフォルダ __fixtures__ は見ない)
function findShared(name) {
  const walk = (dir) => {
    for (const e of readdirSync(dir, { withFileTypes: true })) {
      const p = `${dir}/${e.name}`;
      if (e.isDirectory() && e.name !== '__fixtures__') {
        const hit = walk(p);
        if (hit) return hit;
      } else if (e.name === name) return p;
    }
    return null;
  };
  return walk(`${OUT}/shared`);
}

// 内部のモジュール。Orca の版によってフォルダが違う。並べたフォルダを新しい順に試し、無ければ shared/ の下を同じ名前で探す
function requireShared(...rels) {
  for (const r of rels) {
    try { return require(`${OUT}/shared/${r}`); } catch (e) { if (e.code !== 'MODULE_NOT_FOUND') throw e; }
  }
  const found = findShared(rels[rels.length - 1].split('/').pop());
  if (found) return require(found);
  return stop(`Orca の内部のファイルが見つからない: ${rels.join(' / ')}`);
}

// 会話を書き換える呼び出し (send・respondToQuestion・conversationCommand) の指紋と操作の id を作るモジュール
export const mutation = () => requireShared('agent-session/lifecycle/operations/structured-agent-session-mutation.js',
  'agent-session/lifecycle/structured-agent-session-mutation.js', 'structured-agent-session-mutation.js');

// 送る本文を組むモジュール
export const sendMutation = () => requireShared('agent-session/requests/structured-agent-session-send-mutation.js',
  'structured-agent-session-send-mutation.js');

// 選択肢のウィンドウへの答え (agentSession.respondToQuestion) の指紋。画面と同じ名前 (agentSession.respondTo:question) で計算する。
// メソッドの名前で計算すると「fingerprint が合わない」で断られる
// (domain の関数が無い前の版では、同じ計算を payload の関数に名前を method として渡す)
export function questionAnswerFingerprint(mut, sessionId, fields) {
  const domain = 'agentSession.respondTo:question';
  return mut.structuredAgentSessionDomainFingerprint
    ? mut.structuredAgentSessionDomainFingerprint({ domain, sessionId, fields })
    : mut.structuredAgentSessionPayloadFingerprint({ method: domain, sessionId, fields });
}
