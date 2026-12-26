import { expect, test, type Page } from "@playwright/test";

// Run's Flow tab: the graph with one panel beside it, which lists the agents or shows the open ticket.
test.beforeEach(async ({ request }) => {
  await request.post("/api/__restore");
});
const dock = (page: Page) => page.getByTestId("flow-dock");
const card = (page: Page, map: string) => page.getByTestId("night-graph").locator(`[data-testid="map-card"][data-map="${map}"]`);
/** The live run with the demo board's map open: the steps layout of its tickets. */
const BOARD = "/next/?view=run&fm=demo%2Fboard";
const box = (page: Page, title: string) => page.getByTestId("night-graph").locator(".react-flow__node-box").filter({ hasText: title });

test("the panel says which agent runs, ran and reviewed what; Highlight lights only its boxes", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  await page.goto(BOARD);
  const now = dock(page).locator("ul[aria-label$=' works on']");
  await expect(now.locator("button[data-key]")).toHaveCount(3);
  const agent = dock(page).getByTestId("crew-agent").filter({ hasText: "Run the board against the real hub" });
  await expect(agent).toHaveCount(1);
  const name = (await agent.getAttribute("data-agent")) ?? "";
  // the box names the same agent
  await expect(box(page, "Run the board against the real hub").getByTestId("live-line")).toContainText(name);
  const light = agent.getByRole("button", { name: /^Highlight/ });
  await light.click();
  await expect(light).toHaveAttribute("aria-pressed", "true");
  await expect(box(page, "Run the board against the real hub").locator("button").first()).not.toHaveClass(/opacity-25/);
  await expect(box(page, "Show the queue in order").locator("button").first()).toHaveClass(/opacity-25/); // no agent has had it yet
  await light.click();
  await expect(box(page, "Show the queue in order").locator("button").first()).not.toHaveClass(/opacity-25/);
  expect(errors).toEqual([]);
});

test("a box opens its ticket beside the graph; another box switches it; the arrows step through what runs; Escape goes back to the agents", async ({ page }) => {
  await page.goto(BOARD);
  await box(page, "Run the board against the real hub").locator("button").first().click();
  const ticket = page.getByTestId("docked-ticket");
  await expect(ticket).toContainText("Run the board against the real hub");
  await expect(page).toHaveURL(/t=demo%2Fboard%235/);
  await expect(dock(page).getByTestId("crew")).toBeHidden();
  // the graph stays usable: it is no modal
  await box(page, "Read the accounts' usage").locator("button").first().click();
  await expect(page).toHaveURL(/t=demo%2Fboard%238/);
  await expect(ticket).toContainText("Read the accounts' usage");
  const seen = new Set<string>();
  for (let n = 0; n < 3; n += 1) {
    const was = page.url();
    await ticket.getByRole("button", { name: "Next running ticket" }).click();
    await expect(page).not.toHaveURL(was);
    seen.add(page.url());
  }
  expect(seen.size).toBe(3);
  await page.keyboard.press("Escape");
  await expect(ticket).toHaveCount(0);
  await expect(dock(page).getByTestId("crew")).toBeVisible();
});

test("a row under Needs from another map opens that ticket, picked in its own map's flow", async ({ page }) => {
  await page.goto("/next/?view=run&t=other%2Fsite%233");
  const g = page.getByTestId("night-graph");
  const ticket = page.getByTestId("docked-ticket");
  await expect(g.getByTestId("open-map")).toContainText("The shop site");
  const row = ticket.getByRole("region", { name: "Needs" }).getByRole("button", { name: "Wait on the shop's fonts" }); // the board map's title for its ticket 7
  await expect(row).toContainText("Board"); // the other map's name
  await row.click();
  await expect(page).toHaveURL(/t=demo%2Fboard%237/);
  await expect(page).toHaveURL(/fm=demo%2Fboard/);
  await expect(g.getByTestId("open-map")).toContainText("The demo board");
  await expect(g.locator('.react-flow__node[data-id="demo/board#7"]')).toHaveClass(/outline-3/);
  await expect(g.locator('.react-flow__node[data-id="demo/board#7"]')).toBeInViewport();
  await expect(ticket.getByRole("region", { name: "Unblocks" }).getByRole("button", { name: "Write the shop's copy" })).toBeVisible();
});

