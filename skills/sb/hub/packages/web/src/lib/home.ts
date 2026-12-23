/**
 * Home: the first thing the page shows. One sentence on how the run is going (or how the last one ended), the one list
 * of what waits for the owner, and finished work stuck on a branch. Pure: no React, no DOM; it reads
 * only what the page already fetches (state, nights, the cleared history, tickets).
 */
import type { Night, QueueItem, State, TicketRow } from "@sb-hub/contract";
import { ago, EVERYTHING, foldBehind, isScoped, landedShort, plural, queueView, scopeItems, seenKey, tkey, type FailedRow, type Scope, type Waits } from "./board.ts";
import { nightWords } from "./history.ts";
import { liveItems } from "./night.ts";
import { itemStatus, statusLine, tallyStatus } from "./status.ts";

export type Unlanded = NonNullable<State["unlanded"]>[number];

export interface Home {
  /** How the run is going, or how the last one ended, in one sentence. */
  readonly sentence: string;
  /** "live", "paused", "stopping" or "none": the tone of the sentence. */
  readonly run: "live" | "paused" | "stopping" | "none";
  /** Finished but not landed: the commit is kept and not on main, so Land again is all it takes. */
  readonly unlanded: readonly FailedRow[];
  /** The other failed or stopped runs: they fell short, or someone stopped them. */
  readonly short: readonly FailedRow[];
  readonly questions: Waits["questions"];
  /** Tickets only the owner can decide; one whose run is listed above is not repeated here. */
  readonly decisions: readonly TicketRow[];
  /** In the code: first the ones that need a look, then done runs not yet looked at, close-offs and hub jobs left out. */
  readonly landed: readonly FailedRow[];
  /** How many of `landed` need a look. */
  readonly look: number;
  /** Every run listed, once each: what Mark all seen marks. */
  readonly runs: readonly QueueItem[];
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

/** The run's counts, the same line as the Run head. */
const counts = (items: readonly QueueItem[]): string => statusLine(tallyStatus(items)) || "nothing in it yet";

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

/** Everything Home shows. `w` is what waits (scopeWaits' answer when a project is picked), `scope` that pick. */
export function homeOf(state: State, w: Waits, nights: readonly Night[] | null, scope: Scope = EVERYTHING): Home {
  const { sentence, run } = runSentence(state, nights);
  const rows = foldBehind(w.failed);
  const look = rows.filter((r) => landedShort(r.item));
  const failed = rows.filter((r) => !landedShort(r.item));
  const kept = (r: FailedRow): boolean => itemStatus(r.item).action === "land again";
  const done = scopeItems(scope, landedOf(state, new Set(state.seen)));
  const listed = new Set(w.failed.map((i) => i.key));
  const stuck = (state.unlanded ?? []).filter((u) => !NOT_FINISHED.has(u.reason));
  const anyAtWork = run === "live" || run === "stopping" || queueView(state).running.length > 0;
  return {
    sentence,
    run,
    unlanded: failed.filter(kept),
    short: failed.filter((r) => !kept(r)),
    questions: w.questions,
    decisions: w.tickets.filter((t) => !listed.has(tkey(t))),
    landed: [...look, ...done.map((item) => ({ item, behind: [] }))],
    look: look.length,
    runs: [...w.failed, ...done],
    stuck,
    // design tickets wait days, not minutes: as in the tab's count, they do not make the page busy. With a project
    // picked the page sees only a part, so it never says that nothing waits at all.
    quiet: !anyAtWork && run !== "paused" && w.count === 0 && !isScoped(scope),
  };
}
