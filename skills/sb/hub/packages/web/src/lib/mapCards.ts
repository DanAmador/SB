/**
 * The run's graph from above: one card per map of the run, a frame per project. An arrow runs from a map to the one
 * whose tickets wait for its tickets; two maps that wait for each other share one arrow with two heads. Maps no arrow
 * touches stand apart below. A card's bars are its tickets, step by step. Pure: no React, no DOM.
 */
import { itemMapKey } from "./board.ts";
import { directLinks, layoutLayers, type Link } from "./layers.ts";
import { APART, collator, groupOf, PAD, type LayerEdge, type LayerFrame } from "./nightGraphLayers.ts";
import { cardsOf, COL_GAP, countsLine, GAP, HEAD, JOBS, projectOf, tally, type NightFrame, type NightInput, type NightMemo } from "./nightGraph.ts";
import { statusKind, type StatusKind } from "./status.ts";

export const CARD_W = 240;
export const CARD_H = 124;
/** The room for the line above the maps that stand apart. */
const APART_HEAD = 28;
/** A project whose maps wait for nothing: how many side by side. */
const LOOSE_ACROSS = 3;

export interface MapCard {
  /** What groupOf says of its tickets: the map, or "jobs:<project>". */
  id: string;
  /** The map; "" for jobs. */
  map: string;
  project: string;
  /** Its short name: "Home page" for sb-workflow/home-page. */
  name: string;
  /** Its title, without the "Map: " it may start with. */
  title: string;
  hue: string;
  done: number;
  total: number;
  /** Tickets a worker, the checks or the review has now. */
  active: number;
  /** Its tickets, a list per step. */
  bars: { key: string; status: StatusKind }[][];
  /** No arrow touches it. */
  alone: boolean;
  x: number;
  y: number;
}
export interface MapEdge extends LayerEdge {
  /** Each map waits for the other: a head at both ends. */
  both: boolean;
}
export interface MapCardGraph {
  frames: NightFrame[];
  columns: LayerFrame[];
  /** The line above each project's maps that stand apart. */
  notes: { id: string; text: string; x: number; y: number; w: number; h: number }[];
  cards: MapCard[];
  edges: MapEdge[];
  line: string;
  memo: NightMemo;
}

