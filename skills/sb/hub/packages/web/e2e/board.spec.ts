import { readFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page, type Locator } from "@playwright/test";
import { addLinks } from "@sb-hub/contract";

// Tests share one fixture hub; they run one after another, in this order (the config has one worker). Not "serial": there
// one failure runs the whole file again from the top, so on a loaded machine one slow test cost 24 others their run and
// the check its 20 minutes (2026-12-23). Here only the test that failed runs again.
test.describe.configure({ mode: "default" });

const queuedKeys = async (page: Page): Promise<string[]> => {
  const state = (await (await page.request.get("/api/state")).json()) as { queue: { items: { key: string; state: string }[] } };
  return state.queue.items.filter((i) => i.state === "queued").map((i) => i.key);
};

/** Opens one of the Run view's own tabs. */
const runTab = async (page: Page, name: "Flow" | "Running" | "Maps" | "Queue"): Promise<void> => {
  await page.getByRole("tablist", { name: "Run" }).getByRole("tab", { name: new RegExp(`^${name}`) }).click();
};

// the hub keeps the seen marks, so every test starts with none. The graph tests below were written for the 15-minute
// columns, which are the Horizontal setting; Vertical has its own test ("the graph runs time down"), Steps, the default, flow.spec.ts.
test.beforeEach(async ({ request, page }) => {
  await request.post("/api/__reset-seen");
  await page.addInitScript(() => { if (!sessionStorage.getItem("vertical-test")) localStorage.setItem("sbhub.graphLayout", "horizontal"); });
});

test.describe("The run's graph, the Vertical setting", () => {
  test.beforeEach(async ({ request, page }) => {
    await request.post("/api/__restore");
    await request.post("/api/__job");
    await page.addInitScript(() => { if (sessionStorage.getItem("vertical-test") === null) localStorage.setItem("sbhub.graphLayout", "timeline"); sessionStorage.setItem("vertical-test", "1"); });
  });
  test.afterEach(async ({ request }) => {
    await request.post("/api/__restore");
  });

  test("the graph runs time down: a column per project, a box per ticket, the now line across, one Done box; Horizontal in Settings switches to 15-minute columns", async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(String(e)));
    await page.goto("/next/?view=run");
    const night = page.getByTestId("night-graph");
    await expect(night).toBeVisible();
    for (const p of ["demo", "other"]) await expect(night.locator(".react-flow__node-head", { hasText: p })).toBeVisible();
    await expect(night.locator(".react-flow__node-box")).toHaveCount(8);
    await expect(night.locator(".react-flow__node-now")).toHaveCount(1);
    await expect(night.getByTestId("night-done")).toContainText("of 8 finished");
    await expect(night.getByTestId("night-bar")).toHaveCount(0);
    // the now line lies across: wider than tall
    const now = await night.locator(".react-flow__node-now").boundingBox();
    expect(now && now.width > now.height).toBe(true);
    // the Settings choice switches to the 15-minute columns
    await page.getByRole("button", { name: /settings/i }).click();
    await page.getByRole("radio", { name: /horizontal/i }).click();
    await page.keyboard.press("Escape");
    await expect(night.getByTestId("night-bar")).toHaveCount(8);
    expect(errors).toEqual([]);
  });
});

