/**
 * The run's graph as a timeline: a column per project, time running down, one row (ROW_H) per half hour (SLOT). What
 * ran and what runs sits at the time it started, measured from the night's first start, and is as tall as its run
 * took (at least a box's height); boxes of a project whose runs or boxes would overlap go side by side, and a layout
 * pass (sweep) picks each one's lane so the boxes its arrows join sit near it; a box keeps its lane as the run goes on,
 * and a new project's column goes where its arrows to the others run shortest. A stretch over LONG_EMPTY with nothing
 * shown running is drawn one slot tall. Below the now line what is
 * queued sits in the rows the hub would start it in (its queue order, the 'after' arrows, its maps one at a time per
 * project, one ticket per project at a time unless the project runs more at once). Every 'after' is an arrow, also
 * across projects, and each project's last ticket points at one Done box. Pure: no React, no DOM.
 */
import type { MapRoute, Queue, QueueItem, TicketRow, TrailAction } from "@sb-hub/contract";
import { accountOf, ago, CHAT_RUNNER, ESTIMATE, folder, itemInScope, landedShort, itemMapKey, itemTitle, mapTitle, projOf, SILENT, type Scope } from "./board.ts";
import { mapState, NODE_H, NODE_W, type MapState } from "./map.ts";
import { actionWords, newestCall } from "./sessions.ts";

/** Between rows, and between boxes side by side in a column. */
export const GAP = 24;
/** Between project columns. */
export const COL_GAP = 56;
/** The clock column at the left. */
export const CLOCK_W = 76;
/** The project names above the columns. */
export const HEAD = 40;
/** A row, and a slot of the night. */
export const ROW_H = NODE_H + GAP;
/** The time one row stands for, in seconds: half an hour. */
export const SLOT = 1800;
/** An empty stretch longer than this (seconds; nothing shown runs or starts in it) is drawn one slot tall. */
export const LONG_EMPTY = 2 * 3600;
/** A clock covering this long (seconds) names the day on each day's first label. */
export const DAY_LONG = 20 * 3600;
/** Clock labels closer than this (px) drop the less telling one. */
const LABEL_APART = 28;
export const JOBS = "Jobs";
/** A map's colour inside its project: the first map takes the first. */
export const HUES = ["#2563eb", "#d97706", "#0d9488", "#c026d3", "#65a30d", "#dc2626"] as const;
export const JOB_HUE = "#64748b";

/** How an ended ticket is told. */
export type Outcome = "done" | "landed" | "fell short" | "stopped";
export interface Counts {
  done: number;
  landed: number;
  running: number;
  checking: number;
  next: number;
  "fell short": number;
  stopped: number;
}
const ORDER = ["done", "landed", "running", "checking", "next", "fell short", "stopped"] as const;
const COUNT_WORDS: Readonly<Record<(typeof ORDER)[number], string>> = {
  done: "done",
  landed: "landed, need your look",
  running: "running",
  checking: "in checks",
  next: "next",
  "fell short": "fell short",
  stopped: "stopped",
};

/** '5 done · 2 running · 9 next · 1 fell short': the words for the counts, none for a zero. */
export const countsLine = (c: Counts): string =>
  ORDER.filter((k) => c[k] > 0).map((k) => `${String(c[k])} ${COUNT_WORDS[k]}`).join(" · ");

const emptyCounts = (): Counts => ({ done: 0, landed: 0, running: 0, checking: 0, next: 0, "fell short": 0, stopped: 0 });
function countOf(i: QueueItem): keyof Counts {
  switch (i.state) {
    case "done": return "done";
    case "running": return "running";
    case "queued":
    case "asks": return "next";
    case "checking":
    case "landing": return "checking";
    case "failed": return landedShort(i) ? "landed" : "fell short";
    case "skipped": return "stopped";
    case "landed":
    case "review":
    case "recheck":
    case "unclean":
    case "handed": return "checking";
  }
}
export const tally = (items: readonly QueueItem[]): Counts => {
  const c = emptyCounts();
  for (const i of items) c[countOf(i)] += 1;
  return c;
};

/** What the box says on its second line for each queue state. */
const STATE_WORDS: Readonly<Record<QueueItem["state"], string>> = {
  queued: "Queued",
  running: "Running",
  asks: "Waits for your answer",
  checking: "Its checks run",
  landing: "Landing",
  landed: "Waits for its second pass",
  review: "In its second pass",
  recheck: "Checks waiting to run",
  unclean: "Waits for a clean checkout",
  handed: "To integrate",
  done: "Done",
  failed: "Fell short",
  skipped: "Stopped",
};

/** The state word a stage band says. */
const BAND_WORDS: Readonly<Record<QueueItem["state"], string>> = {
  queued: "Queued",
  running: "Build",
  asks: "Asks you",
  checking: "Checks",
  landing: "Landing",
  landed: "Waits review",
  review: "Review",
  recheck: "Recheck",
  unclean: "Waits checkout",
  handed: "To integrate",
  done: "Done",
  failed: "Failed",
  skipped: "Stopped",
};
/** The least height a band needs for its line of words; a thinner one is drawn true to its time, with no words. */
export const BAND_H = 14;
/** One stage of a box on the down graph: `y` from the top of the box's inside, `h` its height. */
export interface Band {
  y: number;
  h: number;
  /** Its stripe's colour, as a box state. */
  tone: MapState;
  /** Part of a try that failed. */
  failed: boolean;
  label: string;
  /** On the first of a row of bands each thinner than BAND_H: the row's height and one line for all of it. */
  run?: { h: number; label: string };
}
/** Per stage: part of a try that failed, when a higher try follows it or it ends failed (an owner's new go starts at 1 again). */
function lostStages(i: QueueItem): boolean[] {
  const stages = i.stages ?? [];
  const n = stages.length;
  const failed: boolean[] = [];
  for (let from = 0, to = 0; from < n; from = to) {
    while (to < n && stages[to]?.try === stages[from]?.try) to += 1;
    const part = stages.slice(from, to);
    const lost = (stages[to]?.try ?? 0) > (stages[from]?.try ?? 0) || (part.some((s) => s.state === "failed") && !(to === n && landedShort(i)));
    for (const s of part) failed.push(lost && s.state !== "queued");
  }
  return failed;
}

/** One line of a box's hover card: a stage, or a row of the same stage back to back. */
export interface TipRow {
  word: string;
  tone: MapState;
  failed: boolean;
  /** The agent and model that ran it, as "personal · opus"; "" when none did. */
  who: string;
  /** How many stages the line stands for. */
  count: number;
  took: string;
}
/** A box's hover card: who built and reviewed it, and its stages, oldest first, at most TIP_ROWS lines. */
export interface Tip {
  built: string | null;
  reviewed: string | null;
  tries: number;
  rows: TipRow[];
  /** Lines left out, the oldest. */
  more: number;
}
const TIP_ROWS = 12;
const whoOf = (s: { agent?: string | null | undefined; model?: string | null | undefined }): string => [s.agent ?? "", s.model ?? ""].filter(Boolean).join(" · ");
/** The hover card of an item that kept its stages; null without. */
export function stageTip(i: QueueItem, now: number): Tip | null {
  const stages = i.stages ?? [];
  if (stages.length === 0) return null;
  const failed = lostStages(i);
  const rows: TipRow[] = [];
  let last: { state: string; secs: number } | null = null;
  stages.forEach((s, k) => {
    const secs = (stages[k + 1]?.at ?? i.ended ?? now) - s.at;
    const word = k === stages.length - 1 && i.state === "failed" && landedShort(i) ? "Landed, needs your look" : BAND_WORDS[s.state];
    const who = whoOf(s);
    const prev = rows[rows.length - 1];
    if (prev !== undefined && last !== null && last.state === s.state && prev.who === who && prev.failed === (failed[k] === true)) {
      prev.count += 1;
      last.secs += secs;
      if (prev.took !== "") prev.took = took(last.secs);
      return;
    }
    last = { state: s.state, secs };
    const over = s.state === "done" || s.state === "failed" || s.state === "skipped";
    rows.push({ word: s.try > 1 ? `${word} · try ${String(s.try)}` : word, tone: failed[k] === true ? "no checks" : boxState({ ...i, state: s.state }, null), failed: failed[k] === true, who, count: 1, took: over ? "" : took(secs) });
  });
  const lastOf = (state: QueueItem["state"]): string | null => {
    const s = [...stages].reverse().find((x) => x.state === state && (x.agent != null || x.model != null));
    return s === undefined ? null : whoOf(s);
  };
  return {
    built: lastOf("running"),
    reviewed: lastOf("review"),
    tries: Math.max(...stages.map((s) => s.try)),
    rows: rows.slice(-TIP_ROWS),
    more: Math.max(0, rows.length - TIP_ROWS),
  };
}

