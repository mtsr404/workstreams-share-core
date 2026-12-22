// Orca のチャット形式のセッションで、答え待ちの選択肢の窓を「取り消し」の文で答えて閉じる。担当のタブで選択肢の窓を使わない決まりのときに使う。
// 使い方: ELECTRON_RUN_AS_NODE=1 <Orca の本体> orca-chat-cancel-question.mjs <sessionId> [--text <取り消しの文>] [--dry-run]
// 本人の選択ではないことを文に書く。答えは「その他」の欄に入る (選択肢は 1 つも選ばない)
import { randomUUID } from 'node:crypto';
import { mutation, questionAnswerFingerprint, runtimeClient } from './orca_internal.mjs';

const mut = mutation();
const argv = process.argv.slice(2);
const sessionId = argv.shift();
let text = '自動の取り消し (本人の選択ではない): このタブでは選択肢の窓を使わない。この問いは取り消した。問いは窓口へ送る。';
let dryRun = false;
for (let i = 0; i < argv.length; i++) {
  if (argv[i] === '--text') text = argv[++i];
  else if (argv[i] === '--dry-run') dryRun = true;
}
if (!sessionId) { console.error('usage: orca-chat-cancel-question.mjs <sessionId> [--text <t>] [--dry-run]'); process.exit(2); }
const client = await runtimeClient();
const hist = await client.call('agentSession.history', { sessionId, direction: 'tail', limit: 40 });
const page = (hist.result ?? hist).page;
if (!page) { console.error(JSON.stringify(hist)); process.exit(1); }
const pending = (page.items || []).filter((it) => it.body?.kind === 'question' && it.body?.resolution?.state === 'pending' && (page.actionablePromptIds || []).includes(it.itemId));
if (!pending.length) { console.log(JSON.stringify({ sessionId, pending: 0 })); process.exit(0); }
const out = [];
for (const it of pending) {
  const answers = (it.body.questions || []).map((q) => ({ questionId: q.freeTextQuestionId || q.id, optionIds: [], other: text }));
  const fields = { itemId: it.itemId, expectedRevision: it.revision, answers };
  if (dryRun) { out.push({ itemId: it.itemId, questions: answers.length, dryRun: true }); continue; }
  const payloadFingerprint = questionAnswerFingerprint(mut, sessionId, fields);
  const clientOperationId = mut.createStructuredAgentSessionOperationId(() => randomUUID());
  const res = await client.call('agentSession.respondToQuestion', { envelope: { sessionId, clientOperationId, expectedRuntimeFence: page.fence, payloadFingerprint }, ...fields });
  out.push({ itemId: it.itemId, ok: (res.result ?? res)?.ok === true, result: res.result ?? res });
}
console.log(JSON.stringify({ sessionId, pending: pending.length, answered: out }));
process.exit(0);
