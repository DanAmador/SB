/**
 * A worker's live feed: GET /api/item/feed polled with a cursor, so each poll carries only what its log gained.
 * The hub reads the log the worker writes anyway; nothing runs while no feed is open.
 */
import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import type { FeedEvent, QueueItem, Run } from "@sb-hub/contract";
import { get, HubError } from "./api.ts";

export const FEED_MS = 2000;
/** The most events a feed keeps; older ones fall off the top. */
export const FEED_KEEP = 800;

export interface Feed {
  readonly events: readonly FeedEvent[];
  readonly live: boolean;
  /** The feed opened on the end of a long log: earlier lines are not shown. */
  readonly cut: boolean;
  /** The log file it reads (its integrate has its own), null before the first answer or while it has none. */
  readonly log: string | null;
  readonly failed: boolean;
}

const EMPTY: Feed = { events: [], live: false, cut: false, log: null, failed: false };

/** Poll one item's feed every FEED_MS while `on`; a new log (its integrate, a new try) starts the list afresh. */
export function useFeed(key: string, on: boolean): Feed {
  const [feed, setFeed] = useState<Feed>(EMPTY);
  const cursor = useRef<{ log: string | null; offset: number }>({ log: null, offset: 0 });
  useEffect(() => {
    if (!on) return;
    let stop = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    cursor.current = { log: null, offset: 0 }; // the panel is keyed by its item: a new key mounts a new feed
    const poll = async (): Promise<void> => {
      const c = cursor.current;
      try {
        const q: Record<string, string> = { key };
        if (c.log !== null) Object.assign(q, { log: c.log, after: String(c.offset) });
        const a = await get("GET /api/item/feed", q);
        if (stop) return;
        const fresh = a.log !== c.log;
        cursor.current = { log: a.log, offset: a.offset };
        setFeed((f) => {
          const events = fresh ? a.events : a.events.length === 0 ? f.events : [...f.events, ...a.events];
          return { events: events.length > FEED_KEEP ? events.slice(-FEED_KEEP) : events, live: a.live, cut: fresh ? a.cut : f.cut || events.length > FEED_KEEP, log: a.log, failed: false };
        });
      } catch {
        if (!stop) setFeed((f) => ({ ...f, failed: true }));
      }
      if (!stop) timer = setTimeout(() => void poll(), FEED_MS);
    };
    void poll();
    return () => {
      stop = true;
      clearTimeout(timer);
    };
  }, [key, on]);
  return feed;
}

/** The hub's 404: it knows no such run, item or try. */
const orNull = (e: unknown): null => {
  if (e instanceof HubError && e.status === 404) return null;
  throw e;
};

/** One ended try's steps, read once and kept; null when the hub knows no such try. `run` tells apart two runs of one ticket. */
export const useTryFeed = (key: string, n: number, run: string, on: boolean) =>
  useQuery({
    queryKey: ["try-feed", key, n, run],
    queryFn: () => get("GET /api/item/feed", { key, try: String(n) }).catch(orNull),
    enabled: on,
    staleTime: Infinity,
    retry: 1,
  });

/** The queue item a run was, stages and all: in the list of the night it ended in, or among the items cleared off the queue. */
async function itemOf(run: Run): Promise<QueueItem | null> {
  if (run.ended === null) return null;
  const ended = run.ended;
  const same = (i: QueueItem): boolean => i.key === run.key && i.ended === ended;
  const { nights } = await get("GET /api/nights");
  for (const n of nights) {
    if (n.started > ended || (n.ended !== null && n.ended < (run.started ?? ended))) continue;
    const found = (await get("GET /api/night", { id: n.id }).catch(orNull))?.night.items.find(same);
    if (found !== undefined) return found;
  }
  // newest first, so an old one is at the end of what ended since
  const limit = 500;
  const page = await get("GET /api/history", { since: String(ended), limit: String(limit) });
  const found = page.items.find(same);
  if (found !== undefined || page.total <= limit) return found ?? null;
  return (await get("GET /api/history", { since: String(ended), limit: String(limit), offset: String(page.total - limit) })).items.find(same) ?? null;
}

/** An ended run and its queue item, for a page that holds neither: `run` when the page has it, else the key's last run. Read once. */
export const usePastRun = (key: string, run: Run | null, on: boolean) =>
  useQuery({
    queryKey: ["past-run", key, run?.ended ?? null],
    queryFn: async () => {
      const it = run ?? (await get("GET /api/run", { key }).catch(orNull))?.run ?? null;
      return it === null ? null : { run: it, item: await itemOf(it) };
    },
    enabled: on,
    staleTime: Infinity,
    retry: 1,
  });

/** One line of the feed as the page draws it: a tool call carries its result once it came. */
export type FeedRow =
  | { readonly k: "say"; readonly text: string }
  | { readonly k: "owner"; readonly text: string }
  | { readonly k: "line"; readonly text: string }
  | { readonly k: "tool"; readonly name: string; readonly arg: string; readonly result: { readonly ok: boolean; readonly text: string } | null }
  | { readonly k: "start"; readonly model: string }
  | { readonly k: "end"; readonly ok: boolean; readonly text: string };

export function rowsOf(events: readonly FeedEvent[]): FeedRow[] {
  const rows: FeedRow[] = [];
  const open = new Map<string, number>();
  for (const e of events) {
    if (e.k === "tool") {
      if (e.id !== "") open.set(e.id, rows.length);
      rows.push({ k: "tool", name: e.name, arg: e.arg, result: null });
    } else if (e.k === "result") {
      const at = open.get(e.id) ?? -1;
      const row = rows[at];
      if (row?.k === "tool") rows[at] = { ...row, result: { ok: e.ok, text: e.text } };
    } else rows.push(e);
  }
  return rows;
}

/** Only what went wrong: the failed steps, and the last thing the worker said (a plain log's last line when it has no sentences). */
export function problemsOf(rows: readonly FeedRow[]): FeedRow[] {
  const said = rows.findLast((r) => r.k === "say") ?? rows.findLast((r) => r.k === "line");
  return rows.filter((r) => r === said || (r.k === "tool" && r.result?.ok === false) || (r.k === "end" && !r.ok));
}

/** The worker's own last sentence: what it says it is doing now. */
export function headlineOf(events: readonly FeedEvent[]): string | null {
  for (let n = events.length - 1; n >= 0; n--) {
    const e = events[n];
    if (e?.k === "say") return e.text.split("\n").find((l) => l.trim() !== "")?.trim() ?? null;
  }
  return null;
}