/**
 * A box's stages as bands down its inside, which starts at `top` on the graph's time axis `yAt` and is `height` tall:
 * each starts at its time and ends where the next starts, the last at the bottom (the item's end, or now), so a
 * band's height is its stage's time on the axis beside it. One older than the box (a first try: the box starts at the
 * last run) sits at its top. A row of thin bands gets one line for the whole row on its first. Null without stages.
 */
export function stageBands(i: QueueItem, top: number, height: number, yAt: (t: number) => number, now: number): Band[] | null {
  const stages = i.stages ?? [];
  if (stages.length === 0) return null;
  const n = stages.length;
  const ys = stages.map((s, k) => (k === 0 ? 0 : Math.min(height, Math.max(0, yAt(s.at) - top))));
  ys.push(height);
  for (let k = 1; k <= n; k += 1) ys[k] = Math.max(ys[k] ?? 0, ys[k - 1] ?? 0);
  const failed = lostStages(i);
  const bands: Band[] = stages.map((s, k) => {
    const end = stages[k + 1]?.at ?? i.ended ?? now;
    const over = s.state === "done" || s.state === "failed" || s.state === "skipped";
    const y = ys[k] ?? 0;
    const word = k === n - 1 && i.state === "failed" && landedShort(i) ? "Landed, needs your look" : BAND_WORDS[s.state];
    return {
      y, h: (ys[k + 1] ?? height) - y,
      tone: failed[k] === true ? "no checks" : boxState({ ...i, state: s.state }, null),
      failed: failed[k] === true,
      label: [word, s.try > 1 ? `try ${String(s.try)}` : "", s.model ?? "", over ? "" : took(end - s.at)].filter(Boolean).join(" · "),
    };
  });
  // a row of thin bands: its stage words in order of first sight, how many, and the time it took
  for (let from = 0; from < n; ) {
    let to = from;
    while (to < n && (bands[to]?.h ?? 0) < BAND_H) to += 1;
    const next = Math.max(to, from + 1);
    if (to - from < 2) {
      from = next;
      continue;
    }
    const words = [...new Set(stages.slice(from, to).map((s) => BAND_WORDS[s.state]))].join(", ");
    const span = (stages[to]?.at ?? i.ended ?? now) - (stages[from]?.at ?? 0);
    const first = bands[from];
    if (first !== undefined) first.run = { h: (ys[to] ?? height) - (ys[from] ?? 0), label: `${words} · ${String(to - from)} stages · ${took(span)}` };
    from = next;
  }
  return bands;
}

/** The map's own state word for an item, through the map graph's one state function. */
export function boxState(i: QueueItem, place: number | null): MapState {
  switch (i.state) {
    case "queued": return mapState({ state: "ready", status: "open", place }, true);
    case "done": return mapState({ state: "done", status: "resolved", place: null }, true);
    // landed, the review said partly: amber like a decision, not the red of a ticket with no checks
    case "failed": return mapState({ state: landedShort(i) ? "waits for you" : "ready", status: "open", place: null }, false);
    case "skipped": return mapState({ state: "out of scope", status: "out-of-scope", place: null }, true);
    default: return mapState({ state: "claimed", status: "claimed", place: null }, true);
  }
}
export const outcomeOf = (i: QueueItem): Outcome | null => (i.state === "done" ? "done" : i.state === "failed" ? (landedShort(i) ? "landed" : "fell short") : i.state === "skipped" ? "stopped" : null);

/** What the run knows of a ticket besides its queue item: its title and the tickets it comes after (as map#num). */
export interface TicketInfo {
  readonly title: string;
  readonly after: readonly string[];
}
export interface MapInfo {
  readonly title: string;
  readonly tickets: ReadonlyMap<string, TicketInfo>;
}

/** The titles and "after" arrows the maps give; the open tickets fill in what a map has not been read for. */
export function infoOf(routes: readonly (MapRoute | undefined)[], rows: readonly TicketRow[]): { tickets: Map<string, TicketInfo>; maps: Map<string, string> } {
  const tickets = new Map<string, TicketInfo>();
  const maps = new Map<string, string>();
  for (const r of rows) {
    const key = `${r.map}#${String(r.num)}`;
    tickets.set(key, { title: r.title, after: r.blocked_by.filter((b): b is number => typeof b === "number").map((n) => `${r.map}#${String(n)}`) });
    if (!maps.has(r.map)) maps.set(r.map, mapTitle(r));
  }
  for (const m of routes) {
    if (m === undefined) continue;
    maps.set(m.map, m.title);
    for (const t of m.tickets) {
      tickets.set(`${m.map}#${String(t.num)}`, { title: t.title, after: t.blocked_by.filter((b) => b.num !== null).map((b) => `${b.map}#${String(b.num)}`) });
    }
  }
  return { tickets, maps };
}

/**
 * A run as it ran (ticket 169): each ticket that kept its title, map title and 'after' arrows when it started tells
 * them itself, over what the maps say today; a ticket that kept nothing (a run from before) keeps today's.
 */
export function frozenInfo(items: readonly QueueItem[], base: { tickets: ReadonlyMap<string, TicketInfo>; maps: ReadonlyMap<string, string> }): { tickets: Map<string, TicketInfo>; maps: Map<string, string> } {
  const tickets = new Map(base.tickets);
  const maps = new Map(base.maps);
  for (const i of items) {
    if (i.kind !== "ticket") continue;
    if (i.after !== undefined) tickets.set(i.key, { title: i.title ?? tickets.get(i.key)?.title ?? i.key, after: i.after });
    if (i.map_title !== undefined && i.map_title !== "") maps.set(itemMapKey(i), i.map_title);
  }
  return { tickets, maps };
}

/** One ticket of the run as the list and the graph tell it. */
export interface NightCard {
  id: string;
  /** Its map; "" for a job. */
  map: string;
  project: string;
  item: QueueItem;
  title: string;
  state: MapState;
  /** The box's second line: its outcome, or where it is. */
  foot: string;
  /** Its place in the whole line, for a queued ticket. */
  place: number | null;
  outcome: Outcome | null;
  /** The report's obsidian:// link, for an ended ticket that has one. */
  report: string | null;
  /** Its map's colour. */
  hue: string;
}
/** Where a ticket sits: above the now line, on it, or below it (where the hub would start it). */
export type Phase = "ran" | "now" | "next";
export interface NightBox extends NightCard {
  phase: Phase;
  /** Its rank from the top among the graph's distinct box heights: a later row is lower. */
  row: number;
  lane: number;
  x: number;
  y: number;
  /** Its height: as long as its run took on the timeline, at least NODE_H; NODE_H for a queued one. */
  h: number;
  /** Its stages as bands, for a box on the time axis whose item kept them. */
  bands?: Band[];
}
/** One map of the run: its chip above the graph and its group in the phone's list. */
export interface NightFrame {
  id: string;
  /** "" for the jobs. */
  map: string;
  title: string;
  line: string;
  counts: Counts;
  hue: string;
  hidden: boolean;
  boxes: NightCard[];
}
export interface NightColumn {
  project: string;
  x: number;
  w: number;
}
/** One clock label: its text is centred on the time's line, so the node's y is the line less half a box. */
export interface NightRow {
  row: number;
  y: number;
  /** The night's first start, an hour, a start after a long empty stretch, 'now hh:mm', or '≈hh:mm' for a queued row. */
  clock: string;
  phase: Phase;
}
export interface NightEdge {
  id: string;
  from: string;
  to: string;
  /** From one project's column to another's. */
  across: boolean;
}
/** A map's queued tickets drawn as one box: its count and the first to start. Opening it shows the tickets again. */
export interface NightFold {
  /** `fold:<map>`: the box's id, and the end of every arrow that ran to or from one of its tickets. */
  id: string;
  map: string;
  project: string;
  /** The map's title. */
  title: string;
  count: number;
  /** The title of its first ticket to start. */
  next: string;
  hue: string;
  /** The tickets it stands for, in the queue's order. */
  keys: string[];
  lane: number;
  x: number;
  y: number;
}
/** A map with two or more queued tickets shown: what the fold switch lists, folded or open. */
export interface NightFoldable {
  map: string;
  title: string;
  count: number;
  hue: string;
  open: boolean;
}
export const foldId = (map: string): string => `fold:${map}`;
export const DONE_ID = "done";
export interface NightDone {
  x: number;
  y: number;
  finished: number;
  total: number;
  line: string;
}
/** What the next build keeps so nothing moves: the columns' order, how many boxes wide each got, each started box's lane. */
export interface NightMemo {
  cols: readonly string[];
  lanes: ReadonlyMap<string, number>;
  /** Key -> lane, for the boxes that ran or run. */
  slots?: ReadonlyMap<string, number>;
}
export interface NightGraph {
  frames: NightFrame[];
  boxes: NightBox[];
  /** The folded maps' boxes; none unless the input asks to fold. */
  folds: NightFold[];
  /** Every map that folds or could, in the hub's order; none unless the input asks to fold. */
  foldable: NightFoldable[];
  columns: NightColumn[];
  rows: NightRow[];
  edges: NightEdge[];
  /** Where the now line runs (at the current time); null when nothing runs or waits. */
  nowY: number | null;
  done: NightDone | null;
  counts: Counts;
  line: string;
  memo: NightMemo;
}

