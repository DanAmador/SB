/**
 * What the Run tab lets you set: the account and model of a waiting ticket (one, or every ticked one), a review now,
 * and the words for why a ticket waits. The accounts and how many run at once are Models.tsx's.
 */
import { IconCheck, IconChecklist, IconChevronDown, IconRobot, IconX } from "@tabler/icons-react";
import { useState, useSyncExternalStore } from "react";
import type * as React from "react";
import type { QueueItem } from "@sb-hub/contract";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { say } from "@/lib/notice.ts";
import { itemTitle, mapTitle, plural } from "@/lib/board.ts";
import { waitWords } from "@/lib/night.ts";
import { holdWords, type NightFrame } from "@/lib/nightGraph.ts";
import { Store } from "@/lib/store.ts";
import { cn } from "@/lib/utils";
import { AccountList } from "./AccountPicker.tsx";
import { useBoard } from "./context.tsx";

const MODELS = ["haiku", "sonnet", "opus"] as const;

// ---- the ticked waiting rows (the Run tab's own; the table keeps its own ticks) ----

const ticked = new Store<ReadonlySet<string>>(new Set());
const useTicks = (): ReadonlySet<string> => useSyncExternalStore(ticked.subscribe, ticked.get, ticked.get);
const tickRows = (keys: Iterable<string>, on: boolean): void => {
  const next = new Set(ticked.get());
  for (const k of keys) {
    if (on) next.add(k);
    else next.delete(k);
  }
  ticked.set(next);
};
const clearTicks = (): void => {
  ticked.set(new Set());
};

/** The box on a waiting row. */
export function TickBox({ itemKey, title }: { itemKey: string; title: string }): React.JSX.Element {
  const on = useTicks().has(itemKey);
  return (
    <input
      type="checkbox"
      checked={on}
      aria-label={`Pick ${title} for a change of account or model`}
      className="size-4 shrink-0 accent-[var(--brand)]"
      onChange={() => {
        tickRows([itemKey], !on);
      }}
    />
  );
}

// ---- why it waits ----

/** One line of plain words under a waiting row. */
export function WaitReason({ item }: { item: QueueItem }): React.JSX.Element | null {
  const { ix, tickets } = useBoard();
  if (item.waits === undefined) return null;
  const name = (k: string): string => {
    const t = ix.byKey.get(k);
    if (t) return t.title;
    const inMap = tickets?.find((x) => x.map === k);
    return inMap ? mapTitle(inMap) : k;
  };
  return (
    <p data-testid="wait-reason" className="truncate text-xs text-muted-foreground" title={waitWords(item.waits, name)}>
      {waitWords(item.waits, name)}
    </p>
  );
}

// ---- the account and model of a waiting ticket ----

/** Account and model: the menu on one waiting row. */
export function RowMenu({ item, title }: { item: QueueItem; title: string }): React.JSX.Element {
  const { queueWrite, down, busy } = useBoard();
  const [open, setOpen] = useState(false);
  const account = item.agent;
  const model = item.model ?? null;
  const words = `${account ?? "pool"}${model !== null ? ` · ${model}` : ""}`;
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button
          variant="ghost"
          size="xs"
          disabled={down || busy}
          aria-label={`${words}: the account and model for ${title}`}
          className={cn("h-6 max-w-44 gap-1 px-1.5 font-normal", account !== null || model !== null ? "text-brand" : "text-muted-foreground")}
        >
          <IconRobot aria-hidden />
          <span data-testid="row-agent" className="truncate">{words}</span>
          <IconChevronDown className="size-3!" aria-hidden />
        </Button>
      </PopoverTrigger>
      <PopoverContent className="w-[min(18rem,calc(100vw-1rem))] p-1.5">
        <AgentChoice
          account={account}
          model={model}
          onPick={(b) => {
            setOpen(false);
            void queueWrite("POST /api/queue/item_agent", { key: item.key, ...b }, `${title}: ${b.name !== undefined ? (b.name ?? "the run's accounts") : (b.model ?? "its own tier")}.`);
          }}
        />
      </PopoverContent>
    </Popover>
  );
}

