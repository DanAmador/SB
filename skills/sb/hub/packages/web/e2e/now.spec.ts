import { execFileSync, spawn, type ChildProcess } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { expect, test, type Locator, type Page } from "@playwright/test";
import { addLinks, routeOf, type LinkContext } from "@sb-hub/contract";

const FIX = join(import.meta.dirname, "../../contract/fixtures");
const recorded = (name: string): unknown => JSON.parse(readFileSync(join(FIX, name), "utf8"));
/** The programs a real hub installed, with the model each runs per size. */
const INSTALLED = (recorded("state.json") as { body: { installed: Record<string, unknown> } }).body.installed;
/** The notes a real hub put on a ticket in its checks and on one in its second pass. */
const STAGES = (recorded("night/state.json") as { queue: { items: { stages?: { state: string; note: string }[] }[] } }).queue.items.flatMap((i) => i.stages ?? []);
const noteOf = (state: string): string => STAGES.find((x) => x.state === state)?.note ?? "";

// a route still fetching when its test ends would fail the next one
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

/** No run is live and the queue holds only a close-off job, as between runs; today has one run done and one short. */
async function between(page: Page): Promise<void> {
  await page.route("**/api/state", async (route) => {
    const res = await route.fetch();
    const s = (await res.json()) as { now: number; queue: { night: string | null; items: Record<string, unknown>[] } };
    // every link of a real item, all null: a job has no ticket, map or report
    const links = Object.fromEntries(Object.keys(s.queue.items[0]?.links ?? {}).map((k) => [k, null]));
    s.queue.night = null;
    s.queue.items = [
      // queued with no run live: it waits for Start
      { ...s.queue.items.find((i) => i.state === "queued"), night: undefined, waits: undefined },
      {
        key: "job:close-off", kind: "job", agent: null, state: "queued", note: "waits until 09:00", commit: null, tries: 0, started: null, ended: null,
        model: "sonnet", project: "/demo", repo: "/demo", prompt: "close the night", hash: "abc", name: "close-off", title: "Close off the night", close_off: true,
        created: s.now - 3000, not_before: s.now + 3600, waits: { kind: "time", with: null, text: "starts at 09:00" }, links,
      },
    ];
    await route.fulfill({ response: res, json: s });
  });
  await page.route("**/api/runs?*", async (route) => {
    const res = await route.fetch({ url: route.request().url().replace(/since=[\d.]+/, "since=0") });
    const page_ = (await res.json()) as { runs: Record<string, unknown>[] };
    const base = page_.runs[0];
    if (base === undefined) throw new Error("the fixture has no run to copy");
    const t = Date.now() / 1000;
    const runs = [
      { ...base, key: "demo/board#7", title: "Show who runs what", outcome: "done", reason: "", started: t - 1200, ended: t - 600 },
      { ...base, key: "other/site#4", title: "Check the shop's checkout", outcome: "failed", reason: "check failed", started: t - 900, ended: t - 300 },
    ];
    await route.fulfill({ response: res, json: { runs, total: 2, offset: 0, limit: 200 } });
  });
}