test("Run shows one row per worker run, the silent one amber, never a chat session", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  await page.goto("/next/?rt=running");
  await expect(page.getByRole("tab", { name: /^Run\b/ })).toHaveAttribute("aria-selected", "true");
  const runs = page.getByRole("list", { name: "Running now" });
  await expect(runs.getByRole("listitem")).toHaveCount(3);
  // the silent one first, amber, with its last action and when
  const silent = runs.getByRole("listitem").first();
  await expect(silent).toContainText("Read the accounts' usage");
  await expect(silent.getByRole("img", { name: "no report for 5 minutes or more" })).toBeVisible();
  await expect(silent).toContainText("reading the usage file");
  const busy = runs.getByRole("listitem").filter({ hasText: "running the tests" });
  await expect(busy).toContainText("running the tests");
  // 12 min when the fixture hub starts; a loaded machine can take minutes to reach this test (13 and 20 min seen)
  await expect(busy).toContainText(/(1[2-9]|[2-5]\d) min\b/);
  await expect(busy).toContainText("opus");
  await expect(busy).toContainText("try 3 of 5"); // its third try, after two failed ones
  await expect(busy.getByRole("link", { name: "Run the board against the real hub" })).toHaveAttribute("href", "obsidian://open?path=%2Fvault%2Fdemo%2Fboard%2Fissues%2F5.md");
  // your chat session is not a run
  await expect(page.getByRole("list", { name: "Running now" }).getByText("Charting the board")).toHaveCount(0);
  // Home's count is the page's alarm: a question, a failed run, an account
  await expect(page.getByRole("tab", { name: /^Home/ })).toContainText("3");
  // a row opens the ticket's panel, with Message and Stop
  await busy.getByRole("button", { name: "Show details" }).click();
  const sheet = page.getByRole("dialog");
  await expect(sheet.getByRole("link", { name: "Open in Obsidian" }).first()).toHaveAttribute("href", /^obsidian:/);
  await expect(sheet.getByRole("link", { name: "Map" })).toHaveAttribute("href", /^obsidian:/);
  // the worker's log is here, not on its row
  await expect(sheet.getByRole("link", { name: "Log", exact: true })).toHaveAttribute("href", /^obsidian:\/\/open\?path=%2Fvault%2Fruns%2F2026-11-13-board%2F5\.log$/);
  await expect(sheet.getByRole("button", { name: "Message" })).toBeVisible();
  await expect(sheet.getByRole("button", { name: "Stop" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(sheet).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("a stuck worker's run row shows the amber dot and the reason; a click opens its Live block", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  await page.goto("/next/?rt=running");
  const row = page.getByRole("list", { name: "Running now" }).getByRole("listitem").filter({ hasText: "writing the copy" });
  await expect(row.getByRole("img", { name: "looks stuck" })).toBeVisible();
  await expect(row.getByTestId("stuck")).toHaveText("Stuck: ran the same command 3 times in a row: pnpm build");
  // Run's own list is the one place it shows: the Now panel is not on Run
  await expect(page.getByRole("complementary", { name: "Now and next" })).toHaveCount(0);
  await row.getByTestId("stuck").click();
  await expect(page).toHaveURL(/[?&]t=other%2Fsite%233/);
  await expect(page.getByRole("dialog").getByRole("region", { name: "Live" })).toBeVisible();
  expect(errors).toEqual([]);
});

test("the panel's Stop asks why, confirms and calls the stop route; no message is sent", async ({ page }) => {
  // a retry after a slow first try finds the earlier stop still recorded
  await page.request.post("/api/__restore");
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  await page.request.post("/api/__restore"); // a retry starts clean: the first try may have posted the stop
  await page.goto("/next/?rt=running");
  const row = page.getByRole("list", { name: "Running now" }).getByRole("listitem").filter({ hasText: "writing the copy" });
  await row.getByRole("button", { name: "Show details" }).click();
  const sheet = page.getByRole("dialog");
  await sheet.getByRole("button", { name: "Stop" }).click();
  // no reason: it asks for one and posts nothing
  await sheet.getByRole("button", { name: "Stop…" }).click();
  await expect(sheet.getByText("Say why first.")).toBeVisible();
  await sheet.getByLabel("Why it stops").fill("it edits the wrong checkout");
  await sheet.getByRole("button", { name: "Stop…" }).click();
  await expect(sheet.getByText("Stop this worker now: “it edits the wrong checkout”?", { exact: false })).toBeVisible();
  // Cancel posts nothing
  await sheet.getByRole("button", { name: "Cancel" }).first().click();
  expect(await (await page.request.get("/api/__stops")).json()).toEqual([]);
  await sheet.getByRole("button", { name: "Stop…" }).click();
  await sheet.getByRole("button", { name: "Yes, stop it" }).click();
  await expect(sheet.getByText("Stopping, by you: it edits the wrong checkout")).toBeVisible();
  await expect(sheet.getByRole("button", { name: "Stop", exact: true })).toHaveCount(0);
  await expect(sheet.getByRole("button", { name: "Message" })).toBeVisible();
  expect(await (await page.request.get("/api/__stops")).json()).toEqual([{ key: "other/site#3", reason: "it edits the wrong checkout" }]);
  // the old stop sentence is not sent as a message any more
  const st = (await (await page.request.get("/api/state")).json()) as { messages: Record<string, { to: string }> };
  expect(Object.values(st.messages).filter((m) => m.to === "other/site#3")).toEqual([]);
  expect(errors).toEqual([]);
});

test.describe("The run's graph", () => {
  test.beforeEach(async ({ request }) => {
    await request.post("/api/__restore");
    await request.post("/api/__job");
  });
  test.afterEach(async ({ request }) => {
    await request.post("/api/__restore");
  });
  const night = (page: Page) => page.getByTestId("night-graph");
  const maps = (page: Page) => page.getByRole("group", { name: "Maps" });
  const box = (page: Page, name: RegExp) => night(page).getByRole("button", { name });

  test("Everything shows the run as one timeline: a column per project, a chip per map, the now line and one Done box", async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(String(e)));
    await page.goto("/next/?view=run");
    await expect(night(page)).toBeVisible();
    for (const f of ["The demo board", "The shop site", "Jobs"]) await expect(maps(page).getByText(f, { exact: true })).toBeVisible();
    for (const p of ["demo", "other"]) await expect(night(page).getByTestId("night-band").filter({ hasText: p })).toBeVisible();
    await expect(night(page).getByTestId("night-now")).toHaveCount(1);
    await expect(night(page).getByTestId("night-done")).toContainText("of 8 finished");
    await expect(page.getByTestId("head-counts")).toHaveText("1 done · 3 running · 1 in checks · 1 next · 2 fell short");
    await expect(night(page).getByTestId("night-bar")).toHaveCount(8);
    // a ticket the run never queued is not there
    await expect(night(page).getByText("Draw the shop window")).toHaveCount(0);
    await expect(night(page).getByText("Draw the header")).toHaveCount(0);
    // the queued one has its place, drawn dashed below now; an arrow crosses from the demo board to the shop site,
    // and each project's last ticket points at Done
    await expect(box(page, /Show the queue in order.*Queued 1/)).toBeVisible();
    await expect(box(page, /Show the queue in order/)).toHaveClass(/border-dashed/);
    await expect(night(page).getByTestId("night-arrow")).toHaveCount(1 + 2);
    // the graph is the Run view's first tab
    await expect(page.getByRole("tablist", { name: "Run" }).getByRole("tab", { name: /^Flow/ })).toHaveAttribute("aria-selected", "true");
    // any box opens the ticket's panel
    await box(page, /Run the board against the real hub/).click();
    await expect(page.getByRole("dialog")).toBeVisible();
    await expect(page).toHaveURL(/t=demo%2Fboard%235/);
    await page.keyboard.press("Escape");
    // a map chip hides that map's boxes and its arrows; pressed again they come back
    const chip = maps(page).getByRole("button", { pressed: true }).filter({ hasText: "The shop site" });
    await chip.click();
    await expect(night(page).getByTestId("night-bar")).toHaveCount(6);
    await expect(night(page).getByTestId("night-arrow")).toHaveCount(1);
    await maps(page).getByRole("button", { pressed: false }).filter({ hasText: "The shop site" }).click();
    await expect(night(page).getByTestId("night-bar")).toHaveCount(8);
    expect(errors).toEqual([]);
  });

  test("the graph is 15-minute columns: clocks 15 minutes apart, the now line upright, a running bar ending on it, a click on a bar opening its sheet", async ({ page }) => {
    await page.goto("/next/?view=run");
    await expect(night(page).getByTestId("night-bar")).toHaveCount(8);
    // the clocks along the top are a quarter hour apart, left to right
    const ats = await night(page).getByTestId("night-clock").evaluateAll((els) => els.map((e) => Number(e.getAttribute("data-at"))));
    expect(ats.length).toBeGreaterThan(1);
    for (let n = 1; n < ats.length; n += 1) expect((ats[n] ?? 0) - (ats[n - 1] ?? 0)).toBe(900);
    const first = await night(page).getByTestId("night-clock").first().boundingBox();
    const second = await night(page).getByTestId("night-clock").nth(1).boundingBox();
    expect(second?.x ?? 0).toBeGreaterThan(first?.x ?? 0);
    // the now line stands up
    const line = night(page).getByTestId("night-now");
    const running = night(page).getByTestId("night-bar").filter({ hasText: "Run the board against the real hub" });
    // a running ticket's bar ends at it: both are measured again together, since the graph can scroll between two reads
    await expect(async () => {
      const [at, bar] = [await line.boundingBox(), await running.boundingBox()];
      expect(Math.abs((bar?.x ?? 0) + (bar?.width ?? 0) - (at?.x ?? 0))).toBeLessThanOrEqual(3);
    }).toPass({ timeout: 20_000 });
    const now = await line.boundingBox();
    expect(now?.height ?? 0).toBeGreaterThan(50);
    expect(now?.width ?? 99).toBeLessThan(6);
    // the view opens with the now line a third of the way across
    const frame = await night(page).boundingBox();
    expect(Math.abs((now?.x ?? 0) - (frame?.x ?? 0) - (frame?.width ?? 0) / 3)).toBeLessThanOrEqual(frame === null ? 0 : frame.width * 0.1);
    // a title cut to fit shows whole on hover, with the agent on it; a click opens the ticket's sheet
    await expect(running).toHaveAttribute("title", /^Run the board against the real hub\n/);
    await running.click();
    await expect(page.getByRole("dialog")).toBeVisible();
    await expect(page).toHaveURL(/t=demo%2Fboard%235/);
    await page.keyboard.press("Escape");
  });

  test("the clocks stay at the top and the project names at the left while the graph scrolls", async ({ page }) => {
    await page.goto("/next/?view=run");
    const clock = night(page).getByTestId("night-clock").first();
    const band = night(page).getByTestId("night-band").first().getByText("demo", { exact: true });
    await expect(night(page).getByTestId("night-bar")).toHaveCount(8);
    // measured from the graph's own box: a line drawn above it later (a slow poll, under load) moves the whole graph,
    // not the clocks inside it (2026-11-27: off by 24 px on a page that drew late, twice in a row)
    const at = async (): Promise<{ y: number; x: number }> => {
      const [c, b, g] = await Promise.all([clock.boundingBox(), band.boundingBox(), night(page).boundingBox()]);
      return { y: (c?.y ?? 0) - (g?.y ?? 0), x: (b?.x ?? 0) - (g?.x ?? 0) };
    };
    const { y: top, x: left } = await at();
    await night(page).evaluate((el) => { el.scrollTo({ top: 1000, left: 1000 }); });
    await expect.poll(async () => night(page).evaluate((el) => el.scrollLeft > 0)).toBe(true); // it scrolled: the graph is wider than its box
    await expect.poll(async () => Math.abs((await at()).y - top)).toBeLessThan(2);
    await expect.poll(async () => Math.abs((await at()).x - left)).toBeLessThan(2);
  });

  test("picking a project leaves only its frames", async ({ page }) => {
    await page.goto("/next/?project=other");
    await expect(maps(page).getByText("The shop site", { exact: true })).toBeVisible();
    await expect(maps(page).getByText("The demo board", { exact: true })).toHaveCount(0);
    await expect(maps(page).getByText("Jobs", { exact: true })).toHaveCount(0);
    // the head counts the whole run; the project's own counts are on Maps
    await expect(page.getByTestId("head-counts")).toHaveText("1 done · 3 running · 1 in checks · 1 next · 2 fell short");
    await page.goto("/next/?project=other&rt=maps");
    await expect(page.getByTestId("night-line")).toContainText("1 running · 1 fell short");
    await page.goto("/next/?project=demo");
    await expect(maps(page).getByText("The demo board", { exact: true })).toBeVisible();
    await expect(maps(page).getByText("Jobs", { exact: true })).toBeVisible();
    await expect(maps(page).getByText("The shop site", { exact: true })).toHaveCount(0);
  });

  test("a finished box shows its outcome and opens its report; a map chip's arrow picks the map", async ({ page }) => {
    await page.goto("/next/?view=run");
    const done = night(page).getByTestId("night-bar").filter({ hasText: "Wait on the shop's fonts" });
    await expect(done).toContainText("Done");
    await expect(done.getByRole("link", { name: "Report" })).toHaveAttribute("href", /^obsidian:\/\/open\?path=/);
    await expect(night(page).getByTestId("night-bar").filter({ hasText: "Fix the sheet's focus" })).toContainText("Fell short");
    await page.getByRole("button", { name: "Open the map The demo board" }).click();
    await expect(page).toHaveURL(/map=demo%2Fboard/);
    await expect(page.getByTestId("map-graph")).toBeVisible();
    await expect(night(page)).toHaveCount(0);
  });

  test("at 375 px the list is grouped by map and nothing scrolls sideways", async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 800 });
    await page.goto("/next/?view=run");
    await expect(page.getByTestId("night-list").getByRole("region", { name: "The demo board" })).toBeVisible();
    await expect(page.getByTestId("night-list").getByRole("region", { name: "The shop site" }).getByRole("listitem")).toHaveCount(2);
    await expect(page.getByTestId("night-list").getByRole("region", { name: "Jobs" }).getByRole("listitem")).toHaveCount(1);
    await expect(night(page)).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    const dir = process.env.SB_SHOTS;
    if (dir !== undefined) await page.screenshot({ path: `${dir}/run-375.png` });
    await page.getByTestId("night-list").getByRole("region", { name: "The demo board" }).getByRole("button", { name: /Show the queue in order/ }).click();
    await expect(page.getByRole("dialog")).toBeVisible();
  });

  for (const scheme of ["light", "dark"] as const) {
    test(`axe finds no serious or critical issue on the run's graph (${scheme}); screenshot`, async ({ page }) => {
      // A whole-page axe scan ran past 30 s at load 42 (ticket 153's hub check); slow() gives it 90 s.
      test.slow();
      const { default: AxeBuilder } = await import("@axe-core/playwright");
      // at rest: a running box pulses to half opacity, and axe would measure whatever instant it caught
      await page.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
      await page.goto("/next/?view=run");
      await expect(night(page).getByTestId("night-bar")).toHaveCount(8);
      await page.waitForTimeout(800);
      const dir = process.env.SB_SHOTS;
      if (dir !== undefined) await page.screenshot({ path: `${dir}/run-${scheme}-1440.png` });
      const r = await new AxeBuilder({ page }).analyze();
      const bad = r.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
      expect(bad.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`)).toEqual([]);
    });
  }

  test("a ticket that starts and one that ends change in place, without a reload, keeping the scroll and the panel", async ({ page, request }) => {
    await page.goto("/next/?view=run");
    await expect(box(page, /Show the queue in order.*Queued 1/)).toBeVisible();
    // the frame is the same element after the update: it is redrawn in place, never remounted (a remount would reopen it at the now line)
    await night(page).evaluate((el) => { (el as unknown as { same: boolean }).same = true; });
    const view = (): Promise<string> => night(page).evaluate((el) => String((el as unknown as { same?: boolean }).same === true));
    const where = (): Promise<string> => night(page).getByTestId("night-bar").filter({ hasText: "Fix the sheet's focus" }).evaluate((el) => `${el.style.left},${el.style.top}`);
    const zoom = await view();
    expect(zoom).toBe("true");
    const spot = await where();
    await page.evaluate(() => { (window as unknown as { kept: boolean }).kept = true; });
    await box(page, /Fix the sheet's focus/).click();
    await expect(page.getByRole("dialog")).toBeVisible();
    await request.post("/api/__advance");
    try {
      await expect(night(page).getByTestId("night-bar").filter({ hasText: "Show the queue in order" })).toContainText("Running", { timeout: 8000 });
      await expect(night(page).getByTestId("night-bar").filter({ hasText: "Run the board against the real hub" })).toContainText("Done");
      await expect(page.getByTestId("head-counts")).toHaveText("2 done · 3 running · 1 in checks · 2 fell short");
      expect(await view()).toBe(zoom);
      expect(await where()).toBe(spot);
      expect(await page.evaluate(() => (window as unknown as { kept?: boolean }).kept)).toBe(true);
      await expect(page.getByRole("dialog")).toBeVisible();
    } finally {
      await request.post("/api/__restore");
    }
  });
});

/** What the hub itself wrote in its contract test (packages/contract/fixtures): the page's own tests read the same files. */
const recorded = (name: string): { route: string; body: Record<string, unknown> } => JSON.parse(readFileSync(join(import.meta.dirname, "../../contract/fixtures", name), "utf8")) as { route: string; body: Record<string, unknown> };
const linked = (route: string, body: unknown): unknown => addLinks(route as "GET /api/state", body, { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} });

test.describe("The run's graph on the hub's recorded queue answer", () => {
  test("the stop answer's queue draws a band, a bar over several columns and arrows pointing right; clocks 15 minutes apart, the running bar ending on the upright now line, a click opening its sheet", async ({ page }) => {
    const state = recorded("state.json");
    const stop = recorded("queue-stop.json").body as { queue: { items: { state: string; started?: number }[] } };
    const started = stop.queue.items.find((i) => i.state === "running")?.started ?? 0;
    // the page's clock stands ten minutes into the recorded run; the recorded answers are not touched
    await page.clock.install({ time: new Date((started + 600) * 1000) });
    await page.route("**/api/state*", (r) => r.fulfill({ json: linked(state.route, { ...state.body, queue: stop.queue }) }));
    await page.route("**/api/tickets*", (r) => { const t = recorded("tickets.json"); return r.fulfill({ json: linked(t.route, t.body) }); });
    await page.goto("/next/?view=run");
    const g = page.getByTestId("night-graph");
    await expect(g.getByTestId("night-bar")).toHaveCount(5);
    await expect(g.getByTestId("night-band")).toHaveCount(1); // the recorded answer holds one project (repo) and a job of it
    // one bar spans more than one column, and every arrow runs left to right
    const widths = await g.getByTestId("night-bar").evaluateAll((els) => els.map((e) => e.getBoundingClientRect().width));
    expect(Math.max(...widths)).toBeGreaterThan(120);
    const arrows = g.getByTestId("night-arrow");
    expect(await arrows.count()).toBeGreaterThan(0);
    const dirs = await arrows.evaluateAll((els) => els.map((e) => { const m = /^M([\d.]+) .* ([\d.]+) [\d.]+$/.exec(e.getAttribute("d") ?? ""); return Number(m?.[2]) - Number(m?.[1]); }));
    for (const d of dirs) expect(d).toBeGreaterThanOrEqual(0);
    // the clocks along the top are a quarter hour apart, left to right
    const ats = await g.getByTestId("night-clock").evaluateAll((els) => els.map((e) => Number(e.getAttribute("data-at"))));
    expect(ats.length).toBeGreaterThan(1);
    for (let n = 1; n < ats.length; n += 1) expect((ats[n] ?? 0) - (ats[n - 1] ?? 0)).toBe(900);
    const xs = await g.getByTestId("night-clock").evaluateAll((els) => els.map((e) => e.getBoundingClientRect().x));
    for (let n = 1; n < xs.length; n += 1) expect(xs[n] ?? 0).toBeGreaterThan(xs[n - 1] ?? 0);
    // the now line stands up, and the recorded running ticket (repo/one#2) ends on it
    const now = await g.getByTestId("night-now").boundingBox();
    if (now === null) throw new Error("no now line");
    expect(now.height).toBeGreaterThan(50);
    expect(now.width).toBeLessThan(6);
    const running = g.locator("[data-testid='night-bar'][data-key='repo/one#2']");
    const run = await running.boundingBox();
    if (run === null) throw new Error("no bar for the running repo/one#2");
    expect(Math.abs(run.x + run.width - now.x)).toBeLessThanOrEqual(3);
    const dir = process.env.SB_SHOTS;
    if (dir !== undefined) await page.screenshot({ path: `${dir}/run-recorded-1440.png` });
    // a click on the running bar opens its ticket sheet
    await running.getByRole("button").click();
    await expect(page.getByRole("dialog")).toBeVisible();
    await expect(page).toHaveURL(/t=repo%2Fone%232/);
  });
});

test.describe("Run tab", () => {
  const calls = async (page: Page): Promise<{ moveMap: number; map: number }> => (await page.request.get("/api/__calls")).json() as Promise<{ moveMap: number; map: number }>;
  const order = (page: Page) => page.getByTestId("map-block").evaluateAll((els) => els.map((e) => e.getAttribute("data-map")));

  test("?view=runs opens the Run tab on Flow, ?view=queue on its Queue tab", async ({ page }) => {
    for (const [v, tab] of [["runs", /^Flow/], ["queue", /^Queue/]] as const) {
      await page.goto(`/next/?view=${v}`);
      await expect(page.getByRole("tab", { name: /^Run\b/ })).toHaveAttribute("aria-selected", "true");
      await expect(page.getByRole("tablist", { name: "Run" }).getByRole("tab", { name: tab })).toHaveAttribute("aria-selected", "true");
    }
    await expect(page.getByRole("tablist", { name: "Views" }).getByRole("tab", { name: /^Queue/ })).toHaveCount(0);
  });

  test("a block per map in the queue's order with its counts; Running now holds only what runs", async ({ page }) => {
    await page.goto("/next/?rt=maps");
    await expect(page.getByTestId("night-line")).not.toContainText("running"); // the head has the run's counts
    expect(await order(page)).toEqual(["demo/board", "other/site"]);
    const board = page.getByRole("region", { name: "The demo board" });
    await expect(board.getByTestId("counts")).toHaveText("1 done · 2 running · 1 next · 1 fell short");
    // blocks with something running or fallen short start open, in run order: ended, running, next
    await expect(board.locator("li[data-mark]")).toHaveCount(5);
    await expect(board.locator("li[data-mark]").first()).toHaveAttribute("data-mark", "done");
    await expect(board.locator("li[data-mark]").last()).toHaveAttribute("data-mark", "next");
    await expect(board.locator("li[data-key='demo/board#3']")).toContainText("#1");
    await expect(page.getByRole("button", { name: /Unqueue this map: The demo board/ })).toBeVisible();
    // Running now: exactly the three workers; a ticket nobody queued is in neither it nor the blocks
    await expect(page.getByTestId("blocks")).not.toContainText("Drag a ticket into the queue");
    await runTab(page, "Running");
    await expect(page.getByRole("list", { name: "Running now" }).getByRole("listitem")).toHaveCount(3);
    await expect(page.getByRole("list", { name: "Running now" })).not.toContainText("Drag a ticket into the queue");
  });

  test("the Running tab lists the tickets in their checks and second pass apart, and still no unqueued one", async ({ page, request }) => {
    await request.post("/api/__between");
    await page.goto("/next/?rt=running");
    const now = page.getByRole("list", { name: "Running now" });
    await expect(now.getByRole("listitem")).toHaveCount(3);
    const checks = page.getByTestId("run-checks");
    await expect(checks.getByRole("list", { name: "In checks: The shop site" }).locator("li[data-key='other/site#5']")).toContainText("in checks");
    await expect(checks.getByRole("list", { name: "In checks: The demo board" }).locator("li[data-key='demo/board#4']")).toContainText("in checks");
    for (const l of [now, checks]) await expect(l).not.toContainText("Drag a ticket into the queue");
    await runTab(page, "Maps");
    await expect(page.getByTestId("blocks")).not.toContainText("Drag a ticket into the queue");
    await request.post("/api/__restore");
  });

  test("moving a map up calls the route and moves its block", async ({ page }) => {
    await page.goto("/next/?rt=maps");
    const before = await calls(page);
    await page.getByRole("button", { name: "Move The shop site up" }).click();
    await expect.poll(async () => order(page)).toEqual(["other/site", "demo/board"]);
    expect((await calls(page)).moveMap).toBe(before.moveMap + 1);
    await expect(page.getByRole("button", { name: "Move The shop site up" })).toBeDisabled();
    await page.getByRole("button", { name: "Move The shop site down" }).click();
    await expect.poll(async () => order(page)).toEqual(["demo/board", "other/site"]);
  });

  test("at 375 px the tab is one column and nothing scrolls sideways", async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 800 });
    await page.goto("/next/?rt=maps");
    await expect(page.getByTestId("blocks")).toBeVisible();
    const wide = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
    expect(wide).toBe(false);
  });

  test("screenshots of the Run tab", async ({ page }) => {
    const dir = process.env.SB_SHOTS;
    test.skip(dir === undefined, "SB_SHOTS names the folder to write to");
    const to = (n: string): string => `${dir ?? ""}/${n}`;
    await page.emulateMedia({ colorScheme: "light" });
    await page.goto("/next/?rt=maps");
    await expect(page.getByTestId("blocks")).toBeVisible();
    await page.waitForTimeout(300);
    await page.screenshot({ path: to("run-light.png"), fullPage: true });
    await page.emulateMedia({ colorScheme: "dark" });
    await page.waitForTimeout(300);
    await page.screenshot({ path: to("run-dark.png"), fullPage: true });
    await page.setViewportSize({ width: 375, height: 800 });
    await page.waitForTimeout(300);
    await page.screenshot({ path: to("run-phone.png"), fullPage: true });
  });

  test("Queue on a map's row calls the route once, its block appears and the row leaves Queue a map", async ({ page }) => {
    await page.goto("/next/?rt=queue");
    const offer = page.getByRole("region", { name: "Queue a map" });
    const row = offer.locator("li[data-map='demo/batch']");
    await expect(row).toContainText("The batch map");
    await expect(row).toContainText("would add 5 tickets");
    await expect(page.getByRole("region", { name: "The batch map" })).toHaveCount(0);
    const before = await calls(page);
    await row.getByRole("button", { name: "Queue The batch map" }).click();
    await expect(page.getByRole("status")).toContainText("Queued 5 tickets of The batch map");
    await expect(offer.locator("li[data-map='demo/batch']")).toHaveCount(0);
    await runTab(page, "Maps");
    await expect(page.getByRole("region", { name: "The batch map" }).getByTestId("counts")).toHaveText("5 next");
    expect((await calls(page)).map).toBe(before.map + 1);
    // put the fixture back for the tests after this one
    await page.request.post("/api/queue/set", { data: { keys: ["demo/board#3"], version: null } });
  });
});

test("the table's filters live in the page link; the panel opens as a sheet; one tick and Queue queues", async ({ page }) => {
  await page.goto("/next/?view=queue&q=header");
  const found = page.getByTestId("ticket-rows");
  // the title opens the ticket in Obsidian
  await expect(found.getByRole("link", { name: "Draw the header", exact: true })).toHaveAttribute("href", "obsidian://open?path=%2Fvault%2Fdemo%2Fboard%2Fissues%2F1.md");
  await page.getByRole("button", { name: /^can run now/ }).click();
  await expect(page).toHaveURL(/ts=can\+run\+now/);
  await expect(found.getByRole("row")).toHaveCount(1);
  await page.getByRole("button", { name: /^can run now/ }).click();
  await expect(page).not.toHaveURL(/ts=/);
  await found.getByRole("button", { name: "Show details" }).click();
  await expect(page).toHaveURL(/t=demo%2Fboard%231/);
  const sheet = page.getByRole("dialog");
  await expect(sheet.getByRole("heading", { name: "Draw the header" })).toBeVisible();
  // a digest: Open in Obsidian first, no ticket body of its own
  await expect(sheet.getByRole("navigation", { name: "In Obsidian" }).getByRole("link").first()).toHaveText("Open in Obsidian");
  await expect(sheet.getByText("Not this ticket")).toHaveCount(0); // the three steering words are shown (Steer), the ticket body is not
  await expect(sheet.getByRole("button", { name: "Queue it" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(sheet).toHaveCount(0);
  await expect(page).not.toHaveURL(/[?&]t=/);
  await found.getByRole("checkbox", { name: "Tick Draw the header" }).check();
  await page.getByTestId("selection-bar").getByRole("button", { name: /^Queue 1/ }).click();
  // queued, so no longer ticked: the bar is gone
  await expect(page.getByTestId("selection-bar")).toHaveCount(0);
  await runTab(page, "Maps");
  await expect(page.getByRole("region", { name: "The demo board" }).getByText("Draw the header")).toBeVisible();
});

test("Home's list: the failed runs in plain words, the question, the decisions, then the done run with its checks", async ({ page }) => {
  await page.goto("/next/?view=waits");
  const parts = page.getByTestId("home-list").locator("section h2");
  await expect(parts).toHaveText(["Not landed", "Fell short", "Questions", "Tickets that need a decision", "Landed"]);
  await expect(page.getByRole("article", { name: /Question from Charting the board/ })).toBeVisible();
  // the failed run whose branch holds commits leads with Land; Run again is in its menu
  const kept = page.getByRole("region", { name: "Not landed" });
  await expect(kept.getByText("ended without a commit")).toBeVisible();
  await expect(kept.getByRole("button", { name: "Land", exact: true })).toHaveCount(1);
  // one no longer on the open list opens its run
  const failed = page.getByRole("region", { name: "Fell short" });
  await expect(failed.getByRole("button", { name: "Open the run" })).toHaveCount(1);
  const done = page.getByRole("region", { name: "Landed", exact: true });
  await done.getByRole("heading", { name: "Landed", exact: true }).click();
  await expect(done.getByText("1 check passed")).toBeVisible();
  // a picture opens over the page, not in a new tab, and Esc returns to the list
  await done.getByRole("link", { name: "Open board-before.png and 1 more" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  expect(page.context().pages()).toHaveLength(1);
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await done.getByRole("button", { name: "Looks good" }).click();
  await expect(page.getByRole("region", { name: "Landed", exact: true })).toHaveCount(0);
  await expect(page.getByRole("tab", { name: /^Home/ })).toContainText("3");

  // Open the run: shows the run panel, and a failed run stays on Home until dealt with
  await page.getByRole("region", { name: "Fell short" }).getByRole("button", { name: "Open the run" }).first().click();
  await expect(page).toHaveURL(/view=history/);
  await expect(page.getByRole("region", { name: "Run", exact: true })).toBeVisible();
  await page.goBack(); // Back returns to Home's list
  await expect(page).toHaveURL(/view=waits/);
  await expect(page.getByRole("region", { name: "Fell short" }).getByRole("listitem")).toHaveCount(1);
  await expect(page.getByRole("tab", { name: /^Home/ })).toContainText("3");
});

test("Cmd-K opens the command menu with New job and Message", async ({ page }) => {
  await page.goto("/next/?view=run");
  await expect(page.getByTestId("night-graph")).toBeVisible();
  await page.keyboard.press("ControlOrMeta+k");
  const menu = page.getByRole("dialog");
  await expect(menu.getByRole("option", { name: "New job" })).toBeVisible();
  await menu.getByRole("option", { name: /Message/ }).click();
  await expect(page.getByRole("dialog").getByRole("heading", { name: "Message" })).toBeVisible();
});

test("the sidebar picks a map and every view narrows; the pick lives in the page link and the x clears it", async ({ page }) => {
  await page.goto("/next/?rt=running");
  const side = page.getByRole("navigation", { name: "Projects and maps" });
  // Everything, then each project with its maps and two counts each
  await expect(side.getByRole("button", { name: "Everything" })).toHaveAttribute("aria-current", "page");
  const shop = side.getByRole("button", { name: /^other/ });
  await expect(shop.getByLabel("1 can run now")).toBeVisible();
  await expect(shop.getByLabel("1 queued")).toBeVisible();
  await expect(shop.getByRole("img", { name: "running" })).toBeVisible();
  await expect(side.getByText("can run · queued")).toBeVisible();
  await expect(page.getByRole("list", { name: "Running now" }).getByRole("listitem")).toHaveCount(3);

  // collapse a project: its maps go
  await side.getByRole("button", { name: "Collapse other" }).click();
  await expect(side.getByRole("button", { name: /^site/ })).toHaveCount(0);
  await side.getByRole("button", { name: "Expand other" }).click();

  // pick a map: Runs narrows, and the link holds it
  await side.getByRole("button", { name: /^site/ }).click();
  await expect(page).toHaveURL(/project=other&map=other%2Fsite/);
  const runs = page.getByRole("list", { name: "Running now" });
  await expect(runs.getByRole("listitem")).toHaveCount(1);
  await expect(runs).toContainText("Write the shop's copy");
  const crumb = page.getByRole("navigation", { name: "Breadcrumb" });
  await expect(crumb).toContainText("other");
  await expect(crumb).toContainText("site");
  await expect(page.getByRole("tab", { name: /^Run\b/ })).toContainText("1");

  // the search in the Queue tab finds only this map's open tickets; no block of the other map
  await runTab(page, "Queue");
  const found = page.getByTestId("ticket-rows");
  await expect(found.getByRole("row")).toHaveCount(3);
  await expect(found).toContainText("Draw the shop window");
  await expect(found).not.toContainText("Draw the header");
  await runTab(page, "Maps");
  await expect(page.getByTestId("blocks")).not.toContainText("Show the queue in order");

  // Home: the shop's failed run only, no question, no done run
  await page.keyboard.press("1");
  await expect(page.getByRole("region", { name: "Fell short" }).getByRole("listitem")).toHaveCount(1);
  await expect(page.getByRole("region", { name: "Fell short" })).toContainText("pnpm test failed");
  await expect(page.getByRole("region", { name: "Landed", exact: true })).toHaveCount(0);
  await expect(page.getByRole("article", { name: /Question from/ })).toHaveCount(0);
  await expect(page.getByRole("tab", { name: /^Home/ })).toContainText("1");

  // a reload opens the same pick; the x clears it
  await page.reload();
  await expect(page.getByRole("navigation", { name: "Breadcrumb" })).toBeVisible();
  await page.getByRole("button", { name: "Clear the filter" }).click();
  await expect(page).not.toHaveURL(/project=/);
  await expect(page.getByRole("region", { name: "Landed", exact: true })).toBeVisible();

  // keys: 1 is Home, 2 is Run; j then Enter opens a row's panel; Esc closes it; / focuses the search
  // each key waits for the page to answer the one before: a loaded machine dropped the Enter on 2026-11-18
  await page.keyboard.press("2");
  await expect(page.getByRole("tab", { name: /^Run\b/ })).toHaveAttribute("aria-selected", "true");
  await runTab(page, "Maps");
  await expect(page.locator("main li").first()).toBeVisible();
  await page.keyboard.press("j");
  await expect(page.locator("main li:focus")).toHaveCount(1);
  // on to the first ticket row (a map's fold row opens no panel)
  for (let n = 0; n < 15 && (await page.locator("main li:focus button[aria-label='Show details']").count()) === 0; n += 1) await page.keyboard.press("j");
  // the row takes the key for itself: left to the browser, the same press went on to the opened panel's Close button
  await page.evaluate(() => { window.addEventListener("keydown", (ev) => { document.documentElement.dataset.taken = String(ev.defaultPrevented); }, { once: true }); });
  await page.keyboard.press("Enter");
  await expect(page.locator("html")).toHaveAttribute("data-taken", "true");
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await page.keyboard.press("2");
  // the page looks for the Queue tab's search for one second after "/"; that tab took 0.6 to 0.9 s to draw on the
  // test's dev server and failed past it under a full check's load: press again until the search has the focus
  await expect(async () => {
    await page.keyboard.press("/");
    await expect(page.getByRole("searchbox")).toBeFocused({ timeout: 2_000 });
  }).toPass({ timeout: 20_000 });
});

test("maps without work fold behind a per-project line; a picked map stays listed after a reload; old act=1 links still load", async ({ page }) => {
  await page.goto("/next/?view=run&act=1");
  const side = page.getByRole("navigation", { name: "Projects and maps" });
  await expect(side.getByRole("switch", { name: "Active only" })).toHaveCount(0);
  await expect(side.getByRole("button", { name: /^site/ })).toBeVisible();
  await expect(side.getByRole("button", { name: /^old/ })).toHaveCount(0);
  await side.getByRole("button", { name: "1 more: 1 claimed" }).click();
  await expect(side.getByRole("button", { name: /^old/ })).toBeVisible();
  await side.getByRole("button", { name: /^old/ }).click();
  await expect(page).toHaveURL(/map=other%2Fold/);
  await page.reload();
  await expect(side.getByRole("button", { name: /^old/ })).toHaveAttribute("aria-current", "page");
});

test("Cmd-K jumps to a map or a ticket", async ({ page }) => {
  await page.goto("/next/?view=run");
  await expect(page.getByTestId("night-graph")).toBeVisible();
  await page.keyboard.press("ControlOrMeta+k");
  await page.getByRole("option", { name: "other/site", exact: true }).click();
  await expect(page).toHaveURL(/map=other%2Fsite/);
  await page.keyboard.press("ControlOrMeta+k");
  await page.getByRole("option", { name: /Draw the header/ }).click();
  await expect(page).toHaveURL(/t=demo%2Fboard%231/);
});

test("on a phone the sidebar is a sheet behind the menu button", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 800 });
  await page.goto("/next/?rt=running");
  await expect(page.getByRole("navigation", { name: "Projects and maps" })).toHaveCount(0);
  await page.getByRole("button", { name: "Projects and maps" }).click();
  const sheet = page.getByRole("dialog", { name: "Projects" });
  await sheet.getByRole("button", { name: /^other/ }).click();
  await expect(sheet).toHaveCount(0);
  await expect(page).toHaveURL(/project=other/);
  await expect(page.getByRole("list", { name: "Running now" }).getByRole("listitem")).toHaveCount(1);
});

test.describe("The live run and its history", () => {
  test.beforeEach(async ({ request }) => {
    await request.post("/api/__restore");
  });
  test.afterEach(async ({ request }) => {
    await request.post("/api/__restore");
  });
  const head = (page: Page) => page.getByTestId("run-head");
  const noSideways = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);

  test("the head shows the live run's name, start, who started it and one line of counts; nothing of an ended run is on the tab", async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(String(e)));
    await page.goto("/next/?view=run");
    await expect(head(page)).toHaveAttribute("data-live", "true");
    await expect(head(page).getByTestId("run-name")).toHaveText("Night of 2026-11-14, 22:45");
    await expect(head(page).getByTestId("run-started")).toContainText("by Charting the board");
    await expect(head(page).getByTestId("head-counts")).toHaveText("1 done · 3 running · 1 next · 2 fell short");
    // the ended run's tickets are nowhere: not in the graph, not in the blocks, not in the line
    const graph = page.getByTestId("night-graph");
    await expect(graph.getByTestId("night-bar")).toHaveCount(7);
    await expect(graph.getByText("Sweep the old attic")).toHaveCount(0);
    await expect(graph.getByText("The old attic")).toHaveCount(0);
    await runTab(page, "Maps");
    await expect(page.getByTestId("blocks")).toBeVisible();
    await expect(page.getByTestId("blocks").getByText("The old attic")).toHaveCount(0);
    await expect(page.getByTestId("blocks").getByText("Drag a ticket into the queue")).toHaveCount(0);
    await runTab(page, "Running");
    await expect(page.getByRole("list", { name: "Running now" }).getByRole("listitem")).toHaveCount(3);
    expect(errors).toEqual([]);
  });

  test("a project shows frames for its maps, never a bare list; a map shows its own graph", async ({ page }) => {
    await page.goto("/next/?project=demo");
    await expect(page.getByRole("group", { name: "Maps" }).getByText("The demo board", { exact: true })).toBeVisible();
    await expect(page.getByRole("group", { name: "Maps" }).getByText("The shop site", { exact: true })).toHaveCount(0);
    await page.goto("/next/?project=other");
    await expect(page.getByRole("group", { name: "Maps" }).getByText("The shop site", { exact: true })).toBeVisible();
    await expect(page.getByRole("group", { name: "Maps" }).getByText("The old attic", { exact: true })).toHaveCount(0);
    await page.goto("/next/?project=demo&map=demo%2Fboard");
    await expect(page.getByTestId("map-graph")).toBeVisible();
    await expect(page.getByTestId("night-graph")).toHaveCount(0);
  });

  test("the name is renamed by a click", async ({ page }) => {
    await page.goto("/next/?view=run");
    await head(page).getByRole("button", { name: /^Rename the run/ }).click();
    await page.getByRole("textbox", { name: "Run name" }).fill("The big night");
    await page.keyboard.press("Enter");
    await expect(head(page).getByTestId("run-name")).toHaveText("The big night");
  });

  test("Fresh run asks once, ends the run into History and carries what is unfinished into a new live run", async ({ page, request }) => {
    await page.goto("/next/?view=run");
    const before = await head(page).getByTestId("head-counts").textContent();
    await head(page).getByRole("button", { name: "Fresh run" }).click();
    const ask = head(page).getByRole("group", { name: "Start a fresh run?" });
    await expect(ask).toContainText("End this run now and open a fresh one.");
    await ask.getByRole("button", { name: "Keep this run" }).click();
    await expect(ask).toHaveCount(0);
    await head(page).getByRole("button", { name: "Fresh run" }).click();
    await head(page).getByRole("button", { name: "Start fresh run" }).click();
    await expect(head(page)).toHaveAttribute("data-live", "true");
    await expect(head(page).getByTestId("head-counts")).not.toHaveText(before ?? "");
    const nights = (await (await request.get("/api/nights")).json()) as { nights: { state: string; how: string | null }[] };
    expect(nights.nights.filter((n) => n.how === "fresh").map((n) => n.state)).toEqual(["ended"]);
    await request.post("/api/__restore");
  });

  test("Stop run asks once, posts mode after, and the head reads stopping and names what still runs", async ({ page, request }) => {
    await page.goto("/next/?view=run");
    await head(page).getByRole("button", { name: "Stop run" }).click();
    const ask = head(page).getByRole("group", { name: "Stop the run?" });
    await expect(ask).toContainText("Let the 3 running tickets finish, then end the run. 1 ticket will not be reached.");
    await ask.getByRole("button", { name: "Keep it running" }).click();
    await expect(ask).toHaveCount(0);
    expect(await (await request.get("/api/__night-stops")).json()).toEqual([]);
    await head(page).getByRole("button", { name: "Stop run" }).click();
    await head(page).getByRole("button", { name: "Stop after what runs" }).click();
    await expect(head(page)).toHaveAttribute("data-stopping", "true");
    await expect(head(page).getByTestId("stopping")).toContainText("Stopping: waiting for");
    await expect(head(page).getByTestId("stopping")).toContainText("Run the board against the real hub");
    await expect(head(page).getByRole("button", { name: "Stop run" })).toHaveCount(0);
    expect(await (await request.get("/api/__night-stops")).json()).toEqual(["after"]);
  });

  test("with no run live the tab says so, shows the last run as one line, queuing a map waits for Start, and Start opens the run", async ({ page, request }) => {
    await request.post("/api/__nolive");
    await page.goto("/next/?view=run");
    await expect(head(page)).toHaveAttribute("data-live", "false");
    await expect(head(page)).toContainText("No run is live");
    await expect(page.getByTestId("last-run")).toContainText("Night of 2026-11-14, 22:45");
    await expect(page.getByTestId("last-run")).toContainText("Finished");
    await runTab(page, "Maps");
    await expect(page.getByTestId("blocks")).toHaveCount(0);
    await runTab(page, "Queue");
    const offer = page.getByRole("region", { name: "Queue a map" });
    await offer.locator("li[data-map='demo/batch']").getByRole("button", { name: "Queue The batch map" }).click();
    // queueing never starts a run: the work waits for Start
    await expect(head(page)).toHaveAttribute("data-live", "false");
    await expect(page.getByTestId("waits-start")).toHaveText("5 queued, waiting for Start. Nothing runs until you press it.");
    await head(page).getByTestId("run-start").click();
    await expect(head(page)).toHaveAttribute("data-live", "true");
    await expect(head(page).getByTestId("head-counts")).toHaveText("5 next");
  });

  test("History lists two runs newest first; the ended one opens to its graph, a not reached ticket, links and filters", async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(String(e)));
    await page.goto("/next/?view=run");
    // the number keys work once the app has drawn: a press right after load is lost on a loaded machine
    await expect(head(page)).toHaveAttribute("data-live", "true");
    await page.keyboard.press("3");
    const runs = page.getByRole("list", { name: "Runs" });
    await expect(runs.getByRole("listitem")).toHaveCount(2);
    await expect(runs.getByRole("listitem").first()).toContainText("Night of 2026-11-14, 22:45");
    await expect(runs.getByRole("listitem").first()).toContainText("Live");
    await expect(runs.getByRole("listitem").nth(1)).toContainText("Stopped by you");
    await expect(runs.getByRole("listitem").nth(1)).toContainText("1 done · 1 fell short · 2 not reached");
    await runs.getByRole("button", { name: "Night of 2026-11-13, 21:30" }).click();
    await expect(page).toHaveURL(/night=n-old/);
    await expect(page.getByTestId("night-detail")).toContainText("Stopped by you");
    await expect(page.getByTestId("night-graph").getByTestId("night-bar")).toHaveCount(2);
    const lost = page.getByTestId("not-reached");
    await expect(lost.locator("li[data-mark='not reached']")).toHaveCount(2);
    await expect(lost).toContainText("Batch A");
    const tickets = page.getByRole("list", { name: "Tickets of the run" });
    await expect(tickets.getByRole("listitem")).toHaveCount(2);
    await expect(tickets.locator("li[data-key='demo/board#2']").getByRole("link", { name: "Report" })).toHaveAttribute("href", /^obsidian:/);
    await expect(tickets.locator("li[data-key='demo/board#2']").getByRole("link", { name: "Log" })).toHaveAttribute("href", /^obsidian:/);
    // the filters work inside the run
    await page.getByRole("group", { name: "Outcome" }).getByRole("button", { name: "fell short" }).click();
    await expect(tickets.getByRole("listitem")).toHaveCount(1);
    await expect(tickets).toContainText("Sweep the old attic");
    await page.getByRole("group", { name: "Outcome" }).getByRole("button", { name: "fell short" }).click();
    await page.getByRole("searchbox", { name: "Search tickets" }).fill("drag");
    await expect(tickets.getByRole("listitem")).toHaveCount(1);
    await page.getByRole("searchbox", { name: "Search tickets" }).fill("");
    // a reload on the link opens the same run
    await page.reload();
    await expect(page.getByTestId("night-detail")).toBeVisible();
    expect(errors).toEqual([]);
  });

  test("Queue these again queues the two not reached tickets, and Start opens a run with them", async ({ page, request }) => {
    await request.post("/api/__nolive");
    await page.goto("/next/?view=history&night=n-old");
    await page.getByTestId("not-reached").getByRole("button", { name: "Queue these again" }).click();
    await expect(page.getByRole("tab", { name: /^Run\b/ })).toHaveAttribute("aria-selected", "true");
    await expect(page.getByTestId("waits-start")).toContainText("2 queued, waiting for Start");
    await head(page).getByTestId("run-start").click();
    await expect(head(page)).toHaveAttribute("data-live", "true");
    await expect(head(page).getByTestId("head-counts")).toHaveText("2 next");
  });

  test("at 375 px the head, the history and an opened run are one column and nothing scrolls sideways", async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 800 });
    for (const url of ["/next/", "/next/?view=history", "/next/?view=history&night=n-old", "/next/?project=demo"]) {
      await page.goto(url);
      await page.waitForTimeout(300);
      expect(await noSideways(page), url).toBe(true);
    }
  });

  for (const scheme of ["light", "dark"] as const) {
    test(`axe finds no serious or critical issue on the head and an opened run (${scheme})`, async ({ page }) => {
      // A whole-page axe scan ran past 30 s at load 42 (ticket 153's hub check); slow() gives it 90 s.
      test.slow();
      const { default: AxeBuilder } = await import("@axe-core/playwright");
      await page.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
      for (const url of ["/next/", "/next/?view=history&night=n-old"]) {
        await page.goto(url);
        await page.waitForTimeout(700);
        const r = await new AxeBuilder({ page }).analyze();
        const bad = r.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
        expect(bad.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`), url).toEqual([]);
      }
    });
  }

  /** Screenshots for the report: SB_SHOTS=<folder> writes them; without it this test does nothing. */
  test("screenshots of the head and of History", async ({ page }) => {
    const dir = process.env.SB_SHOTS;
    test.skip(dir === undefined, "SB_SHOTS names the folder to write to");
    const to = (n: string): string => `${dir ?? ""}/${n}`;
    await page.goto("/next/?view=run");
    await expect(head(page)).toHaveAttribute("data-live", "true");
    await page.waitForTimeout(900);
    await page.screenshot({ path: to("run-head-1440.png") });
    await page.goto("/next/?view=history&night=n-old");
    await expect(page.getByTestId("night-detail")).toBeVisible();
    await page.waitForTimeout(900);
    await page.screenshot({ path: to("history-run-1440.png"), fullPage: true });
    await page.setViewportSize({ width: 375, height: 800 });
    await page.goto("/next/?view=run");
    await expect(head(page).getByTestId("run-started")).toBeVisible();
    await page.screenshot({ path: to("run-head-375.png") });
    await page.goto("/next/?view=history");
    await expect(page.getByRole("list", { name: "Runs" })).toBeVisible();
    await page.screenshot({ path: to("history-375.png") });
    await page.goto("/next/?view=history&night=n-old");
    await expect(page.getByTestId("night-detail")).toBeVisible();
    await page.waitForTimeout(500);
    await page.screenshot({ path: to("history-run-375.png"), fullPage: true });
  });
});