export interface NightInput {
  /** The queue's items, finished ones kept until the run is cleared, in the queue's order. */
  items: readonly QueueItem[];
  /** The queued maps in the hub's order. */
  maps: readonly string[];
  info: { tickets: ReadonlyMap<string, TicketInfo>; maps: ReadonlyMap<string, string> };
  scope: Scope;
  /** Maps whose chip is off. */
  hidden?: ReadonlySet<string> | undefined;
  /** Project -> how many of its tickets run at once (the queue's repos); 1 when absent. */
  atOnce?: ReadonlyMap<string, number> | undefined;
  /** Seconds, for the clock of the rows still to come. */
  now?: number | undefined;
  prev?: NightMemo | undefined;
  /** Fold each map's queued tickets into one box when it has two or more (off when absent). */
  fold?: boolean | undefined;
  /** The maps opened again: their queued tickets show one by one. */
  open?: ReadonlySet<string> | undefined;
  /** How many passes the layout makes (SWEEPS when absent); 0 keeps the first free lanes it starts from (the old layout). */
  sweeps?: number | undefined;
}

/** The queue's repos as project -> tickets at once. */
export const atOnceOf = (repos: Queue["repos"]): Map<string, number> =>
  new Map(Object.entries(repos ?? {}).map(([repo, l]) => [folder(repo), l.at_once] as const));

const pad = (n: number): string => String(n).padStart(2, "0");
/** '21:05', local time. */
export const clock = (sec: number): string => {
  const d = new Date(sec * 1000);
  return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
};
/** A clock label before it is drawn: where, its time (none for the waiting row), and what goes before the time. */
interface Label {
  at: number;
  t: number | null;
  pre: string;
  phase: Phase;
}
/** The local calendar day of a time, as a key. */
export const dayOf = (sec: number): string => new Date(sec * 1000).toDateString();
/** 'Tue', local. */
export const weekday = (sec: number): string => new Date(sec * 1000).toLocaleDateString("en-GB", { weekday: "short" });
/** The hub still has it (checks, second pass, a clean checkout, an integrator) and kept no time for it. */
const WAITING: readonly QueueItem["state"][] = ["landed", "review", "recheck", "unclean", "handed"];
export const timeless = (i: QueueItem): boolean => i.started == null && i.ended == null && i.landed_at == null && WAITING.includes(i.state);
export const projectOf = (i: QueueItem): string => (i.kind === "job" ? folder(i.project) : projOf(itemMapKey(i)));
/** The rows to come by the hub's rules: queued row (0 first) and lane in its column per queued key. */
function queueRows(all: readonly QueueItem[], maps: readonly string[], after: (k: string) => string[], atOnce: ReadonlyMap<string, number> | undefined) {
  const row = new Map<string, number>();
  const lane = new Map<string, number>();
  const used = new Map<string, number>();
  const at = (r: number, p: string): string => `${String(r)}|${p}`;
  const take = (k: string, r: number, p: string): void => {
    const n = used.get(at(r, p)) ?? 0;
    used.set(at(r, p), n + 1);
    row.set(k, r);
    lane.set(k, n);
  };
  // a row at a time, the way the hub scans its queue; what ran or runs is already before every row to come
  const cap = (p: string): number => Math.max(1, atOnce?.get(p) ?? 1);
  const rank = (i: QueueItem): number => maps.indexOf(itemMapKey(i));
  let left = all.filter((i) => i.state === "queued");
  const waiting = new Set(left.map((i) => i.key));
  for (let k = 0; left.length > 0; k += 1) {
    const before = (key: string): boolean => !waiting.has(key) || (row.get(key) ?? Infinity) < k;
    for (const i of left) {
      const p = projectOf(i);
      const n = used.get(at(k, p)) ?? 0;
      if (n >= cap(p) || (i.kind === "job" && n > 0)) continue;
      if (!after(i.key).every(before)) continue;
      // in a project the hub starts tickets only from its first map with work
      const mine = rank(i);
      if (i.kind !== "job" && mine >= 0 && left.some((o) => o.kind !== "job" && projectOf(o) === p && rank(o) >= 0 && rank(o) < mine && !before(o.key))) continue;
      take(i.key, k, p);
      if (i.kind === "job") used.set(at(k, p), cap(p));
    }
    const rest = left.filter((i) => !row.has(i.key));
    // nothing could start (an 'after' that loops): the first one left goes next so the row count stays finite
    const first = rest[0];
    if (rest.length === left.length && first !== undefined) take(first.key, k, projectOf(first));
    left = rest.filter((i) => !row.has(i.key));
  }
  return { row, lane };
}

interface Span {
  from: number;
  to: number;
}
/**
 * Time -> y: ROW_H per SLOT from t0, except that each stretch over LONG_EMPTY that no span covers is drawn one slot
 * tall (so a box that ended just before it never pushes the next one sideways). Returns the stretches too.
 */
function timeline(spans: readonly Span[], t0: number): { yAt: (t: number) => number; breaks: Span[] } {
  const breaks: Span[] = [];
  let end = -Infinity;
  for (const s of [...spans].sort((a, b) => a.from - b.from)) {
    if (end > -Infinity && s.from - end > LONG_EMPTY) breaks.push({ from: end, to: s.from });
    end = Math.max(end, s.to);
  }
  const yAt = (t: number): number => {
    let v = t - t0;
    for (const g of breaks) {
      const len = g.to - g.from;
      if (t >= g.to) v -= len - SLOT;
      else if (t > g.from) v -= (t - g.from) * (1 - SLOT / len);
    }
    return HEAD + (ROW_H * v) / SLOT;
  };
  return { yAt, breaks };
}

/** The local half hours (:00 and :30) after `from` up to `to`, as seconds. */
function slotsBetween(from: number, to: number): number[] {
  const d = new Date(from * 1000);
  d.setMinutes(d.getMinutes() < 30 ? 0 : 30, 0, 0);
  const out: number[] = [];
  for (d.setMinutes(d.getMinutes() + 30); d.getTime() / 1000 <= to && out.length < 2000; d.setMinutes(d.getMinutes() + 30)) out.push(d.getTime() / 1000);
  return out;
}

/** How long a run took, in words: "25 min", "1 h 5 min". */
export function took(secs: number): string {
  const m = Math.max(1, Math.round(secs / 60));
  if (m < 60) return `${String(m)} min`;
  return m % 60 === 0 ? `${String(m / 60)} h` : `${String(Math.floor(m / 60))} h ${String(m % 60)} min`;
}

/** A running ticket a chat builds: whose, and, for one it took from the queue (ticket 173), its checks or their failure. */
function chatRunning(i: QueueItem): string {
  const who = `chat ${i.agent ?? ""}`.trim();
  if (i.kind === "ticket" && i.done_ask !== undefined) return `Checks run · ${who}`;
  if (i.kind === "ticket" && i.chat_back !== undefined) return `Back to ${who}`;
  return `In ${who}`;
}

/** What a landed ticket's review waits for (ticket 297), in words; null when the hub says nothing holds it. */
export function holdWords(i: QueueItem): string | null {
  if (i.kind !== "ticket" || i.state !== "landed" || i.review_hold === undefined) return null;
  const h = i.review_hold;
  if (h.reviewing === true) return "this map's review is running";
  if (h.counter_until !== undefined) return `counter-review till ${clock(h.counter_until)}`;
  const parts = ([[h.queued, "queued"], [h.running, "running"], [h.checking, "in checks"], [h.recheck, "recheck"], [h.asks, "to answer"], [h.handed, "to integrate"]] as const)
    .flatMap(([n, w]) => (n === undefined ? [] : [`${String(n)} ${w}`]));
  return parts.length === 0 ? null : parts.join(", ");
}

