// 子のタブに出ている選択肢のウィンドウ (エージェントが本人に選ばせる質問) に、窓口から答える。
// 使い方: ELECTRON_RUN_AS_NODE=1 <Orca の本体> layers/runtime/chat-answer.mjs <sessionId> '<answers JSON>'
//   (Orca のセッションの中なら、ふつうの node でも動く。本体の場所は orca_internal.mjs が引く)
//   answers: [{"questionId":"q1","optionIds":["q1:choice-1"]}, {"questionId":"q2","optionIds":[],"other":"自由記述"}]
// 未回答の質問の item を history から探し、その itemId と revision で agentSession.respondToQuestion を呼ぶ。
import { randomUUID } from 'node:crypto';
import { writeFileSync } from 'node:fs';
import { mutation, questionAnswerFingerprint, runtimeClient } from './orca_internal.mjs';

const mut = mutation();
const [sessionId, answersJson] = process.argv.slice(2);
const answers = JSON.parse(answersJson);
const client = await runtimeClient();
const hist = await client.call('agentSession.history', { sessionId, direction: 'tail', limit: 120 });
const page = (hist.result ?? hist).page;
const actionable = JSON.stringify(page.actionablePromptIds ?? []);
const item = [...page.items].reverse().find((it) => it.body?.kind === 'question' && actionable.includes(it.itemId.split('%3A').pop()));
if (!item) { console.log(JSON.stringify({ ok: false, error: 'no pending question' })); process.exit(1); }
const fields = { itemId: item.itemId, expectedRevision: item.revision, answers };
const payloadFingerprint = questionAnswerFingerprint(mut, sessionId, fields);
const clientOperationId = mut.createStructuredAgentSessionOperationId(() => randomUUID());
const res = await client.call('agentSession.respondToQuestion', {
  envelope: { sessionId, clientOperationId, expectedRuntimeFence: page.fence, payloadFingerprint },
  ...fields,
});
writeFileSync(1, JSON.stringify({ ok: (res.result ?? res)?.ok === true, itemId: item.itemId, questions: item.body.questions.map((q) => ({ id: q.id, header: q.header, options: q.options.map((o) => o.id + ' ' + o.label) })), result: res.result ?? res }) + '\n');
process.exit((res.result ?? res)?.ok === true ? 0 : 1);