const nameOf = (map: string): string => {
  const s = (map.split("/").pop() ?? map).replaceAll("-", " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
};

/** How one map waits for another, over all their tickets. */
interface Pair {
  from: string;
  to: string;
  /** How many tickets wait this way, and the other way. */
  n: number;
  back: number;
  holds: boolean;
}

export function mapCardGraph(input: NightInput): MapCardGraph {
  const { after, scoped, mapOrder, cardOf, frames, shown } = cardsOf(input);
  const items = [...shown].sort((a, b) => collator.compare(a.key, b.key));
  const byKey = new Map(items.map((i) => [i.key, i]));
  const groups = new Map<string, typeof items>();
  for (const i of items) groups.set(groupOf(i), [...(groups.get(groupOf(i)) ?? []), i]);

  const inside = new Map<string, Link[]>();
  const pairs = new Map<string, Pair>();
  for (const i of items) {
    const to = groupOf(i);
    for (const a of after(i.key)) {
      const first = byKey.get(a);
      if (first === undefined) continue;
      const from = groupOf(first);
      if (from === to) {
        inside.set(to, [...(inside.get(to) ?? []), [a, i.key]]);
        continue;
      }
      const turned = pairs.get(`${to}>${from}`);
      const p = turned ?? pairs.get(`${from}>${to}`) ?? { from, to, n: 0, back: 0, holds: false };
      if (turned === undefined) p.n += 1;
      else p.back += 1;
      p.holds ||= first.state !== "done";
      pairs.set(`${p.from}>${p.to}`, p);
    }
  }
  // two maps that wait for each other: the arrow runs the way more tickets wait
  const edgesOf = [...pairs.values()].map((p): Pair => (p.back > p.n ? { ...p, from: p.to, to: p.from, n: p.back, back: p.n } : p));
  const id = (p: Pair): string => `${p.from}>${p.to}`;
  const inOrder = (a: Pair, b: Pair): number => collator.compare(id(a), id(b));
  // a loop of maps gives way at its thinnest arrow; then by name, so a count that changes moves no card
  const direct = new Set(directLinks([...edgesOf].sort((a, b) => b.n - a.n || inOrder(a, b)).map((p): Link => [p.from, p.to])).map((l) => l.join(">")));
  const placed = edgesOf.filter((p) => direct.has(id(p))).sort(inOrder);
  // of the rest, one that a longer way already says stays out, as in the steps; one that closes a loop says something new
  const ways = new Map<string, string[]>();
  for (const p of placed) ways.set(p.from, [...(ways.get(p.from) ?? []), p.to]);
  const reaches = (from: string, to: string): boolean => {
    const seen = new Set([from]);
    for (const k of seen) for (const n of ways.get(k) ?? []) seen.add(n);
    return seen.has(to);
  };
  const extra = edgesOf.filter((p) => !direct.has(id(p)) && (p.back > 0 || !reaches(p.from, p.to))).sort(inOrder);
  const tied = new Set(edgesOf.flatMap((p) => [p.from, p.to]));

  const barsOf = (group: string): MapCard["bars"] => {
    const keys = (groups.get(group) ?? []).map((i) => i.key);
    const l = layoutLayers(keys, inside.get(group) ?? [], { w: 1, h: 1 });
    return l.rows.map((_, r) =>
      keys.filter((k) => l.at.get(k)?.layer === r).sort((a, b) => (l.at.get(a)?.x ?? 0) - (l.at.get(b)?.x ?? 0))
        .flatMap((k) => { const i = byKey.get(k); return i === undefined ? [] : [{ key: k, status: statusKind(i) }]; }));
  };

  const cols = [...new Set([...(input.prev?.cols ?? []), ...mapOrder.map((m) => m.split("/")[0] ?? m), ...items.map(projectOf)])];
  const columns: LayerFrame[] = [];
  const notes: MapCardGraph["notes"] = [];
  const cards: MapCard[] = [];
  const edges: MapEdge[] = [];
  const projects = new Map([...groups].map(([g, its]) => [g, its[0] === undefined ? "" : projectOf(its[0])]));
  let x = 0;
  for (const project of cols) {
    const mine = [...groups.keys()].filter((g) => projects.get(g) === project).sort(collator.compare);
    if (mine.length === 0) continue;
    const place = (g: string, cx: number, y: number): void => {
      const its = groups.get(g) ?? [];
      const [one] = its;
      if (one === undefined) return;
      const map = itemMapKey(one);
      const counts = tally(its);
      cards.push({
        id: g, map, project, name: map === "" ? JOBS : nameOf(map), title: map === "" ? "Work with no map" : (input.info.maps.get(map) ?? map).replace(/^Map: /, ""), hue: cardOf(one).hue,
        done: counts.done, total: its.length, active: counts.running + counts.checking, bars: barsOf(g), alone: !tied.has(g), x: cx, y,
      });
    };
    const left = x + PAD;
    const linked = mine.filter((g) => tied.has(g));
    const own = placed.filter((p) => projects.get(p.from) === project && projects.get(p.to) === project);
    const l = layoutLayers(linked, own.map((p): Link => [p.from, p.to]), { w: CARD_W, h: CARD_H });
    for (const [g, at] of l.at) place(g, left + at.x, HEAD + at.y);
    const ways = new Map(l.edges.map((e) => [`${e.from}>${e.to}`, e.points]));
    for (const p of own) edges.push({ id: id(p), from: p.from, to: p.to, both: p.back > 0, across: false, holds: p.holds, points: ways.get(id(p))?.map((q) => ({ x: left + q.x, y: HEAD + q.y })) ?? null });

    const loose = mine.filter((g) => !tied.has(g));
    let w = l.w;
    let bottom = HEAD + l.h;
    if (loose.length > 0) {
      const across = Math.min(loose.length, Math.max(LOOSE_ACROSS, Math.floor((l.w + GAP) / (CARD_W + GAP))));
      let top = HEAD;
      w = Math.max(w, across * (CARD_W + GAP) - GAP);
      if (linked.length > 0) {
        notes.push({ id: `apart:${project}`, text: "These wait for no other map", x: left, y: bottom + APART, w, h: APART_HEAD });
        top = bottom + APART + APART_HEAD;
      }
      for (const [n, g] of loose.entries()) place(g, left + (n % across) * (CARD_W + GAP), top + Math.floor(n / across) * (CARD_H + GAP));
      bottom = top + Math.ceil(loose.length / across) * (CARD_H + GAP) - GAP;
    }
    columns.push({ project, x, w: w + 2 * PAD, h: bottom + PAD, ids: mine });
    x += w + 2 * PAD + COL_GAP;
  }
  // between two projects' frames, and the arrows that close a loop: no way of the layout's own
  const drawn = new Set(edges.map((e) => e.id));
  for (const p of [...placed, ...extra]) {
    if (!drawn.has(id(p))) edges.push({ id: id(p), from: p.from, to: p.to, both: p.back > 0, across: projects.get(p.from) !== projects.get(p.to), holds: p.holds, points: null });
  }
  return { frames, columns, notes, cards, edges, line: countsLine(tally(scoped)), memo: { cols, lanes: new Map() } };
}

/** The card pointed at and those an arrow of its own joins; null when no arrow touches it. */
export function nearCards(edges: readonly Pick<MapEdge, "from" | "to">[], id: string): Set<string> | null {
  const its = edges.filter((e) => e.from === id || e.to === id);
  return its.length === 0 ? null : new Set(its.flatMap((e) => [e.from, e.to]));
}
