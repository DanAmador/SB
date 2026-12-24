/**
 * Lays tickets out by what waits for what: row 0 waits for nothing here, every other ticket sits one row below the
 * last one it waits for. Arrows never cross a box: they leave a box's bottom middle, run sideways only in the gap
 * between two rows, each ticket on a line of its own there, and pass a row in a free lane between its boxes. All the
 * arrows of one ticket share one trunk. Where things sit depends only on the ids and the links, so a ticket that
 * starts or ends moves nothing. Pure: no React, no DOM.
 */
export interface Point {
  x: number;
  y: number;
}
export type Link = readonly [from: string, to: string];
export interface Layers {
  /** Each box's top-left corner and its row. */
  at: Map<string, Point & { layer: number }>;
  /** The top of each row. */
  rows: number[];
  edges: { from: string; to: string; points: Point[] }[];
  w: number;
  h: number;
}

/** Between two boxes of a row. */
const BOX_GAP = 24;
/** Room for a trunk that passes a row, and between two of them. */
const LANE = 12;
/** Between a row's bottom and the first line in the gap, between two lines, and from the last line to the next row. */
const LINE_TOP = 18;
const LINE_GAP = 12;
const LINE_FOOT = 28;
/** A gap with straight arrows only. */
const PLAIN_GAP = 44;
/** Arrows into one box end this far apart, and this far in from its sides. */
const PORT = 14;
const PORT_SIDE = 18;
/** Between two groups of tickets no arrow joins. */
const GROUP_GAP = 56;
const SWEEPS = 16;
/** Two uprights closer than this read as one line. */
const SAME = 8;

/** The links without a loop (the one that closes it goes) and without those a longer way already says: with a > b > c, a > c is left out. */
export function directLinks(links: readonly Link[]): Link[] {
  const next = new Map<string, Set<string>>();
  const reaches = (from: string, to: string, skip?: string): boolean => {
    const seen = new Set<string>([from]);
    const todo = [...(next.get(from) ?? [])].filter((n) => n !== skip);
    for (let k = todo.pop(); k !== undefined; k = todo.pop()) {
      if (k === to) return true;
      if (seen.has(k)) continue;
      seen.add(k);
      todo.push(...(next.get(k) ?? []));
    }
    return false;
  };
  const kept: Link[] = [];
  for (const [a, b] of links) {
    if (a === b || next.get(a)?.has(b) === true || reaches(b, a)) continue;
    next.set(a, (next.get(a) ?? new Set()).add(b));
    kept.push([a, b]);
  }
  return kept.filter(([a, b]) => !reaches(a, b, b));
}

/** Everything on the way to a ticket and after it, itself included. */
export function chainOf(links: readonly Link[], id: string): Set<string> {
  const out = new Set<string>([id]);
  for (const [f, t] of [[0, 1], [1, 0]] as const) {
    const todo = [id];
    for (let k = todo.pop(); k !== undefined; k = todo.pop()) {
      for (const l of links) {
        if (l[f] !== k || (out.has(l[t]) && l[t] !== id)) continue;
        out.add(l[t]);
        todo.push(l[t]);
      }
    }
  }
  return out;
}

/** A box, or the lane its trunk takes through a row it only passes. */
interface Unit {
  id: string;
  /** The box whose trunk this is; its own id for a box. */
  src: string;
  box: boolean;
  w: number;
  x: number;
  up: Unit[];
  down: Unit[];
}

/** The nearest places to `want` that keep the order and the room `apart` between neighbours (weighted least squares). */
function spread(want: readonly number[], weight: readonly number[], apart: (k: number) => number): number[] {
  const shift: number[] = [];
  let s = 0;
  for (let k = 0; k < want.length; k += 1) {
    if (k > 0) s += apart(k);
    shift.push(s);
  }
  const blocks: { sum: number; w: number; n: number }[] = [];
  for (const [k, v] of want.entries()) {
    const w = weight[k] ?? 1;
    let b = { sum: (v - (shift[k] ?? 0)) * w, w, n: 1 };
    for (let last = blocks.at(-1); last !== undefined && last.sum / last.w > b.sum / b.w; last = blocks.at(-1)) {
      b = { sum: b.sum + last.sum, w: b.w + last.w, n: b.n + last.n };
      blocks.pop();
    }
    blocks.push(b);
  }
  const out: number[] = [];
  for (const b of blocks) for (let k = 0; k < b.n; k += 1) out.push(b.sum / b.w + (shift[out.length] ?? 0));
  return out;
}