/** A box's second line: where it is, and for a finished run how long it took. */
export function footOf(i: QueueItem, p: number | null): string {
  const held = holdWords(i);
  if (held !== null) return `Held: ${held}`;
  if (p !== null) return `${STATE_WORDS[i.state]} ${String(p)}`;
  const words = i.runner === CHAT_RUNNER ? (i.state === "running" ? chatRunning(i) : i.state === "done" ? "Done in a chat" : "A chat stopped, still open") : landedShort(i) ? "Landed, needs your look" : i.kind === "ticket" && i.handed ? `To integrate · ${i.handed.to}` : STATE_WORDS[i.state];
  return i.started != null && i.ended != null && i.ended > i.started ? `${words} · ${took(i.ended - i.started)}` : words;
}

/** A box's live line: what happens to its ticket right now. */
export interface Live {
  words: string;
  /** Agent, model and, from the second one on, the try; "" outside a worker's run. */
  who: string;
  /** How long since the worker's last action; "" when there is none. */
  age: string;
  /** That action is over 5 minutes old. */
  old: boolean;
}
/**
 * The live line of a running, checking, landing or in-review item, else null. Running: its worker's newest action
 * (`actions`, the trail), who runs it and how long ago. The others have no trail: the item's own note.
 */
export function liveLine(i: QueueItem, actions: readonly TrailAction[], now: number, queueAgent: string | null | undefined): Live | null {
  const note = i.note.split("\n")[0] ?? "";
  if (i.state === "checking" || i.state === "landing" || i.state === "review") return note === "" ? null : { words: note, who: "", age: "", old: false };
  if (i.state !== "running") return null;
  const call = newestCall(actions);
  const at = call === undefined ? null : (call.end ?? call.start);
  const who = [accountOf(i, queueAgent), i.model ?? "", i.tries > 0 ? `try ${String(i.tries + 1)}` : ""].filter(Boolean).join(" · ");
  return { words: actionWords(actions) ?? (note || "starting"), who, age: at === null ? "" : ago(now, at), old: at !== null && now - at > SILENT };
}

/** What both layouts share: one item per key, the 'after' arrows among them, the cards and the chips, what is shown. */
function cardsOf(input: Pick<NightInput, "items" | "maps" | "info" | "scope" | "hidden">) {
  const { info, scope, maps } = input;
  const hidden = input.hidden ?? new Set<string>();
  // one box per key; a key the queue holds twice shows its latest
  const latest = new Map<string, QueueItem>();
  for (const i of input.items) latest.set(i.key, i);
  const all = [...latest.values()];
  const after = (k: string): string[] => (info.tickets.get(k)?.after ?? []).filter((a) => a !== k && latest.has(a));

  const scoped = all.filter((i) => itemInScope(scope, i));
  const queued = new Map(scoped.filter((i) => i.state === "queued").map((i, n) => [i.key, n + 1]));
  const mapOrder = [...new Set([...maps, ...scoped.filter((i) => i.kind !== "job").map(itemMapKey)])];
  const hueOf = (m: string): string => {
    if (m === "") return JOB_HUE;
    const same = mapOrder.filter((o) => projOf(o) === projOf(m));
    return HUES[Math.max(0, same.indexOf(m)) % HUES.length] ?? JOB_HUE;
  };
  const cardOf = (i: QueueItem): NightCard => {
    const p = queued.get(i.key) ?? null;
    const m = itemMapKey(i);
    return {
      id: i.key,
      map: m,
      project: projectOf(i),
      item: i,
      title: info.tickets.get(i.key)?.title ?? itemTitle(i, null),
      state: boxState(i, p),
      foot: footOf(i, p),
      place: p,
      outcome: outcomeOf(i),
      report: outcomeOf(i) !== null ? i.links.report : null,
      hue: hueOf(m),
    };
  };

  // the chips and the list: a map each in the hub's order, then the jobs
  const frames: NightFrame[] = [];
  for (const m of [...mapOrder, ""]) {
    const its = scoped.filter((i) => itemMapKey(i) === m);
    if (its.length === 0) continue;
    const counts = tally(its);
    frames.push({
      id: m === "" ? "f:jobs" : `f:${m}`, map: m, title: m === "" ? JOBS : (info.maps.get(m) ?? (m.split("/").pop() ?? m)),
      line: countsLine(counts), counts, hue: hueOf(m), hidden: hidden.has(m), boxes: its.map(cardOf),
    });
  }
  // the graph: what the chips leave shown
  const shown = scoped.filter((i) => !hidden.has(itemMapKey(i)));
  return { latest, all, after, scoped, mapOrder, cardOf, frames, shown };
}

const phaseOf = (i: QueueItem): Phase => (i.state === "running" ? "now" : i.state === "queued" ? "next" : "ran");
/** The night's usual run in seconds: the middle of the finished runs, else the rough 1.5 h the toolbar counts with. */
const usualOf = (all: readonly QueueItem[]): number => {
  const runs = all.filter((i) => i.started != null && i.ended != null && i.state !== "skipped").map((i) => (i.ended ?? 0) - (i.started ?? 0)).sort((a, b) => a - b);
  return runs[Math.floor(runs.length / 2)] ?? ESTIMATE;
};

