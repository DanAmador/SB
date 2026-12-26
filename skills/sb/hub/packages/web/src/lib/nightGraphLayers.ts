/**
 * The run's graph by steps, the default layout: a frame per project, and in it a row per step. Step 1 waits for no
 * other ticket of the run, each next step for the one above it (lib/layers.ts places the boxes and the arrows).
 * Tickets nothing links stand apart below. The time is told, not drawn to scale: each step says from when to when it
 * ran, each box its own start and end, and what is queued about when it starts. Pure: no React, no DOM.
 */
import type { QueueItem } from "@sb-hub/contract";
import { itemMapKey } from "./board.ts";
import { directLinks, layoutLayers, type Link, type Point } from "./layers.ts";
import { NODE_W } from "./map.ts";
import { BAND_TOP, cardsOf, clock, COL_GAP, countsLine, DAY_LONG, dayOf, GAP, HEAD, phaseOf, projectOf, queueRows, stageBands, tally, took, usualOf, weekday, type NightBox, type NightFrame, type NightInput, type NightMemo } from "./nightGraph.ts";

/** A box here: its title's two lines, its map, its times and its state. */
export const LAYER_H = 112;
/** The room at a frame's left for its steps' names and times. */
export const STEP_W = 112;
/** A frame's room around what it holds. */
export const PAD = 16;
/** Between the last step and the tickets nothing links. */
export const APART = 40;
/** A project of single tickets only: how many side by side. */
const LOOSE_ACROSS = 4;
/** Seconds a weekday alone names a day for. */
const WEEK = 6 * 24 * 3600;

export interface LayerBox extends NightBox {
  /** Its map's name; "" when the frame shows one map only. */
  mapTitle: string;
  /** "02:10–04:13", "since 14:10", "≈ 18:30"; "" when no time is known. */
  time: string;
}
export interface LayerStep {
  id: string;
  /** "Step 3", or "No links" for the tickets nothing links. */
  name: string;
  /** When it ran: "02:00", "to 05:10"; or "≈ 18:30" for one still to come. */
  times: string[];
  done: number;
  total: number;
  x: number;
  y: number;
  w: number;
  h: number;
}
export interface LayerFrame {
  project: string;
  x: number;
  w: number;
  h: number;
  ids: string[];
}
export interface LayerEdge {
  id: string;
  from: string;
  to: string;
  /** From one project's frame to another's. */
  across: boolean;
  /** The way it takes; none for one across frames. */
  points: Point[] | null;
  /** What it comes from is not done: the ticket it points at still waits. */
  holds: boolean;
}
export interface LayerGraph {
  frames: NightFrame[];
  columns: LayerFrame[];
  steps: LayerStep[];
  boxes: LayerBox[];
  edges: LayerEdge[];
  line: string;
  memo: NightMemo;
}

export const collator = new Intl.Collator("en", { numeric: true });

/** The card a ticket belongs to on the maps layer: its map, or its project's jobs. */
export const groupOf = (i: QueueItem): string => (i.kind === "job" ? `jobs:${projectOf(i)}` : itemMapKey(i));

export interface LayerInput extends NightInput {
  /** The one map opened from its card (groupOf): only its tickets are drawn, hidden or not; the clock still counts the whole run's. */
  only?: string | undefined;
}

