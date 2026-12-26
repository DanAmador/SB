import type { MapTicket, QueueItem } from "@sb-hub/contract";

/** The states of a try that still runs: its worker, then the hub checking and landing what it made (`hub_base.BUSY`).
 * The hub adds a try to `spend` only after those, from its start. */
const RUNS: readonly QueueItem["state"][] = ["running", "checking", "landing"];

/** The minutes worked on a ticket: its note's (`run_minutes`), plus its queue item's `spend` (not on the note yet),
 * plus the try that runs now (`now` in the hub's seconds); null when none is known, never 0. A bundle runs as one
 * item, so its running try counts on that item's ticket alone until it ends and the hub shares it out. A recheck
 * runs the checks alone and keeps the `started` of a try already in `spend` or on the note: no try runs then. */
export function workedMinutes(ticket: Pick<MapTicket, "run_minutes"> | null | undefined, item: QueueItem | null | undefined, now: number): number | null {
  const spend = item?.spend?.run_minutes ?? 0;
  // `check` stays on the item after a recheck, so it says nothing about a worker that is `running` again
  const rechecking = item?.kind === "ticket" && item.state !== "running" && item.check?.recheck === true;
  const running = item?.started != null && RUNS.includes(item.state) && !rechecking ? Math.max(0, now - item.started) / 60 : 0;
  const total = (ticket?.run_minutes ?? 0) + spend + running;
  return total > 0 ? total : null;
}