const mean = (xs: readonly number[]): number => xs.reduce((a, b) => a + b, 0) / xs.length;

/** Arrow pairs that cross between two rows, for the rows' order as it stands. */
function crossings(rows: readonly (readonly Unit[])[]): number {
  let n = 0;
  for (const [r, row] of rows.entries()) {
    const at = new Map((rows[r + 1] ?? []).map((u, k) => [u, k]));
    const ends = row.map((u) => u.down.map((d) => at.get(d) ?? 0));
    for (let a = 0; a < ends.length; a += 1) for (let b = a + 1; b < ends.length; b += 1) for (const x of ends[a] ?? []) for (const y of ends[b] ?? []) if (x > y) n += 1;
  }
  return n;
}

/** Orders each row so few arrows cross, then slides the boxes over and under what they are linked to. */
function arrange(rows: Unit[][]): void {
  let best = rows.map((r) => [...r]);
  let low = crossings(rows);
  for (let s = 0; s < SWEEPS && low > 0; s += 1) {
    const downward = s % 2 === 0;
    for (let k = 1; k < rows.length; k += 1) {
      const r = downward ? k : rows.length - 1 - k;
      const near = new Map((rows[downward ? r - 1 : r + 1] ?? []).map((u, n) => [u, n]));
      const row = rows[r] ?? [];
      const want = new Map(row.map((u, n) => {
        const ns = (downward ? u.up : u.down).map((o) => near.get(o) ?? 0);
        return [u, ns.length === 0 ? n : mean(ns)];
      }));
      row.sort((a, b) => (want.get(a) ?? 0) - (want.get(b) ?? 0));
    }
    const now = crossings(rows);
    if (now < low) {
      low = now;
      best = rows.map((r) => [...r]);
    }
  }
  for (const [r, row] of best.entries()) rows[r] = row;

  const apart = (row: readonly Unit[]) => (k: number): number => {
    const a = row[k - 1];
    const b = row[k];
    return a === undefined || b === undefined ? 0 : (a.w + b.w) / 2 + (a.box || b.box ? BOX_GAP : LANE);
  };
  const place = (row: readonly Unit[], want: (u: Unit) => number, weight: (u: Unit) => number): void => {
    for (const [k, x] of spread(row.map(want), row.map(weight), apart(row)).entries()) {
      const u = row[k];
      if (u !== undefined) u.x = x;
    }
  };
  for (const row of rows) place(row, () => 0, () => 1);
  const xs = (us: readonly Unit[], u: Unit): number => (us.length === 0 ? u.x : mean(us.map((o) => o.x)));
  for (let s = 0; s < SWEEPS; s += 1) {
    if (s % 2 === 0) for (const row of rows) place(row, (u) => xs(u.up, u), (u) => (u.box ? 1 : 4));
    else for (const row of rows.toReversed()) place(row, (u) => xs(u.down, u), (u) => (u.box ? 1 : 4));
  }
  // last, down again with the trunks held upright: the boxes give way
  for (const row of rows) place(row, (u) => (u.box ? xs([...u.up, ...u.down], u) : xs(u.up, u)), (u) => (u.box ? 1 : 1e6));
  for (const row of rows) for (const u of row) u.x = Math.round(u.x);
}

