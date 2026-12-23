/**
 * The run's status, one toolbar button: when the run should be done (or what runs), and a fold-out with every worker
 * running and every ticket in its checks, how many run at once and on which accounts, when each map should finish,
 * and each account's usage. It replaced three toolbar chips (accounts, usage, done) and the run head's settings button.
 */
import { IconActivity, IconChevronRight, IconClock } from "@tabler/icons-react";
import type * as React from "react";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { endsAt, hm, mapEtas, mapTitle, plural, tickErrorLine } from "@/lib/board.ts";
import { accountLines, liveRecord } from "@/lib/night.ts";
import { say } from "@/lib/notice.ts";
import { nowNext } from "@/lib/now.ts";
import { poolPace } from "@/lib/pace.ts";
import { cn } from "@/lib/utils";
import { useNights } from "@/lib/hub.ts";
import { useBoard } from "./context.tsx";
import { RunningNow } from "./NowRunning.tsx";
import { poolWords, UsageDetail } from "./Pace.tsx";
import { Limits } from "./RunControls.tsx";

export function Status(): React.JSX.Element {
  const { state, ix, writes, down, busy } = useBoard();
  const nights = useNights();
  const stopping = liveRecord(nights.data?.nights ?? [], state.queue.night)?.state === "stopping";
  const end = state.queue.night === null ? 0 : endsAt(state, ix, stopping);
  const n = nowNext(state.queue.items);
  const pace = poolPace(state);
  const low = accountLines(state).some((a) => a.inPool && ((a.five ?? 0) >= 85 || (a.week ?? 0) >= 85 || a.limitedUntil !== null));
  const warn = pace.tight || low;
  const counts = [`${String(n.running.length)} running`, n.queued.length > 0 ? `${String(n.queued.length)} queued` : ""].filter(Boolean).join(" · ");
  const failing = tickErrorLine(state.queue.tick_error);
  const label = end > 0 ? `Done ~${hm(end)}` : counts;
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button
          variant="outline"
          size="sm"
          data-testid="status-button"
          aria-label={`Status: ${label}${warn ? " · an account runs low" : ""}`}
          title="The run's status: what runs, at once and accounts, finish times, usage"
          className={cn(warn && "border-warn/60")}
        >
          {end > 0 ? <IconClock aria-hidden /> : <IconActivity aria-hidden />}
          <span className="hidden tabular-nums md:inline">{label}</span>
          {warn && <span className="size-2 rounded-full bg-warn" aria-hidden />}
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" data-testid="status" className="flex max-h-[min(80dvh,48rem)] w-[min(40rem,calc(100vw-1rem))] flex-col gap-4 overflow-y-auto p-3">
        <header className="flex flex-wrap items-baseline gap-x-2">
          <p className="text-sm font-semibold">{end > 0 ? `The run should be done about ${hm(end)}` : state.queue.night === null ? "No run is live" : "The run"}</p>
          <span className="text-xs text-muted-foreground">{counts}</span>
        </header>
        <section aria-label="Running" className="flex flex-col gap-1">
          <h3 className="text-xs font-medium text-muted-foreground uppercase">Running</h3>
          <RunningNow all />
        </section>
        <Limits />
        {failing !== null && (
          <Fold title="Queue loop" line={failing.title} testid="tick-error-fold" open>
            <p className="text-sm text-destructive">{failing.detail}</p>
          </Fold>
        )}
        {end > 0 && (
          <Fold title="When each map finishes" testid="eta-fold">
            <EtaList />
          </Fold>
        )}
        <Fold title="Usage" line={poolWords(pace)} testid="usage-fold">
          <UsageDetail />
        </Fold>
        <Button
          variant="ghost"
          size="xs"
          className="self-start"
          disabled={down || busy}
          onClick={() => {
            void writes.scan().then(say);
          }}
        >
          Scan for agents
        </Button>
      </PopoverContent>
    </Popover>
  );
}

function Fold({ title, line, testid, open, children }: { title: string; line?: string; testid: string; open?: boolean; children: React.ReactNode }): React.JSX.Element {
  return (
    <details data-testid={testid} open={open} className="group rounded-xl border bg-card">
      <summary className="flex cursor-pointer list-none items-start gap-2 px-3 py-2 text-sm [&::-webkit-details-marker]:hidden">
        <IconChevronRight className="mt-0.5 size-4 shrink-0 transition-transform group-open:rotate-90" aria-hidden />
        <span className="flex min-w-0 flex-col">
          <span className="font-medium">{title}</span>
          {line !== undefined && <span className="text-xs text-muted-foreground">{line}</span>}
        </span>
      </summary>
      <div className="border-t px-3 py-3">{children}</div>
    </details>
  );
}

/** Each map's finish and how it was worked out. */
function EtaList(): React.JSX.Element {
  const { state, ix, tickets } = useBoard();
  const nameOf = (map: string): string => {
    const t = tickets?.find((x) => x.map === map);
    return map === "" ? "Jobs" : t === undefined ? map : mapTitle(t);
  };
  const slots = Object.keys(state.queue.repos ?? {}).length;
  return (
    <div className="flex flex-col gap-2 text-sm">
      <ul data-testid="eta-maps" className="flex flex-col gap-1.5">
        {mapEtas(state, ix).map((e) => (
          <li key={e.map} data-testid="eta-map" className="flex flex-col">
            <span className="flex items-baseline justify-between gap-2">
              <span className="truncate font-medium">{nameOf(e.map)}</span>
              <span className="shrink-0 tabular-nums">~{hm(e.end)}</span>
            </span>
            <span className="text-xs text-muted-foreground">
              {e.queued > 0 ? `${plural(e.queued, "ticket")} queued` : "running now"} at {Math.round(e.minutes)} min each, {e.measured ? "as the finished ones took" : "no finished ticket to go by"}; {e.atOnce} at once
            </span>
          </li>
        ))}
      </ul>
      <p className="text-xs text-muted-foreground">
        Each ticket is reckoned at the middle time of its map's finished tickets, 90 minutes when there are none. {slots > 1 ? "Repos run side by side, so the run ends with the latest." : ""}
      </p>
    </div>
  );
}
