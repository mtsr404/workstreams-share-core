// Orca のチャットのセッションが今使っているエージェントの会話の id (エージェントの会話の記録の名前) を出す (読み取りだけ)。
// 使い方: ELECTRON_RUN_AS_NODE=1 <Orca の本体> layers/runtime/session-provider-id.mjs <Orca のセッション ID>...
// 1 行に 1 つ {"session": <Orca の ID>, "provider": <エージェントの会話の id か null>} を出す。
// 履歴のチケットの id が「<エージェント>:<会話の id>:…」の形なので、そこから読む (インターフェース runtime.agent_conversation_id)
import { runtimeClient } from './orca_internal.mjs';

const client = await runtimeClient();
for (const sessionId of process.argv.slice(2)) {
  let provider = null;
  try {
    const hist = await client.call('agentSession.history', { sessionId, direction: 'tail', limit: 50 });
    const items = ((hist.result ?? hist).page ?? {}).items ?? [];
    for (const it of items) {
      const m = String(it.itemId ?? '').match(/(?:^|:)[a-z][a-z-]*:([0-9a-f-]{36}):/);
      if (m) { provider = m[1]; break; }
    }
  } catch (e) { /* 読めなければ null */ }
  console.log(JSON.stringify({ session: sessionId, provider }));
}
process.exit(0);
