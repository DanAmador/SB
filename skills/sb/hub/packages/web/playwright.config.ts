import { execFileSync } from "node:child_process";
import { defineConfig, devices } from "@playwright/test";

/** A port nothing listens on now, so two checks running at once do not collide. */
function freePort(): string {
  const script = "const s=require('net').createServer().listen(0,'127.0.0.1',()=>{process.stdout.write(String(s.address().port));s.close()})";
  return execFileSync(process.execPath, ["-e", script], { encoding: "utf8" }).trim();
}

// Chosen once in the main process; workers inherit the env and so read the same ports.
process.env.SB_E2E_FIXTURE_PORT ??= freePort();
process.env.SB_E2E_WEB_PORT ??= freePort();

/** The board against a fixture hub: the Vite dev server's /api goes to e2e/fixture-server.ts. */
const FIXTURE = Number(process.env.SB_E2E_FIXTURE_PORT);
const WEB = Number(process.env.SB_E2E_WEB_PORT);

export default defineConfig({
  testDir: "e2e",
  timeout: 60_000, // the machine ran at load 40-70 while this ran: 30 s timed out unrelated tests
  // One more go for a test that fails once: on 2026-11-16 the map view's box-drag test failed two unrelated hub
  // tickets while Unity and three workers loaded the machine, and passed on main. A real break fails twice.
  retries: 1,
  // The first spec pays for the dev server's cold compile: on 2026-12-07 answers.spec's first card took 20 s alone and
  // missed the 5 s default twice at load 40-70 (ticket 272's landing). A wait that holds still passes at once.
  expect: { timeout: 20_000 },
  // One worker: every spec shares the one fixture hub, and a spec's __restore or __between rewrites the queue under
  // another file's test (2026-11-27: live.spec's restore made a run live under now.spec's "no run is live", and a
  // parallel page took the reply live.spec waited for). One worker took 7.4 min at load 37 against 5.6 in parallel.
  workers: 1,
  reporter: "list",
  use: { baseURL: `http://127.0.0.1:${String(WEB)}`, trace: "retain-on-failure", ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } },
  webServer: [
    { command: "node e2e/fixture-server.ts", port: FIXTURE, env: { FIXTURE_PORT: String(FIXTURE) }, reuseExistingServer: false },
    {
      command: `vite --port ${String(WEB)} --strictPort --host 127.0.0.1`,
      url: `http://127.0.0.1:${String(WEB)}/next/`,
      env: { SB_HUB_URL: `http://127.0.0.1:${String(FIXTURE)}` },
      reuseExistingServer: false,
    },
  ],
});
