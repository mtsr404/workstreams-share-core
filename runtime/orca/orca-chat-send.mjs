// Orca のチャット形式 (structured) セッションへユーザーメッセージか会話のコマンドを送る。
// 使い方: ELECTRON_RUN_AS_NODE=1 <Orca の本体> orca-chat-send.mjs <sessionId> (--text <text> | --file <path> | --command <clear|compact> [--when-idle <秒>]) [--queue] [--fence-only]
//   sessionId は `orca worktree ps --json` の agents[].paneKey の "structured-agent-session-" の後ろ、":" の前
//   --queue  : エージェントが作業中なら host 側に queue する (delivery=queue-if-active)。付けないと作業中でも割り込み注入になる
//   --command : 会話のコマンド (clear・compact) を送る。--when-idle <秒> の間は手が空くのを待ってから送る
//   --fence-only : 送らずに現在の fence / working だけ出す
import { randomUUID } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { mutation, runtimeClient, sendMutation } from './orca_internal.mjs';

const mut = mutation();
const sendm = sendMutation();

const argv = process.argv.slice(2);
const sessionId = argv.shift();
let text = null, queue = false, fenceOnly = false, command = null, whenIdle = 0;
for (let i = 0; i < argv.length; i++) {
  if (argv[i] === '--text') text = argv[++i];
  else if (argv[i] === '--file') text = readFileSync(argv[++i], 'utf8');
  else if (argv[i] === '--queue') queue = true;
  else if (argv[i] === '--command') command = argv[++i];
  else if (argv[i] === '--when-idle') whenIdle = Number(argv[++i]) || 0;
  else if (argv[i] === '--fence-only') fenceOnly = true;
}
if (!sessionId || (!fenceOnly && !text && !command)) { console.error('usage: orca-chat-send.mjs <sessionId> (--text <t> | --file <p> | --command <clear|compact> [--when-idle <秒>]) [--queue] [--fence-only]'); process.exit(2); }

const client = await runtimeClient();
const hist = await client.call('agentSession.history', { sessionId, direction: 'tail', limit: 1 });
const page = (hist.result ?? hist).page;
if (!page) { console.error(JSON.stringify(hist)); process.exit(1); }
if (fenceOnly) { console.log(JSON.stringify({ sessionId, fence: page.fence, working: page.working, latestTurn: page.latestTurn?.turn?.state ?? null })); process.exit(0); }

// 会話のコマンド (/clear・/compact)。/clear は作業中だと待ちに積めないので、--when-idle <秒> の間は手が空くのを待ってから送る
if (command) {
  if (!['clear', 'compact'].includes(command)) { console.error('--command は clear か compact'); process.exit(2); }
  let cur = page;
  const until = Date.now() + whenIdle * 1000;
  while (cur.working && Date.now() < until) {
    await new Promise((r) => setTimeout(r, 5000));
    const h = await client.call('agentSession.history', { sessionId, direction: 'tail', limit: 1 });
    cur = (h.result ?? h).page ?? cur;
  }
  if (cur.working) { console.error(JSON.stringify({ sent: false, sessionId, reason: 'まだ作業中' })); process.exit(3); }
  const cfields = { command };
  const cfp = mut.structuredAgentSessionPayloadFingerprint({ method: 'agentSession.conversationCommand', sessionId, fields: cfields });
  const cid = mut.createStructuredAgentSessionOperationId(() => randomUUID());
  const cres = await client.call('agentSession.conversationCommand', { envelope: { sessionId, clientOperationId: cid, expectedRuntimeFence: cur.fence, payloadFingerprint: cfp }, ...cfields });
  console.log(JSON.stringify({ sent: true, sessionId, command, fence: cur.fence, result: cres.result ?? cres }));
  process.exit(cres.error ? 1 : 0);
}

const body = sendm.structuredAgentSessionSendBody(text, []);
const fields = { body, ...(queue ? { delivery: 'queue-if-active' } : {}) };
const payloadFingerprint = mut.structuredAgentSessionPayloadFingerprint({ method: 'agentSession.send', sessionId, fields });
const clientOperationId = mut.createStructuredAgentSessionOperationId(() => randomUUID());
const res = await client.call('agentSession.send', {
  envelope: { sessionId, clientOperationId, expectedRuntimeFence: page.fence, payloadFingerprint },
  ...fields,
});
// 届いたかは終わりの値で返す (インターフェース runtime の send は終わりの値 0 を「届いた」と読む)。RPC が error を答えで返したら届いていない
const ok = !res.error && (res.result ?? res)?.ok !== false;
console.log(JSON.stringify({ sent: ok, sessionId, fence: page.fence, working: page.working, queue, result: res.result ?? res }));
process.exit(ok ? 0 : 1);
