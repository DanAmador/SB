/**
 * What happened: every try of a ticket, newest first, and what its checks and landings waited for between them. A try
 * opens on its steps, read once from its log, in the rows the live feed draws; the one that runs now is the live feed.
 */
import { IconChevronRight } from "@tabler/icons-react";
import { useId, useState } from "react";
import type * as React from "react";
import type { QueueItem, Run } from "@sb-hub/contract";
import { Button } from "@/components/ui/button";
import { dayStart, hm } from "@/lib/board.ts";
import { problemsOf, rowsOf, usePastRun, useTryFeed } from "@/lib/feed.ts";
import { took } from "@/lib/nightGraph.ts";
import type { StatusTone } from "@/lib/status.ts";
import { firstOpen, happened, type TryRow, type WaitRow } from "@/lib/tries.ts";
import { cn } from "@/lib/utils";
import { who } from "@/lib/who.ts";
import { WhoLabels } from "./bits.tsx";
import { useBoard } from "./context.tsx";
import { LiveFeed, StepRow } from "./LiveFeed.tsx";

const TEXT: Readonly<Record<StatusTone, string>> = { ok: "text-ok", warn: "text-warn", bad: "text-destructive", brand: "text-brand", muted: "text-muted-foreground" };

/** "21:04", with its day when that is not today. */
const when = (at: number, now: number): string =>
  `${dayStart(at) === dayStart(now) ? "" : `${new Date(at * 1000).toLocaleDateString([], { day: "numeric", month: "short" })} `}${hm(at)}`;