test("screenshots of Home's list", async ({ page }) => {
  const dir = process.env.SB_SHOTS;
  test.skip(dir === undefined, "SB_SHOTS names the folder to write to");
  const to = (n: string): string => `${dir ?? ""}/${n}`;
  await page.goto("/next/?view=waits");
  await expect(page.getByRole("button", { name: "Mark all seen" })).toBeVisible();
  await page.waitForTimeout(300);
  await page.screenshot({ path: to("waits-before.png") });
  await page.getByRole("button", { name: "Mark all seen" }).click();
  await expect(page.getByRole("region", { name: "Fell short" })).toHaveCount(0);
  await page.waitForTimeout(300);
  await page.screenshot({ path: to("waits-after.png") });
});

test("Home's list at 375 px: nothing scrolls sideways; screenshot", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 800 });
  await page.goto("/next/?view=waits");
  await expect(page.getByRole("button", { name: "Mark all seen" })).toBeVisible();
  await page.waitForTimeout(300);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  const dir = process.env.SB_SHOTS;
  if (dir !== undefined) await page.screenshot({ path: `${dir}/waits-375.png`, fullPage: true });
});

test("a 1,136-character 'judged partly' reason does not widen Home or hide History at 375 px", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  const long = `judged partly: ${"the first item is not met because the report does not say what was run. ".repeat(15)}`.slice(0, 1136);
  await page.route("**/api/state", async (route) => {
    const res = await route.fetch();
    const st = (await res.json()) as { queue: { items: { state: string; note: string; verdict?: string; landed_at?: number | null }[] } };
    const it = st.queue.items.find((i) => i.state === "failed");
    if (it !== undefined) { it.note = long; it.verdict = "partly"; it.landed_at = 1; }
    await route.fulfill({ response: res, json: st });
  });
  await page.setViewportSize({ width: 375, height: 800 });
  await page.goto("/next/?view=waits");
  await expect(page.getByRole("button", { name: "Mark all seen" })).toBeVisible();
  await page.waitForTimeout(300);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  await expect(page.getByRole("tablist", { name: "Views" }).getByRole("tab", { name: /History/ })).toBeInViewport({ ratio: 1 });
  const dir = process.env.SB_SHOTS;
  if (dir !== undefined) await page.screenshot({ path: `${dir}/waits-375-long.png`, fullPage: true });
  expect(errors).toEqual([]);
});

