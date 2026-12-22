// Orca 本体の RPC を呼ぶ (CLI と同じ RuntimeClient を使う)。
// 使い方: ELECTRON_RUN_AS_NODE=1 <Orca の本体> orca_rpc.mjs <method> '<params json>'
import { runtimeClient } from './orca_internal.mjs';

const client = await runtimeClient();
const [method, params] = process.argv.slice(2);
const res = await client.call(method, JSON.parse(params || '{}'));
process.stdout.write(JSON.stringify(res.result ?? res) + '\n');
process.exit(0);