test("with no run live, the Now panel still shows the queued job and today's runs, and folds away", async ({ page }) => {
  await between(page);
  await page.goto("/next/?rt=running");
  await expect(page.getByTestId("run-head")).toContainText("No run is live");
  // the waiting close-off is nearly always there: the run head does not name it
  await expect(page.getByTestId("outside-run")).toHaveCount(0);
  const panel = page.getByRole("complementary", { name: "Now and next" });
  await expect(page.getByTestId("run-running")).toContainText("No worker is running.");
  // Run has its own tabs for what the panel lists: the panel is Home's
  await expect(panel).toHaveCount(0);
  await page.goto("/next/");
  const queued = panel.getByRole("region", { name: "Queued" });
  // the close-off is one quiet line under the queue, not an item in it
  await expect(queued.getByRole("listitem")).toHaveCount(1);
  await expect(queued.getByRole("listitem").first()).toContainText("waits for Start");
  await expect(queued).not.toContainText("Close off the night");
  await expect(queued.getByTestId("close-off-next")).toHaveText(/^Morning note at /);
  const clock = panel.getByTestId("today-clock");
  await expect(clock.locator("[data-outcome=done]")).toHaveCount(1);
  await expect(clock.locator("[data-outcome=short]")).toHaveCount(1);
  // the two runs overlap, so they sit side by side
  const [a, b] = await Promise.all([clock.locator("[data-outcome=done]").boundingBox(), clock.locator("[data-outcome=short]").boundingBox()]);
  expect(a && b && Math.abs(a.x - b.x) > 10).toBe(true);
  await page.screenshot({ path: test.info().outputPath("now-1440.png") });

  // a block opens its run in History
  await clock.locator("[data-outcome=short]").click();
  await expect(page).toHaveURL(/view=history/);
  await expect(page).toHaveURL(/run=other%2Fsite%234/);

  // folded, it stays folded after a reload, with the count on its button
  await panel.getByRole("button", { name: "Hide Now" }).click();
  await expect(panel.getByRole("region", { name: "Queued" })).toHaveCount(0);
  await page.reload();
  await panel.getByRole("button", { name: "Show Now: 1 queued" }).click();
  await expect(panel.getByRole("region", { name: "Queued" })).toContainText("Morning note at");
});

test("on a phone the Now panel is a fold on History", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 800 });
  await between(page);
  await page.goto("/next/?view=history");
  await expect(page.getByRole("complementary", { name: "Now and next" })).toHaveCount(0);
  const fold = page.getByTestId("now-panel");
  await expect(fold.locator(":scope > summary")).toContainText("Now1 queued");
  await expect(fold.getByRole("region", { name: "Queued" })).toContainText("Morning note at");
  await fold.locator(":scope > summary").click();
  await expect(fold.getByRole("region", { name: "Queued" })).toBeHidden();
  await page.screenshot({ path: test.info().outputPath("now-375.png"), fullPage: true });
});

/** A worker on Codex and one on Claude, and two tickets in their checks, one of them on Antigravity. */
async function running(page: Page): Promise<void> {
  await page.request.post("/api/__between");
  await page.route("**/api/state", async (route) => {
    const res = await route.fetch();
    const s = (await res.json()) as { installed: Record<string, unknown>; queue: { items: Record<string, unknown>[] } };
    s.installed = { ...s.installed, codex: INSTALLED.codex, agy: INSTALLED.agy };
    const more: Record<string, Record<string, unknown>> = {
      "demo/board#5": { runner: "codex", model: "opus" },
      "demo/board#8": { model: "sonnet" },
      "other/site#3": { model: "sonnet" },
      "other/site#5": { runner: "agy", model: "sonnet", state: "checking", note: noteOf("checking") },
      "demo/board#4": { runner: "main", model: "opus", note: noteOf("review") },
    };
    s.queue.items = s.queue.items.map((i) => ({ ...i, ...more[String(i.key)] }));
    await route.fulfill({ response: res, json: s });
  });
}