for (const [view, scheme] of [["run", "light"], ["run", "dark"], ["waits", "light"], ["waits", "dark"], ["history", "light"], ["history", "dark"]] as const) {
  test(`axe finds no serious or critical issue on ${view} (${scheme})`, async ({ page }) => {
    // A whole-page axe scan ran past 30 s at load 42 (ticket 153's hub check); slow() gives it 90 s.
    test.slow();
    const { default: AxeBuilder } = await import("@axe-core/playwright");
    await page.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
    await page.goto(`/next/?view=${view}`);
    await expect(page.getByRole("tablist", { name: "Views" }).getByRole("tab", { selected: true })).toBeVisible();
    await page.waitForTimeout(500);
    const r = await new AxeBuilder({ page }).analyze();
    const bad = r.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
    expect(bad.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`)).toEqual([]);
  });
}

test.describe("Run tab: who is on each ticket", () => {
  test("the head names the session in charge, a row with a worker opens its panel, Helpers and joined chats only", async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(String(e)));
    await page.goto("/next/?rt=maps");
    await expect(page.getByRole("tab", { name: /Sessions/ })).toHaveCount(0);
    const demo = page.locator("[data-testid=map-block][data-map='demo/board']");
    await expect(demo.getByTestId("in-charge")).toContainText("Charting the board");
    await expect(page.locator("[data-testid=map-block][data-map='other/site']").getByTestId("in-charge")).toContainText("run by the queue");
    const row = demo.locator("li[data-key='demo/board#5']");
    await expect(row).toHaveAttribute("data-worker", "live");
    await row.getByRole("button", { name: /^Open the worker on/ }).click();
    const sheet = page.getByRole("dialog");
    await expect(sheet.getByRole("img", { name: "What the session is doing, as a map" }).locator("svg")).toBeVisible();
    const feed = sheet.getByRole("list", { name: "Last actions" });
    await expect(feed.getByRole("listitem")).toHaveCount(5);
    await expect(feed.getByRole("img", { name: "failed" })).toHaveCount(1);
    await expect(sheet).toContainText("context 72%");
    await page.keyboard.press("Escape");
    await expect(sheet).toHaveCount(0);
    // helpers, folded
    const helpers = demo.getByTestId("helpers");
    await expect(helpers).not.toHaveAttribute("open", "");
    await helpers.locator("summary").click();
    await helpers.getByRole("button", { name: /Scout the tests/ }).click();
    await expect(page.getByRole("dialog")).toContainText("Scout the tests");
    await page.keyboard.press("Escape");
    await runTab(page, "Running");
    const other = page.getByTestId("other-chats");
    await expect(other).toContainText("1 live");
    await expect(other).toContainText("Reading the old notes");
    await expect(other).toContainText("implementer");
    await expect(page.getByText("A chat that never joined")).toHaveCount(0);
    await expect(other).toContainText("Helpers (1)");
    // the tab counts running workers
    await expect(page.getByRole("tab", { name: /^Run\b/ })).toContainText("3");
    expect(errors).toEqual([]);
  });

  test("a silent worker's row carries the silent mark", async ({ page }) => {
    await page.goto("/next/?rt=maps");
    const blocks = page.getByTestId("blocks");
    const row = blocks.locator("li[data-key='demo/board#8']");
    await expect(row).toHaveAttribute("data-worker", "silent");
    await expect(row.getByTestId("silent")).toBeVisible();
    await expect(blocks.locator("li[data-key='demo/board#5']").getByTestId("silent")).toHaveCount(0);
  });

  test("?view=sessions and a sess link land on the Run tab with the panel open", async ({ page }) => {
    await page.goto("/next/?view=sessions");
    await expect(page.getByRole("tablist", { name: "Views" }).getByRole("tab", { selected: true })).toContainText("Run");
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await page.goto("/next/?view=sessions&sess=demo%2Fboard%235");
    // the panel is modal: the tabs behind it are hidden from the accessibility tree until it closes
    await expect(page.getByRole("dialog").getByRole("list", { name: "Last actions" })).toBeVisible();
    await expect(page.getByRole("tablist", { name: "Views", includeHidden: true }).getByRole("tab", { selected: true, includeHidden: true })).toContainText("Run");
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(page.getByRole("tablist", { name: "Views" }).getByRole("tab", { selected: true })).toContainText("Run");
  });

  test("at 375 px nothing scrolls sideways", async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 800 });
    await page.goto("/next/?rt=running");
    await expect(page.getByTestId("other-chats")).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  });

  test("screenshots of who is on each ticket", async ({ page }) => {
    const dir = process.env.SB_SHOTS;
    test.skip(dir === undefined, "SB_SHOTS names the folder to write to");
    const to = (n: string): string => `${dir ?? ""}/${n}`;
    const shoot = async (scheme: "light" | "dark", name: string, sheet: boolean): Promise<void> => {
      await page.emulateMedia({ colorScheme: scheme });
      await page.goto(sheet ? "/next/?rt=maps&sess=demo%2Fboard%235" : "/next/?rt=maps");
      if (sheet) await expect(page.getByRole("dialog").getByRole("list", { name: "Last actions" })).toBeVisible();
      else await page.locator("[data-testid=helpers] summary").click();
      await page.waitForTimeout(600);
      await page.screenshot({ path: to(name) });
    };
    await shoot("light", "run-who-1440.png", false);
    await shoot("dark", "run-who-dark-1440.png", false);
    await shoot("light", "run-panel-1440.png", true);
    await page.setViewportSize({ width: 375, height: 800 });
    await shoot("light", "run-who-375.png", false);
    await shoot("dark", "run-panel-375.png", true);
  });
});

test("screenshots of a check that could not run", async ({ page }) => {
  const dir = process.env.SB_SHOTS;
  test.skip(dir === undefined, "SB_SHOTS names the folder to write to");
  const to = (n: string): string => `${dir ?? ""}/${n}`;
  await page.route("**/api/state", async (route) => {
    const res = await route.fetch();
    const body = (await res.json()) as { queue: { night: string; items: Record<string, unknown>[] } };
    const t = Date.now() / 1000;
    const failed = body.queue.items.find((i) => i.key === "demo/board#6");
    body.queue.items.push({
      links: failed?.links, night: body.queue.night,
      key: "demo/board#2", kind: "ticket", agent: null, state: "recheck", tries: 1, started: t - 1800, ended: t - 600,
      commit: "fedcba9876543210", rechecks: 1, recheck_at: t + 600, run: "/vault/runs/2026-11-13-board", log: "/vault/runs/2026-11-13-board/2.log",
      note: "check could not run: pnpm test exited 75 (the tool it needs did not answer); rechecking in 10 minutes (1 of 6)",
      checks: [{ cmd: "pnpm test", code: 75, secs: 300, tail: "Unity Editor did not answer" }],
    });
    await route.fulfill({ response: res, json: body });
  });
  await page.goto("/next/?rt=maps");
  await expect(page.locator("li[data-mark=recheck]")).toBeVisible();
  await page.waitForTimeout(300);
  await page.screenshot({ path: to("runs-recheck.png") });
  await page.goto("/next/?view=runs&t=demo%2Fboard%232");
  await expect(page.getByRole("dialog").getByText("1 of 1 check could not run")).toBeVisible();
  await expect(page.getByRole("dialog").getByRole("button", { name: "Queue it" })).toHaveCount(0);
  await page.getByRole("dialog").getByText("1 of 1 check could not run").click();
  await page.waitForTimeout(300);
  await page.screenshot({ path: to("sheet-recheck.png") });
});

test("a run whose Done when changed shows both lists and the owner's two buttons (ticket 268)", async ({ page }) => {
  const dir = process.env.SB_SHOTS;
  await page.route("**/api/state", async (route) => {
    const res = await route.fetch();
    const body = (await res.json()) as { queue: { night: string; items: Record<string, unknown>[] } };
    const t = Date.now() / 1000;
    const failed = body.queue.items.find((i) => i.key === "demo/board#6");
    const was = "1. Command: pytest passes\n2. Command: pnpm lint passes";
    const now = "1. Command: pytest collects\n2. Command: pnpm lint passes";
    body.queue.items.push({
      links: failed?.links, night: body.queue.night,
      key: "demo/board#2", kind: "ticket", agent: null, state: "recheck", tries: 1, started: t - 1800, ended: null,
      commit: "fedcba9876543210", rechecks: null, recheck_at: null, run: "/vault/runs/2026-11-13-board", log: "/vault/runs/2026-11-13-board/2.log",
      note: `Done when changed: the ticket's Done when is not the one its run was handed, so nothing landed; it waits for you to accept the new list or put the old one back.\nWas:\n${was}\nNow:\n${now}`,
      done_when_lock: { hash: "0".repeat(64), text: was },
      done_when_changed: { was, now, at: t - 60 },
    });
    await route.fulfill({ response: res, json: body });
  });
  await page.goto("/next/?view=runs&t=demo%2Fboard%232");
  const sheet = page.getByRole("dialog");
  await expect(sheet.getByText("Done when changed: nothing landed.")).toBeVisible();
  await expect(sheet.getByText("1. Command: pytest passes", { exact: false })).toBeVisible();
  await expect(sheet.getByText("1. Command: pytest collects", { exact: false }).first()).toBeVisible();
  await expect(sheet.getByRole("button", { name: "Accept new Done when" })).toBeVisible();
  await expect(sheet.getByRole("button", { name: "Put old Done when back" })).toBeVisible();
  await expect(sheet.getByRole("group", { name: "Ticket actions" }).getByRole("button", { name: "Recheck" })).toHaveCount(0);
  if (dir !== undefined) {
    await sheet.getByText("Done when changed: nothing landed.").scrollIntoViewIfNeeded();
    await page.waitForTimeout(300);
    await page.screenshot({ path: `${dir}/done-when-changed.png` });
    await sheet.getByRole("button", { name: "Accept new Done when" }).click();
    await sheet.getByRole("button", { name: /^Accept new Done when/ }).last().click();
    await page.waitForTimeout(300);
    await page.screenshot({ path: `${dir}/done-when-accept-confirm.png` });
  }
});

