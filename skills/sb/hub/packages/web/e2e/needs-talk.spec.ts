import { readFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test } from "@playwright/test";
import { addLinks } from "@sb-hub/contract";

/** Needs a talk at phone width (ticket 247): the ticket rows are the hub's own /api/tickets answer, recorded by
 * tests/test_contract_fixtures.py, two of them not ready. Every reason wraps instead of being cut off.
 * SB_SHOTS=<folder> saves a picture of the list. */
const SHOTS = process.env.SB_SHOTS;
const fx = JSON.parse(readFileSync(join(import.meta.dirname, "../../contract/fixtures/tickets.json"), "utf8")) as { body: unknown };
const rows = addLinks("GET /api/tickets", fx.body, { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} });

test.use({ viewport: { width: 390, height: 844 } });

test("Needs a talk lists the two not-ready tickets with every reason readable at 390 px", async ({ page }) => {
  await page.route(/\/api\/tickets(\?|$)/, (route) => route.fulfill({ json: rows }));
  await page.goto("/next/");
  const part = page.getByRole("region", { name: "Needs a talk" });
  await part.getByRole("heading", { name: "Needs a talk" }).click();
  const list = part.getByRole("list", { name: "Tickets that need a talk" });
  await expect(list.locator(":scope > li")).toHaveCount(2);
  for (const [title, reason] of [["H", /its Done when is not a numbered list/], ["G", /it has no Done when/]] as const) {
    const why = list.getByRole("list", { name: `Why ${title} cannot run alone` });
    await expect(why.getByText(reason)).toBeVisible();
  }
  // nothing in the section is wider than its box: no reason, title or map runs off the edge
  const cut = await part.evaluate((el) => [...el.querySelectorAll("span, p, a, button")].filter((e) => e.scrollWidth > e.clientWidth + 1).map((e) => e.textContent));
  expect(cut).toEqual([]);
  const box = await part.boundingBox();
  expect((box?.x ?? 0) + (box?.width ?? 0)).toBeLessThanOrEqual(390);
  await part.scrollIntoViewIfNeeded();
  if (SHOTS) await part.screenshot({ path: join(SHOTS, "needs-talk-390.png") });
});
