import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, it } from "vitest";
import { pinnedServer } from "./pinned.ts";

function setup(): { home: string; main: string; copy: string } {
  const root = mkdtempSync(join(tmpdir(), "sb-pin-"));
  const home = join(root, "home");
  const main = join(root, "main");
  const copy = join(root, "copy");
  for (const d of [home, main, join(copy, "skills/sb/hub/packages/server/src")]) mkdirSync(d, { recursive: true });
  writeFileSync(join(copy, "skills/sb/hub/packages/server/src/index.ts"), "");
  return { home, main, copy };
}

it("runs nothing else with no pin", () => {
  const { home, main } = setup();
  expect(pinnedServer(home, main)).toBeUndefined();
});

it("hands the main checkout's server over to the pinned copy's, and the copy runs itself", () => {
  const { home, main, copy } = setup();
  writeFileSync(join(home, "hub-pinned.json"), JSON.stringify({ dir: copy, sha: "abc", main, why: "x", at: 1 }));
  expect(pinnedServer(home, main)).toBe(join(copy, "skills/sb/hub/packages/server/src/index.ts"));
  expect(pinnedServer(home, copy)).toBeUndefined();
});

it("ignores a pin that is not JSON or names a copy with no server", () => {
  const { home, main, copy } = setup();
  writeFileSync(join(home, "hub-pinned.json"), "{not json");
  expect(pinnedServer(home, main)).toBeUndefined();
  writeFileSync(join(home, "hub-pinned.json"), JSON.stringify({ dir: join(copy, "gone") }));
  expect(pinnedServer(home, main)).toBeUndefined();
});