test("screenshots of the sidebar", async ({ page }) => {
  const dir = process.env.SB_SHOTS;
  test.skip(dir === undefined, "SB_SHOTS names the folder to write to");
  const to = (n: string): string => `${dir ?? ""}/${n}`;
  // a map whose tickets cannot run only for want of checks, so the mark shows
  await page.route("**/api/tickets", async (route) => {
    const res = await route.fetch();
    const body = (await res.json()) as Record<string, unknown>[];
    const first = body[0] ?? {};
    body.push({ ...first, map: "other/bare", num: 1, map_title: "bare", checks: [], state: "not ready", reason: "no check commands", file: "/vault/other/bare/issues/1.md" });
    await route.fulfill({ response: res, json: body });
  });
  await page.goto("/next/?view=run");
  const side = page.getByRole("navigation", { name: "Projects and maps" });
  await expect(side.getByText("no checks")).toBeVisible();
  await page.waitForTimeout(400);
  await page.screenshot({ path: to("sidebar-1440.png") });
  await page.emulateMedia({ colorScheme: "dark" });
  await page.waitForTimeout(300);
  await page.screenshot({ path: to("sidebar-dark-1440.png") });
  await page.emulateMedia({ colorScheme: "light" });
  await page.setViewportSize({ width: 375, height: 800 });
  await page.goto("/next/?view=run");
  await page.getByRole("button", { name: "Projects and maps" }).click();
  const sheet = page.getByRole("dialog", { name: "Projects" });
  await expect(sheet.getByText("no checks")).toBeVisible();
  // the sheet itself does not scroll sideways
  expect(await sheet.evaluate((e) => e.scrollWidth <= e.clientWidth)).toBe(true);
  await page.waitForTimeout(400);
  await page.screenshot({ path: to("sidebar-375.png") });
});