/** `item` is the ticket's queue item when the page has it, `run` the ended run it is about; with no item, both are looked up. */
export function WhatHappened({ itemKey, item, run, paths }: { itemKey: string; item: QueueItem | null; run: Run | null; paths: readonly string[] }): React.JSX.Element | null {
  const { state } = useBoard();
  const past = usePastRun(itemKey, run, item === null && /#\d+$/.test(itemKey));
  const [toggled, setToggled] = useState<Readonly<Record<string, boolean>>>({});
  const [problems, setProblems] = useState(false);
  const it = item ?? past.data?.item ?? null;
  const of = run ?? past.data?.run ?? null;
  const waiting = item === null && past.isPending && past.fetchStatus !== "idle";
  const rows = waiting ? [] : happened(it, of, state.now);
  // the ticket is on the line again: the hub reads the steps of that newer run, not of this one
  const newer = run !== null && state.queue.items.some((x) => x.key === itemKey && x.started !== run.started);
  const opened = firstOpen(rows);
  const log = it?.links.log ?? of?.links.log ?? null;
  // a ticket that never ran has nothing to tell; a run's page always says how it stands
  if (rows.length === 0 && run === null) return null;
  return (
    <section aria-label="What happened" className="flex min-w-0 flex-col gap-1.5">
      <div className="flex min-h-7 items-center gap-2">
        <h3 className="flex-1 text-xs font-medium text-muted-foreground">What happened</h3>
        {rows.some((r) => r.k === "try" && !r.running) && (
          <Button size="xs" variant={problems ? "default" : "outline"} aria-pressed={problems} title="Leave the failed steps and the last thing the worker said" onClick={() => { setProblems(!problems); }}>
            Only problems
          </Button>
        )}
      </div>
      {rows.length === 0 ? (
        <p className="text-sm text-muted-foreground">{waiting ? "Reading its tries…" : "It ended before a worker started."}</p>
      ) : (
        <ol aria-label="Tries, newest first" className="flex flex-col divide-y rounded-lg border bg-card">
          {rows.map((r) =>
            r.k === "wait" ? (
              <Wait key={r.id} r={r} now={state.now} />
            ) : (
              <Try
                key={r.id} r={newer ? { ...r, old: true } : r} itemKey={itemKey} paths={paths} log={log} problems={problems}
                open={toggled[r.id] ?? r.id === opened} onOpen={(o) => { setToggled({ ...toggled, [r.id]: o }); }}
              />
            ),
          )}
        </ol>
      )}
    </section>
  );
}

function Wait({ r, now }: { r: WaitRow; now: number }): React.JSX.Element {
  return (
    <li data-testid="wait" title={r.note} className="flex flex-wrap items-baseline gap-x-2 px-3 py-1.5 text-xs text-muted-foreground">
      <span className="min-w-0 flex-1 basis-40 break-words">
        {`${r.words[0]?.toUpperCase() ?? ""}${r.words.slice(1)}`}
        {r.count > 1 && <span className="font-medium text-foreground">{` ${String(r.count)} times`}</span>}
      </span>
      <span className="shrink-0">{`${when(r.from, now)} · ${took(r.to - r.from)}`}</span>
    </li>
  );
}

interface TryProps { r: TryRow; itemKey: string; paths: readonly string[]; log: string | null; problems: boolean; open: boolean; onOpen: (open: boolean) => void }

function Try({ r, itemKey, paths, log, problems, open, onOpen }: TryProps): React.JSX.Element {
  const { state } = useBoard();
  const body = useId();
  const shown = open || r.running;
  const name = `Try ${String(r.n)}`;
  const meta = [r.account, r.at === null ? null : when(r.at, state.now), r.secs === null ? null : took(r.secs), r.cost === undefined ? null : `$${r.cost.toFixed(2)}`].filter((x) => x !== null).join(" · ");
  const line = (
    <>
      <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span className="text-sm font-medium">{name}</span>
        <WhoLabels who={who(state.installed, r.who)} />
        <span data-testid="try-meta" className="text-xs text-muted-foreground">{`${meta}${r.old ? `${meta === "" ? "" : " · "}before it was queued again` : ""}`}</span>
      </span>
      <span data-testid="try-end" className={cn("text-sm break-words", TEXT[r.tone], !shown && "line-clamp-2")}>{r.end}</span>
    </>
  );
  return (
    <li data-testid="try" data-try={r.n} className="min-w-0">
      {r.running ? (
        <div className="flex flex-col gap-0.5 px-3 pt-2">{line}</div>
      ) : (
        <button type="button" aria-expanded={open} aria-controls={open ? body : undefined} onClick={() => { onOpen(!open); }} className="flex w-full items-start gap-1.5 rounded-lg px-2 py-2 text-left hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none">
          <IconChevronRight aria-hidden className={cn("mt-0.5 size-4 shrink-0 text-muted-foreground transition-transform", open && "rotate-90")} />
          <span className="flex min-w-0 flex-1 flex-col gap-0.5">{line}</span>
        </button>
      )}
      {r.running && <div className="px-3 pt-1 pb-3"><LiveFeed itemKey={itemKey} paths={paths} running /></div>}
      {open && !r.running && <div id={body} className="px-3 pb-3"><Steps r={r} name={name} itemKey={itemKey} log={log} problems={problems} /></div>}
    </li>
  );
}

function Steps({ r, name, itemKey, log, problems }: { r: TryRow; name: string; itemKey: string; log: string | null; problems: boolean }): React.JSX.Element {
  const q = useTryFeed(itemKey, r.n, `${String(r.at)}+${String(r.secs)}`, !r.old);
  const link = log !== null && <a href={log} className="text-brand underline-offset-2 hover:underline">Open the log</a>;
  const say = (words: string): React.JSX.Element => <p className="text-sm text-muted-foreground">{words} {link}</p>;
  if (r.old) return say("The page reads the steps of the ticket's newest run only; this try's are in the log.");
  if (q.isPending) return <p className="text-sm text-muted-foreground" aria-live="polite">Reading its steps…</p>;
  if (q.isError) {
    return (
      <p className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
        The hub did not answer for its steps.
        <Button size="xs" variant="outline" onClick={() => { void q.refetch(); }}>Try again</Button>
      </p>
    );
  }
  const all = rowsOf(q.data?.events ?? []);
  if (all.length === 0) return say("No steps were saved for this try.");
  const rows = problems ? problemsOf(all) : all;
  const clean = problems && !rows.some((x) => x.k === "tool" || x.k === "end");
  return (
    <div className="flex flex-col gap-1.5">
      {clean && <p className="text-xs text-muted-foreground">No step failed. The last thing it said:</p>}
      <ol aria-label={`Steps of ${name.toLowerCase()}`} tabIndex={0} className="flex max-h-96 flex-col divide-y overflow-y-auto rounded-lg border bg-background text-sm">
        {q.data?.cut === true && <li className="px-3 py-1 text-xs text-muted-foreground">Earlier steps are only in the log. {link}</li>}
        {rows.map((x, n) => <StepRow key={n} r={x} over />)}
      </ol>
    </div>
  );
}
