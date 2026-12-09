/**
 * The hub: `pnpm --dir skills/sb/hub start` (or `node packages/server/src/index.ts [--port N]`).
 * Listens on 127.0.0.1 (and on SB_HUB_PHONE_ADDRESS when set, behind SB_HUB_PHONE_SECRET) (8765, SB_HUB_PORT or --port), starts the Python hub as its child and answers
 * for it through the contract. Stops the child on SIGTERM or Ctrl-C, and stops when the child does.
 */
import "./stampConsole.ts"; // before anything can log: every line of the hub's log starts with its time
// next: a failed switch hands this server over to the previous build's (ticket 135)
import "./redirect.ts";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { serve } from "@hono/node-server";
import { createApp } from "./app.ts";
import { hubHome, hubPort, phoneSetting } from "./config.ts";
import { LOG_EVERY_MS, rotateLog } from "./logfile.ts";
import { recordExit } from "./stops.ts";
import { startPython, type PythonHub } from "./python.ts";
import { upstream } from "./upstream.ts";
import { linkContext, vaultDir } from "./vault.ts";

const port = hubPort(process.argv.slice(2), process.env);
let phone: ReturnType<typeof phoneSetting>;
try {
  phone = phoneSetting(process.env);
} catch (e) {
  console.error(`sb hub: ${e instanceof Error ? e.message : String(e)}`);
  process.exit(1);
}
const home = hubHome(process.env);
const webDir = new URL("../../web/dist", import.meta.url).pathname;
let python: PythonHub | undefined;

const app = createApp({ port, phone, webDir, links: linkContext(vaultDir(process.env)), upstream: upstream(() => python?.port), log: (line) => { console.error(line); } });

// The public port first: when it is taken this exits before touching any Python hub.
const server = serve({ fetch: app.fetch, hostname: "127.0.0.1", port });
server.once("error", (e: Error) => {
  console.error(`sb hub: cannot listen on 127.0.0.1:${String(port)}: ${e.message}`);
  process.exit(1);
});
// The one extra address, only when the owner set it (SB_HUB_PHONE_ADDRESS); never 0.0.0.0.
const extra = phone === undefined ? undefined : serve({ fetch: app.fetch, hostname: phone.address, port });
extra?.once("error", (e: Error) => {
  console.error(`sb hub: cannot listen on ${phone?.address ?? ""}:${String(port)}: ${e.message}`);
  process.exit(1);
});
server.once("listening", () => {
  mkdirSync(home, { recursive: true });
  startPython(home).then(
    (p) => {
      python = p;
      p.child.once("exit", (code, signal) => {
        console.error(`sb hub: the Python hub stopped (${signal ?? String(code)})`);
        if (!stopping && recordExit(home, { pid: p.child.pid, startedAt: p.startedAt, code, signal, stderr: p.tail.get() })) console.error("sb hub: that was a crash; recorded in stops.jsonl");
        process.exit(stopping ? 0 : 1);
      });
      console.log(`sb hub on http://127.0.0.1:${String(port)}`);
      if (phone !== undefined) console.log(`sb hub for the phone on http://${phone.address}:${String(port)}/?token=<SB_HUB_PHONE_SECRET>`);
    },
    (e: unknown) => {
      console.error(`sb hub: ${e instanceof Error ? e.message : String(e)}`);
      process.exit(1);
    },
  );
});

// The log launchd writes to stays under 5 MB: checked at start and every 10 minutes (ticket 253).
const logFile = join(home, "com.sb.hub.log");
let rotateFailed = false;
function rotate(): void {
  try {
    const archive = rotateLog(logFile);
    if (archive !== undefined) console.error(`sb hub: the log passed 5 MB; kept as ${archive}`);
  } catch (e) {
    if (rotateFailed) return;
    rotateFailed = true;
    console.error(`sb hub: cannot rotate ${logFile}: ${e instanceof Error ? e.message : String(e)}`);
  }
}
rotate();
setInterval(rotate, LOG_EVERY_MS).unref();

let stopping = false;
function stop(): void {
  if (stopping) return;
  stopping = true;
  server.close();
  extra?.close();
  // SIGTERM ends the Python hub's workers, as stopping it directly does.
  if (python !== undefined) python.child.kill("SIGTERM");
  else process.exit(0);
}
process.on("SIGTERM", stop);
process.on("SIGINT", stop);
