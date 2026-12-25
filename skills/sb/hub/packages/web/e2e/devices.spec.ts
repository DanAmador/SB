import { expect, test } from "@playwright/test";

/** The Devices popup: connect a computer, do the one step it asks for, give it a project, take it off again. SB_E2E_SHOTS=<folder> saves pictures. */
const shot = async (page: import("@playwright/test").Page, name: string): Promise<void> => {
  if (process.env.SB_E2E_SHOTS) await page.screenshot({ path: `${process.env.SB_E2E_SHOTS}/${name}.png` });
};
const fits = (page: import("@playwright/test").Page): Promise<boolean> => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);

test("a device is connected, signed in, given a project and removed", async ({ page, request }) => {
  await request.post("/api/__restore", { data: {} });
  await page.goto("/next/?view=run");
  await page.getByTestId("devices-button").click();
  const pop = page.getByTestId("devices");
  await expect(pop.getByText("MacBook", { exact: true })).toBeVisible();
  await expect(pop.getByRole("heading", { name: "Where projects run" })).toHaveCount(0);

  // an address with no user is refused in words, and what was typed stays
  await pop.getByLabel("Connect a device").fill("laptop.local");
  await pop.getByRole("button", { name: "Connect", exact: true }).click();
  await expect(page.getByText(/write it as user@name\.local/)).toBeVisible();
  await expect(pop.getByLabel("Connect a device")).toHaveValue("laptop.local");
  await pop.getByRole("button", { name: "First time? Prepare the device" }).click();
  await expect(pop.getByTestId("connect").locator("code")).toContainText("Add-WindowsCapability -Online -Name OpenSSH.Server");
  await expect(pop.getByTestId("connect").locator("code")).toContainText("ssh-ed25519 AAAAfixture");
  await shot(page, "devices-connect");
  await pop.getByRole("radio", { name: "Mac or Linux" }).click();
  await expect(pop.getByTestId("connect").locator("code")).toContainText("authorized_keys");

  await pop.getByLabel("Connect a device").fill("me@laptop.local");
  await pop.getByRole("button", { name: "Connect", exact: true }).click();
  const card = pop.locator('[data-device="laptop"]');
  await expect(card.getByTestId("device-state")).toHaveText("Needs a step");
  await expect(card.locator("code")).toHaveText("claude update; claude auth login");
  await expect(pop.getByTestId("connect")).toHaveCount(0);
  await shot(page, "devices-setup");
  await card.getByRole("button", { name: "Check laptop now" }).click();
  await expect(card.getByTestId("device-state")).toHaveText("Ready");
  await expect(card.locator("code")).toHaveCount(0);

  // a project that can leave this Mac is given to it; one that cannot says so
  await pop.getByLabel("Where camino runs").selectOption("laptop");
  await expect(card).toContainText("1 project");
  await expect(pop.locator('[data-project="game"]')).toContainText("This Mac only");
  await shot(page, "devices");

  // switched off: it keeps its project, which runs here meanwhile, and asks for nothing
  const flip = card.getByRole("switch", { name: "laptop takes work" });
  await expect(flip).toHaveAttribute("aria-checked", "true");
  await flip.click();
  await expect(card.getByTestId("device-state")).toHaveText("Switched off");
  await expect(flip).toHaveAttribute("aria-checked", "false");
  await expect(card).toContainText("Its 1 project runs on this Mac until it is on again.");
  await expect(card.getByRole("button", { name: "Check laptop now" })).toBeDisabled();
  await expect(pop.getByLabel("Where camino runs")).toHaveValue("laptop");
  await expect(pop.getByLabel("Where camino runs").locator("option:checked")).toHaveText("laptop (off)");
  await shot(page, "devices-off");
  await page.setViewportSize({ width: 375, height: 800 });
  await expect.poll(() => fits(page)).toBe(true);
  await shot(page, "devices-off-phone");
  await flip.press("Space");
  await expect(card.getByTestId("device-state")).toHaveText("Ready");
  await expect(flip).toBeFocused();
  await page.setViewportSize({ width: 375, height: 800 });
  await expect.poll(() => fits(page)).toBe(true);
  await expect(card).toBeInViewport();
  await shot(page, "devices-phone");

  await card.getByRole("button", { name: "Remove laptop" }).click();
  await expect(card).toContainText("Its 1 project will run on this Mac again.");
  await card.getByRole("button", { name: "Remove", exact: true }).click();
  await expect(card).toHaveCount(0);
  await expect(pop.getByTestId("connect")).toBeVisible();
  await request.post("/api/__restore", { data: {} });
});