test.describe("Map view", () => {
  test("picking a map draws one node per ticket and an arrow per after; a node opens its panel; the legend names the states", async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(String(e)));
    await page.goto("/next/?view=run");
    await page.getByRole("navigation", { name: "Projects and maps" }).getByRole("button", { name: /^board / }).click();
    const graph = page.getByTestId("map-graph");
    await expect(graph.locator(".react-flow__node")).toHaveCount(8 + 1);
    await expect(graph.locator(".react-flow__edge")).toHaveCount(6);
    await expect(page.getByRole("list", { name: "Legend" }).getByRole("listitem")).toHaveCount(9);
    // the queued one shows its place; the other map's blocker is named by its map
    await expect(graph.getByRole("button", { name: /Show the queue in order\s*3 · Queued\s*next 1/ })).toBeVisible();
    await expect(graph.getByRole("button", { name: /other\/site/ })).toBeVisible();
    // keyboard: Tab reaches a node, Enter opens its panel
    const node = graph.getByRole("button", { name: /^Drag a ticket into the queue 2 / });
    await node.focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("dialog")).toBeVisible();
    await expect(page).toHaveURL(/t=demo%2Fboard%232/);
    await page.keyboard.press("Escape");
    await graph.getByRole("button", { name: /^Decide the colour scheme 4 / }).click();
    await expect(page.getByRole("dialog")).toBeVisible();
    expect(errors).toEqual([]);
  });

  test("the legend counts each state; a pressed chip dims the boxes of every other state and lives in the page link", async ({ page }) => {
    await page.goto("/next/?project=demo&map=demo%2Fboard");
    const graph = page.getByTestId("map-graph");
    const legend = page.getByRole("list", { name: "Legend" });
    const queued = legend.getByRole("button", { name: /^Queued/ });
    await expect(queued).toContainText("1");
    const box = graph.getByRole("button", { name: /Show the queue in order/ });
    const other = graph.getByRole("button", { name: /^Drag a ticket into the queue 2 / });
    await expect(other).not.toHaveClass(/opacity-25/);
    // each state reads in words: running, a place in line, and not queued
    await expect(other).toContainText("2 · Running");
    await expect(box).toContainText("next 1");
    await expect(graph.getByRole("button", { name: /· Not queued/ }).first()).toBeVisible();
    await expect(graph.getByRole("button", { name: "Show running" })).toBeVisible();
    await queued.click();
    await expect(page).toHaveURL(/ms=queued/);
    await expect(queued).toHaveAttribute("aria-pressed", "true");
    await expect(box).not.toHaveClass(/opacity-25/);
    await expect(other).toHaveClass(/opacity-25/);
    await page.reload();
    await expect(graph.getByRole("button", { name: /^Drag a ticket into the queue 2 / })).toHaveClass(/opacity-25/);
    await legend.getByRole("button", { name: /^Queued/ }).click();
    await expect(page).not.toHaveURL(/ms=/);
    await expect(graph.getByRole("button", { name: /^Drag a ticket into the queue 2 / })).not.toHaveClass(/opacity-25/);
  });

  test("a box dragged over three nodes ticks them; the bar says 3, Queue queues those three, Table shows them ticked; Escape clears", async ({ page }) => {
    // the box runs along a row: A, B and C side by side with D below, which is the Vertical layout (Horizontal stacks them)
    await page.addInitScript(() => { sessionStorage.setItem("vertical-test", "1"); localStorage.removeItem("sbhub.graphLayout"); });
    const before = await queuedKeys(page);
    await page.goto("/next/?project=demo&map=demo%2Fbatch");
    const graph = page.getByTestId("map-graph");
    await expect(graph.locator(".react-flow__node")).toHaveCount(5);
    // the graph is under what needs the owner and what runs: bring it on screen for the pointer
    await graph.evaluate((e) => { e.scrollIntoView({ block: "center" }); });
    await page.waitForTimeout(500);
    const rect = async (name: string) => {
      const b = await graph.getByRole("button", { name: new RegExp(`^${name} `) }).boundingBox();
      if (b === null) throw new Error(`${name} is not on screen`);
      return b;
    };
    const [a, c, d] = [await rect("Batch A"), await rect("Batch C"), await rect("Batch D")];
    const area = await graph.boundingBox();
    if (area === null) throw new Error("the graph is not on screen");
    // from the empty space above A to the middle of the last box of that row: A, B and C only. The drag starts well
    // inside the graph: within 40 px of its edge the drawing slides under the pointer for as long as it stays there, so
    // on a loaded machine a drag from the edge ticked all five
    expect(a.x + 20 - area.x).toBeGreaterThan(40);
    await page.mouse.move(a.x + 20, a.y - 6);
    await page.mouse.down();
    await page.mouse.move(c.x + c.width / 2, a.y + a.height / 2, { steps: 8 });
    await page.mouse.up();
    const bar = page.getByTestId("selection-bar");
    await expect(bar).toBeVisible();
    await expect(bar).toContainText("3");
    await expect(graph.getByText("Ticked")).toHaveCount(3);
    expect(d.y).toBeGreaterThan(a.y + a.height);
    const shots = process.env.SB_SHOTS;
    if (shots !== undefined) await page.screenshot({ path: `${shots}/box-ticked-light.png`, fullPage: true });
    // Shift-click ticks a fourth, a second one unticks it
    await graph.getByRole("button", { name: /^Batch D / }).click({ modifiers: ["Shift"] });
    await expect(graph.getByText("Ticked")).toHaveCount(4);
    await graph.getByRole("button", { name: /^Batch D / }).click({ modifiers: ["Shift"] });
    await expect(graph.getByText("Ticked")).toHaveCount(3);
    await expect(page.getByRole("dialog")).toHaveCount(0);
    if (shots !== undefined) {
      await page.emulateMedia({ colorScheme: "dark" });
      await page.reload();
      await expect(graph.getByText("Ticked")).toHaveCount(0);
      await page.mouse.move(a.x + 20, a.y - 6);
      await page.mouse.down();
      await page.mouse.move(c.x + c.width / 2, a.y + a.height / 2, { steps: 8 });
      await page.mouse.up();
      await expect(graph.getByText("Ticked")).toHaveCount(3);
      await page.screenshot({ path: `${shots}/box-ticked-dark.png`, fullPage: true });
    }
    // Table keeps the three ticked
    await page.getByRole("radio", { name: "Table" }).click();
    const rows = page.getByTestId("ticket-rows");
    await expect(rows.getByRole("checkbox", { checked: true })).toHaveCount(3);
    for (const l of ["A", "B", "C"]) await expect(rows.getByRole("checkbox", { name: `Tick Batch ${l}` })).toBeChecked();
    await page.getByRole("radio", { name: "Graph" }).click();
    await expect(graph.getByText("Ticked")).toHaveCount(3);
    // Escape clears
    await page.keyboard.press("Escape");
    await expect(bar).toHaveCount(0);
    await expect(graph.getByText("Ticked")).toHaveCount(0);
    // the node menu
    await graph.getByRole("button", { name: /^Batch E / }).click({ button: "right" });
    await page.getByRole("menuitem", { name: "Tick everything this comes after" }).click();
    await expect(graph.getByText("Ticked")).toHaveCount(3);
    await page.keyboard.press("Escape");
    await graph.getByRole("button", { name: /^Batch D / }).click({ button: "right" });
    if (shots !== undefined) await page.screenshot({ path: `${shots}/node-menu.png` });
    await page.getByRole("menuitem", { name: "Tick everything that comes after this" }).click();
    await expect(graph.getByText("Ticked")).toHaveCount(2);
    await page.keyboard.press("Escape");
    await expect(bar).toHaveCount(0);
    await expect(graph.getByText("Ticked")).toHaveCount(0);
    // queue three by a box again. The page may have scrolled meanwhile so far that the graph's top edge sits
    // under the sticky header, where a drag would start on the header: bring the graph to the middle, then measure again
    await graph.evaluate((el) => { el.scrollIntoView({ block: "center" }); });
    const [a2, c2] = [await rect("Batch A"), await rect("Batch C")];
    await page.mouse.move(a2.x + 20, a2.y - 6);
    await page.mouse.down();
    await page.mouse.move(c2.x + c2.width / 2, a2.y + a2.height / 2, { steps: 8 });
    await page.mouse.up();
    await expect(graph.getByText("Ticked")).toHaveCount(3);
    await bar.getByRole("button", { name: /^Queue 3/ }).click();
    await expect.poll(() => queuedKeys(page)).toEqual([...before, "demo/batch#1", "demo/batch#2", "demo/batch#3"]);
    await expect(bar).toHaveCount(0);
    await page.request.post("/api/queue/set", { data: { keys: before, version: null } });
  });

  test("a box drag ticks only what it covers while the page is slow to measure the boxes again", async ({ page }) => {
    // a loaded machine, made certain: once the graph is drawn, every size report comes 2 s late (2026-12-23: a redraw
    // dropped the boxes' measurements and the next pointer move ticked all five, which failed ticket 346's landing)
    await page.addInitScript(() => {
      sessionStorage.setItem("vertical-test", "1");
      localStorage.removeItem("sbhub.graphLayout");
      const Real = window.ResizeObserver;
      window.ResizeObserver = class extends Real {
        constructor(cb: ResizeObserverCallback) {
          super((entries, self) => {
            if (document.documentElement.dataset.slow === "1") setTimeout(() => { cb(entries, self); }, 2_000);
            else cb(entries, self);
          });
        }
      };
    });
    await page.goto("/next/?project=demo&map=demo%2Fbatch");
    const graph = page.getByTestId("map-graph");
    await expect(graph.locator(".react-flow__node")).toHaveCount(5);
    await expect(graph.locator(".react-flow__edge").first()).toBeAttached();
    await graph.evaluate((el) => { el.scrollIntoView({ block: "center" }); });
    const a = await graph.getByRole("button", { name: /^Batch A / }).boundingBox();
    const c = await graph.getByRole("button", { name: /^Batch C / }).boundingBox();
    if (a === null || c === null) throw new Error("the row is not on screen");
    await page.evaluate(() => { document.documentElement.dataset.slow = "1"; });
    await page.mouse.move(a.x + 20, a.y - 6);
    await page.mouse.down();
    for (let n = 1; n <= 8; n += 1) {
      await page.mouse.move(a.x + 20 + ((c.x + c.width / 2 - a.x - 20) * n) / 8, a.y - 6 + ((a.height / 2 + 6) * n) / 8);
      await page.waitForTimeout(50); // the page redraws between two moves
    }
    await page.mouse.up();
    await expect(page.getByTestId("selection-bar")).toContainText("3 tickets ticked");
    await expect(graph.getByText("Ticked")).toHaveCount(3);
  });

  test("at 375 px a plain list shows instead of the graph, and nothing scrolls sideways", async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 800 });
    await page.goto("/next/?project=demo&map=demo%2Fboard");
    const list = page.getByRole("list", { name: "Tickets of the map" });
    await expect(list.getByRole("listitem")).toHaveCount(8);
    await expect(page.getByTestId("map-graph")).toHaveCount(0);
    await expect(list.getByRole("listitem").nth(2)).toContainText("next 1");
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await list.getByRole("button", { name: /Show the queue in order/ }).click();
    await expect(page.getByRole("dialog")).toBeVisible();
  });

  for (const scheme of ["light", "dark"] as const) {
    test(`axe finds no serious or critical issue on a map (${scheme}); screenshot`, async ({ page }) => {
      // A whole-page axe scan ran past 30 s at load 42 (ticket 153's hub check); slow() gives it 90 s.
      test.slow();
      const { default: AxeBuilder } = await import("@axe-core/playwright");
      await page.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
      await page.goto("/next/?project=demo&map=demo%2Fboard");
      await expect(page.getByTestId("map-graph").locator(".react-flow__node")).toHaveCount(9);
      await page.waitForTimeout(800);
      const dir = process.env.SB_SHOTS;
      if (dir !== undefined) await page.screenshot({ path: `${dir}/map-${scheme}-1440.png` });
      const r = await new AxeBuilder({ page }).analyze();
      const bad = r.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
      expect(bad.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`)).toEqual([]);
    });
  }
});

test.describe("Map head", () => {
  const bare = "/next/?project=demo&map=demo%2Fbare";
  test("a map without checks says its tickets are judged by the review and can still be queued; setting checks removes the note", async ({ page }) => {
    await page.request.post("/api/__bare");
    await page.goto(bare);
    const head = page.getByTestId("map-head");
    await expect(head.getByRole("heading", { name: "The bare map" })).toBeVisible();
    await expect(head.getByText("Four tickets and no checks yet.")).toBeVisible();
    await expect(head.getByText("No checks: a ticket without its own is judged by the review of its Done when only")).toBeVisible();
    await expect(head.getByRole("button", { name: "Queue this map" })).toBeEnabled();
    await expect(page.getByTestId("map-counts")).toHaveText("1 stuck · 1 need a decision · 2 without checks");
    const dir = process.env.SB_SHOTS;
    if (dir !== undefined) {
      await page.screenshot({ path: `${dir}/maphead-1440-nochecks.png` });
      await page.setViewportSize({ width: 375, height: 800 });
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
      await page.screenshot({ path: `${dir}/maphead-375-nochecks.png` });
      await page.setViewportSize({ width: 1440, height: 900 });
    }
    // set the checks: the note goes
    await head.getByRole("button", { name: "Set them" }).click();
    await head.getByLabel("Checks of this map, separated by ;").fill("pnpm test; pnpm lint");
    await head.getByRole("button", { name: "Save checks" }).click();
    await expect(head.getByText("No checks: a ticket without its own is judged by the review of its Done when only")).toHaveCount(0);
    await expect(page.getByTestId("map-counts")).toHaveText("2 can run · 1 stuck · 1 need a decision");
    await expect(head.getByText("Checks (2)")).toBeVisible();
    // queue the whole map: the third, after the first, is in line too
    const before = (await queuedKeys(page)).length;
    await head.getByRole("button", { name: "Queue this map" }).click();
    await expect(page.getByTestId("map-queued")).toHaveText("Queued 3 tickets; left 1 ticket: needs your decision.");
    await expect(page.getByTestId("map-counts")).toHaveText("3 queued · 1 need a decision");
    expect((await queuedKeys(page)).length).toBe(before + 3);
    expect(await queuedKeys(page)).toEqual(expect.arrayContaining(["demo/bare#1", "demo/bare#2", "demo/bare#3"]));
    await page.request.post("/api/__restore");
    await expect(head.getByRole("button", { name: "Queue this map" })).toBeDisabled();
  });

  test("the head holds at 375 px and in dark: one column, nothing scrolls sideways; screenshots", async ({ page }) => {
    const dir = process.env.SB_SHOTS;
    await page.goto("/next/?project=demo&map=demo%2Fboard");
    await expect(page.getByTestId("map-head")).toBeVisible();
    await expect(page.getByTestId("map-counts")).toHaveText("1 done · 1 running · 1 queued · 1 can run · 2 stuck · 1 need a decision");
    await page.waitForTimeout(800);
    if (dir !== undefined) await page.screenshot({ path: `${dir}/maphead-1440.png` });
    await page.setViewportSize({ width: 375, height: 800 });
    await page.goto(bare);
    await expect(page.getByTestId("map-head")).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.emulateMedia({ colorScheme: "dark" });
    await page.goto("/next/?project=demo&map=demo%2Fboard");
    await expect(page.getByTestId("map-head")).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    if (dir !== undefined) await page.screenshot({ path: `${dir}/maphead-375-dark.png` });
  });
});

test.describe("Ticket table", () => {
  const rowsOf = (page: Page) => page.getByTestId("ticket-rows").getByRole("row");
  const bar = (page: Page) => page.getByTestId("selection-bar");
  const tick = (page: Page, title: string) => page.getByRole("checkbox", { name: `Tick ${title}`, exact: true });

  test("tick three tickets that can run, press Queue, and all three are queued", async ({ page }) => {
    await page.goto("/next/?view=queue&project=demo&map=demo%2Fbatch");
    await expect(rowsOf(page)).toHaveCount(5);
    await expect(bar(page)).toHaveCount(0);
    for (const l of ["A", "B", "C"]) await tick(page, `Batch ${l}`).check();
    await expect(bar(page)).toContainText("3 tickets ticked");
    await expect(bar(page).getByRole("button", { name: /^Queue 3/ })).toBeVisible();
    // nothing ticked is queued yet, so Unqueue has nothing to do
    await expect(bar(page).getByRole("button", { name: /^Unqueue 0/ })).toBeDisabled();
    await bar(page).getByRole("button", { name: /^Queue 3/ }).click();
    await expect(page.getByRole("status").last()).toContainText("Queued 3 tickets.");
    expect(await queuedKeys(page)).toEqual(expect.arrayContaining(["demo/batch#1", "demo/batch#2", "demo/batch#3"]));
    await expect(rowsOf(page).filter({ hasText: "Batch A" })).toContainText("queued, number");
  });

  test("tick two, Comment, and both notes carry the comment; a refusal is named by its title", async ({ page }) => {
    await page.goto("/next/?view=queue&project=demo&map=demo%2Fbatch");
    await tick(page, "Batch D").check();
    await tick(page, "Batch E").check();
    // Queue skips what is already queued: here none of the two, so it applies to both and Unqueue to none
    await bar(page).getByRole("button", { name: /^Comment 2/ }).click();
    await page.getByRole("textbox", { name: "Comment" }).fill("fail");
    await page.getByRole("button", { name: "Comment on 2 tickets" }).click();
    await expect(page.getByRole("alert").last()).toContainText("Commented on 0 of 2. Failed: Batch D (refused for the test); Batch E (refused for the test)");
    await page.getByRole("textbox", { name: "Comment" }).fill("Checked by hand");
    await page.getByRole("button", { name: "Comment on 2 tickets" }).click();
    await expect(page.getByRole("status").last()).toContainText("Commented on 2 tickets.");
    const actions = (await (await page.request.get("/api/__actions")).json()) as { action: string; key: string; text: string }[];
    expect(actions.filter((a) => a.action === "comment" && a.text === "Checked by hand").map((a) => a.key).sort()).toEqual(["demo/batch#4", "demo/batch#5"]);
    await expect(bar(page)).toHaveCount(0);
  });

  test("a button says how many it applies to and skips; Drop asks once and confirms with the count", async ({ page }) => {
    await page.goto("/next/?view=queue&project=demo&map=demo%2Fbatch");
    await tick(page, "Batch A").check(); // queued by the first test
    await tick(page, "Batch D").check();
    await expect(bar(page).getByRole("button", { name: /^Queue 1\s*skips 1/ })).toBeVisible();
    await expect(bar(page).getByRole("button", { name: /^Unqueue 1\s*skips 1/ })).toBeVisible();
    await expect(bar(page).getByRole("button", { name: /^Drop 1\s*skips 1/ })).toBeVisible();
    await bar(page).getByRole("button", { name: /^Drop/ }).click();
    await page.getByRole("textbox", { name: "Reason for dropping" }).fill("Not needed");
    await page.getByRole("button", { name: "Drop 1 ticket", exact: true }).click();
    await expect(page.getByRole("status").last()).toContainText("Dropped 1 ticket, skipped 1.");
    const actions = (await (await page.request.get("/api/__actions")).json()) as { action: string; key: string }[];
    expect(actions.filter((a) => a.action === "drop").map((a) => a.key)).toEqual(["demo/batch#4"]);
  });

  test("the 'can run now' chip's count is the fixture's ready count, apart from 'can run after another'", async ({ page }) => {
    const state = (await (await page.request.get("/api/state")).json()) as { queue: { items: { key: string; state: string; kind: string }[] } };
    const tickets = (await (await page.request.get("/api/tickets")).json()) as { map: string; num: number; state: string }[];
    const busy = new Set(state.queue.items.filter((i) => ["queued", "running", "done"].includes(i.state)).map((i) => i.key));
    const ready = tickets.filter((t) => t.map.startsWith("demo/") && t.state === "ready" && !busy.has(`${t.map}#${String(t.num)}`)).length;
    expect(ready).toBeGreaterThan(0);
    await page.goto("/next/?view=queue&project=demo");
    const chip = page.getByRole("group", { name: "State" }).getByRole("button", { name: /^can run now/ });
    await expect(chip).toContainText(String(ready));
    await expect(page.getByRole("group", { name: "State" }).getByRole("button", { name: /^can run after another/ })).toHaveCount(0);
    await chip.click();
    await expect(rowsOf(page)).toHaveCount(ready);
    await expect(page).toHaveURL(/ts=can\+run\+now/);
    // a sort by a column header is kept in the link too
    await page.getByRole("button", { name: "Title", exact: true }).click();
    await expect(page).toHaveURL(/sort=title/);
    const titles = await rowsOf(page).locator("td:nth-child(2) > div > a").allInnerTexts();
    expect(titles).toEqual([...titles].sort((a, b) => a.toLowerCase().localeCompare(b.toLowerCase())));
  });

  test("Space ticks the focused row, Shift-click a range, the header box every row shown", async ({ page }) => {
    await page.goto("/next/?view=queue&project=demo&map=demo%2Fbatch&sort=title");
    await expect(rowsOf(page)).toHaveCount(5);
    await rowsOf(page).first().focus();
    await page.keyboard.press("Space");
    await expect(tick(page, "Batch A")).toBeChecked();
    await expect(bar(page)).toContainText("1 ticket ticked");
    await tick(page, "Batch D").click({ modifiers: ["Shift"] });
    for (const l of ["A", "B", "C", "D"]) await expect(tick(page, `Batch ${l}`)).toBeChecked();
    await expect(tick(page, "Batch E")).not.toBeChecked();
    await expect(bar(page)).toContainText("4 tickets ticked");
    await page.keyboard.press("Space");
    await page.getByRole("checkbox", { name: "Tick every ticket shown" }).check();
    await expect(bar(page)).toContainText("5 tickets ticked");
    await page.getByRole("checkbox", { name: "Tick every ticket shown" }).uncheck();
    await expect(bar(page)).toHaveCount(0);
  });

  test("a map shows Graph | Table, kept in the link, with finished tickets in the table", async ({ page }) => {
    await page.goto("/next/?project=demo&map=demo%2Fboard");
    await expect(page.getByTestId("map-graph")).toBeVisible();
    await page.getByRole("radio", { name: "Table" }).click();
    await expect(page).toHaveURL(/mv=table/);
    await expect(page.getByTestId("map-graph")).toHaveCount(0);
    await expect(rowsOf(page)).toHaveCount(8);
    await expect(rowsOf(page).filter({ hasText: "Draw the header" })).toContainText("done");
    await expect(rowsOf(page).filter({ hasText: "Show the queue in order" })).toContainText("queued");
    await page.reload();
    await expect(page.getByRole("radio", { name: "Table" })).toHaveAttribute("aria-checked", "true");
    await page.getByRole("radio", { name: "Graph" }).click();
    await expect(page.getByTestId("map-graph")).toBeVisible();
    await expect(page).not.toHaveURL(/mv=/);
  });

  test("at 375 px the table is one column and nothing scrolls sideways", async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 800 });
    await page.goto("/next/?view=queue&project=demo");
    await expect(rowsOf(page).first()).toBeVisible();
    await tick(page, "Batch A").check();
    await expect(bar(page)).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    const dir = process.env.SB_SHOTS;
    if (dir !== undefined) await page.screenshot({ path: `${dir}/table-375.png` });
    await bar(page).getByRole("button", { name: /^Comment/ }).click();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  });

  for (const [scheme, url] of [["light", "/next/?view=queue&project=demo"], ["dark", "/next/?project=demo&map=demo%2Fboard&mv=table"]] as const) {
    test(`axe finds no serious or critical issue on the table (${scheme}); screenshot`, async ({ page }) => {
      // A whole-page axe scan ran past 30 s at load 42 (ticket 153's hub check); slow() gives it 90 s.
      test.slow();
      const { default: AxeBuilder } = await import("@axe-core/playwright");
      await page.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
      await page.goto(url);
      await expect(rowsOf(page).first()).toBeVisible();
      await tick(page, scheme === "light" ? "Batch B" : "Show the queue in order").check();
      await tick(page, scheme === "light" ? "Batch C" : "Fix the sheet's focus").check();
      await page.waitForTimeout(500);
      const dir = process.env.SB_SHOTS;
      if (dir !== undefined) await page.screenshot({ path: `${dir}/table-${scheme}-1440.png` });
      const r = await new AxeBuilder({ page }).analyze();
      const bad = r.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
      expect(bad.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`)).toEqual([]);
    });
  }
});

test.describe("Run tab: why it waits, how many at once, which account and model", () => {
  interface Calls { parallel: { repo: string; n: number | "auto" }[]; agentMax: { name: string; n: number | null }[]; agents: string[][]; itemAgent: Record<string, unknown>[]; options: Record<string, unknown>[] }
  const calls = async (page: Page): Promise<Calls> => (await page.request.get("/api/__calls")).json() as Promise<Calls>;
  const noSideways = (page: Page): Promise<boolean> => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);

  test("a waiting row says what it waits for; a project runs automatically or up to a number, on the Models tab", async ({ page }) => {
    await page.goto("/next/?rt=maps");
    const row = page.locator("li[data-key='demo/board#3']");
    await expect(row.getByTestId("wait-reason")).toHaveText("waits for Run the board against the real hub: both change src/");
    await page.getByTestId("status-button").click();
    await expect(page.getByTestId("eta-fold")).toBeVisible();
    await expect(page.getByTestId("repo-line")).toHaveCount(0); // Run holds no limits
    await page.getByRole("tab", { name: "Models" }).click();
    const line = page.getByTestId("repo-line").first();
    await expect(line.getByTestId("repo-words")).toContainText("2 running · 1 shares files with other work");
    const most = line.getByRole("combobox", { name: "Agents at once in demo" });
    await expect(most).toHaveValue("2");
    await most.selectOption({ label: "Automatic" });
    await expect.poll(async () => (await calls(page)).parallel).toEqual([{ repo: "/demo", n: "auto" }]);
    await expect(most).toHaveValue("");
    await most.selectOption({ label: "Up to 2" });
    await expect.poll(async () => (await calls(page)).parallel.at(-1)).toEqual({ repo: "/demo", n: 2 });
    await expect(most).toHaveValue("2");
  });

  test("the toolbar shows the time the run has left, with no time input; final review lives on the Models tab", async ({ page }) => {
    await page.goto("/next/?view=run");
    await expect(page.locator("input[type=time]")).toHaveCount(0);
    const chip = page.getByTestId("status-button");
    await expect(chip).toContainText(/^~.+ left$/);
    await chip.click();
    await expect(page.locator("input[type=time]")).toHaveCount(0);
    // the Status fold-out: what runs, then each map's time left folded away
    await expect(page.getByTestId("status").getByRole("list", { name: "Running now" })).toBeVisible();
    await page.getByTestId("eta-fold").locator(":scope > summary").click();
    // earlier tests may have queued more; the demo board's queued ticket is always listed
    await expect(page.getByTestId("eta-map").first()).toBeVisible();
    await expect(page.getByTestId("eta-maps")).toContainText("The demo board");
    await expect(page.getByTestId("eta-maps")).toContainText("queued at 90 min each");
    await page.screenshot({ path: "/Users/danamador/Documents/Second Brain/wayfinder/sb-workflow/runs/2026-11-19-hub-typed/183-media/eta-popover.png" });
    await page.getByRole("tab", { name: "Models" }).click();
    const box = page.getByRole("checkbox", { name: "Final review after the last ticket" });
    await expect(box).not.toBeChecked();
    await box.click();
    await expect(box).toBeChecked();
    expect((await calls(page)).options.at(-1)).toMatchObject({ final_review: true });
    await page.screenshot({ path: "/Users/danamador/Documents/Second Brain/wayfinder/sb-workflow/runs/2026-11-19-hub-typed/183-media/run-settings.png" });
  });

  test("an account's two bars, and its switch calls the agents route", async ({ page }) => {
    await page.goto("/next/?view=run");
    await page.getByTestId("status-button").click();
    await page.getByRole("tab", { name: "Models" }).click();
    const spare = page.locator("[data-testid=account-line][data-account='spare']");
    await expect(spare.getByRole("progressbar", { name: "5 hours use" })).toHaveAttribute("aria-valuenow", "90");
    await expect(spare.getByRole("progressbar", { name: "week use" })).toHaveAttribute("aria-valuenow", "70");
    await expect(spare.getByRole("switch")).toHaveAttribute("aria-checked", "false");
    await spare.getByRole("switch").click();
    await expect(spare.getByRole("switch")).toHaveAttribute("aria-checked", "true");
    // the switch turns on from the predicted state before its POST lands: wait for the call, not read it once
    await expect.poll(async () => (await calls(page)).agents.at(-1)).toEqual(["main", "spare"]);
    await spare.getByRole("switch").click();
    await expect(spare.getByRole("switch")).toHaveAttribute("aria-checked", "false");
    // its own limit; Auto gives it back to the hub
    const most = spare.getByRole("combobox", { name: "The most agents at once on spare" });
    await expect(most).toHaveValue("");
    await most.selectOption({ label: "Up to 6" });
    await expect(most).toHaveValue("6");
    await most.selectOption({ label: "Auto, up to 4" });
    await expect(most).toHaveValue("");
    expect((await calls(page)).agentMax).toEqual([{ name: "spare", n: 6 }, { name: "spare", n: null }]);
    // hidden, it leaves the list and can be brought back
    await spare.getByRole("button", { name: "Hide spare" }).click();
    await expect(spare).toHaveCount(0);
    await page.getByTestId("hidden-accounts").getByRole("button", { name: "Show spare again" }).click();
    await expect(spare).toBeVisible();
    // the last account cannot be switched off
    await expect(page.locator("[data-testid=account-line][data-account='main']").getByRole("switch")).toBeDisabled();
  });

  test("a row's menu sets its account and model; the row shows them; ticked rows get the same from the bar", async ({ page }) => {
    await page.goto("/next/?rt=maps");
    const row = page.locator("li[data-key='demo/board#3']");
    await row.getByRole("button", { name: /the account and model for/ }).click();
    await page.getByRole("option", { name: /^spare/ }).click();
    await expect(row.getByTestId("row-agent")).toHaveText("spare");
    await row.getByRole("button", { name: /the account and model for/ }).click();
    await page.getByRole("listbox", { name: "Model" }).getByRole("option", { name: "opus" }).click();
    await expect(row.getByTestId("row-agent")).toHaveText("spare · opus");
    const c = (await calls(page)).itemAgent;
    expect(c.slice(-2)).toEqual([{ key: "demo/board#3", name: "spare" }, { key: "demo/board#3", model: "opus" }]);
    await row.getByRole("checkbox").check();
    const bar = page.getByTestId("tick-bar");
    await expect(bar).toContainText("1 ticket ticked");
    await bar.getByRole("button", { name: "Set account and model" }).click();
    await page.getByRole("option", { name: /^The run's accounts/ }).click();
    await expect(row.getByTestId("row-agent")).toHaveText("pool · opus");
    await expect(bar).toHaveCount(0);
  });

  test("at 375 px nothing scrolls sideways, with a row ticked", async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 800 });
    await page.goto("/next/?rt=maps");
    await page.locator("li[data-key='demo/board#3']").getByRole("checkbox").check();
    await expect(page.getByTestId("tick-bar")).toBeVisible();
    expect(await noSideways(page)).toBe(true);
  });

  for (const [scheme, w] of [["light", 1440], ["dark", 375]] as const) {
    test(`axe is clean and a picture is taken (${scheme}, ${String(w)} px)`, async ({ page }) => {
      // A whole-page axe scan ran past 30 s at load 42 (ticket 153's hub check); slow() gives it 90 s.
      test.slow();
      const { default: AxeBuilder } = await import("@axe-core/playwright");
      await page.setViewportSize({ width: w, height: w === 375 ? 800 : 900 });
      await page.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
      await page.goto("/next/?rt=maps");
      await page.locator("li[data-key='demo/board#3']").getByRole("checkbox").check();
      await page.waitForTimeout(500);
      const dir = process.env.SB_SHOTS;
      if (dir !== undefined) await page.screenshot({ path: `${dir}/limits-${String(w)}-${scheme}.png`, fullPage: true });
      const r = await new AxeBuilder({ page }).analyze();
      const bad = r.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
      expect(bad.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`)).toEqual([]);
    });
  }
});