test("on a narrower screen a box opens the sheet, and the agents fold above the graph", async ({ page }) => {
  await page.setViewportSize({ width: 1100, height: 800 });
  await page.goto(BOARD);
  await expect(page.getByTestId("crew-fold")).toBeVisible();
  await expect(dock(page)).toHaveCount(0);
  await box(page, "Run the board against the real hub").locator("button").first().click();
  await expect(page.getByRole("dialog")).toContainText("Run the board against the real hub");
  await expect(page.getByTestId("docked-ticket")).toHaveCount(0);
});

for (const scheme of ["light", "dark"] as const) {
  test(`axe finds no serious or critical issue with the agents and with a ticket beside the graph (${scheme}); screenshots`, async ({ page }) => {
    test.slow();
    const { default: AxeBuilder } = await import("@axe-core/playwright");
    await page.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
    await page.goto(BOARD);
    await expect(dock(page).getByTestId("crew-agent").first()).toBeVisible();
    for (const what of ["agents", "ticket"]) {
      if (what === "ticket") {
        await box(page, "Run the board against the real hub").locator("button").first().click();
        await expect(page.getByTestId("docked-ticket")).toBeVisible();
      }
      await page.waitForTimeout(800);
      await page.screenshot({ path: test.info().outputPath(`flow-${what}-${scheme}.png`) });
      const r = await new AxeBuilder({ page }).analyze();
      const bad = r.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
      expect(bad.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`)).toEqual([]);
    }
  });
}

test("the graph opens by steps: each ticket below what it waits for, its time on its box, arrows clear of the boxes; pointing at one lights its chain", async ({ page, request }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  await request.post("/api/__many"); // a map whose own tickets wait for each other
  await page.goto("/next/?view=run&fm=shop%2Fbasket");
  const g = page.getByTestId("night-graph");
  await expect(g.getByTestId("night-step").filter({ hasText: "Step 1" }).first()).toBeAttached();
  await expect(g.locator(".react-flow__node-box")).toHaveCount(5); // the basket's tickets of the run, not the other eleven maps'
  await expect(box(page, "basket, part 2").getByTestId("box-time")).toContainText("since ");
  // every arrow points down: its box sits lower than the one it comes from
  const edges = g.locator(".react-flow__edge");
  await expect(edges.first()).toBeAttached();
  const wrong = await g.evaluate((el) => {
    const top = (id: string): number => el.querySelector(`.react-flow__node[data-id="${id}"]`)?.getBoundingClientRect().top ?? NaN;
    return [...el.querySelectorAll(".react-flow__edge")].map((e) => (e.getAttribute("data-id") ?? "").split(">")).filter(([a = "", b = ""]) => a.split("/")[0] === b.split("/")[0] && !(top(a) < top(b)));
  });
  expect(wrong).toEqual([]);
  await expect(g.locator(".in-chain")).toHaveCount(0);
  const to = ((await edges.first().getAttribute("data-id")) ?? "").split(">")[1] ?? "";
  await g.locator(`.react-flow__node[data-id="${to}"] button`).first().focus();
  await g.locator(`.react-flow__node[data-id="${to}"]`).dispatchEvent("mouseover");
  await expect(g.locator(".in-chain").first()).toBeAttached();
  expect(errors).toEqual([]);
});

test("a browser that kept the old Vertical choice opens by steps; Settings still has the time graph", async ({ page }) => {
  await page.addInitScript(() => { if (sessionStorage.getItem("seen") === null) { sessionStorage.setItem("seen", "1"); localStorage.setItem("sbhub.graphLayout", "vertical"); } });
  await page.goto("/next/?view=run");
  const g = page.getByTestId("night-graph");
  await expect(g.getByTestId("map-card")).toHaveCount(2);
  await page.getByRole("button", { name: /settings/i }).click();
  await page.getByRole("radio", { name: /^Vertical/ }).click();
  await page.keyboard.press("Escape");
  await expect(g.locator(".react-flow__node-now")).toHaveCount(1);
  await expect(g.getByTestId("night-step")).toHaveCount(0);
  await expect(g.getByTestId("map-card")).toHaveCount(0);
});

test.describe("the run opens on one card per map", () => {
  const keys = (page: Page) => page.getByTestId("night-graph").locator(".react-flow__node-box").evaluateAll((els) => els.map((e) => e.getAttribute("data-id") ?? "").sort());
  const BOARDS = ["demo/board#3", "demo/board#5", "demo/board#6", "demo/board#7", "demo/board#8"];

  test("a click on a card opens that map's tickets alone; a reload keeps them; Back and All maps show the cards", async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(String(e)));
    await page.goto("/next/?view=run");
    const g = page.getByTestId("night-graph");
    await expect(g.getByTestId("map-card")).toHaveCount(2);
    await expect(g.locator(".react-flow__node-box")).toHaveCount(0);
    await expect(card(page, "demo/board")).toContainText("1 of 5 done");
    await expect(card(page, "demo/board").getByTestId("card-bar")).toHaveCount(5);
    // the shop's ticket 3 waits for the board's ticket 7
    await expect(g.locator(".react-flow__edge")).toHaveCount(1);
    await expect(g.locator(".react-flow__edge")).toHaveAttribute("data-id", "demo/board>other/site");

    await card(page, "demo/board").click();
    await expect(page).toHaveURL(/fm=demo%2Fboard/);
    await expect(g.getByTestId("open-map")).toContainText("The demo board");
    await expect(g.locator(".react-flow__node-box")).toHaveCount(5);
    expect(await keys(page)).toEqual(BOARDS);
    await page.reload();
    await expect(g.locator(".react-flow__node-box")).toHaveCount(5);
    expect(await keys(page)).toEqual(BOARDS);
    await page.goBack();
    await expect(g.getByTestId("map-card")).toHaveCount(2);
    await expect(page).not.toHaveURL(/fm=/);

    await card(page, "other/site").click();
    await expect(g.locator(".react-flow__node-box")).toHaveCount(2);
    await g.getByRole("button", { name: "All maps" }).click();
    await expect(g.getByTestId("map-card")).toHaveCount(2);
    expect(errors).toEqual([]);
  });

  for (const scheme of ["light", "dark"] as const) {
    test(`a tag names the other map a ticket comes from or leads to; no tag covers a box or a tag; a click opens that map with the linked ticket picked (${scheme}); screenshots`, async ({ page, request }) => {
      test.slow();
      const { default: AxeBuilder } = await import("@axe-core/playwright");
      await request.post("/api/__many");
      await page.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
      await page.goto("/next/?view=run&fm=shop%2Fbasket");
      const g = page.getByTestId("night-graph");
      const tag = (name: string) => g.getByTestId("map-tag").filter({ hasText: name });
      await expect(tag("From Catalogue")).toHaveAttribute("title", "Catalogue: catalogue, part 5");
      await expect(tag("To Orders")).toHaveCount(1);
      await expect(tag("To Payments")).toHaveCount(1);
      await expect(g.getByTestId("map-tag")).toHaveCount(3);
      await page.waitForTimeout(800);
      const rects = await g.locator('[data-testid="map-tag"], .react-flow__node-box').evaluateAll((els) => els.map((e) => ({ tag: e.getAttribute("data-testid") === "map-tag", r: e.getBoundingClientRect().toJSON() as DOMRect })));
      const covered = rects.flatMap((a, n) => rects.slice(n + 1).filter((b) => (a.tag || b.tag) && a.r.left < b.r.right && b.r.left < a.r.right && a.r.top < b.r.bottom && b.r.top < a.r.bottom));
      expect(covered).toEqual([]);
      await page.screenshot({ path: test.info().outputPath(`tags-${scheme}.png`) });
      const r = await new AxeBuilder({ page }).analyze();
      expect(r.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`)).toEqual([]);

      // part 4 is on the way to what Payments waits for, not on the way to Orders
      await box(page, "basket, part 4").locator("button").first().click();
      await expect(tag("To Orders").locator("..")).toHaveClass(/opacity-25/);
      await expect(tag("To Payments").locator("..")).not.toHaveClass(/opacity-25/);
      await expect(tag("From Catalogue").locator("..")).not.toHaveClass(/opacity-25/);
      await page.waitForTimeout(800);
      await page.screenshot({ path: test.info().outputPath(`tags-picked-${scheme}.png`) });

      await tag("From Catalogue").click();
      await expect(page).toHaveURL(/fm=shop%2Fcatalogue/);
      await expect(page).toHaveURL(/t=shop%2Fcatalogue%235/);
      await expect(g.getByTestId("open-map")).toContainText("The catalogue every shop page reads");
      await expect(page.getByTestId("docked-ticket")).toContainText("catalogue, part 5");
      await expect(tag("To Basket")).toHaveCount(1);
      await expect(g.locator(".in-chain").first()).toBeAttached();
      await page.goBack();
      await expect(g.getByTestId("open-map")).toContainText("The basket keeps what you put in it");
    });
  }

  test("a link with an open ticket opens on that ticket's map, and closing the ticket stays there", async ({ page }) => {
    await page.goto("/next/?view=run&t=other%2Fsite%233");
    const g = page.getByTestId("night-graph");
    await expect(page.getByTestId("docked-ticket")).toBeVisible();
    await expect(g.getByTestId("open-map")).toContainText("The shop site");
    expect(await keys(page)).toEqual(["other/site#3", "other/site#4"]);
    await page.keyboard.press("Escape");
    await expect(page.getByTestId("docked-ticket")).toHaveCount(0);
    await expect(g.getByTestId("open-map")).toContainText("The shop site");
  });

  test("an ended run in History has the same two layers", async ({ page }) => {
    await page.goto("/next/?view=history&night=n-old");
    const g = page.getByTestId("night-graph");
    await expect(g.getByTestId("map-card")).toHaveCount(2);
    await card(page, "demo/board").click();
    await expect(page).toHaveURL(/fm=demo%2Fboard/);
    await expect(g.locator(".react-flow__node-box")).toHaveCount(1);
    await page.goBack();
    await expect(g.getByTestId("map-card")).toHaveCount(2);
  });

  for (const scheme of ["light", "dark"] as const) {
    test(`twelve maps: every name and count is on its card, unlinked maps stand below, two that wait for each other share one arrow, pointing at a card fades the rest; axe (${scheme}); screenshots`, async ({ page, request }) => {
      test.slow();
      const { default: AxeBuilder } = await import("@axe-core/playwright");
      await request.post("/api/__many");
      await page.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
      await page.setViewportSize({ width: 1440, height: 1500 }); // tall enough that the whole run opens in view
      await page.goto("/next/?view=run");
      const g = page.getByTestId("night-graph");
      await expect(g.getByTestId("map-card")).toHaveCount(12);
      await expect(card(page, "shop/basket")).toContainText("Basket");
      await expect(card(page, "shop/basket")).toContainText("1 of 5 done");
      await expect(card(page, "shop/basket")).toContainText("1 active");
      const y = async (map: string): Promise<number> => (await card(page, map).boundingBox())?.y ?? NaN;
      for (const linked of ["shop/catalogue", "shop/delivery", "shop/help-desk"]) expect(await y("shop/print-labels")).toBeGreaterThan(await y(linked));
      const both = g.locator('.react-flow__edge[data-id="shop/orders>shop/payments"], .react-flow__edge[data-id="shop/payments>shop/orders"]');
      await expect(both).toHaveCount(1);
      await expect(both.locator("path[marker-start][marker-end]")).toHaveCount(1);
      await page.waitForTimeout(800);
      const [canvas, ...cards] = await Promise.all([g.locator(".react-flow").boundingBox(), ...(await g.getByTestId("map-card").all()).map((c) => c.boundingBox())]);
      if (canvas === null) throw new Error("no canvas");
      for (const b of cards) {
        expect(b?.x ?? 0).toBeGreaterThanOrEqual(canvas.x);
        expect((b?.x ?? NaN) + (b?.width ?? NaN)).toBeLessThanOrEqual(canvas.x + canvas.width);
        expect((b?.y ?? NaN) + (b?.height ?? NaN)).toBeLessThanOrEqual(canvas.y + canvas.height);
        expect(b?.width ?? 0).toBeGreaterThanOrEqual(180); // of 240: the name reads at 12 px or more
      }
      await page.screenshot({ path: test.info().outputPath(`cards-${scheme}.png`) });
      const r = await new AxeBuilder({ page }).analyze();
      expect(r.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`)).toEqual([]);

      await card(page, "shop/basket").hover();
      await expect(card(page, "stock/old-barcodes")).toHaveClass(/opacity-25/);
      await expect(card(page, "shop/catalogue")).not.toHaveClass(/opacity-25/);
      await page.waitForTimeout(400);
      await page.screenshot({ path: test.info().outputPath(`cards-pointed-${scheme}.png`) });
      await card(page, "shop/basket").click();
      await expect(g.locator(".react-flow__node-box")).toHaveCount(5);
      await page.waitForTimeout(800);
      await page.screenshot({ path: test.info().outputPath(`opened-${scheme}.png`) });
    });
  }
});
