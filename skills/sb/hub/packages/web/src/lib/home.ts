/**
 * Home: the first thing the page shows. One sentence on how the run is going (or how the last one ended), what needs
 * the owner, what landed since they last looked, and finished work stuck on a branch. Pure: no React, no DOM; it reads
 * only what the page already fetches (state, nights, the cleared history, tickets).
 */
import type { Night, QueueItem, State, TicketRow } from "@sb-hub/contract";
import { ago, landedShort, plural, queueView, seenKey, type Waits } from "./board.ts";
import { nightWords } from "./history.ts";
import { liveItems } from "./night.ts";

/** One line of "what needs you": the view draws its main button from the kind. */
export type Need =
  | { readonly kind: "question"; readonly id: string; readonly q: string; readonly options: readonly string[]; readonly fallback: string | null }
  | { readonly kind: "landed" | "failed"; readonly item: QueueItem }
  | { readonly kind: "signed-out"; readonly account: string }
  | { readonly kind: "widget"; readonly project: string; readonly label: string; readonly value: string }
  | { readonly kind: "decide"; readonly tickets: readonly TicketRow[] };

export type Unlanded = NonNullable<State["unlanded"]>[number];

export interface Home {
  /** How the run is going, or how the last one ended, in one sentence. */
  readonly sentence: string;
  /** "live", "paused", "stopping" or "none": the tone of the sentence. */
  readonly run: "live" | "paused" | "stopping" | "none";
  readonly needs: readonly Need[];
  /** Done runs not yet looked at, newest first: on the list or cleared from it, close-offs and hub jobs left out. */
  readonly landed: readonly QueueItem[];
  /** Hub branches whose work finished (failed, stopped, done) but never reached the session branch. */
  readonly stuck: readonly Unlanded[];
  /** Nothing runs and nothing waits (design tickets aside): Home says so and offers Start a run. */
  readonly quiet: boolean;
}

/** An item still at work: anything not queued and not ended. */
const ENDED: ReadonlySet<string> = new Set(["done", "failed", "skipped"]);
const atWork = (i: QueueItem): boolean => i.state !== "queued" && !ENDED.has(i.state);
/** The reasons hub_git.UNLANDED_REASONS gives a branch whose ticket is still at work or still waits its turn. */
const NOT_FINISHED: ReadonlySet<string> = new Set(["running", "waiting"]);
const housekeeping = (i: QueueItem): boolean => i.kind === "job" && (i.close_off === true || i.hub === true);

function counts(items: readonly QueueItem[]): string {
  const running = items.filter(atWork).length;
  const next = items.filter((i) => i.state === "queued").length;
  const done = items.filter((i) => i.state === "done").length;
  const short = items.filter((i) => i.state === "failed").length;
  const parts = [running > 0 ? `${String(running)} running` : "", next > 0 ? `${String(next)} queued` : "", done > 0 ? `${String(done)} done` : "", short > 0 ? `${String(short)} fell short` : ""].filter(Boolean);
  return parts.length > 0 ? parts.join(", ") : "nothing in it yet";
}

/** The sentence and its tone, from the queue and the run records (null while nights load). */
export function runSentence(state: State, nights: readonly Night[] | null): { sentence: string; run: Home["run"] } {
  const id = state.queue.night;
  const list = nights ?? [];
  if (id === null || (id === undefined && queueView(state).running.length === 0 && queueView(state).next.length === 0)) {
    const last = list.find((n) => n.state === "ended") ?? null;
    // still loading: say only what the state itself says
    if (nights === null) return { sentence: "No run is live.", run: "none" };
    if (last === null) return { sentence: "No run is live, and none has ended yet.", run: "none" };
    return { sentence: `No run is live. The last one, ${last.name}, ended ${ago(state.now, last.ended)}: ${nightWords(last.counts)}.`, run: "none" };
  }
  const items = liveItems(state.queue, state);
  const rec = list.find((n) => n.id === id) ?? null;
  const name = rec?.name ?? "The run";
  if (rec?.state === "stopping") {
    const left = items.filter(atWork).length;
    return { sentence: `${name} is stopping: ${left > 0 ? `${plural(left, "ticket")} still at work` : "nothing still at work"}, nothing new starts.`, run: "stopping" };
  }
  if (state.queue.paused) {
    return { sentence: `${name} is paused, so nothing new starts: ${counts(items)}.`, run: "paused" };
  }
  return { sentence: `${name} is going: ${counts(items)}.`, run: "live" };
}

/** Done runs the owner has not looked at, newest first, once each. */
export function landedOf(state: State, seen: ReadonlySet<string>): QueueItem[] {
  const qv = queueView(state);
  const out: QueueItem[] = [];
  const had = new Set<string>();
  for (const i of [...qv.done, ...qv.doneCleared]) {
    const k = seenKey(i);
    if (seen.has(k) || had.has(k) || housekeeping(i)) continue;
    had.add(k);
    out.push(i);
  }
  return out.sort((x, y) => (y.ended ?? 0) - (x.ended ?? 0));
}

/** Everything Home shows. `w` is waitsFor's answer for the same state, so Home and Waits for you never disagree. */
export function homeOf(state: State, w: Waits, nights: readonly Night[] | null): Home {
  const { sentence, run } = runSentence(state, nights);
  const needs: Need[] = [
    ...w.questions.filter(([, q]) => q.answer === null).map(([id, q]): Need => ({ kind: "question", id, q: q.q, options: q.options, fallback: q.default })),
    ...w.failed.filter(landedShort).map((item): Need => ({ kind: "landed", item })),
    ...w.failed.filter((i) => !landedShort(i)).map((item): Need => ({ kind: "failed", item })),
    ...w.signedOut.map((account): Need => ({ kind: "signed-out", account })),
    ...w.badWidgets.map((b): Need => ({ kind: "widget", project: b.project, label: b.label, value: b.value })),
    ...(w.tickets.length > 0 ? [{ kind: "decide", tickets: w.tickets } as const] : []),
  ];
  const landed = landedOf(state, new Set(state.seen));
  const stuck = (state.unlanded ?? []).filter((u) => !NOT_FINISHED.has(u.reason));
  const anyAtWork = run === "live" || run === "stopping" || queueView(state).running.length > 0;
  // design tickets wait days, not minutes: as in the Waits tab's count, they do not make the page busy
  const waiting = needs.filter((n) => n.kind !== "decide").length;
  return { sentence, run, needs, landed, stuck, quiet: !anyAtWork && run !== "paused" && waiting === 0 };
}
