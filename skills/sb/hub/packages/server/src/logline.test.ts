import { beforeEach, describe, expect, it } from "vitest";
import { resetLogDay, stampLines } from "./logline.ts";

describe("stampLines", () => {
  beforeEach(resetLogDay);

  it("starts every line with HH:MM:SS and names the date once per day", () => {
    const a = new Date(2026, 11, 8, 23, 59, 58);
    const b = new Date(2026, 11, 8, 23, 59, 59);
    const c = new Date(2026, 11, 9, 0, 0, 1);
    expect(stampLines("sb hub: one", a)).toBe("23:59:58 --- 2026-12-08\n23:59:58 sb hub: one\n");
    expect(stampLines("sb hub: two\nthree", b)).toBe("23:59:59 sb hub: two\n23:59:59 three\n");
    const out = stampLines("sb hub: four\n", c);
    expect(out).toBe("00:00:01 --- 2026-12-09\n00:00:01 sb hub: four\n");
    for (const l of out.trimEnd().split("\n")) expect(l).toMatch(/^\d\d:\d\d:\d\d /);
  });
});