test("Review finished now: not there while no ticket waits for a review, on with the count once one has landed, and says when a map's review comes", async ({ page, request }) => {
  await request.post("/api/__restore");
  await page.setViewportSize({ width: 375, height: 800 });
  await page.goto("/next/?rt=maps");
  await expect(page.getByTestId("blocks")).toBeVisible();
  await expect(page.getByRole("button", { name: /to review$/ })).toHaveCount(0);
  await request.post("/api/__between");
  await page.getByRole("button", { name: "1 to review" }).click({ timeout: 10_000 });
  const one = page.getByRole("button", { name: "Review 1 finished now" });
  await expect(one).toBeEnabled({ timeout: 10_000 });
  await expect(page.getByTestId("review-now")).toContainText("finished tickets are reviewed when its run ends");
  const dir = process.env.SB_SHOTS;
  await page.getByTestId("review-now").scrollIntoViewIfNeeded();
  if (dir !== undefined) await page.screenshot({ path: `${dir}/126-phone.png` });
  await request.post("/api/__restore");
});

test("A finished ticket says what holds its map's review, and its map's button reviews that map alone", async ({ page, request }) => {
  await request.post("/api/__restore");
  await request.post("/api/__held");
  const dir = process.env.SB_SHOTS;
  const states = async (): Promise<Record<string, string>> => {
    const s = (await (await request.get("/api/state")).json()) as { queue: { items: { key: string; state: string }[] } };
    return Object.fromEntries(s.queue.items.filter((i) => ["demo/board#2", "demo/board#6", "other/site#1"].includes(i.key)).map((i) => [i.key, i.state]));
  };
  await page.setViewportSize({ width: 1440, height: 900 });

  // the map view: the header's button, the box and the table's row say what holds it
  await page.goto("/next/?project=demo&map=demo%2Fboard");
  const head = page.getByTestId("map-head");
  await expect(head).toContainText("2 finished tickets wait for review, held by: 1 queued, 2 running");
  await expect(head.getByRole("button", { name: "Review this map now" })).toBeEnabled();
  await expect(page.getByTestId("map-graph")).toContainText("Held: 1 queued, 2 running");
  if (dir !== undefined) {
    await head.screenshot({ path: `${dir}/map-head.png` });
    await page.getByTestId("map-graph").scrollIntoViewIfNeeded();
    await page.screenshot({ path: `${dir}/map-view.png` });
  }
  await page.getByRole("radio", { name: "Table" }).click();
  await expect(page.locator("tr[data-key='demo/board#2']")).toContainText("Review waits: 1 queued, 2 running");

  // the run's graph says it on the boxes
  await page.goto("/next/?view=run");
  await expect(page.getByTestId("night-graph")).toContainText("Held: 1 queued, 2 running");
  await expect(page.getByTestId("night-graph")).toContainText("Held: counter-review till ");
  if (dir !== undefined) {
    await page.screenshot({ path: `${dir}/run-graph.png` });
    await page.getByTestId("night-bar").filter({ hasText: "counter-review" }).scrollIntoViewIfNeeded();
    await page.getByTestId("night-graph").screenshot({ path: `${dir}/counter-bar.png` });
  }

  // the Running tab: a frame a map, each with its own button
  await runTab(page, "Running");
  const frames = page.getByTestId("map-frame");
  await expect(frames).toHaveCount(2);
  const demo = frames.filter({ hasText: "The demo board" });
  const site = frames.filter({ hasText: "The shop site" });
  await expect(demo).toContainText("held by: 1 queued, 2 running");
  await expect(site).toContainText("held by: counter-review till ");

  await demo.getByRole("button", { name: "Review this map now" }).click();
  await expect.poll(states).toEqual({ "demo/board#2": "review", "demo/board#6": "review", "other/site#1": "landed" });
  // its tickets stay listed while the review runs; only the button goes
  await expect(demo.getByRole("button", { name: "Review this map now" })).toHaveCount(0);
  await expect(site.getByRole("button", { name: "Review this map now" })).toBeVisible();

  // the button over every tab still starts what is left
  await page.goto("/next/?rt=maps");
  await page.getByRole("button", { name: "1 to review" }).click();
  await page.getByRole("button", { name: "Review 1 finished now" }).click();
  await expect.poll(states).toEqual({ "demo/board#2": "review", "demo/board#6": "review", "other/site#1": "review" });

  // a narrow screen's list names it too
  await request.post("/api/__held");
  await page.setViewportSize({ width: 375, height: 800 });
  await page.goto("/next/?project=demo&map=demo%2Fboard");
  const list = page.getByRole("list", { name: "Tickets of the map" });
  await expect(list).toContainText("Review waits: 1 queued, 2 running");
  if (dir !== undefined) {
    await list.scrollIntoViewIfNeeded();
    await page.screenshot({ path: `${dir}/phone-map.png` });
  }
  await request.post("/api/__restore");
});

