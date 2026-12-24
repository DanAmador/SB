/** A session's thread in its panel: its replies, your messages with how far they got, its question, and the reply box. */
import { expect, test, type Page } from "@playwright/test";

const open = async (page: Page, agent: string): Promise<ReturnType<Page["getByRole"]>> => {
  await page.goto(`/next/?rt=maps&sess=${encodeURIComponent(agent)}`);
  const thread = page.getByRole("dialog").getByRole("region", { name: "Thread" });
  await expect(thread).toBeVisible();
  return thread;
};

test("a worker's thread shows its replies as Markdown, and a reply goes from waiting to delivered", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  const thread = await open(page, "demo/board#5");
  const log = thread.getByRole("log", { name: "Replies and your messages" });
  await expect(log).toContainText("Reading the ticket and the board's tests first.");
  await expect(log.locator("strong", { hasText: "Found it." })).toBeVisible();
  await expect(log.locator("ul li", { hasText: "the poll drops it" })).toBeVisible();
  const box = thread.getByRole("textbox", { name: "Your reply" });
  await expect(thread.getByRole("button", { name: "Send" })).toBeDisabled();
  await box.fill("Leave the header alone.");
  await box.press("ControlOrMeta+Enter");
  await expect(box).toHaveValue("");
  const mine = log.getByRole("listitem").filter({ hasText: "Leave the header alone." });
  await expect(mine).toContainText("waiting");
  // newest last, and in view
  await expect(log.locator(":scope > li").last()).toContainText("Leave the header alone.");
  await expect(mine).toBeInViewport();
  // the worker's next step hands it over
  await page.request.get("/api/item/feed?key=demo%2Fboard%235&log=5.log&after=0");
  await expect(mine).toContainText(/delivered \d\d:\d\d/);
  expect(errors).toEqual([]);
});

test("a session's open question is in its thread with its answer buttons, and not in another's", async ({ page }) => {
  const thread = await open(page, "s-1");
  await expect(thread).toContainText("Ship the new board tonight?");
  await expect(thread.getByRole("button", { name: /^Yes/ })).toBeVisible();
  await expect(thread.getByRole("button", { name: /^Not yet/ })).toBeVisible();
  await expect((await open(page, "demo/board#5")).getByText("Ship the new board tonight?")).toHaveCount(0);
});

test("a session with no replies says so and still has the box; at 375 px nothing scrolls sideways", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 800 });
  const thread = await open(page, "h-1");
  await expect(thread).toContainText("No replies to show yet.");
  await expect(thread.getByRole("textbox", { name: "Your reply" })).toBeEnabled();
  await open(page, "s-1");
  expect(await page.getByRole("dialog").evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
});

test("screenshots of the thread", async ({ page }) => {
  const dir = process.env.SB_SHOTS;
  test.skip(dir === undefined, "SB_SHOTS names the folder to write to");
  const shoot = async (scheme: "light" | "dark", agent: string, name: string): Promise<void> => {
    await page.emulateMedia({ colorScheme: scheme });
    await expect((await open(page, agent)).getByRole("log")).toContainText("waiting");
    await expect(page.locator("[data-testid=map-block][data-map='demo/board']")).toBeAttached();
    await page.waitForTimeout(600);
    await page.screenshot({ path: `${dir ?? ""}/${name}` });
  };
  await page.request.post("/api/send", { data: { to: "demo/board#5", text: "Use the short title." } });
  await page.request.get("/api/item/feed?key=demo%2Fboard%235&log=5.log&after=0");
  await page.request.post("/api/send", { data: { to: "demo/board#5", text: "Then tell me what is left." } });
  await page.request.post("/api/send", { data: { to: "s-1", text: "Show me the plan first." } });
  await page.setViewportSize({ width: 1440, height: 900 });
  await shoot("light", "demo/board#5", "thread-worker-light.png");
  await shoot("dark", "s-1", "thread-question-dark.png");
  await page.setViewportSize({ width: 375, height: 800 });
  await shoot("light", "s-1", "thread-question-375.png");
});