for (const width of [1440, 375]) {
  test(`each running row and row in checks says model, program, state and time, at ${String(width)} px`, async ({ page }) => {
    await page.setViewportSize({ width, height: width < 500 ? 800 : 900 });
    await running(page);
    await page.goto("/next/?rt=running");
    const list = page.getByRole("list", { name: "Running now" });
    const checks = page.getByTestId("run-checks").getByRole("list");
    await expect(list.locator(":scope > li")).toHaveCount(3);
    await expect(checks.locator(":scope > li")).toHaveCount(2);
    const reads = async (key: string, model: string, program: string, state: string, time: RegExp, doing: string | RegExp): Promise<void> => {
      const row = list.or(checks).locator(`:scope > li[data-key='${key}']`);
      await expect(row.getByTestId("who-model")).toHaveText(model);
      await expect(row.getByTestId("who-program")).toHaveText(program);
      await expect(row.getByTestId("row-state")).toHaveText(state);
      await expect(row.getByTestId("row-meta")).toHaveText(time);
      await expect(row.getByTestId("row-doing")).toContainText(doing);
    };
    await reads("demo/board#5", "gpt-6.3-astra", "Codex", "running", /^codex · \d+ min · try 3 of 5$/, "running the tests");
    await reads("demo/board#8", "sonnet", "Claude Code", "running", /^main · \d+ min$/, "reading the usage file");
    await reads("other/site#5", "gemini-4-neon-medium", "Antigravity", "in checks", /^agy · \d+ min$/, "its worker ended; its checks run");
    await reads("demo/board#4", "opus", "Claude Code", "in checks", /^main · \d+ min$/, "the review runs on main");
    // Report and Log are in the ticket panel; a worker's row keeps Message
    await expect(list.getByRole("link", { name: /^(Report|Review|Log)$/ })).toHaveCount(0);
    await expect(list.locator(":scope > li[data-key='demo/board#5']").getByRole("button", { name: /^Message the worker on/ })).toBeVisible();
    // no label is cut off
    const cut = await list.locator("[data-testid=who-model], [data-testid=who-program], [data-testid=row-state], [data-testid=row-meta]").evaluateAll((all) => {
      const edge = (e: Element): DOMRect => (e.closest("ul") as Element).getBoundingClientRect();
      return all.filter((e) => e.scrollWidth > e.clientWidth + 1 || e.getBoundingClientRect().right > edge(e).right + 1).map((e) => e.textContent);
    });
    expect(cut).toEqual([]);
    // tall enough that the whole list is on screen, clear of the sticky header
    await page.setViewportSize({ width, height: 1300 });
    await list.screenshot({ path: test.info().outputPath(`running-${String(width)}.png`) });
    await page.request.post("/api/__restore");
  });
}