test("Review this map now is off on a read-only page", async ({ page, request }) => {
  await request.post("/api/__restore");
  await request.post("/api/__held");
  await page.addInitScript(() => { Object.assign(window, { __SB_WIDGET__: true }); });
  await page.goto("/next/?project=demo&map=demo%2Fboard");
  await expect(page.getByTestId("map-head").getByRole("button", { name: "Review this map now" })).toBeDisabled();
  await request.post("/api/__restore");
});

/** The rows the real hub sent for a ticket with no checks and one with no Done when (contract/fixtures/unready/). */
test("a map of recorded hub rows names the ticket with no Done when at 375 px, and Queue this map is off when all would be skipped", async ({ page }) => {
  const body = (file: string): unknown => (JSON.parse(readFileSync(new URL(`../../contract/fixtures/unready/${file}`, import.meta.url), "utf8")) as { body: unknown }).body;
  // the links the server in front of the hub adds
  const links = (name: "GET /api/tickets" | "GET /api/map", file: string): unknown => addLinks(name, body(file), { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} });
  const rows = links("GET /api/tickets", "tickets.json") as { map: string; title: string }[];
  const route = links("GET /api/map", "map.json") as { tickets: { title: string }[] };
  let only = "";
  const keep = (t: { title: string }): boolean => only === "" || t.title === only;
  await page.route("**/api/tickets", (r) => r.fulfill({ json: rows.filter(keep) }));
  await page.route("**/api/map?**", (r) => r.fulfill({ json: { ...route, tickets: route.tickets.filter(keep) } }));
  await page.setViewportSize({ width: 375, height: 800 });
  await page.goto("/next/?project=repo&map=repo%2Fbare");
  const head = page.getByTestId("map-head");
  await expect(page.getByTestId("map-counts")).toHaveText("1 without checks · 1 with no Done when");
  await expect(head.getByRole("button", { name: "Queue this map" })).toBeEnabled();
  const list = page.getByRole("list", { name: "Tickets of the map" });
  await expect(list.getByRole("button", { name: /No Done when/ }).last()).toContainText("No Done when");
  await expect(list).not.toContainText("Stuck behind another");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  const dir = process.env.SB_SHOTS;
  if (dir !== undefined) await page.screenshot({ path: `${dir}/unready-375.png`, fullPage: true });
  only = "No Done when";
  await page.reload();
  await expect(head.getByRole("button", { name: "Queue this map" })).toBeDisabled();
  await expect(head.getByText("No ticket here can be queued now.")).toBeVisible();
  if (dir !== undefined) await head.screenshot({ path: `${dir}/unready-off-375.png` });
});

/** What the Run view puts first, and what it says when a read fails (ticket 158). */
test.describe("Run: what needs you first", () => {
  test.beforeEach(async ({ request }) => { await request.post("/api/__restore"); });
  test.afterEach(async ({ request }) => { await request.post("/api/__restore"); });

  const top = async (l: Locator): Promise<number> => (await l.boundingBox())?.y ?? Number.NaN;

  test("at 375 px every tab of Run, what needs you and the flow's first ticket are on the first screen", async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 800 });
    await page.goto("/next/?view=run");
    const first = page.getByTestId("night-list").getByRole("listitem").first();
    await expect(first).toBeVisible();
    expect(await top(first)).toBeLessThan(700);
    const tabs = page.getByRole("tablist", { name: "Run" });
    expect(await tabs.evaluate((e) => e.scrollWidth <= e.clientWidth)).toBe(true); // no tab is cut off
    await page.getByRole("button", { name: /needs? you$/ }).click();
    await expect(page.getByTestId("run-needs").locator("li[data-status]").first()).toBeVisible();
    await page.keyboard.press("Escape");
    // the agents are one line above the graph until opened
    await expect(page.getByTestId("crew")).toBeHidden();
    await page.getByTestId("crew-fold").locator(":scope > summary").click();
    await expect(page.getByTestId("crew")).toBeVisible();
    await runTab(page, "Running");
    await expect(page.getByTestId("other-chats")).toBeVisible();
    await runTab(page, "Queue");
    await expect(page.getByRole("region", { name: "Queue a map" })).toBeVisible();
  });

  for (const view of ["home", "run"]) {
    test(`no row that waits shows more than 2 buttons outside its menu, on ${view}`, async ({ page }) => {
      await page.goto(`/next/?view=${view}`);
      if (view === "run") await page.getByRole("button", { name: /needs? you$/ }).click();
      const rows = page.getByTestId(view === "home" ? "home" : "run-needs").locator("li[data-status]");
      await expect(rows.first()).toBeVisible();
      const buttons = await rows.evaluateAll((all) => all.map((r) => [...r.querySelectorAll("button")].filter((b) => b.checkVisibility()).length));
      expect(Math.max(...buttons)).toBeLessThanOrEqual(2);
    });
  }

  test("a ticket list that cannot be read is said, with when it was last read", async ({ page }) => {
    let fail = false;
    await page.route("**/api/tickets*", (route) => (fail ? route.fulfill({ status: 500, body: "no" }) : route.continue()));
    await page.goto("/next/?view=run");
    await expect(page.getByTestId("night-graph")).toBeVisible();
    await expect(page.getByTestId("tickets-read")).toHaveCount(0);
    fail = true;
    // the next change on the hub makes the page read the list again
    await page.request.post("/api/__advance");
    await expect(page.getByTestId("tickets-read")).toContainText(/could not be read, trying again\. Last read .*\d:\d\d/, { timeout: 30_000 });
  });

  test("a ticket list that never could be read is said too", async ({ page }) => {
    await page.route("**/api/tickets*", (route) => route.fulfill({ status: 500, body: "no" }));
    await page.goto("/next/?view=run");
    await expect(page.getByTestId("tickets-read")).toContainText("The ticket list could not be read yet", { timeout: 30_000 });
  });

  test("a stopping run shows no end time", async ({ page }) => {
    await page.goto("/next/?rt=maps");
    const line = page.getByTestId("night-line");
    await expect(line).toContainText("the queue ends about");
    await page.request.post("/api/night/stop", { data: { mode: "after" } });
    await expect(page.getByTestId("run-head")).toHaveAttribute("data-stopping", "true");
    await expect(line).not.toContainText("ends about");
    const chip = page.getByTestId("status-button");
    await expect(chip).not.toContainText(/ left$/);
    await chip.click();
    await expect(page.getByTestId("status")).not.toContainText(/About .+ left/);
  });

  test("the graph zooms only with Ctrl or Cmd held; another view starts at the top", async ({ page }) => {
    await page.goto("/next/?project=demo&map=demo%2Fbatch");
    const graph = page.getByTestId("map-graph");
    await expect(graph.locator(".react-flow__node")).toHaveCount(5);
    await graph.evaluate((e) => { e.scrollIntoView({ block: "center" }); });
    await page.waitForTimeout(500);
    const zoom = (): Promise<string> => graph.locator(".react-flow__viewport").evaluate((e) => (e as HTMLElement).style.transform);
    const before = await zoom();
    await graph.hover();
    await page.mouse.wheel(0, 120);
    await page.waitForTimeout(300);
    expect(await zoom()).toBe(before);
    for (const key of ["Control", "Meta"] as const) {
      const was = await zoom();
      await page.keyboard.down(key);
      await page.mouse.wheel(0, -120);
      await expect.poll(zoom).not.toBe(was);
      await page.keyboard.up(key);
    }
    await page.evaluate(() => { window.scrollTo(0, document.body.scrollHeight); });
    expect(await page.evaluate(() => window.scrollY)).toBeGreaterThan(0);
    await page.getByRole("tablist", { name: "Views" }).getByRole("tab", { name: /^History/ }).click();
    await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(0);
  });
});
