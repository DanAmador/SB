/**
 * History after the move to history.db (ticket 243), on a real hub: the real Python hub (`sbhub.py serve`) starts on an
 * old state.json, which still holds its ended nights and cleared items, and moves them to history.db. The page, its
 * reads sent to that hub instead of the fixture one, lists the same runs and, in each, the same tickets the old file
 * held; the cleared items reach it from GET /api/history, and GET /api/state carries none.
 */
import { execFileSync, spawn, type ChildProcess } from "node:child_process";
import { existsSync, mkdtempSync, readdirSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { expect, test, type Page } from "@playwright/test";
import { addLinks, routeOf, type LinkContext } from "@sb-hub/contract";

const HERE = new URL(".", import.meta.url).pathname;
const SBHUB = join(HERE, "..", "..", "..", "..", "scripts", "sbhub.py");
const ctx: LinkContext = { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} };

interface Before {
  nights: { id: string; name: string; keys: string[] }[];
  cleared: string[];
}

let home = "";
let port = 0;
let hub: ChildProcess | null = null;
let before: Before = { nights: [], cleared: [] };

test.beforeAll(async () => {
  home = mkdtempSync(join(tmpdir(), "sb-history-"));
  const env = { ...process.env, SB_HUB_HOME: home, SB_VAULT: join(home, "Vault"), SB_HUB_QUEUE: "0", SB_HUB_NOTIFY: "0", PATH: `/opt/homebrew/bin:${process.env.PATH ?? ""}` };
  for (const k of ["SB_HUB_PORT", "SB_HUB_AGENT", "SB_HUB_PARENT"]) Reflect.deleteProperty(env, k);
  before = JSON.parse(execFileSync("python3", [join(HERE, "history_hub.py"), "old", home], { env, encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] })) as Before;
  port = Number(execFileSync(process.execPath, ["-e", "const s=require('net').createServer().listen(0,'127.0.0.1',()=>{process.stdout.write(String(s.address().port));s.close()})"], { encoding: "utf8" }));
  const proc = spawn("python3", [SBHUB, "serve", "--port", String(port)], { env, stdio: ["ignore", "pipe", "inherit"] });
  hub = proc;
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

/** Every /api/ read of the page goes to the real hub, its answer given links as the TypeScript server gives them. */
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

test("History shows the runs and tickets the old state.json held, read from history.db", async ({ page }) => {
  await onRealHub(page);
  // the hub moved the old file's history: history.db is there, a dated copy of the old file is kept
  expect(existsSync(join(home, "history.db"))).toBe(true);
  expect(readdirSync(join(home, "backups")).filter((f) => /^state-\d{8}-\d{6}-before-history\.json$/.test(f))).toHaveLength(1);
  const state = (await (await fetch(`http://127.0.0.1:${String(port)}/api/state`)).json()) as { queue: Record<string, unknown> };
  expect(state.queue).not.toHaveProperty("cleared");

  const cleared = page.waitForResponse((r) => new URL(r.url()).pathname === "/api/history");
  await page.goto("/next/?view=history");
  const runs = page.getByRole("list", { name: "Runs" });
  await expect(runs.locator("li[data-night]")).toHaveCount(before.nights.length);
  // the same runs, newest first, with their names
  expect(await runs.locator("li[data-night]").evaluateAll((els) => els.map((e) => e.getAttribute("data-night")))).toEqual(before.nights.map((n) => n.id));
  for (const n of before.nights) await expect(runs.locator(`li[data-night="${n.id}"]`)).toContainText(n.name);
  // the page asked history.db's route for the cleared items, and got the old file's
  const page1 = (await (await cleared).json()) as { items: { key: string }[] };
  expect(page1.items.map((i) => i.key).sort()).toEqual([...before.cleared].sort());

  for (const n of before.nights) {
    await page.goto(`/next/?view=history&night=${n.id}`);
    await expect(page.getByTestId("night-detail")).toContainText(n.name);
    const rows = page.getByRole("list", { name: "Tickets of the run" }).locator("li[data-key]");
    await expect(rows).toHaveCount(n.keys.length);
    expect((await rows.evaluateAll((els) => els.map((e) => e.getAttribute("data-key")))).sort()).toEqual([...n.keys].sort());
  }

  const dir = process.env.SB_SHOTS;
  if (dir !== undefined) {
    await page.goto("/next/?view=history");
    await expect(runs.locator("li[data-night]")).toHaveCount(before.nights.length);
    await page.waitForTimeout(600);
    await page.screenshot({ path: `${dir}/history-runs.png` });
    await page.goto(`/next/?view=history&night=${before.nights[0]?.id ?? ""}`);
    await expect(page.getByRole("list", { name: "Tickets of the run" }).locator("li[data-key]")).toHaveCount(before.nights[0]?.keys.length ?? 0);
    await page.waitForTimeout(600);
    await page.screenshot({ path: `${dir}/history-run-open.png`, fullPage: true });
  }
});