/** One ticket's line in a gap: from its trunk at `x` to where each of its arrows goes down. */
interface Net {
  x: number;
  to: number[];
  level: number;
}
/** Gives each net that turns a line of its own in the gap, in the order that crosses least; returns how many lines it takes. */
function lines(nets: Net[]): number {
  const span = (n: Net): [number, number] => [Math.min(n.x, ...n.to), Math.max(n.x, ...n.to)];
  const level = (order: readonly Net[]): void => {
    for (const [k, n] of order.entries()) {
      const [a, b] = span(n);
      n.level = 0;
      for (const o of order.slice(0, k)) {
        const [c, d] = span(o);
        if (a <= d + SAME && c <= b + SAME) n.level = Math.max(n.level, o.level + 1);
      }
    }
  };
  const cost = (order: readonly Net[]): number => {
    level(order);
    let c = 0;
    for (const a of order) {
      const [lo, hi] = span(a);
      for (const b of order) {
        if (a === b) continue;
        if (a.level < b.level && b.x > lo && b.x < hi) c += 1;
        if (a.level > b.level) for (const x of b.to) if (x > lo && x < hi) c += 1;
        // a's arrow comes down where b's trunk still runs: the two would read as one line
        if (b.level >= a.level) for (const x of a.to) if (Math.abs(x - b.x) < SAME) c += 100;
      }
    }
    return c;
  };
  let order = [...nets].sort((a, b) => a.x - b.x);
  let low = cost(order);
  for (let better = true; better && low > 0; ) {
    better = false;
    for (let i = 0; i < order.length; i += 1) {
      for (let j = 0; j < order.length; j += 1) {
        if (i === j) continue;
        const t = [...order];
        t.splice(j, 0, ...t.splice(i, 1));
        const c = cost(t);
        if (c >= low) continue;
        low = c;
        order = t;
        better = true;
      }
    }
  }
  level(order);
  return Math.max(0, ...order.map((n) => n.level + 1));
}

