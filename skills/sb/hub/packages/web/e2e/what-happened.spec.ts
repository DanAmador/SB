/**
 * What happened (ticket 351) on a real hub: tries_hub.py puts three tickets through the hub's own queue writes, so the
 * stages, the tries' log starts and the ended night are the hub's. The ticket panel shows each try with its model,
 * program and end, a try opens on its own steps, and a past run opens from History with its own.
 * SB_SHOTS=<folder> saves the pictures.
 */
import { execFileSync, spawn, type ChildProcess } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { expect, test, type Locator, type Page } from "@playwright/test";
import { addLinks, routeOf, type LinkContext } from "@sb-hub/contract";

const HERE = new URL(".", import.meta.url).pathname;
const SHOTS = process.env.SB_SHOTS;
const ctx: LinkContext = { exists: () => true, real: (p) => p, findTicket: () => null, runs: {} };

let home = "";
let port = 0;
let hub: ChildProcess | null = null;

test.beforeAll(async () => {
  home = mkdtempSync(join(tmpdir(), "sb-tries-"));
  const env = { ...process.env, SB_HUB_HOME: join(home, "hub"), SB_VAULT: join(home, "Vault"), SB_HUB_QUEUE: "0", SB_HUB_NOTIFY: "0", PATH: `/opt/homebrew/bin:${process.env.PATH ?? ""}` };
  for (const k of ["SB_HUB_PORT", "SB_HUB_AGENT", "SB_HUB_PARENT"]) Reflect.deleteProperty(env, k);
  port = Number(execFileSync(process.execPath, ["-e", "const s=require('net').createServer().listen(0,'127.0.0.1',()=>{process.stdout.write(String(s.address().port));s.close()})"], { encoding: "utf8" }));
  const proc = spawn("python3", [join(HERE, "tries_hub.py"), String(port)], { env, stdio: ["ignore", "pipe", "inherit"] });
  hub = proc;
  const first = await new Promise<string>((ok) => {
    createInterface({ input: proc.stdout }).once("line", ok);
    proc.once("exit", (code) => { ok(`exit ${String(code)}`); });
  });
  expect(first).toBe(`sb hub on http://127.0.0.1:${String(port)}`);
});

test.afterAll(async () => {
  // the hub writes into its home while it shuts down: wait for it before the folder goes
  const proc = hub;
  if (proc !== null && proc.exitCode === null && proc.signalCode === null) {
    const gone = new Promise<void>((ok) => { proc.once("exit", () => { ok(); }); });
    proc.kill();
    await Promise.race([gone, new Promise<void>((ok) => { setTimeout(ok, 5000); })]);
  }
  if (home !== "") rmSync(home, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
});

/** Every /api/ read goes to the real hub, its answer given links as the TypeScript server gives them; the feed reads made. */
async function onRealHub(page: Page): Promise<string[]> {
  const feeds: string[] = [];
  await page.route("**/api/**", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.pathname === "/api/item/feed") feeds.push(url.search);
    const ask = (): Promise<Response> => fetch(`http://127.0.0.1:${String(port)}${url.pathname}${url.search}`, {
      method: req.method(),
      headers: { "Content-Type": "application/json" },
      ...(req.method() === "POST" ? { body: req.postData() ?? "{}" } : {}),
    });
    const r = await ask().catch(ask); // fetch may reuse a connection the Python hub has just closed ("other side closed")
    const name = routeOf(req.method(), url.pathname);
    const type = r.headers.get("content-type") ?? "";
    if (name === undefined || !type.startsWith("application/json")) {
      await route.fulfill({ status: r.status, contentType: type, body: Buffer.from(await r.arrayBuffer()) });
      return;
    }
    await route.fulfill({ status: r.status, json: addLinks(name, await r.json(), ctx) });
  });
  return feeds;
}

const ticket = "/next/?view=run&t=tries%2Flab%231";
const block = (page: Page): Locator => page.getByRole("region", { name: "What happened" });

test("a ticket with three tries names each one's model, program and end, newest first, with one line for its repeated wait", async ({ page }) => {
  await onRealHub(page);
  await page.goto(ticket);
  const tries = block(page).getByTestId("try");
  await expect(tries).toHaveCount(3);
  const want = [
    { n: "Try 3", model: /gpt-5\.5/i, program: "Codex", end: /python3 tests\/wall\.py/, meta: /^spare · .*21 min/ },
    { n: "Try 2", model: /opus/i, program: "Claude Code", end: /python3 tests\/wall\.py/, meta: /^main · .*40 min/ },
    { n: "Try 1", model: /sonnet/i, program: "Claude Code", end: /without a commit/, meta: /^main · .*25 min/ },
  ];
  for (const [k, w] of want.entries()) {
    const row = tries.nth(k);
    await expect(row.getByText(w.n, { exact: true })).toBeVisible();
    await expect(row.getByTestId("who-model")).toHaveText(w.model);
    await expect(row.getByTestId("who-program")).toHaveText(w.program);
    await expect(row.getByTestId("try-end")).toHaveText(w.end);
    await expect(row.getByTestId("try-end")).not.toContainText("of 3 failed");
    await expect(row.getByTestId("try-meta")).toHaveText(w.meta);
  }
  await expect(block(page).getByTestId("wait")).toHaveCount(1);
  await expect(block(page).getByTestId("wait")).toContainText("another ticket is in its Unity stage 3 times");
});

