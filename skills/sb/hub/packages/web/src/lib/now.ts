/**
 * The Now panel's rules: what the queue works on and what it starts next, whichever run an item belongs to (a
 * close-off job belongs to none), and today's runs as blocks on one day's clock.
 */
import type { QueueItem, Run } from "@sb-hub/contract";
import { runStatus, STATUS_WORDS, type StatusKind, type StatusTone } from "./status.ts";

/** No worker has it: the hub checks it, lands it, or it landed and waits for its review. */
const IN_CHECKS: readonly string[] = ["checking", "landing", "landed", "review", "recheck"];

export interface NowNext {
  /** A worker has it now. */
  readonly running: readonly QueueItem[];
  readonly checks: readonly QueueItem[];
  /** In the order they start, without the waiting close-off job. */
  readonly queued: readonly QueueItem[];
  /**
   * The morning close-off job while it waits for its hour. The hub queues the next one as soon as the last has run,
   * so it is nearly always there: the panel gives it one quiet line, not a place in the queue.
   */
  readonly closeOff: JobItem | null;
}

type JobItem = Extract<QueueItem, { kind: "job" }>;
const waitingCloseOff = (i: QueueItem): i is JobItem => i.state === "queued" && i.kind === "job" && i.close_off === true;

export const nowNext = (items: readonly QueueItem[]): NowNext => ({
  running: items.filter((i) => i.state === "running"),
  checks: items.filter((i) => IN_CHECKS.includes(i.state)),
  queued: items.filter((i) => i.state === "queued" && !waitingCloseOff(i)),
  closeOff: items.find(waitingCloseOff) ?? null,
});

/** The queue in one line: "2 running · 1 in checks · 3 queued". */
export function countWords(n: NowNext): string {
  const parts = ([[n.running, "running"], [n.checks, "in checks"], [n.queued, "queued"]] as const).filter(([l]) => l.length > 0).map(([l, w]) => `${String(l.length)} ${w}`);
  return parts.length === 0 ? "nothing running or queued" : parts.join(" · ");
}

type TicketItem = Extract<QueueItem, { kind: "ticket" }>;
/** The queued tickets in the order they start: a queue move's place counts these alone, never the jobs. */
export const queuedTickets = (items: readonly QueueItem[]): TicketItem[] => items.filter((i): i is TicketItem => i.kind === "ticket" && i.state === "queued");
/** The tickets an item runs: a bundle's, else its own. */
export const keysOf = (i: QueueItem): readonly string[] => (i.kind === "ticket" && i.bundle !== undefined ? i.bundle.keys : [i.key]);

/** How many other queued tickets name one of `keys` among their open blockers. */
export const waitingOn = (items: readonly QueueItem[], keys: readonly string[], blockers: (key: string) => readonly string[]): number =>
  queuedTickets(items).filter((i) => !keys.includes(i.key) && keysOf(i).some((k) => blockers(k).some((b) => keys.includes(b)))).length;

const mapOf = (key: string): string => key.slice(0, key.lastIndexOf("#"));

/**
 * What Run next says once the hub has moved `key`: the hub keeps a ticket behind what it waits for, and its queued
 * maps in their order, so a ticket that does not end first says what it still waits for.
 */
export function runNextWords(items: readonly QueueItem[], key: string, blockers: (key: string) => readonly string[], name: (keyOrMap: string) => string): string {
  const queued = queuedTickets(items);
  const place = queued.findIndex((i) => i.key === key);
  const item = queued[place];
  if (item === undefined) return "Moved.";
  const own = keysOf(item);
  const after = [...new Set(own.flatMap(blockers))].filter((b) => !own.includes(b));
  if (after.length > 0) return `${place === 0 ? "First in line" : "Moved up"}: it still waits for ${after.map(name).join(", ")}.`;
  if (place === 0) return "Runs next.";
  const maps = [...new Set(queued.slice(0, place).map((i) => mapOf(i.key)))].filter((m) => m !== mapOf(key));
  return maps.length > 0 ? `Moved to the front of its map: it still waits for the map ${maps.map(name).join(", ")}.` : "Moved up.";
}

export interface DayBlock {
  readonly key: string;
  readonly title: string;
  /** How it stands, from the one status function. */
  readonly kind: StatusKind | "unknown";
  readonly words: string;
  readonly tone: StatusTone;
  readonly account: string | null;
  /** Clipped to the day: a run that began yesterday starts at midnight. */
  readonly start: number;
  readonly end: number;
  /** Its column: runs that overlap sit side by side. */
  readonly lane: number;
}

/**
 * Today's ended runs and what runs now, from `from` (midnight) to `to` (now), each in the first lane free at its start.
 * A run still going comes from the queue, not the run list, so it is not drawn twice.
 */
export function dayBlocks(runs: readonly Run[], running: readonly QueueItem[], title: (i: QueueItem) => string, from: number, to: number): { blocks: DayBlock[]; lanes: number } {
  const raw = [
    ...runs.filter((r) => r.ended !== null && r.ended > from).map((r) => ({ key: r.key, title: r.title, ...runStatus(r), account: r.account, start: r.started ?? r.ended ?? to, end: r.ended ?? to })),
    ...running.map((i) => ({ key: i.key, title: title(i), kind: "running" as const, words: STATUS_WORDS.running, tone: "brand" as const, account: i.runner ?? i.agent, start: i.started ?? to, end: to })),
  ]
    .map((b) => ({ ...b, start: Math.max(from, Math.min(b.start, to)), end: Math.max(from, Math.min(b.end, to)) }))
    .sort((a, b) => a.start - b.start || a.end - b.end);
  const ends: number[] = [];
  const blocks = raw.map((b) => {
    let lane = ends.findIndex((e) => e <= b.start);
    if (lane < 0) lane = ends.push(0) - 1;
    ends[lane] = b.end;
    return { ...b, lane };
  });
  return { blocks, lanes: Math.max(1, ends.length) };
}

/** A wait or a run in words that stay short past a day: "25 min", "3 h 5 min", "1 d 2 h". */
export function long(secs: number): string {
  const m = Math.max(0, Math.floor(secs / 60));
  if (m < 60) return `${String(m)} min`;
  const h = Math.floor(m / 60);
  if (h < 24) return m % 60 === 0 ? `${String(h)} h` : `${String(h)} h ${String(m % 60)} min`;
  return h % 24 === 0 ? `${String(Math.floor(h / 24))} d` : `${String(Math.floor(h / 24))} d ${String(h % 24)} h`;
}
