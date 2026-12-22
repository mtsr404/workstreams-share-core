import { exitWhenFlushed } from "./exit.ts";
import { main } from "./main.ts";

const code = await main(process.argv.slice(2), {
  env: process.env,
  out: (line) => console.log(line),
  err: (line) => console.error(line),
});
await exitWhenFlushed(code);
