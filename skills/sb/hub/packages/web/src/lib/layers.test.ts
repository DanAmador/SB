import { describe, expect, it } from "vitest";
import { chainOf, directLinks, layoutLayers, roundedPath, type Layers, type Link } from "./layers.ts";

const BOX = { w: 220, h: 112 };
const lay = (ids: string[], links: Link[]) => layoutLayers(ids, links, BOX);

/** Every straight piece of every arrow, with the ticket it comes from. */
const pieces = (l: Layers) => l.edges.flatMap((e) => e.points.slice(1).map((b, k) => ({ from: e.from, a: e.points[k] ?? b, b })));
/** Pieces that run through a box, and pairs of two tickets' uprights that lie on each other. */
function faults(l: Layers): { through: number; onTop: number } {
  const ps = pieces(l);
  let through = 0;
  let onTop = 0;
  for (const { a, b } of ps) {
    for (const at of l.at.values()) {
      if (Math.max(a.x, b.x) > at.x + 1 && Math.min(a.x, b.x) < at.x + BOX.w - 1 && Math.max(a.y, b.y) > at.y + 1 && Math.min(a.y, b.y) < at.y + BOX.h - 1) through += 1;
    }
  }
  for (const [n, p] of ps.entries()) {
    for (const q of ps.slice(n + 1)) {
      if (p.from === q.from || p.a.x !== p.b.x || q.a.x !== q.b.x || Math.abs(p.a.x - q.a.x) > 3) continue;
      if (Math.min(p.b.y, q.b.y) - Math.max(p.a.y, q.a.y) > 1) onTop += 1;
    }
  }
  return { through, onTop };
}
/** A made-up run: each ticket waits for up to three earlier ones, the same every time. */
function made(n: number, seed: number): { ids: string[]; links: Link[] } {
  let s = seed;
  const next = (m: number): number => {
    s = (s * 1103515245 + 12345) % 2147483648;
    return Math.floor((s / 2147483648) * m);
  };
  const ids = Array.from({ length: n }, (_, k) => `t${String(k)}`);
  const links: Link[] = [];
  for (let k = 1; k < n; k += 1) for (let j = next(4); j > 0; j -= 1) links.push([`t${String(Math.max(0, k - 1 - next(12)))}`, `t${String(k)}`]);
  return { ids, links };
}

describe("directLinks", () => {
  it("leaves out a link a longer way already says, and the one that closes a loop", () => {
    expect(directLinks([["a", "b"], ["b", "c"], ["a", "c"]])).toEqual([["a", "b"], ["b", "c"]]);
    expect(directLinks([["a", "b"], ["b", "a"], ["a", "a"], ["a", "b"]])).toEqual([["a", "b"]]);
  });
});

describe("chainOf", () => {
  it("is all that comes before a ticket and all that comes after, not its neighbours' other ways", () => {
    expect([...chainOf([["a", "b"], ["b", "c"], ["a", "x"], ["y", "c"]], "b")].sort()).toEqual(["a", "b", "c"]);
  });
});

describe("layoutLayers", () => {
  it("puts each ticket one row below the last one it waits for", () => {
    const l = lay(["a", "b", "c", "d"], [["a", "b"], ["b", "c"], ["a", "d"], ["c", "d"]]);
    expect(["a", "b", "c", "d"].map((k) => l.at.get(k)?.layer)).toEqual([0, 1, 2, 3]);
    expect(l.rows).toHaveLength(4);
  });

  it("draws a chain as one straight line", () => {
    const l = lay(["a", "b", "c"], [["a", "b"], ["b", "c"]]);
    for (const e of l.edges) expect(e.points).toHaveLength(2);
    expect(new Set(pieces(l).flatMap((p) => [p.a.x, p.b.x])).size).toBe(1);
  });

  it("ends every arrow on the top of the box it points at, and starts it under the one it leaves", () => {
    const { ids, links } = made(40, 7);
    const l = lay(ids, links);
    for (const e of l.edges) {
      const [a, b] = [l.at.get(e.from), l.at.get(e.to)];
      const [first, last] = [e.points[0], e.points.at(-1)];
      expect(first).toEqual({ x: (a?.x ?? 0) + BOX.w / 2, y: (a?.y ?? 0) + BOX.h });
      expect(last?.y).toBe(b?.y);
      expect((last?.x ?? 0) - (b?.x ?? 0)).toBeGreaterThan(0);
      expect((last?.x ?? 0) - (b?.x ?? 0)).toBeLessThan(BOX.w);
    }
  });

  it("runs no arrow through a box, lays no two tickets' arrows on each other and overlaps no box, over many made-up runs", () => {
    for (let seed = 1; seed <= 20; seed += 1) {
      const { ids, links } = made(40, seed);
      const l = lay(ids, links);
      expect(faults(l), `seed ${String(seed)}`).toEqual({ through: 0, onTop: 0 });
      const at = [...l.at.values()];
      for (const [n, a] of at.entries()) for (const b of at.slice(n + 1)) if (a.layer === b.layer) expect(Math.abs(a.x - b.x)).toBeGreaterThanOrEqual(BOX.w);
    }
  });

  it("holds for no ticket, and for tickets nothing links", () => {
    expect(lay([], [])).toMatchObject({ rows: [], edges: [], w: 0, h: 0 });
    expect(lay(["a", "b"], []).rows).toHaveLength(1);
  });

  it("lays out 150 tickets in under half a second", () => {
    const { ids, links } = made(150, 3);
    lay(ids, links);
    const t = process.cpuUsage();
    lay(ids, links);
    expect(process.cpuUsage(t).user / 1000).toBeLessThan(500);
  });
});

describe("roundedPath", () => {
  it("rounds a corner, never by more than half its shorter side", () => {
    expect(roundedPath([{ x: 0, y: 0 }, { x: 0, y: 40 }, { x: 10, y: 40 }])).toBe("M0 0L0 32Q0 40 5 40L10 40");
    expect(roundedPath([])).toBe("");
  });
});
