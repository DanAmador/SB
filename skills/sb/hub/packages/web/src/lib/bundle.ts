/**
 * A bundle (ticket 117) is one queue item: one worker builds its 2 to 4 tickets in order, keyed by its first ticket.
 * The page draws it as one row (ticket 118); these are the words for its title and each of its tickets' states.
 */
import type { QueueItem } from "@sb-hub/contract";

/** A bundle ticket's state, as its row says it. */
export type BundleState = "waiting" | "working" | "landed" | "back in queue" | "dropped";

export interface BundleTicket {
  readonly key: string;
  readonly state: BundleState;
  /** The hub's own words on how it ended, when it has some (why it went back to the queue, or left). */
  readonly note: string;
}

export interface Bundle {
  readonly name: string;
  readonly tickets: readonly BundleTicket[];
}

interface Done {
  key?: unknown;
  res?: { state?: unknown } | null;
  note?: unknown;
  gone?: unknown;
}

/**
 * The bundle a queue item stands for, or null for a single item. The hub writes `bundle.done` once its worker ended:
 * a ticket judged there landed, went back to the queue (a note, or a result that did not land) or left (`gone`).
 * One not judged yet is `working` while the item runs (its worker holds every ticket it has not judged), else waiting.
 */
export function bundleOf(i: QueueItem): Bundle | null {
  if (i.kind !== "ticket" || i.bundle === undefined) return null;
  const done = new Map<string, Done>();
  for (const d of (i.bundle.done ?? []) as Done[]) if (typeof d.key === "string") done.set(d.key, d);
  const busy = i.state === "running";
  return {
    name: i.bundle.name,
    tickets: i.bundle.keys.map((key): BundleTicket => {
      const d = done.get(key);
      if (d === undefined) return { key, state: busy ? "working" : "waiting", note: "" };
      if (typeof d.gone === "string") return { key, state: "dropped", note: d.gone };
      if (d.res?.state === "landed") return { key, state: "landed", note: "" };
      return { key, state: "back in queue", note: typeof d.note === "string" ? d.note : "" };
    }),
  };
}

/** A bundle row's title: "trio · 3 tickets". */
export const bundleTitle = (b: Pick<Bundle, "name" | "tickets">): string => `${b.name} · ${String(b.tickets.length)} tickets`;
