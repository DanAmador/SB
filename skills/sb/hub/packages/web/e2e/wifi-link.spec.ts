/**
 * Settings phone link (ticket 354): inline SVG QR code decodes to the made-up link,
 * re-reads when Settings reopens, and shows the start command when the LAN server is down.
 * WIFI_SHOTS=<folder> saves pictures at 1440 px.
 */
import { join } from "node:path";
import jsQR from "jsqr";
import { PNG } from "pngjs";
import { expect, test } from "@playwright/test";

test.describe.configure({ mode: "serial" });

const LINK_1 = "http://192.0.2.42:8766/v/test-token-0123456789abcdef012345/";
const LINK_2 = "http://198.51.100.7:8766/v/test-token-0123456789abcdef012345/";
const shots = process.env.WIFI_SHOTS ?? "";

function decodeQr(pngBytes: Buffer): string | null {
  const png = PNG.sync.read(pngBytes);
  const res = jsQR(new Uint8ClampedArray(png.data), png.width, png.height);
  return res?.data ?? null;
}

test.beforeEach(async ({ request }) => {
  await request.post("/api/__restore");
  await request.post("/api/__phone", { data: { url: LINK_1, up: true } });
});

test("Settings draws an inline SVG QR code that decodes to the phone link, with Copy and the read-only note", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(String(e)));

  await page.goto("/next/");
  await page.getByRole("button", { name: "Settings" }).click();

  const block = page.getByTestId("phone-block");
  await expect(block).toBeVisible();
  await expect(block.getByTestId("phone-url")).toHaveText(LINK_1);
  await expect(block.getByRole("button", { name: "Copy" })).toBeVisible();
  await expect(block.getByText("Same Wi-Fi only. The phone can look, not change anything.")).toBeVisible();
  await expect(block.getByTestId("phone-down")).toBeHidden();

  const qr = block.getByTestId("phone-qr");
  await expect(qr).toBeVisible();
  const decoded = decodeQr(await qr.screenshot());
  expect(decoded).toBe(LINK_1);
  expect(page.url()).not.toContain("test-token");

  if (shots !== "") await page.screenshot({ path: join(shots, "phone-link-1440.png") });
  expect(errors).toEqual([]);
});

test("reopening Settings reads the new Wi-Fi address and shows the start command when the phone server is down", async ({ page, request }) => {
  await page.goto("/next/");
  const settingsBtn = page.getByRole("button", { name: "Settings" });

  await settingsBtn.click();
  await expect(page.getByTestId("phone-url")).toHaveText(LINK_1);
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("phone-block")).toBeHidden();

  await request.post("/api/__phone", { data: { url: LINK_2, up: false } });

  await settingsBtn.click();
  const block = page.getByTestId("phone-block");
  await expect(block.getByTestId("phone-url")).toHaveText(LINK_2);
  await expect(block.getByTestId("phone-down")).toBeVisible();
  await expect(block.getByTestId("phone-down")).toContainText("sbhub_lan.py serve");

  const decoded = decodeQr(await block.getByTestId("phone-qr").screenshot());
  expect(decoded).toBe(LINK_2);

  if (shots !== "") await page.screenshot({ path: join(shots, "phone-link-down-1440.png") });
});
