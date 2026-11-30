/**
 * Imported first by index.ts: when a failed switch pinned the previous build (pinned.ts), this server runs that
 * copy's server as its child on the same arguments, passes it SIGTERM and Ctrl-C, and ends when it does; nothing
 * of this build starts meanwhile.
 */
import { spawn } from "node:child_process";
import { hubHome } from "./config.ts";
import { pinnedServer } from "./pinned.ts";

const other = pinnedServer(hubHome(process.env), new URL("../../../../../../", import.meta.url).pathname);
if (other !== undefined) {
  console.error(`sb hub: running the previous build's server ${other} (hub-pinned.json)`);
  const child = spawn(process.execPath, [other, ...process.argv.slice(2)], { stdio: "inherit", env: process.env });
  process.on("SIGTERM", () => child.kill("SIGTERM"));
  process.on("SIGINT", () => child.kill("SIGINT"));
  await new Promise<never>(() => {
    child.once("exit", (code, signal) => process.exit(code ?? (signal === null ? 0 : 1)));
  });
}