interface Pick { name?: string | null; model?: "haiku" | "sonnet" | "opus" | null }

function AgentChoice({ account, model, onPick }: { account: string | null | undefined; model: string | null | undefined; onPick: (b: Pick) => void }): React.JSX.Element {
  return (
    <div className="flex flex-col gap-1">
      <p className="px-2 pt-1 text-xs text-muted-foreground">Account</p>
      <AccountList chosen={account ?? null} onPick={(name) => { onPick({ name }); }} />
      <p className="px-2 pt-1 text-xs text-muted-foreground">Model</p>
      <ul role="listbox" aria-label="Model" className="flex flex-col gap-0.5">
        {([null, ...MODELS] as const).map((m) => (
          <li key={m ?? ""} role="option" aria-selected={(model ?? null) === m}>
            <button type="button" className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm hover:bg-accent focus-visible:bg-accent" onClick={() => { onPick({ model: m }); }}>
              <IconCheck className={cn("size-4 shrink-0", (model ?? null) === m ? "text-brand" : "invisible")} aria-hidden />
              <span className="font-medium">{m ?? "the ticket's own"}</span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** The bar over the ticked waiting rows: one account and model for all of them. */
export function TickBar({ items }: { items: readonly QueueItem[] }): React.JSX.Element | null {
  const { ix, queueWrite, down, busy } = useBoard();
  const keys = useTicks();
  const [open, setOpen] = useState(false);
  const mine = items.filter((i) => i.state === "queued" && keys.has(i.key));
  if (mine.length === 0) return null;
  const set = async (b: Pick): Promise<void> => {
    let done = 0;
    for (const i of mine) {
      const out = await queueWrite("POST /api/queue/item_agent", { key: i.key, ...b }, `${itemTitle(i, ix.byKey.get(i.key))}: done.`);
      if (!out.ok) break;
      done += 1;
    }
    if (done === mine.length) clearTicks();
  };
  return (
    <div role="region" aria-label="Ticked waiting tickets" data-testid="tick-bar" className="sticky bottom-2 z-20 flex flex-wrap items-center gap-1.5 rounded-xl border bg-card p-3 shadow-lg">
      <span className="mr-1 text-sm font-medium tabular-nums">{`${plural(mine.length, "ticket")} ticked`}</span>
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger asChild>
          <Button size="xs" variant="outline" disabled={down || busy}>
            <IconRobot aria-hidden />
            Set account and model
          </Button>
        </PopoverTrigger>
        <PopoverContent className="w-[min(18rem,calc(100vw-1rem))] p-1.5">
          <AgentChoice
            account={undefined}
            model={undefined}
            onPick={(b) => {
              setOpen(false);
              void set(b);
            }}
          />
        </PopoverContent>
      </Popover>
      <Button size="xs" variant="ghost" className="ml-auto" onClick={clearTicks}>
        <IconX aria-hidden />
        Clear
      </Button>
    </div>
  );
}

// ---- Review finished now ----

/** The finished tickets no review has taken yet, with a button that starts every map's review at once. */
export function ReviewNow(): React.JSX.Element {
  const { state, tickets, writes, down, busy } = useBoard();
  const [pending, setPending] = useState(false);
  const [said, setSaid] = useState("");
  const waiting = state.queue.items.filter((i) => i.kind === "ticket" && i.state === "landed").length;
  const off = down || busy || pending || waiting === 0;
  // busy is on for the read-only phone page and chat card
  const nameOf = (map: string): string => {
    const t = tickets?.find((x) => x.map === map);
    return t === undefined ? map : mapTitle(t);
  };
  const press = async (): Promise<void> => {
    setPending(true);
    const out = await writes.reviewNow();
    setPending(false);
    say(out);
    setSaid(!out.ok ? "" : out.started.length === 0 ? "No review started: each map with finished tickets already has one running." : `Review started on ${out.started.map(nameOf).join(", ")}.`);
  };
  if (waiting === 0) {
    return (
      <div data-testid="review-now" className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
        <Button variant="outline" size="sm" disabled onClick={() => { void press(); }}>
          <IconChecklist aria-hidden />
          Review finished now
        </Button>
        <span className="text-muted-foreground">No finished ticket waits for a review.</span>
        {said !== "" && <span>{said}</span>}
      </div>
    );
  }
  // tickets wait: a banner at the top of Run, on every tab, with the count large
  return (
    <div data-testid="review-now" className="flex flex-wrap items-center gap-x-4 gap-y-3 rounded-xl border border-brand/40 bg-brand/10 px-4 py-3">
      <span data-testid="review-waiting" className="text-4xl leading-none font-semibold tabular-nums">{waiting}</span>
      <span className="flex min-w-40 flex-1 flex-col text-sm">
        <span className="font-medium">{waiting === 1 ? "finished ticket waits for its review" : "finished tickets wait for their review"}</span>
        <span className="text-muted-foreground">A map's finished tickets are reviewed when its run ends, or sooner: at 4 tickets, or after an hour.</span>
        {said !== "" && <span>{said}</span>}
      </span>
      <Button variant="brand" size="lg" disabled={off} onClick={() => { void press(); }} className="w-full text-base sm:w-auto">
        <IconChecklist aria-hidden />
        {`Review ${String(waiting)} finished now`}
      </Button>
    </div>
  );
}

// ---- Review this map now (ticket 297) ----

/** One map's finished tickets that wait for its review: what holds it, with a button that starts that review alone.
 * Nothing when the map has none. */
export function MapReview({ map }: { map: string }): React.JSX.Element | null {
  const { state, writes, down, busy } = useBoard();
  const [pending, setPending] = useState(false);
  const [said, setSaid] = useState("");
  // one the owner has to accept a changed Done when for is never taken by a review
  const waiting = state.queue.items.filter((i) => i.kind === "ticket" && i.state === "landed" && i.done_when_changed === undefined && i.key.startsWith(`${map}#`));
  if (waiting.length === 0) return null;
  const held = waiting.map(holdWords).find((w) => w !== null);
  const press = async (): Promise<void> => {
    setPending(true);
    const out = await writes.reviewNow(map);
    setPending(false);
    say(out);
    setSaid(!out.ok ? "" : out.started.length === 0 ? "No review started: one already runs for this map, or none can start yet." : "Review started.");
  };
  return (
    <div data-testid="map-review" data-map={map} className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
      <span className="min-w-0 flex-1">
        {`${plural(waiting.length, "finished ticket")} ${waiting.length === 1 ? "waits" : "wait"} for review`}
        {held !== undefined && <span className="text-muted-foreground">{`, held by: ${held}`}</span>}
        {said !== "" && <span className="text-muted-foreground">{`. ${said}`}</span>}
      </span>
      {/* busy is on for the read-only phone page and chat card */}
      <Button variant="outline" size="sm" disabled={down || busy || pending} onClick={() => { void press(); }}>
        <IconChecklist aria-hidden />
        Review this map now
      </Button>
    </div>
  );
}

/** The graph's map frames that have finished tickets waiting: one framed row a map, in its colour. */
export function MapReviews({ frames }: { frames: readonly NightFrame[] }): React.JSX.Element | null {
  const { state } = useBoard();
  const waits = new Set(state.queue.items.filter((i) => i.kind === "ticket" && i.state === "landed" && i.done_when_changed === undefined).map((i) => i.key.replace(/#\d+$/, "")));
  const its = frames.filter((f) => f.map !== "" && !f.hidden && waits.has(f.map));
  if (its.length === 0) return null;
  return (
    <div className="flex flex-col gap-1.5">
      {its.map((f) => (
        <section key={f.id} aria-label={`${f.title} review`} data-testid="map-frame" className="flex flex-col gap-1 rounded-lg border bg-card px-3 py-2" style={{ borderLeftColor: f.hue, borderLeftWidth: 6 }}>
          <h3 className="text-xs font-semibold">{f.title}</h3>
          <MapReview map={f.map} />
        </section>
      ))}
    </div>
  );
}