export function layerGraph(input: LayerInput): LayerGraph {
  const { only } = input;
  const { all, after, scoped, mapOrder, cardOf, frames, shown: every } = cardsOf(input);
  const shown = only === undefined ? every : scoped.filter((i) => groupOf(i) === only);
  const now = input.now ?? Date.now() / 1000;
  // about when each queued ticket starts: the hub's own order, a usual run per turn
  const turn = queueRows(all, input.maps, after, input.atOnce).row;
  const usual = usualOf(all);
  const nextAt = Math.max(now, ...all.filter((i) => i.state === "running").map((i) => (i.started ?? now) + usual));
  const startsAt = new Map(shown.filter((i) => phaseOf(i) === "next").map((i) => [i.key, nextAt + (turn.get(i.key) ?? 0) * usual]));

  // a run over about a day names the day with the hour
  const known = [...shown.flatMap((i) => [i.started, i.ended].filter((t): t is number => t != null)), ...startsAt.values()];
  const named = known.length > 0 && Math.max(...known) - Math.min(...known) >= DAY_LONG;
  // a weekday says which one only within the last six days
  const day = (t: number): string => (Math.abs(now - t) < WEEK ? weekday(t) : new Date(t * 1000).toLocaleDateString("en-GB", { day: "numeric", month: "short" }));
  const say = (t: number, beside?: number): string => (named && (beside === undefined || dayOf(beside) !== dayOf(t)) ? `${day(t)} ${clock(t)}` : clock(t));

  const keys = new Set(shown.map((i) => i.key));
  const links = directLinks([...shown].sort((a, b) => collator.compare(a.key, b.key)).flatMap((i) => after(i.key).filter((a) => keys.has(a)).map((a): Link => [a, i.key])));
  const linked = new Set(links.flat());
  const byKey = new Map(shown.map((i) => [i.key, i]));
  const over = (k: string): boolean => byKey.get(k)?.state === "done";

  const cols = [...new Set([...(input.prev?.cols ?? []), ...mapOrder.map((m) => m.split("/")[0] ?? m), ...shown.map(projectOf)])];
  const columns: LayerFrame[] = [];
  const steps: LayerStep[] = [];
  const boxes: LayerBox[] = [];
  const edges: LayerEdge[] = [];
  let x = 0;
  for (const p of cols) {
    // in the order of their names, never of the queue: a ticket that starts or moves up in line keeps its place
    const mine = shown.filter((i) => projectOf(i) === p).sort((a, b) => collator.compare(a.key, b.key));
    if (mine.length === 0) continue;
    const several = new Set(mine.map(itemMapKey)).size > 1;
    const left = x + STEP_W;
    const place = (key: string, bx: number, y: number, row: number): void => {
      const i = byKey.get(key);
      if (i === undefined) return;
      const card = cardOf(i);
      const phase = phaseOf(i);
      const from = i.started ?? null;
      const to = i.ended ?? null;
      const starts = startsAt.get(key);
      const secs = Math.max(1, (to ?? now) - (i.stages?.[0]?.at ?? from ?? now));
      // the strip down the box's edge: its stages' shares of its run
      const inside = LAYER_H - 2 * BAND_TOP;
      const bands = phase === "next" || from === null ? null : stageBands(i, 0, inside, (t) => (inside * (t - ((to ?? now) - secs))) / secs, now);
      boxes.push({
        ...card, phase, row, lane: 0, x: bx, y, h: LAYER_H, ...(bands !== null && { bands }),
        mapTitle: several ? (frames.find((f) => f.map === card.map)?.title ?? "").replace(/^Map: /, "") : "",
        time: starts !== undefined ? `≈ ${say(starts)}` : from === null ? "" : to === null ? `since ${say(from)} · ${took(now - from)}` : `${say(from)}–${say(to, from)}`,
      });
    };
    const step = (id: string, name: string, its: readonly string[], y: number, h: number): void => {
      const is = its.flatMap((k) => byKey.get(k) ?? []);
      const starts = is.flatMap((i) => (i.started == null ? [] : [i.started]));
      const from = starts.length > 0 ? Math.min(...starts) : null;
      const busy = is.some((i) => i.started != null && i.ended == null);
      const ends = is.flatMap((i) => (i.ended == null ? [] : [i.ended]));
      const next = is.flatMap((i) => startsAt.get(i.key) ?? []);
      const times = from !== null ? [say(from), busy ? "to now" : ends.length > 0 ? `to ${say(Math.max(...ends), from)}` : ""] : next.length > 0 ? [`≈ ${say(Math.min(...next))}`] : [];
      steps.push({ id, name, times: times.filter(Boolean), done: is.filter((i) => i.state === "done").length, total: is.length, x, y, w: 0, h });
    };

    const inSteps = mine.filter((i) => linked.has(i.key)).map((i) => i.key);
    const own = new Set(inSteps);
    const l = layoutLayers(inSteps, links.filter(([a, b]) => own.has(a) && own.has(b)), { w: NODE_W, h: LAYER_H });
    for (const [r, top] of l.rows.entries()) step(`${p}:${String(r + 1)}`, `Step ${String(r + 1)}`, inSteps.filter((k) => l.at.get(k)?.layer === r), HEAD + top, LAYER_H);
    for (const [k, at] of l.at) place(k, left + at.x, HEAD + at.y, at.layer);
    for (const e of l.edges) edges.push({ id: `${e.from}>${e.to}`, from: e.from, to: e.to, across: false, holds: !over(e.from), points: e.points.map((q) => ({ x: left + q.x, y: HEAD + q.y })) });

    const loose = mine.filter((i) => !linked.has(i.key)).map((i) => i.key);
    let w = l.w;
    let bottom = HEAD + l.h;
    if (loose.length > 0) {
      const fits = Math.floor((l.w + GAP) / (NODE_W + GAP));
      const across = Math.min(loose.length, Math.max(LOOSE_ACROSS, fits));
      const top = inSteps.length > 0 ? bottom + APART : HEAD;
      for (const [n, k] of loose.entries()) place(k, left + (n % across) * (NODE_W + GAP), top + Math.floor(n / across) * (LAYER_H + GAP), l.rows.length + Math.floor(n / across));
      const h = Math.ceil(loose.length / across) * (LAYER_H + GAP) - GAP;
      step(`${p}:loose`, "No links", loose, top, h);
      w = Math.max(w, across * (NODE_W + GAP) - GAP);
      bottom = top + h;
    }
    const width = STEP_W + w + PAD;
    for (const s of steps) if (s.w === 0) s.w = width;
    columns.push({ project: p, x, w: width, h: bottom + PAD, ids: mine.map((i) => i.key) });
    x += width + COL_GAP;
  }
  for (const [a, b] of links) {
    const [from, to] = [byKey.get(a), byKey.get(b)];
    if (from === undefined || to === undefined || projectOf(from) === projectOf(to)) continue;
    edges.push({ id: `${a}>${b}`, from: a, to: b, across: true, holds: !over(a), points: null });
  }
  return { frames, columns, steps, boxes, edges, line: countsLine(tally(scoped)), memo: { cols, lanes: new Map() } };
}
