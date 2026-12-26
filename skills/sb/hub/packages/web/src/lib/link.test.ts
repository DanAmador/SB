import { beforeEach, describe, expect, it, vi } from "vitest";
import { readLink, writeLink } from "./link.ts";

describe("the map opened in the run's graph (fm)", () => {
  it("a link keeps it, and opens Run", () => {
    const l = readLink("?fm=p%2Fa");
    expect([l.view, l.fm]).toEqual(["run", "p/a"]);
    expect(readLink(writeLink(l))).toEqual(l);
    const past = readLink("?view=history&night=n1&fm=p%2Fa");
    expect(readLink(writeLink(past))).toEqual(past);
    expect(readLink("?view=run").fm).toBe("");
  });

  describe("setLink", () => {
    const [push, replace] = [vi.fn(), vi.fn()];
    beforeEach(() => {
      vi.resetModules();
      push.mockClear();
      replace.mockClear();
      vi.stubGlobal("location", { search: "?view=run", pathname: "/next/", hash: "" });
      vi.stubGlobal("history", { pushState: push, replaceState: replace });
      return () => { vi.unstubAllGlobals(); };
    });

    it("opening a map and going back up are steps Back returns from; the page's own settling is not", async () => {
      const { setLink } = await import("./link.ts");
      setLink({ fm: "p/a" });
      expect(push).toHaveBeenLastCalledWith(null, "", "/next/?view=run&fm=p%2Fa");
      setLink({ fm: "" });
      expect(push).toHaveBeenCalledTimes(2);
      setLink({ fm: "p/b" }, true);
      expect(push).toHaveBeenCalledTimes(2);
      expect(replace).toHaveBeenLastCalledWith(null, "", "/next/?view=run&fm=p%2Fb");
    });

    it("another view, run, project or map starts at the cards; a ticket keeps the open map", async () => {
      const { setLink } = await import("./link.ts");
      const last = (): string => String([...push.mock.calls, ...replace.mock.calls].at(-1)?.[2]);
      setLink({ fm: "p/a" });
      setLink({ t: "p/a#1" });
      expect(last()).toContain("fm=p%2Fa");
      for (const go of [{ view: "history" }, { night: "n1" }, { project: "p" }, { map: "p/b" }] as const) {
        setLink({ fm: "p/a" });
        push.mockClear();
        replace.mockClear();
        setLink(go);
        expect(last()).not.toContain("fm=");
      }
    });
  });
});
