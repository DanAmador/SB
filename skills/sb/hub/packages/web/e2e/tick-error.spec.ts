/**
 * The queue loop failing (ticket 224), on a real hub: its queue loop runs with every pass forced to raise. The board,
 * its reads sent to that hub, shows one red line above the queue and the Status fold-out names the error, until a
 * pass ends well.
 */
import { spawn, type ChildProcess } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { execFileSync } from "node:child_process";
import { expect, test, type Page } from "@playwright/test";
import { addLinks, routeOf, type LinkContext } from "@sb-hub/contract";

const HERE = new URL(".", import.meta.url).pathname;
const ctx: LinkContext = { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} };

let home = "";
let port = 0;
let hub: ChildProcess | null = null;
const log: string[] = [];

test.beforeAll(async () => {
  home = mkdtempSync(join(tmpdir(), "sb-tick-"));
  const env = { ...process.env, SB_HUB_HOME: home, SB_VAULT: join(home, "Vault"), SB_HUB_NOTIFY: "0", PATH: `/opt/homebrew/bin:${process.env.PATH ?? ""}` };
  for (const k of ["SB_HUB_PORT", "SB_HUB_AGENT", "SB_HUB_PARENT", "SB_HUB_QUEUE"]) Reflect.deleteProperty(env, k);
  port = Number(execFileSync(process.execPath, ["-e", "const s=require('net').createServer().listen(0,'127.0.0.1',()=>{process.stdout.write(String(s.address().port));s.close()})"], { encoding: "utf8" }));
  const proc = spawn("python3", [join(HERE, "tick_hub.py"), String(port)], { env, stdio: ["ignore", "pipe", "pipe"] });
  hub = proc;
  createInterface({ input: proc.stderr }).on("line", (l) => log.push(l));
  const first = await new Promise<string>((ok) => { createInterface({ input: proc.stdout }).once("line", ok); });
  expect(first).toBe(`sb hub on http://127.0.0.1:${String(port)}`);
});

test.afterAll(async () => {
  // The hub writes into its home while it shuts down: wait for it to exit (5 s at most) before removing the folder,
  // or rmSync meets a file written mid-removal and fails with ENOTEMPTY (seen under load on 2026-12-10).
  const proc = hub;
  if (proc !== null && proc.exitCode === null && proc.signalCode === null) {
    const gone = new Promise<void>((ok) => { proc.once("exit", () => { ok(); }); });
    proc.kill();
    await Promise.race([gone, new Promise<void>((ok) => { setTimeout(ok, 5000); })]);
  }
  if (home !== "") rmSync(home, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
});

async function onRealHub(page: Page): Promise<void> {
  await page.route("**/api/**", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const r = await fetch(`http://127.0.0.1:${String(port)}${url.pathname}${url.search}`, {
      method: req.method(),
      headers: { "Content-Type": "application/json" },
      ...(req.method() === "POST" ? { body: req.postData() ?? "{}" } : {}),
    });
    const name = routeOf(req.method(), url.pathname);
    const type = r.headers.get("content-type") ?? "";
    if (name === undefined || !type.startsWith("application/json")) {
      await route.fulfill({ status: r.status, contentType: type, body: Buffer.from(await r.arrayBuffer()) });
      return;
    }
    await route.fulfill({ status: r.status, json: addLinks(name, await r.json(), ctx) });
  });
}

test("a failing queue loop shows one red line and the Status fold-out names the error; screenshots", async ({ page }) => {
  await onRealHub(page);
  await expect.poll(async () => ((await (await fetch(`http://127.0.0.1:${String(port)}/api/state`)).json()) as { queue: { tick_error?: unknown } }).queue.tick_error, { timeout: 30_000 }).toBeDefined();
  await page.goto("/next/?view=run");
  const line = page.getByTestId("hub-update");
  await expect(line).toHaveCount(1);
  await expect(line).toContainText(/^queue loop failing since \d\d:\d\d.*KeyError: 'session-brief.md names tickets/);
  await expect(line).toHaveClass(/text-destructive/);
  await page.getByTestId("status-button").click();
  await expect(page.getByTestId("tick-error-fold")).toContainText("KeyError: 'session-brief.md names tickets");
  await expect(page.getByTestId("tick-error-fold")).toBeVisible();
  await page.waitForTimeout(400);
  const dir = process.env.SB_SHOTS;
  if (dir !== undefined) await page.screenshot({ path: `${dir}/tick-error-status.png` });
  await page.keyboard.press("Escape");
  if (dir !== undefined) await page.screenshot({ path: `${dir}/tick-error-board.png` });
  // the hub's own log: every line starts with its time
  expect(log.length).toBeGreaterThan(0);
  for (const l of log) expect(l).toMatch(/^\d\d:\d\d:\d\d /);
});