test("the newest failed try is open; the first one opens on its own steps, read once, and Only problems leaves its failed step", async ({ page }) => {
  const feeds = await onRealHub(page);
  await page.goto(ticket);
  await expect(block(page).getByRole("list", { name: "Steps of try 3" })).toContainText("The second coat is missing.");
  await expect(block(page).getByRole("list", { name: /^Steps of/ })).toHaveCount(1);

  await block(page).getByRole("button", { name: /^Try 1/ }).click();
  const steps = block(page).getByRole("list", { name: "Steps of try 1" });
  await expect(steps).toContainText("Reading the wall's plan.");
  await expect(steps).toContainText("/lab/wall.md");
  await expect(steps).not.toContainText("I look for a brush first."); // try 2's

  await block(page).getByRole("button", { name: "Only problems" }).click();
  await expect(steps).toContainText("paint --coat 1");
  await expect(steps.getByRole("img", { name: "failed" })).toHaveCount(1);
  await expect(steps).toContainText("There is no brush, so I stop here.");
  await expect(steps).not.toContainText("/lab/wall.md");
  await expect(steps).not.toContainText("Reading the wall's plan.");

  await block(page).getByRole("button", { name: "Only problems" }).click();
  await expect(steps).toContainText("/lab/wall.md");
  await page.waitForTimeout(4000); // longer than the live feed's own poll: an ended try is not asked for again
  expect(feeds.map((f) => new URLSearchParams(f).get("try")).sort()).toEqual(["1", "3"]);
});

test("a past run opens from History with its steps, and one with none saved says so and links its log", async ({ page }) => {
  await onRealHub(page);
  await page.goto("/next/?view=history");
  await page.getByRole("list", { name: "Runs" }).getByText("The first night").click();
  await page.getByRole("listitem").filter({ hasText: "Hang the door" }).getByRole("button", { name: "Details" }).click();
  await expect(page.getByRole("region", { name: "Run", exact: true }).getByRole("heading", { name: "Hang the door" })).toBeVisible();
  await expect(block(page).getByTestId("who-program")).toHaveText("Claude Code");
  await expect(block(page).getByTestId("try-meta")).toContainText("15 min");
  await block(page).getByRole("button", { name: /^Try 1/ }).click();
  await expect(block(page).getByRole("list", { name: "Steps of try 1" })).toContainText("Hanging the door.");
  if (SHOTS !== undefined) await page.getByRole("region", { name: "Run", exact: true }).screenshot({ path: join(SHOTS, "past-run.png") });

  await page.getByRole("listitem").filter({ hasText: "Sweep the floor" }).getByRole("button", { name: "Details" }).click();
  await expect(page.getByRole("region", { name: "Run", exact: true }).getByRole("heading", { name: "Sweep the floor" })).toBeVisible();
  await expect(block(page)).toContainText("No steps were saved for this try."); // it failed, so it is open already
  await expect(block(page).getByRole("link", { name: "Open the log" })).toHaveAttribute("href", /3\.log/);
});

test("while a worker runs, the live feed is its try's line, and the failed tries stand below it", async ({ page, request }) => {
  await request.post("/api/__restore"); // the fixture hub: demo/board#5 runs its third try
  await page.goto("/next/?view=run&t=demo%2Fboard%235");
  const tries = block(page).getByTestId("try");
  await expect(tries).toHaveCount(3);
  await expect(tries.first().getByTestId("try-end")).toHaveText("running");
  await expect(tries.first().getByRole("log", { name: "Live feed" })).toBeVisible();
  await expect(tries.first().getByRole("button", { name: /^Try 3/ })).toHaveCount(0);
  await expect(tries.nth(1).getByRole("button", { name: /^Try 2/ })).toHaveAttribute("aria-expanded", "true");
  await expect(tries.nth(1)).toContainText("No steps were saved for this try.");
  if (SHOTS !== undefined) await block(page).screenshot({ path: join(SHOTS, "running.png") });
});

for (const width of [1440, 375]) {
  test(`the block fits at ${String(width)} px with three tries and one open`, async ({ page }) => {
    await onRealHub(page);
    await page.setViewportSize({ width, height: 900 });
    await page.goto(ticket);
    await expect(block(page).getByRole("list", { name: "Steps of try 3" })).toBeVisible();
    await expect(block(page).getByTestId("try")).toHaveCount(3);
    expect(await block(page).evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(0);
    await block(page).scrollIntoViewIfNeeded();
    if (SHOTS !== undefined) {
      await page.screenshot({ path: join(SHOTS, `panel-${String(width)}.png`) });
      await block(page).screenshot({ path: join(SHOTS, `block-${String(width)}.png`) });
    }
  });
}