/** The queued rows against a real hub (queue_hub.py): its own queue, tickets, move, remove and add. */
test.describe("a queued row's Run next and Remove", () => {
  // each test builds its own vault through sbmap and starts a hub on it: 60 s ran out at load 120 (2026-12-23)
  test.describe.configure({ timeout: 180_000 });
  const ctx: LinkContext = { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} };
  let home = "";
  let url = "";
  let hub: ChildProcess | null = null;

  interface Queued { version: number; maps: string[]; items: { key: string; kind: string; state: string; agent: string | null }[] }
  const queueOf = async (): Promise<Queued> => ((await (await fetch(`${url}/api/state`)).json()) as { queue: Queued }).queue;
  const send = async (path: string, body: Record<string, unknown>): Promise<void> => {
    const r = await fetch(`${url}${path}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    expect(r.status, await r.clone().text()).toBe(200);
  };
  const order = async (): Promise<string[]> => (await queueOf()).items.filter((i) => i.state === "queued").map((i) => i.key);
  const START = ["queue/lab#1", "queue/lab#2", "queue/lab#3", "queue/lab#4", "queue/shed#5"];

  test.beforeEach(async ({ page }) => {
    home = mkdtempSync(join(tmpdir(), "sb-queue-"));
    const env = { ...process.env, SB_HUB_HOME: join(home, "hub"), SB_VAULT: join(home, "Vault"), SB_HUB_NOTIFY: "0", PATH: `/opt/homebrew/bin:${process.env.PATH ?? ""}` };
    for (const k of ["SB_HUB_PORT", "SB_HUB_AGENT", "SB_HUB_PARENT", "SB_HUB_QUEUE"]) Reflect.deleteProperty(env, k);
    const port = execFileSync(process.execPath, ["-e", "const s=require('net').createServer().listen(0,'127.0.0.1',()=>{process.stdout.write(String(s.address().port));s.close()})"], { encoding: "utf8" });
    url = `http://127.0.0.1:${port}`;
    const proc = spawn("python3", [join(import.meta.dirname, "queue_hub.py"), port], { env, stdio: ["ignore", "pipe", "inherit"] });
    hub = proc;
    const first = await new Promise<string>((ok) => { createInterface({ input: proc.stdout }).once("line", ok); });
    expect(first).toBe(`sb hub on ${url}`);
    await send("/api/queue/set", { keys: START, version: null });
    // the hub starts what others wait on first: put it second, so the tests take a ticket from the middle
    await send("/api/queue/move", { key: "queue/lab#2", to: 1, version: null });
    expect(await order()).toEqual(START);
    await page.route("**/api/**", async (route) => {
      const req = route.request();
      const at = new URL(req.url());
      const r = await fetch(`${url}${at.pathname}${at.search}`, { method: req.method(), headers: { "Content-Type": "application/json" }, ...(req.method() === "POST" ? { body: req.postData() ?? "{}" } : {}) });
      const name = routeOf(req.method(), at.pathname);
      const type = r.headers.get("content-type") ?? "";
      if (name === undefined || !type.startsWith("application/json")) await route.fulfill({ status: r.status, contentType: type, body: Buffer.from(await r.arrayBuffer()) });
      else await route.fulfill({ status: r.status, json: addLinks(name, await r.json(), ctx) });
    });
  });

  test.afterEach(async ({ page }) => {
    await page.unrouteAll({ behavior: "ignoreErrors" });
    // the hub writes into its home while it shuts down: wait for it before removing the folder
    const proc = hub;
    if (proc !== null && proc.exitCode === null && proc.signalCode === null) {
      const gone = new Promise<void>((ok) => { proc.once("exit", () => { ok(); }); });
      proc.kill();
      await Promise.race([gone, new Promise<void>((ok) => { setTimeout(ok, 5000); })]);
    }
    if (home !== "") rmSync(home, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
  });

  const rowsOf = async (page: Page): Promise<Locator> => {
    await page.goto("/next/?rt=queue");
    const list = page.getByRole("region", { name: "Queued" }).getByRole("list").first();
    await expect(list.locator(":scope > li")).toHaveCount(5);
    await expect(list).toContainText("Lay the base");
    return list;
  };
  const press = async (list: Locator, key: string, name: RegExp): Promise<void> => {
    const row = list.locator(`:scope > li[data-key='${key}']`);
    await row.hover();
    await row.getByRole("button", { name }).click();
  };
  const toast = (page: Page, words: string): Locator => page.getByRole("status").filter({ hasText: words });

  test("Run next puts a ticket first, or says what it still waits for", async ({ page }) => {
    const list = await rowsOf(page);
    const next = (key: string): Locator => list.locator(`:scope > li[data-key='${key}']`).getByRole("button", { name: /^Run next/ });
    await expect(next("queue/lab#1")).toHaveCount(0);
    // hidden until the row is hovered or has the focus
    const buttons = next("queue/lab#3").locator("..");
    await expect(buttons).toHaveCSS("opacity", "0");
    await next("queue/lab#3").focus();
    await expect(buttons).toHaveCSS("opacity", "1");
    await list.locator(":scope > li[data-key='queue/lab#3']").hover();
    await page.screenshot({ path: test.info().outputPath("queued-hover-1440.png") });

    await press(list, "queue/lab#3", /^Run next/);
    await expect(toast(page, "Runs next.")).toBeVisible();
    await expect(list.locator(":scope > li").first()).toHaveAttribute("data-key", "queue/lab#3");
    expect((await order())[0]).toBe("queue/lab#3");

    // Hang the door waits on Build the wall: the hub keeps it behind, and the page says so
    await press(list, "queue/lab#4", /^Run next/);
    await expect(toast(page, "it still waits for Build the wall.")).toBeVisible();
    expect(await order()).toEqual(["queue/lab#3", "queue/lab#1", "queue/lab#2", "queue/lab#4", "queue/shed#5"]);

    // the hub keeps maps in their order: the other map's ticket gets only to the front of its own
    await press(list, "queue/shed#5", /^Run next/);
    await expect(toast(page, "it still waits for the map The queue lab.")).toBeVisible();
  });

  test("Run next is tried once more when the queue changed under it", async ({ page }) => {
    const list = await rowsOf(page);
    let moves = 0;
    await page.route("**/api/queue/move", async (route) => {
      moves += 1;
      if (moves === 1) await send("/api/queue/pause", { paused: true });
      await route.fallback();
    });
    await press(list, "queue/lab#3", /^Run next/);
    await expect(toast(page, "Runs next.")).toBeVisible();
    expect(moves).toBe(2);
    expect((await order())[0]).toBe("queue/lab#3");
  });

  test("Remove takes a ticket out, and Undo puts it back at its place", async ({ page }) => {
    const list = await rowsOf(page);
    await press(list, "queue/lab#2", /^Remove from the queue/);
    await expect(toast(page, "Removed from the queue. 1 queued ticket waits on it.")).toBeVisible();
    await expect(list.locator(":scope > li[data-key='queue/lab#2']")).toHaveCount(0);
    expect(await order()).not.toContain("queue/lab#2");
    await page.getByRole("button", { name: "Undo" }).click();
    await expect(toast(page, "Queued again in its place.")).toBeVisible();
    await expect(list.locator(":scope > li").nth(1)).toHaveAttribute("data-key", "queue/lab#2");
    expect(await order()).toEqual(START);
  });

  test("Undo puts back a map that Remove emptied, and the account on the row", async ({ page }) => {
    await send("/api/queue/move_map", { map: "queue/shed", to: 0, version: null });
    const before = await order();
    expect(before[0]).toBe("queue/shed#5");
    const list = await rowsOf(page);
    await press(list, "queue/shed#5", /^Remove from the queue/);
    await expect(toast(page, "Removed from the queue.")).toBeVisible();
    expect((await queueOf()).maps).toEqual(["queue/lab"]);
    await page.getByRole("button", { name: "Undo" }).click();
    await expect(toast(page, "Queued again in its place.")).toBeVisible();
    expect(await order()).toEqual(before);
  });

  test("a job's row has Remove only", async ({ page }) => {
    execFileSync("git", ["init", "-q", join(home, "Vault")]); // a job runs in a checkout
    await send("/api/queue/job", { project: join(home, "Vault"), prompt: "Tidy the shed", name: "tidy" });
    const job = (await queueOf()).items.find((i) => i.kind === "job")?.key ?? "";
    await page.goto("/next/?rt=queue");
    const list = page.getByRole("region", { name: "Queued" }).getByRole("list").first();
    const row = list.locator(`:scope > li[data-key='${job}']`);
    await row.hover();
    await expect(row.getByRole("button", { name: /^Run next/ })).toHaveCount(0);
    await row.getByRole("button", { name: /^Remove from the queue/ }).click();
    await expect(toast(page, "Job removed.")).toBeVisible();
    expect(await order()).toEqual(START);
  });

  test.describe("on a touch screen", () => {
    test.use({ viewport: { width: 375, height: 800 }, hasTouch: true, isMobile: true });

    test("the buttons show with no hover", async ({ page }) => {
      const list = await rowsOf(page);
      const b = list.locator(":scope > li[data-key='queue/lab#3']").getByRole("button", { name: /^Run next/ });
      await expect(b.locator("..")).toHaveCSS("opacity", "1");
      await list.screenshot({ path: test.info().outputPath("queued-375.png") });
      await b.tap();
      await expect(toast(page, "Runs next.")).toBeVisible();
    });
  });
});
