// 子のチャットセッションの末尾を読む (読み取りだけ)。
// 使い方: ELECTRON_RUN_AS_NODE=1 <Orca の本体> layers/runtime/chat-tail.mjs <sessionId> [limit]
import { writeFileSync } from 'node:fs';
import { runtimeClient } from './orca_internal.mjs';

const [sessionId, limit = '3'] = process.argv.slice(2);
const client = await runtimeClient();
const hist = await client.call('agentSession.history', { sessionId, direction: 'tail', limit: Number(limit) });
writeFileSync(1, JSON.stringify(hist.result ?? hist));
process.exit(0);