export function nightGraph(input: NightInput): NightGraph {
  const { maps } = input;
  const { latest, all, after, scoped, mapOrder, cardOf, frames, shown } = cardsOf(input);
  // the rows to come come from the whole run, so a project or map left out still takes the turns it takes
  const plan = queueRows(all, maps, after, input.atOnce);

  const prevCols = input.prev?.cols ?? [];
  const projects = [...new Set([...prevCols, ...mapOrder.map(projOf), ...shown.map(projectOf)])].filter((p) => shown.some((i) => projectOf(i) === p));
  // still in the hub's hands with no time kept: it waits now, so it sits below the now line, not at the run's start
  // (a run days long would draw it days above, its arrows down the whole graph)
  const waits = shown.filter(timeless);
  const live = shown.some((i) => phaseOf(i) !== "ran") || waits.length > 0;

  // what ran and runs: at its start on the timeline, measured from the night's first start
  const t = input.now ?? Date.now() / 1000;
  const started = shown.filter((i) => phaseOf(i) !== "next" && !timeless(i));
  const startAt = (i: QueueItem): number | null => i.started ?? i.ended ?? i.landed_at ?? (i.state === "running" ? t : null);
  const known = started.map(startAt).filter((s): s is number => s !== null);
  // a clock behind a start still draws the now line below it
  const nowT = Math.max(t, ...known);
  const t0 = known.length > 0 ? Math.min(...known) : nowT;
  const spanOf = (i: QueueItem): Span => {
    // a ticket with no time at all (stopped before it started) sits at the night's start
    const from = startAt(i) ?? t0;
    return { from, to: i.state === "running" ? nowT : Math.max(from, i.ended ?? from) };
  };
  const spans = new Map(started.map((i) => [i.key, spanOf(i)]));
  const { yAt, breaks } = timeline([...spans.values(), ...(live ? [{ from: nowT, to: nowT }] : [])], t0);

  // the lanes the layout starts from (and keeps, with sweeps: 0): in start order, the one a box had if still free, else
  // the first free one; the boxes that had a lane go first, so one that shows up late with an earlier start never
  // pushes them over. A box holds its lane from its top down to its bottom or its run's end, whichever is lower, plus a gap.
  const prevSlots = input.prev?.slots ?? new Map<string, number>();
  const where = new Map<string, { y: number; lane: number; h: number }>();
  const places: Place[] = [];
  const order = new Map(shown.map((i, n) => [i.key, n]));
  const placeOf = (i: QueueItem, top: number, bottom: number, lane: number, fixed: boolean): void => {
    places.push({ key: i.key, p: projectOf(i), top, bottom, lane, fixed, n: order.get(i.key) ?? 0 });
  };
  let lowest = -Infinity;
  const byStart = [...started].sort((a, b) => (spans.get(a.key)?.from ?? 0) - (spans.get(b.key)?.from ?? 0));
  for (const i of [...byStart.filter((o) => prevSlots.has(o.key)), ...byStart.filter((o) => !prevSlots.has(o.key))]) {
    const s = spans.get(i.key) ?? { from: t0, to: t0 };
    const top = yAt(s.from);
    const bottom = Math.max(top + NODE_H, yAt(s.to));
    const me = { top, bottom };
    const col = places.filter((o) => o.p === projectOf(i) && clash(o, me));
    const fits = (l: number): boolean => col.every((o) => o.lane !== l);
    const had = prevSlots.get(i.key);
    let l = had;
    if (l === undefined || !fits(l)) {
      l = 0;
      while (!fits(l)) l += 1;
    }
    // a box that ran keeps the lane the memo gave it: the layout moves only the boxes new since the last build
    placeOf(i, top, bottom, l, l === had);
    where.set(i.key, { y: top, lane: l, h: bottom - top });
    lowest = Math.max(lowest, bottom);
  }
  const nowY = live ? yAt(nowT) : null;

  // what waits with no time: right below the now line, its project's at-once side by side, a row at a time
  const wTop = nowY === null ? HEAD : Math.max(nowY + ROW_H / 2, lowest + GAP);
  const waitRow = new Map<string, number>();
  for (const i of waits) {
    const p = projectOf(i);
    const n = waitRow.get(p) ?? 0;
    const across = Math.max(1, input.atOnce?.get(p) ?? 1);
    const y = wTop + Math.floor(n / across) * ROW_H;
    where.set(i.key, { y, lane: n % across, h: NODE_H });
    placeOf(i, y, y + NODE_H, n % across, false);
    waitRow.set(p, n + 1);
  }
  const waitRows = Math.max(0, ...[...waitRow].map(([p, n]) => Math.ceil(n / Math.max(1, input.atOnce?.get(p) ?? 1))));

  // folding: a map's queued tickets, two or more, stand as one box where its first to start would sit; its other
  // tickets take no row, and every arrow to or from one of them ends at that box
  const queuedOf = new Map<string, QueueItem[]>();
  for (const i of shown) {
    if (phaseOf(i) !== "next" || i.kind === "job") continue;
    const m = itemMapKey(i);
    queuedOf.set(m, [...(queuedOf.get(m) ?? []), i]);
  }
  const canFold = input.fold === true ? mapOrder.filter((m) => (queuedOf.get(m)?.length ?? 0) >= 2) : [];
  const folded = canFold.filter((m) => input.open?.has(m) !== true);
  /** A folded ticket's key -> the key its map's box is placed by (its first ticket to start). */
  const lead = new Map<string, string>();
  for (const m of folded) {
    const its = queuedOf.get(m) ?? [];
    const first = [...its].sort((a, b) => (plan.row.get(a.key) ?? 0) - (plan.row.get(b.key) ?? 0))[0];
    if (first !== undefined) for (const i of its) lead.set(i.key, first.key);
  }
  const placed = shown.filter((i) => (lead.get(i.key) ?? i.key) === i.key);
  const at = (k: string): string => lead.get(k) ?? k;

  // what is queued: below the now line (and what waits), a row at a time; a row nothing shown sits in drops out
  const qRows = [...new Set(placed.filter((i) => phaseOf(i) === "next").map((i) => plan.row.get(i.key) ?? 0))].sort((a, b) => a - b);
  const qTop = nowY === null ? 0 : wTop + waitRows * ROW_H;
  const qY = (o: number): number => qTop + Math.max(0, qRows.indexOf(o)) * ROW_H;
  for (const i of placed) {
    if (phaseOf(i) !== "next") continue;
    const y = qY(plan.row.get(i.key) ?? 0);
    where.set(i.key, { y, lane: plan.lane.get(i.key) ?? 0, h: NODE_H });
    placeOf(i, y, y + NODE_H, plan.lane.get(i.key) ?? 0, false);
  }

  // the 'after' arrows among what is shown, which the layout pulls short
  const shownKeys = new Set(shown.map((i) => i.key));
  const links: [string, string][] = [...new Map(shown.flatMap((i) => after(i.key).filter((a) => shownKeys.has(a) && at(a) !== at(i.key)).map((a): [string, [string, string]] => [`${at(a)}>${at(i.key)}`, [at(a), at(i.key)]]))).values()];
  const sweeps = input.sweeps ?? SWEEPS;
  const projectOfKey = new Map(places.map((q) => [q.key, q.p]));
  const lanesOf = (): Map<string, number> => {
    const m = new Map(input.prev?.lanes ?? []);
    for (const q of places) m.set(q.p, Math.max(m.get(q.p) ?? 1, q.lane + 1));
    return m;
  };
  const cols = sweeps > 0 ? columnOrder(prevCols, projects, lanesOf(), links, (k) => projectOfKey.get(k) ?? "") : [...new Set([...prevCols, ...projects])];
  const shownCols = cols.filter((p) => projects.includes(p));
  sweep(places, links, shownCols, lanesOf(), sweeps);

  const lanes = lanesOf();
  const columns: NightColumn[] = [];
  let x = CLOCK_W;
  for (const p of shownCols) {
    const n = lanes.get(p) ?? 1;
    const w = n * NODE_W + (n - 1) * GAP;
    columns.push({ project: p, x, w });
    x += w + COL_GAP;
  }
  const colOf = new Map(columns.map((c) => [c.project, c]));
  const laneOf = new Map(places.map((q) => [q.key, q.lane]));
  const slots = new Map(prevSlots);
  for (const i of started) slots.set(i.key, laneOf.get(i.key) ?? 0);
  const levels = [...new Set([...where.values()].map((w) => w.y))].sort((a, b) => a - b);
  const xOf = (i: QueueItem, l: number): number => (colOf.get(projectOf(i))?.x ?? CLOCK_W) + l * (NODE_W + GAP);
  const boxes: NightBox[] = shown.filter((i) => !lead.has(i.key)).map((i) => {
    const { y, h } = where.get(i.key) ?? { y: HEAD, h: NODE_H };
    const l = laneOf.get(i.key) ?? 0;
    // a queued or waiting box does not sit at its time: no bands. 2: the box's border
    const bands = phaseOf(i) === "next" || timeless(i) ? null : stageBands(i, y + 2, h - 4, yAt, nowT);
    return { ...cardOf(i), phase: phaseOf(i), row: levels.indexOf(y), lane: l, x: xOf(i, l), y, h, ...(bands !== null && { bands }) };
  });
  const titleOf = (m: string): string => frames.find((f) => f.map === m)?.title ?? (m.split("/").pop() ?? m);
  const hueOf = (m: string): string => frames.find((f) => f.map === m)?.hue ?? JOB_HUE;
  const folds: NightFold[] = folded.flatMap((m): NightFold[] => {
    const its = queuedOf.get(m) ?? [];
    const first = its.find((i) => lead.get(i.key) === i.key);
    if (first === undefined) return [];
    const l = laneOf.get(first.key) ?? 0;
    return [{ id: foldId(m), map: m, project: projectOf(first), title: titleOf(m), count: its.length, next: cardOf(first).title, hue: hueOf(m), keys: its.map((i) => i.key), lane: l, x: xOf(first, l), y: where.get(first.key)?.y ?? HEAD }];
  });
  const foldable: NightFoldable[] = canFold.map((m) => ({ map: m, title: titleOf(m), count: queuedOf.get(m)?.length ?? 0, hue: hueOf(m), open: !folded.includes(m) }));
  /** A ticket's key -> the id of the box that shows it. */
  const idOf = (k: string): string => (lead.has(k) ? foldId(k.replace(/#\d+$/, "")) : k);

  // the clock: 'now', the night's first start and each start after a long empty stretch, every half hour between, and
  // about when each queued row would start, from the night's usual run; a label too close to a more telling one drops
  const usual = usualOf(all);
  const running = all.filter((i) => i.state === "running");
  const nextAt = Math.max(t, ...running.map((i) => (i.started ?? t) + usual));
  // a run over more than one day names the day on the first label of each day, so 10:00 never reads as the same hour
  const labels: Label[] = [];
  if (nowY !== null) labels.push({ at: nowY, t, pre: "now ", phase: "now" });
  if (started.length > 0) {
    labels.push({ at: yAt(t0), t: t0, pre: "", phase: "ran" });
    for (const g of breaks) labels.push({ at: yAt(g.to), t: g.to, pre: "", phase: "ran" });
    const end = Math.max(live ? nowT : t0, ...[...spans.values()].map((s) => s.to));
    for (const h of slotsBetween(t0, end)) if (!breaks.some((g) => h > g.from && h < g.to)) labels.push({ at: yAt(h), t: h, pre: "", phase: "ran" });
  }
  if (waitRows > 0 && nowY !== null) labels.push({ at: wTop, t: null, pre: "waiting", phase: "next" });
  for (const [n, o] of qRows.entries()) labels.push({ at: qTop + n * ROW_H, t: nextAt + o * usual, pre: "≈", phase: "next" });
  const kept: Label[] = [];
  for (const l of labels) if (kept.every((k) => Math.abs(k.at - l.at) >= LABEL_APART)) kept.push(l);
  kept.sort((a, b) => a.at - b.at);
  // an overnight run reads fine without days; once its clock covers about a day, an hour could repeat
  const times = kept.flatMap((l) => (l.t === null ? [] : [l.t]));
  const named = times.length > 0 && Math.max(...times) - Math.min(...times) >= DAY_LONG;
  let lastDay = "";
  const rows: NightRow[] = kept.map((l, n) => {
    if (l.t === null) return { row: n, y: l.at - NODE_H / 2, clock: l.pre, phase: l.phase };
    const day = dayOf(l.t);
    const withDay = named && day !== lastDay && l.phase !== "now";
    lastDay = day;
    return { row: n, y: l.at - NODE_H / 2, clock: `${l.pre}${withDay ? `${weekday(l.t)} ` : ""}${clock(l.t)}`, phase: l.phase };
  });

  const edges: NightEdge[] = [];
  const drawn = new Set<string>();
  for (const i of shown) {
    for (const a of after(i.key)) {
      const from = latest.get(a);
      if (from === undefined || !shownKeys.has(a)) continue;
      // one arrow per pair of boxes: a folded map takes one from each box before it, and gives one to each after
      const id = `${idOf(a)}>${idOf(i.key)}`;
      if (idOf(a) === idOf(i.key) || drawn.has(id)) continue;
      drawn.add(id);
      edges.push({ id, from: idOf(a), to: idOf(i.key), across: projectOf(from) !== projectOf(i) });
    }
  }
  let done: NightDone | null = null;
  const ends = [...boxes.map((b) => ({ id: b.id, project: b.project, y: b.y, lane: b.lane, h: b.h })), ...folds.map((f) => ({ id: f.id, project: f.project, y: f.y, lane: f.lane, h: NODE_H }))];
  if (ends.length > 0) {
    for (const c of columns) {
      const last = ends.filter((b) => b.project === c.project).sort((a, b) => b.y - a.y || b.lane - a.lane)[0];
      if (last !== undefined) edges.push({ id: `${last.id}>${DONE_ID}`, from: last.id, to: DONE_ID, across: false });
    }
    const finished = boxes.filter((b) => b.outcome !== null).length;
    const total = boxes.length + folds.reduce((n, f) => n + f.count, 0);
    const right = x - COL_GAP;
    const bottom = Math.max(...ends.map((b) => b.y + b.h));
    done = { x: CLOCK_W + Math.max(0, (right - CLOCK_W - NODE_W) / 2), y: bottom + 2 * GAP, finished, total, line: `${String(finished)} of ${String(total)} finished` };
  }

  const counts = tally(scoped);
  return { frames, boxes, folds, foldable, columns, rows, edges, nowY, done, counts, line: countsLine(counts), memo: { cols, lanes, slots } };
}

/** The layout's passes over the boxes, alternately top down and bottom up; fixed, so a night always draws the same. */
export const SWEEPS = 15;
/** A box to lay out: its project, how far down it reaches (y, its run included), its lane, and whether the memo holds it. */
interface Place {
  key: string;
  p: string;
  top: number;
  bottom: number;
  lane: number;
  fixed: boolean;
  /** Its place among the shown items, the tie-break that keeps the layout the same each time. */
  n: number;
}
/** Two boxes of a column that would touch (with a gap between) if they shared a lane. */
const clash = (a: Pick<Place, "top" | "bottom">, b: Pick<Place, "top" | "bottom">): boolean => !(b.top >= a.bottom + GAP - 0.5 || b.bottom + GAP <= a.top + 0.5);

/**
 * The columns' order: the ones the memo keeps stay where they were, first; each new project, in the hub's order, goes
 * in after them where the arrows across projects run shortest (at the end when that is a tie, as before).
 */
function columnOrder(prev: readonly string[], projects: readonly string[], lanes: ReadonlyMap<string, number>, links: readonly [string, string][], projOfKey: (k: string) => string): string[] {
  const width = (p: string): number => {
    const n = lanes.get(p) ?? 1;
    return n * NODE_W + (n - 1) * GAP + COL_GAP;
  };
  const pairs = links.map(([a, b]) => [projOfKey(a), projOfKey(b)] as const).filter(([a, b]) => a !== b);
  const cost = (cols: readonly string[]): number => {
    const mid = new Map<string, number>();
    let x = 0;
    for (const p of cols) {
      if (!projects.includes(p)) continue;
      mid.set(p, x + width(p) / 2);
      x += width(p);
    }
    let c = 0;
    for (const [a, b] of pairs) {
      const xa = mid.get(a);
      const xb = mid.get(b);
      if (xa !== undefined && xb !== undefined) c += Math.abs(xa - xb);
    }
    return c;
  };
  const cols = [...new Set(prev)];
  // never before a column the memo keeps, so no box drawn already moves sideways
  const kept = cols.length;
  for (const p of projects) {
    if (cols.includes(p)) continue;
    let best = cols.length;
    let low = Infinity;
    for (let k = cols.length; k >= kept; k -= 1) {
      const c = cost([...cols.slice(0, k), p, ...cols.slice(k)]);
      if (c < low - 0.5) {
        low = c;
        best = k;
      }
    }
    cols.splice(best, 0, p);
  }
  return cols;
}

/**
 * The layout pass (ticket 221): each box's up-down stays its time; its lane moves. A pass takes the boxes in start
 * order and gives each the free lane of its column nearest the middle of the boxes it comes after, wherever they are;
 * every other pass goes from the bottom up and pulls toward the boxes that come after it instead (one side a pass, so
 * two linked boxes never trade lanes back and forth). Linked boxes line up and arrows rarely cross. A lane is free
 * when no box already given one this pass would touch it there; taking boxes in time order means one is always free
 * within the lanes the column already has. A box with nothing pulling it this pass leans to its own lane; one the
 * memo holds never moves. Of the passes (the lanes it starts from included) the one whose arrows cross least is kept.
 */
function sweep(places: Place[], links: readonly [string, string][], cols: readonly string[], lanes: ReadonlyMap<string, number>, sweeps: number): void {
  const step = NODE_W + GAP;
  const colX = new Map<string, number>();
  let x = 0;
  for (const p of cols) {
    colX.set(p, x);
    const n = lanes.get(p) ?? 1;
    x += n * NODE_W + (n - 1) * GAP + COL_GAP;
  }
  const at = new Map(places.map((q) => [q.key, q]));
  // what each box comes after (the pull on a pass down) and what comes after it (on a pass up)
  const parents = new Map<string, Place[]>();
  const children = new Map<string, Place[]>();
  for (const [a, b] of links) {
    const qa = at.get(a);
    const qb = at.get(b);
    if (qa === undefined || qb === undefined) continue;
    parents.set(b, [...(parents.get(b) ?? []), qa]);
    children.set(a, [...(children.get(a) ?? []), qb]);
  }
  const xOf = (q: Place): number => (colX.get(q.p) ?? 0) + q.lane * step;
  const pairs = links.flatMap(([a, b]) => {
    const qa = at.get(a);
    const qb = at.get(b);
    return qa === undefined || qb === undefined ? [] : [[qa, qb] as const];
  });
  const score = (): { crossings: number; sideways: number } =>
    tangleOf(pairs.map(([a, b]) => ({ from: a.key, to: b.key, x1: xOf(a) + NODE_W / 2, y1: a.bottom, x2: xOf(b) + NODE_W / 2, y2: b.top })));
  // the best pass wins (fewest crossings, then the shortest sideways run), never one that widens a column
  let best = places.map((q) => q.lane);
  let low = score();
  const free = places.filter((q) => !q.fixed);
  const down = [...free].sort((a, b) => a.top - b.top || a.n - b.n);
  const up = [...free].sort((a, b) => b.bottom - a.bottom || a.n - b.n);
  for (let s = 0; s < sweeps; s += 1) {
    const given = new Map<string, Place[]>();
    for (const q of places) if (q.fixed) given.set(q.p, [...(given.get(q.p) ?? []), q]);
    const near = s % 2 === 0 ? parents : children;
    for (const q of s % 2 === 0 ? down : up) {
      const ns = near.get(q.key) ?? [];
      const want = ns.length === 0 ? q.lane : (ns.reduce((sum, o) => sum + xOf(o), 0) / ns.length - (colX.get(q.p) ?? 0)) / step;
      const mine = given.get(q.p) ?? [];
      const blocked = new Set(mine.filter((o) => clash(o, q)).map((o) => o.lane));
      const n = lanes.get(q.p) ?? 1;
      let pick = -1;
      let off = Infinity;
      for (let l = 0; l < n || pick < 0; l += 1) {
        if (blocked.has(l)) continue;
        const d = Math.abs(l - want);
        if (d < off - 1e-9) {
          off = d;
          pick = l;
        }
      }
      q.lane = pick;
      mine.push(q);
      given.set(q.p, mine);
    }
    const now = score();
    if (places.every((q) => q.lane < (lanes.get(q.p) ?? 1)) && (now.crossings < low.crossings || (now.crossings === low.crossings && now.sideways < low.sideways - 0.5))) {
      low = now;
      best = places.map((q) => q.lane);
    }
  }
  for (const [k, q] of places.entries()) q.lane = best[k] ?? q.lane;
}

/** A straight 'after' arrow as drawn: from the bottom middle of one box to the top middle of the next. */
interface Seg {
  from: string;
  to: string;
  x1: number;
  y1: number;
  x2: number;
  y2: number;
}
/**
 * How tangled the graph reads: the pairs of 'after' arrows that cross (two from or into the same box never count)
 * and the arrows' total sideways run in px. The Done arrows are left out.
 */
export function tangle(g: Pick<NightGraph, "boxes" | "edges">): { crossings: number; sideways: number } {
  const at = new Map(g.boxes.map((b) => [b.id, b]));
  const segs: Seg[] = [];
  for (const e of g.edges) {
    const a = at.get(e.from);
    const b = at.get(e.to);
    if (a === undefined || b === undefined) continue;
    segs.push({ from: e.from, to: e.to, x1: a.x + NODE_W / 2, y1: a.y + a.h, x2: b.x + NODE_W / 2, y2: b.y });
  }
  return tangleOf(segs);
}
function tangleOf(segs: readonly Seg[]): { crossings: number; sideways: number } {
  const side = (ax: number, ay: number, bx: number, by: number, cx: number, cy: number): number => Math.sign((bx - ax) * (cy - ay) - (by - ay) * (cx - ax));
  let crossings = 0;
  for (let i = 0; i < segs.length; i += 1) {
    for (let j = i + 1; j < segs.length; j += 1) {
      const s = segs[i];
      const t = segs[j];
      if (s === undefined || t === undefined) continue;
      if (s.from === t.from || s.from === t.to || s.to === t.from || s.to === t.to) continue;
      const d1 = side(s.x1, s.y1, s.x2, s.y2, t.x1, t.y1);
      const d2 = side(s.x1, s.y1, s.x2, s.y2, t.x2, t.y2);
      const d3 = side(t.x1, t.y1, t.x2, t.y2, s.x1, s.y1);
      const d4 = side(t.x1, t.y1, t.x2, t.y2, s.x2, s.y2);
      if (d1 * d2 < 0 && d3 * d4 < 0) crossings += 1;
    }
  }
  return { crossings, sideways: segs.reduce((sum, s) => sum + Math.abs(s.x2 - s.x1), 0) };
}

/** The point to centre on: the now line, under the tickets that run (else the ones queued); null when nothing does. */
/** How wide the whole graph is, its clock included: the view opens zoomed so all of it fits across. */
export function spanOf(g: Pick<NightGraph, "columns">): number {
  return Math.max(0, ...g.columns.map((c) => c.x + c.w));
}

export function focusOf(g: Pick<NightGraph, "boxes"> & Partial<Pick<NightGraph, "nowY">>): { x: number; y: number } | null {
  const run = g.boxes.filter((b) => b.phase === "now");
  const pick = run.length > 0 ? run : g.boxes.filter((b) => b.phase === "next");
  if (pick.length === 0) return null;
  const xs = pick.map((b) => b.x + NODE_W / 2);
  const ys = pick.map((b) => b.y + NODE_H / 2);
  return { x: (Math.min(...xs) + Math.max(...xs)) / 2, y: g.nowY ?? Math.min(...ys) };
}

/*
 * The run graph in 15-minute columns (ticket 149): time runs left to right, a column (CHUNK_W) per quarter hour from
 * the quarter the night's first start falls in, a band per project top to bottom. What ran or runs is a bar from the
 * column it started in to the column it ended in (a running one to the now column); bars of a band that share a
 * column take separate tracks, as few as fit. Right of the now line each queued ticket sits in the earliest column
 * where every ticket it comes after has ended (a queued or running one by the night's usual run) and no ticket of
 * its project in the columns it would take shares a path with it (the hub's rule: a ticket naming no path, and a
 * job, shares with all), as long as the usual run: what could run at once if only the after arrows and shared files
 * held tickets back. A future column of a project that runs more than the project's at-once limit says so. Pure.
 */

/** A column of the chunk graph, in seconds: a quarter hour. */
export const CHUNK = 900;
/** A column's width. */
export const CHUNK_W = 120;
/** The space between two bars side by side in time. */
export const BAR_GAP = 8;
/** A bar's height, and the space between two tracks. */
export const BAR_H = 52;
export const TRACK_GAP = 8;
/** The strip of column clocks along the top. */
export const CLOCK_H = 32;
/** A band's head (its project's name) and the space under its last track; between bands. */
export const BAND_HEAD = 28;
export const BAND_FOOT = 12;
export const BAND_GAP = 16;
/** Where the first column starts: room for the project names at the left of the bands. */
export const LEFT = 140;

/** The hub's overlap rule (sbhub.py paths_overlap): either names no path, or one path lies in or is another. */
export function pathsMeet(a: readonly string[], b: readonly string[]): boolean {
  const clean = (l: readonly string[]): string[] => l.map((x) => x.trim().replace(/^\/+|\/+$/g, ""));
  const x = clean(a);
  const y = clean(b);
  if (x.length === 0 || y.length === 0) return true;
  return x.some((p) => y.some((q) => p === "" || q === "" || p === q || p.startsWith(`${q}/`) || q.startsWith(`${p}/`)));
}

/** The open tickets' paths, map#num -> paths, from sbmap's rows. */
export const pathsOf = (rows: readonly TicketRow[]): Map<string, readonly string[]> =>
  new Map(rows.map((r) => [`${r.map}#${String(r.num)}`, r.paths] as const));

export interface ChunkBar extends NightCard {
  phase: Phase;
  project: string;
  /** Its first and last column (0 is the night's first), both its own. */
  from: number;
  to: number;
  track: number;
  x: number;
  y: number;
  w: number;
  h: number;
  /** When it ends, in seconds: its real end, or for one that runs or waits the end the night's usual run gives it. */
  until: number;
}
export interface ChunkColumn {
  chunk: number;
  x: number;
  /** Its start, seconds. */
  at: number;
  /** 'hh:mm', '≈hh:mm' for a column still to come. */
  clock: string;
  phase: Phase;
}
export interface ChunkBand {
  project: string;
  y: number;
  h: number;
  tracks: number;
}
/** Under a future column of a project: more of its tickets could run in it than the hub runs at once. */
export interface ChunkNote {
  project: string;
  chunk: number;
  x: number;
  y: number;
  could: number;
  runs: number;
  text: string;
}
/** What the next build keeps so the bands stay in place. */
export interface ChunkMemo {
  bands: readonly string[];
}
export interface ChunkInput extends Omit<NightInput, "prev"> {
  /** map#num -> the ticket's paths (the open tickets' rows); a running ticket's own paths win. */
  paths?: ReadonlyMap<string, readonly string[]> | undefined;
  prev?: ChunkMemo | undefined;
}
export interface ChunkGraph {
  frames: NightFrame[];
  bars: ChunkBar[];
  columns: ChunkColumn[];
  bands: ChunkBand[];
  notes: ChunkNote[];
  /** Every 'after' arrow, and one from each band's last bar to Done. */
  edges: NightEdge[];
  /** The now line; null when nothing runs or waits. */
  nowX: number | null;
  done: NightDone | null;
  right: number;
  bottom: number;
  counts: Counts;
  line: string;
  memo: ChunkMemo;
}

/** The local quarter hour `t` falls in, as seconds. */
const quarterOf = (t: number): number => {
  const d = new Date(t * 1000);
  d.setMinutes(Math.floor(d.getMinutes() / 15) * 15, 0, 0);
  return d.getTime() / 1000;
};

export function chunkGraph(input: ChunkInput): ChunkGraph {
  const { latest, all, after, scoped, mapOrder, cardOf, frames, shown } = cardsOf(input);
  const t = input.now ?? Date.now() / 1000;
  const startAt = (i: QueueItem): number | null => i.started ?? i.ended ?? (i.state === "running" ? t : null);
  const known = all.filter((i) => i.state !== "queued").map(startAt).filter((s): s is number => s !== null);
  const nowT = Math.max(t, ...known);
  const c0 = quarterOf(known.length > 0 ? Math.min(...known) : nowT);
  /** The column `s` falls in; `end` for an end time, which belongs to the column before when it falls on a line. */
  const chunkOf = (s: number, end = false): number => Math.max(0, end ? Math.ceil((s - c0) / CHUNK) - 1 : Math.floor((s - c0) / CHUNK));
  const startOf = (c: number): number => c0 + c * CHUNK;
  const nowC = chunkOf(nowT);
  const usual = usualOf(all);
  const len = Math.max(1, Math.ceil(usual / CHUNK));
  const cap = (p: string): number => Math.max(1, input.atOnce?.get(p) ?? 1);
  const pathOf = (i: QueueItem): readonly string[] => (i.kind === "job" ? [] : (i.paths ?? input.paths?.get(i.key) ?? []));

  // what ran or runs: a bar from its start's column to its end's; a running one also holds its paths until its usual end
  const span = new Map<string, { from: number; to: number; until: number }>();
  interface Hold { key: string; project: string; paths: readonly string[]; from: number; to: number }
  const holds: Hold[] = [];
  for (const i of all) {
    if (i.state === "queued") continue;
    const from = startAt(i) ?? startOf(0);
    const until = i.state === "running" ? Math.max(nowT, from + usual) : Math.max(from, i.ended ?? from);
    const a = chunkOf(from);
    span.set(i.key, { from: a, to: i.state === "running" ? Math.max(a, nowC) : Math.max(a, chunkOf(until, true)), until });
    if (i.state === "running") holds.push({ key: i.key, project: projectOf(i), paths: pathOf(i), from: a, to: Math.max(a, nowC, chunkOf(until, true)) });
  }

  // what is queued, in the queue's order over the whole run (a hidden map still holds its files): each in the earliest
  // column right of now where its after tickets have ended and nothing of its project it meets on a path is held
  let left = all.filter((i) => i.state === "queued");
  while (left.length > 0) {
    const ready = left.filter((i) => after(i.key).every((a) => span.has(a)));
    // an 'after' that loops: the first one left goes as if its after tickets had ended, so the layout stays finite
    const go = ready.length > 0 ? ready : left.slice(0, 1);
    for (const i of go) {
      const ends = after(i.key).map((a) => span.get(a)?.until ?? nowT);
      let c = Math.max(nowC + 1, ...ends.map((e) => Math.ceil((e - c0) / CHUNK)));
      const p = projectOf(i);
      const mine = pathOf(i);
      const clash = (at: number): boolean => holds.some((h) => h.project === p && h.from <= at + len - 1 && h.to >= at && pathsMeet(mine, h.paths));
      while (clash(c)) c += 1;
      span.set(i.key, { from: c, to: c + len - 1, until: startOf(c) + usual });
      holds.push({ key: i.key, project: p, paths: mine, from: c, to: c + len - 1 });
    }
    const placed = new Set(go.map((i) => i.key));
    left = left.filter((i) => !placed.has(i.key));
  }

  // the bands, in the order they had, then the hub's map order; tracks inside each, first free from the earliest bar
  const prev = input.prev?.bands ?? [];
  const projects = [...new Set([...prev, ...mapOrder.map(projOf), ...shown.map(projectOf)])].filter((p) => shown.some((i) => projectOf(i) === p));
  const track = new Map<string, number>();
  const tracksOf = new Map<string, number>();
  for (const p of projects) {
    const ends: number[] = [];
    const mine = shown.filter((i) => projectOf(i) === p).map((i, n) => ({ i, n, s: span.get(i.key) ?? { from: 0, to: 0, until: c0 } }));
    for (const { i, s } of mine.sort((a, b) => a.s.from - b.s.from || a.s.to - b.s.to || a.n - b.n)) {
      let k = ends.findIndex((e) => e < s.from);
      if (k < 0) k = ends.push(s.to) - 1;
      else ends[k] = s.to;
      track.set(i.key, k);
    }
    tracksOf.set(p, Math.max(1, ends.length));
  }
  const bands: ChunkBand[] = [];
  let y = CLOCK_H;
  for (const p of projects) {
    const n = tracksOf.get(p) ?? 1;
    const h = BAND_HEAD + n * BAR_H + (n - 1) * TRACK_GAP + BAND_FOOT;
    bands.push({ project: p, y, h, tracks: n });
    y += h + BAND_GAP;
  }
  const bandOf = new Map(bands.map((b) => [b.project, b]));
  const xOf = (c: number): number => LEFT + c * CHUNK_W;
  const bars: ChunkBar[] = shown.map((i) => {
    const s = span.get(i.key) ?? { from: 0, to: 0, until: c0 };
    const k = track.get(i.key) ?? 0;
    return {
      ...cardOf(i), phase: phaseOf(i), project: projectOf(i), from: s.from, to: s.to, track: k, until: s.until,
      x: xOf(s.from), y: (bandOf.get(projectOf(i))?.y ?? CLOCK_H) + BAND_HEAD + k * (BAR_H + TRACK_GAP), w: (s.to - s.from + 1) * CHUNK_W - BAR_GAP, h: BAR_H,
    };
  });

  const live = shown.some((i) => phaseOf(i) !== "ran");
  const last = Math.max(live ? nowC : 0, ...bars.map((b) => b.to));
  const columns: ChunkColumn[] = [];
  for (let c = 0; c <= last; c += 1) {
    const phase: Phase = !live || c < nowC ? "ran" : c === nowC ? "now" : "next";
    columns.push({ chunk: c, x: xOf(c), at: startOf(c), clock: `${phase === "next" ? "≈" : ""}${clock(startOf(c))}`, phase });
  }

  // a future column of a project whose layout runs more than the hub runs at once there
  const notes: ChunkNote[] = [];
  for (const b of bands) {
    const p = b.project;
    for (let c = nowC + 1; live && c <= last; c += 1) {
      const could = holds.filter((h) => h.project === p && h.from <= c && h.to >= c).length;
      if (could > cap(p)) notes.push({ project: p, chunk: c, x: xOf(c), y: b.y + b.h - BAND_FOOT, could, runs: cap(p), text: `${String(could)} could run, hub runs ${String(cap(p))}` });
    }
  }

  const shownKeys = new Set(shown.map((i) => i.key));
  const edges: NightEdge[] = [];
  for (const i of shown) {
    for (const a of after(i.key)) {
      const from = latest.get(a);
      if (from === undefined || !shownKeys.has(a)) continue;
      edges.push({ id: `${a}>${i.key}`, from: a, to: i.key, across: projectOf(from) !== projectOf(i) });
    }
  }
  const bottom = Math.max(CLOCK_H, y - BAND_GAP);
  let right = xOf(last + 1);
  let done: NightDone | null = null;
  if (bars.length > 0) {
    for (const b of bands) {
      const end = bars.filter((x) => x.project === b.project).sort((p, q) => q.to - p.to || q.track - p.track)[0];
      if (end !== undefined) edges.push({ id: `${end.id}>${DONE_ID}`, from: end.id, to: DONE_ID, across: false });
    }
    const finished = bars.filter((b) => b.outcome !== null).length;
    done = { x: right + BAR_GAP, y: CLOCK_H + Math.max(0, (bottom - CLOCK_H - NODE_H) / 2), finished, total: bars.length, line: `${String(finished)} of ${String(bars.length)} finished` };
    right = done.x + NODE_W;
  }
  const nowX = live ? LEFT + ((nowT - c0) / CHUNK) * CHUNK_W : null;
  const counts = tally(scoped);
  return { frames, bars, columns, bands, notes, edges, nowX, done, right, bottom, counts, line: countsLine(counts), memo: { bands: [...new Set([...prev, ...projects])] } };
}