export function layoutLayers(ids: readonly string[], given: readonly Link[], box: { w: number; h: number }): Layers {
  const known = new Set(ids);
  const links = directLinks(given.filter(([a, b]) => known.has(a) && known.has(b)));
  const ups = new Map<string, string[]>();
  const downs = new Map<string, string[]>();
  for (const [a, b] of links) {
    ups.set(b, [...(ups.get(b) ?? []), a]);
    downs.set(a, [...(downs.get(a) ?? []), b]);
  }
  const layer = new Map<string, number>();
  const layerOf = (id: string): number => {
    const had = layer.get(id);
    if (had !== undefined) return had;
    const l = Math.max(-1, ...(ups.get(id) ?? []).map(layerOf)) + 1;
    layer.set(id, l);
    return l;
  };
  for (const id of ids) layerOf(id);

  // the groups no arrow joins, the biggest first, each arranged by itself
  const seen = new Set<string>();
  const groups: string[][] = [];
  for (const id of ids) {
    if (seen.has(id)) continue;
    const g: string[] = [];
    const todo = [id];
    seen.add(id);
    for (let k = todo.pop(); k !== undefined; k = todo.pop()) {
      g.push(k);
      for (const o of [...(downs.get(k) ?? []), ...(ups.get(k) ?? [])]) {
        if (seen.has(o)) continue;
        seen.add(o);
        todo.push(o);
      }
    }
    groups.push(g);
  }
  groups.sort((a, b) => b.length - a.length);

  const units = new Map<string, Unit>();
  /** A box's trunk from the box on, a unit per row it reaches. */
  const trunks = new Map<string, Unit[]>();
  const all: Unit[][] = [];
  let left = 0;
  for (const g of groups) {
    const rows: Unit[][] = [];
    const add = (r: number, u: Unit): Unit => {
      while (rows.length <= r) rows.push([]);
      rows[r]?.push(u);
      return u;
    };
    for (const id of g) units.set(id, add(layerOf(id), { id, src: id, box: true, w: box.w, x: 0, up: [], down: [] }));
    const join = (a: Unit, b: Unit): void => {
      a.down.push(b);
      b.up.push(a);
    };
    for (const id of g) {
      const me = units.get(id);
      if (me === undefined) continue;
      const trunk = [me];
      const kids = downs.get(id) ?? [];
      const last = Math.max(0, ...kids.map(layerOf));
      for (let r = layerOf(id) + 1; r <= last; r += 1) {
        const from = trunk.at(-1) ?? me;
        for (const k of kids) {
          const to = units.get(k);
          if (to !== undefined && layerOf(k) === r) join(from, to);
        }
        if (r < last) {
          const lane = add(r, { id: `${id}~${String(r)}`, src: id, box: false, w: LANE, x: 0, up: [], down: [] });
          join(from, lane);
          trunk.push(lane);
        }
      }
      trunks.set(id, trunk);
    }
    arrange(rows);
    const lo = Math.min(...rows.flat().map((u) => u.x - u.w / 2));
    const hi = Math.max(...rows.flat().map((u) => u.x + u.w / 2));
    for (const u of rows.flat()) u.x += left - lo;
    left += hi - lo + GROUP_GAP;
    for (const [r, row] of rows.entries()) all[r] = [...(all[r] ?? []), ...row];
  }

  // where each arrow enters its box: straight below its trunk when the box reaches that far, else near that side
  const port = new Map<string, number>();
  const portKey = (a: Unit, b: Unit): string => `${a.src}>${b.id}`;
  for (const u of units.values()) {
    const from = [...u.up].sort((a, b) => a.x - b.x);
    const [lo, hi] = [u.x - u.w / 2 + PORT_SIDE, u.x + u.w / 2 - PORT_SIDE];
    const gap = Math.min(PORT, (hi - lo) / Math.max(1, from.length - 1));
    const xs = spread(from.map((a) => Math.min(hi, Math.max(lo, a.x))), from.map(() => 1), () => gap);
    for (const [k, a] of from.entries()) {
      const least = lo + k * gap;
      const most = hi - (from.length - 1 - k) * gap;
      port.set(portKey(a, u), Math.min(most, Math.max(least, xs[k] ?? u.x)));
    }
  }
  const endX = (a: Unit, b: Unit): number => (b.box ? (port.get(portKey(a, b)) ?? b.x) : b.x);

  const tops: number[] = [];
  const lineY = new Map<Unit, number>();
  let y = 0;
  for (const row of all) {
    tops.push(y);
    const nets = new Map<Unit, Net>();
    for (const u of row) {
      const to = u.down.map((d) => endX(u, d));
      if (to.some((x) => x !== u.x)) nets.set(u, { x: u.x, to, level: 0 });
    }
    const n = lines([...nets.values()]);
    for (const [u, net] of nets) lineY.set(u, y + box.h + LINE_TOP + net.level * LINE_GAP);
    y += box.h + (n === 0 ? PLAIN_GAP : LINE_TOP + (n - 1) * LINE_GAP + LINE_FOOT);
  }

  const at: Layers["at"] = new Map();
  for (const [id, u] of units) at.set(id, { x: u.x - u.w / 2, y: tops[layerOf(id)] ?? 0, layer: layerOf(id) });
  const edges = links.map(([from, to]) => {
    const b = units.get(to);
    const points: Point[] = [];
    for (const u of trunks.get(from) ?? []) {
      if (points.length === 0) points.push({ x: u.x, y: (tops[layerOf(from)] ?? 0) + box.h });
      const next = u.down.find((d) => d === b) ?? u.down.find((d) => !d.box);
      if (next === undefined) break;
      const x = endX(u, next);
      const line = lineY.get(u);
      if (x !== u.x && line !== undefined) points.push({ x: u.x, y: line }, { x, y: line });
      if (next === b) {
        points.push({ x, y: tops[layerOf(to)] ?? 0 });
        break;
      }
    }
    return { from, to, points };
  });
  const bottom = tops.at(-1);
  return { at, rows: tops, edges, w: Math.max(0, left - GROUP_GAP), h: bottom === undefined ? 0 : bottom + box.h };
}

/** The points as one line with rounded corners (an SVG path). */
export function roundedPath(points: readonly Point[], radius = 8): string {
  const [first] = points;
  if (first === undefined) return "";
  let d = `M${String(first.x)} ${String(first.y)}`;
  for (let k = 1; k < points.length; k += 1) {
    const [a, b, c] = [points[k - 1], points[k], points[k + 1]];
    if (a === undefined || b === undefined) continue;
    if (c === undefined) {
      d += `L${String(b.x)} ${String(b.y)}`;
      continue;
    }
    const near = (o: Point): Point => {
      const len = Math.hypot(o.x - b.x, o.y - b.y);
      const r = len === 0 ? 0 : Math.min(radius, len / 2) / len;
      return { x: b.x + (o.x - b.x) * r, y: b.y + (o.y - b.y) * r };
    };
    const [p, q] = [near(a), near(c)];
    d += `L${String(p.x)} ${String(p.y)}Q${String(b.x)} ${String(b.y)} ${String(q.x)} ${String(q.y)}`;
  }
  return d;
}
