/**
 * Run, in four tabs under the run's head. Flow is the main one: the run's graph (or the picked map's) with the agents
 * and the open ticket beside it. Running: every worker, then what is in its checks or waits for a review, then the
 * joined chats. Maps: a block per map, a checklist of its tickets in run order. Queue: the line in the order it starts,
 * and the search that finds a ticket or a map to add. What needs you and the review button drop down from the tabs' row.
 */
import { IconAlertTriangle, IconBell, IconChecklist, IconListNumbers, IconMap, IconTopologyStar3, IconArrowBackUp, IconBan, IconChevronDown, IconChevronRight, IconChevronUp, IconCircleCheck, IconCircleDashed, IconClock, IconGitCommit, IconGripVertical, IconHourglass, IconLoader2, IconMail, IconMessages, IconPlus, IconRobot, IconX, IconZzz } from "@tabler/icons-react";
import { useState } from "react";
import type * as React from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ago, sessionOf, brokenBuilds, hubLines, type HubFields, dur, endsAt, firstLine, hm, itemTitle, mapTitle, plainReason, plural, projOf, tryOf, showOf, ticketInScope, type Waits } from "@/lib/board.ts";
import { HEALTH_TONE, HEALTH_WORDS, itemStatus, STATUS_TONE, type StatusTone } from "@/lib/status.ts";
import { healthOf, liveRecord, liveState, MARK_WORDS, nightBlocks, nightLine, pairNight, type MapPair, type Mark, type NightBlock, type NightRow, type Pairing } from "@/lib/night.ts";
import { helperCards, sessionCards, type SessionCard } from "@/lib/sessions.ts";
import { RUN_TABS, setLink, useLink } from "@/lib/link.ts";
import { nowNext } from "@/lib/now.ts";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { cn } from "@/lib/utils";
import { BranchTag, Empty, FileLinks, Fold, SectionTitle, ToneIcon } from "./bits.tsx";
import { endedIcon, NextStep } from "./EndedRuns.tsx";
import { RowTitle } from "./BundleTitle.tsx";
import { bundleOf } from "@/lib/bundle.ts";
import { ReviewNow, RowMenu, TickBar, TickBox, WaitReason } from "./RunControls.tsx";
import { NeedsYou } from "./NeedsYou.tsx";
import { FlowDesk } from "./FlowDesk.tsx";
import { InChecks } from "./InChecks.tsx";
import { QueuedList } from "./NowPanel.tsx";
import { JoinedChats, RunningNow, runningOf } from "./NowRunning.tsx";
import { RunHead } from "./RunHead.tsx";
import { useNights } from "@/lib/hub.ts";
import { holdWords } from "@/lib/nightGraph.ts";
import { TicketTable } from "./TicketTable.tsx";
import { useBoard } from "./context.tsx";



/** The map a block drags: its name. */
const DRAG_MAP = "application/x-sb-map";

const TIMER_WORDS: Record<string, string> = { recheck: "checks run again", review: "review", close_off: "morning close-off", stop: "the run stops" };

/** What the timers table has due next (ticket 137): one line, the first few rows with their clock time. */
function DueNext(): React.JSX.Element | null {
  const { state } = useBoard();
  const rows = (state.timers ?? []).filter((t) => t.status === "pending").slice(0, 4);
  if (rows.length === 0) return null;
  return (
    <p data-testid="due-next" className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-xl bg-muted px-3 py-2 text-sm text-muted-foreground">
      <IconClock className="size-4 shrink-0" aria-hidden />
      <span className="font-medium">Due next</span>
      {rows.map((t) => (
        <span key={t.id}>
          {hm(t.due)} {TIMER_WORDS[t.kind] ?? t.kind}
          {t.kind === "recheck" || t.kind === "review" ? ` (${t.target})` : ""}
        </span>
      ))}
    </p>
  );
}

export function RunView({ w }: { w: Waits }): React.JSX.Element {
  const { state, ix, scope, agents } = useBoard();
  const nights = useNights();
  const link = useLink();
  // the live run only: nothing from an ended one
  const night = nightBlocks(liveState(state), ix, scope, true);
  const pairing = pairNight(state, night, sessionCards(state, ix, agents), helperCards(state, ix, agents));
  const stop = endsAt(state, ix, liveRecord(nights.data?.nights ?? [], state.queue.night)?.state === "stopping");
  const live = state.queue.night !== null;
  const table = !(scope.map !== "" && link.mv === "table");
  const busy = runningOf(state, ix, scope);
  const landed = state.queue.items.filter((i) => i.kind === "ticket" && i.state === "landed").length;
  const narrow = "mx-auto flex w-full max-w-4xl flex-col gap-6";
  return (
    <div className="flex flex-col gap-4">
      <h2 className="sr-only">Run</h2>
      {brokenBuilds(state.queue.builds, (k) => ix.byKey.get(k)?.title ?? k).map((line) => (
        <p key={line} role="alert" data-testid="build-broken" className="flex items-center gap-2 rounded-xl bg-destructive-soft px-3 py-2 text-sm text-destructive">
          <IconAlertTriangle className="size-4 shrink-0" aria-hidden />
          {line}
        </p>
      ))}
      {hubLines(state.queue as HubFields).map((l) => (
        <p key={l.text} role="status" data-testid="hub-update" className={cn("flex items-center gap-2", l.bad ? "rounded-xl bg-destructive-soft px-3 py-2 text-sm text-destructive" : "text-xs text-muted-foreground")}>
          {l.bad ? <IconAlertTriangle className="size-4 shrink-0" aria-hidden /> : <IconHourglass className="size-4 shrink-0" aria-hidden />}
          {l.text}
        </p>
      ))}
      <RunHead />
      <Tabs
        value={link.rt}
        onValueChange={(v) => {
          const rt = RUN_TABS.find((x) => x === v);
          if (rt) setLink({ rt });
        }}
        className="flex flex-col gap-4"
      >
        <div className="flex flex-wrap items-center gap-2">
          <TabsList aria-label="Run" className="w-full max-w-full justify-start overflow-x-auto sm:w-auto">
            <TabsTrigger value="flow" className="px-2 sm:px-3">
              <IconTopologyStar3 aria-hidden className="hidden size-4 sm:block" />
              Flow
            </TabsTrigger>
            <TabsTrigger value="running" className="px-2 sm:px-3">
              <IconRobot aria-hidden className="hidden size-4 sm:block" />
              Running
              <Count n={busy.rows.length} />
            </TabsTrigger>
            <TabsTrigger value="maps" className="px-2 sm:px-3">
              <IconMap aria-hidden className="hidden size-4 sm:block" />
              Maps
              <Count n={night.blocks.length} />
            </TabsTrigger>
            <TabsTrigger value="queue" className="px-2 sm:px-3">
              <IconListNumbers aria-hidden className="hidden size-4 sm:block" />
              Queue
              <Count n={nowNext(state.queue.items).queued.length} />
            </TabsTrigger>
          </TabsList>
          <div className="flex flex-wrap items-center gap-2 sm:ml-auto">
            {w.count > 0 && (
              <Drop words={`${String(w.count)} ${w.count === 1 ? "needs" : "need"} you`} icon={IconBell} label="Needs you">
                <NeedsYou w={w} />
              </Drop>
            )}
            {live && landed > 0 && (
              <Drop words={`${String(landed)} to review`} icon={IconChecklist} label="Waiting for a review">
                <ReviewNow />
              </Drop>
            )}
          </div>
        </div>
        <TabsContent value="flow" className="outline-none">
          <FlowDesk />
        </TabsContent>
        <TabsContent value="running" className={cn(narrow, "outline-none")}>
          <section aria-labelledby="running-title" data-testid="run-running" className="flex flex-col gap-1">
            <SectionTitle>
              <span id="running-title">Running now</span>
            </SectionTitle>
            <div className="rounded-xl border bg-card px-4 py-1.5">
              <RunningNow workers />
            </div>
          </section>
          <InChecks />
          <JoinedChats />
        </TabsContent>
        <TabsContent value="maps" className={cn(narrow, "outline-none")}>
          {live ? (
            <>
              <p data-testid="night-line" className="flex flex-wrap items-center gap-x-2 text-sm empty:hidden">
                {/* the head counts the whole run: only a picked project or map has counts of its own */}
                {scope.project !== "" && <span className="font-medium">{nightLine(night)}</span>}
                {stop > state.now && (
                  <span className="inline-flex items-center gap-1 text-muted-foreground">
                    <IconClock className="size-3.5" aria-hidden />
                    the queue ends about {hm(stop)}
                  </span>
                )}
                {state.queue.paused && <Badge tone="warn">paused</Badge>}
              </p>
              <MapBlocks night={night} pairing={pairing} />
              <TickBar items={state.queue.items} />
            </>
          ) : (
            <Empty>No run is live: queue a map or a ticket and a run starts by itself.</Empty>
          )}
        </TabsContent>
        <TabsContent value="queue" className="flex flex-col gap-6 outline-none xl:flex-row xl:items-start xl:gap-4">
          <div className="flex min-w-0 flex-col gap-4 xl:order-2 xl:w-72 xl:shrink-0">
            <DueNext />
            <div data-testid="queue-line" className="max-h-96 overflow-y-auto rounded-xl border bg-card px-4 py-3 xl:max-h-[calc(100dvh-15.5rem)]">
              <QueuedList />
            </div>
          </div>
          <div className="flex min-w-0 flex-1 flex-col gap-6">
            {table ? <TicketTable /> : <Empty>This map&rsquo;s tickets are in the table on the Flow tab.</Empty>}
            <QueueAMap />
          </div>
        </TabsContent>
      </Tabs>
    </div>
  );
}

const Count = ({ n }: { n: number }): React.JSX.Element | null => (n > 0 ? <span className="text-xs text-muted-foreground tabular-nums">{n}</span> : null);

/** A button on the tabs' row that drops a short list down, on every tab: the graph keeps the page. */
function Drop({ words, icon: Ic, label, children }: { words: string; icon: typeof IconBell; label: string; children: React.ReactNode }): React.JSX.Element {
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button variant="outline" size="sm">
          <Ic aria-hidden />
          {words}
          <IconChevronDown aria-hidden />
        </Button>
      </PopoverTrigger>
      <PopoverContent aria-label={label} className="max-h-[70dvh] w-[min(40rem,calc(100vw-2rem))] overflow-y-auto">
        {children}
      </PopoverContent>
    </Popover>
  );
}

/** A map with nothing running, checking or still to come: only finished or stopped tickets. */
const idle = (b: NightBlock): boolean => b.counts.running + b.counts.next + b.counts.checking + b.counts.recheck + b.counts.unclean + b.counts.handed === 0;

/**
 * The night map by map, a fold per project when there are several (open while it has work left). Inside, the maps
 * with work come first; the finished ones fold away under one line.
 */
function MapBlocks({ night, pairing }: { night: ReturnType<typeof nightBlocks>; pairing: Pairing }): React.JSX.Element {
  if (night.blocks.length === 0) {
    return (
      <section aria-label="The night, map by map" data-testid="blocks" className="flex flex-col gap-3">
        <Empty>Nothing is running, queued or ended today.</Empty>
      </section>
    );
  }
  const projects = new Map<string, NightBlock[]>();
  for (const b of night.blocks) {
    const p = b.project || "Jobs";
    projects.set(p, [...(projects.get(p) ?? []), b]);
  }
  const blocks = (bs: readonly NightBlock[]): React.JSX.Element => {
    const busy = bs.filter((b) => !idle(b));
    const done = bs.filter(idle);
    return (
      <div className="flex flex-col gap-3">
        {busy.map((b) => (
          <Block key={b.map || "jobs"} b={b} queued={night.queuedMaps} pair={pairing.maps.get(b.map)} />
        ))}
        {done.length > 0 && (
          <Fold
            defaultOpen={busy.length === 0 && projects.size === 1}
            summary={<span className="text-muted-foreground">{`Finished, nothing left to run (${String(done.length)})`}</span>}
          >
            <div className="mt-2 flex flex-col gap-3">
              {done.map((b) => (
                <Block key={b.map || "jobs"} b={b} queued={night.queuedMaps} pair={pairing.maps.get(b.map)} />
              ))}
            </div>
          </Fold>
        )}
      </div>
    );
  };
  return (
    <section aria-label="The night, map by map" data-testid="blocks" className="flex flex-col gap-3">
      {projects.size === 1
        ? blocks(night.blocks)
        : [...projects].map(([p, bs]) => {
            const left = bs.filter((b) => !idle(b)).length;
            const running = bs.reduce((n, b) => n + b.counts.running, 0);
            const next = bs.reduce((n, b) => n + b.counts.next, 0);
            return (
              <Fold
                key={p}
                defaultOpen={left > 0}
                summary={
                  <span className="flex min-w-0 items-baseline gap-2">
                    <span className="font-semibold">{p}</span>
                    <span className="truncate text-xs text-muted-foreground">
                      {[plural(bs.length, "map"), running > 0 ? `${String(running)} running` : "", next > 0 ? `${String(next)} next` : "", left === 0 ? "all finished" : ""].filter(Boolean).join(" · ")}
                    </span>
                  </span>
                }
              >
                <div className="mt-2 pl-5">{blocks(bs)}</div>
              </Fold>
            );
          })}
    </section>
  );
}

// ---- one map ----

/** A row's icon; its colour is the one status function's. */
const MARKS: Readonly<Record<Mark, [typeof IconCircleCheck, StatusTone]>> = {
  done: [IconCircleCheck, STATUS_TONE.done],
  landed: [IconGitCommit, STATUS_TONE.landed],
  running: [IconLoader2, STATUS_TONE.running],
  asks: [IconMessages, STATUS_TONE.asks],
  checking: [IconHourglass, STATUS_TONE.checking],
  next: [IconCircleDashed, STATUS_TONE.next],
  short: [IconX, STATUS_TONE.short],
  stopped: [IconBan, STATUS_TONE.stopped],
  recheck: [IconBan, STATUS_TONE.waiting],
  unclean: [IconHourglass, STATUS_TONE.waiting],
  handed: [IconGitCommit, STATUS_TONE.waiting],
};

function Block({ b, queued, pair }: { b: NightBlock; queued: readonly string[]; pair: MapPair | undefined }): React.JSX.Element {
  const { state, queueWrite, down, busy } = useBoard();
  const [open, setOpen] = useState(b.open);
  const [over, setOver] = useState(false);
  const can = !down && !busy;
  const isJobs = b.map === "";
  const reorder = (to: number): void => {
    if (to < 0 || to >= queued.length || to === b.at) return;
    void queueWrite("POST /api/queue/move_map", { map: b.map, to, version: state.queue.version }, "Moved the map.");
  };
  const unqueueMap = (): void => {
    const keep = state.queue.items.filter((i) => i.state === "queued" && i.kind === "ticket" && !b.rows.some((r) => r.item.key === i.key)).map((i) => i.key);
    void queueWrite("POST /api/queue/set", { keys: keep, version: state.queue.version }, `Unqueued ${b.title}.`);
  };
  const hasNext = b.counts.next > 0;
  const id = `block-${b.map || "jobs"}`.replace(/[^a-z0-9-]/gi, "-");
  return (
    <section
      aria-label={b.title}
      data-testid="map-block"
      data-map={b.map}
      onDragOver={(ev) => {
        if (b.at < 0 || !ev.dataTransfer.types.includes(DRAG_MAP)) return;
        ev.preventDefault();
        setOver(true);
      }}
      onDragLeave={() => {
        setOver(false);
      }}
      onDrop={(ev) => {
        setOver(false);
        const from = ev.dataTransfer.getData(DRAG_MAP);
        if (b.at < 0 || from === "" || from === b.map) return;
        ev.preventDefault();
        void queueWrite("POST /api/queue/move_map", { map: from, to: b.at, version: state.queue.version }, "Moved the map.");
      }}
      className={cn("min-w-0 rounded-xl border bg-card", over && "outline-2 outline-dashed outline-brand/60")}
    >
      <header className="flex flex-wrap items-center gap-x-2 gap-y-1 px-2 py-2">
        {!isJobs && b.at >= 0 ? (
          <span
            draggable={can}
            title="Drag to reorder"
            aria-hidden
            className={cn("flex shrink-0 text-muted-foreground", can && "cursor-grab")}
            onDragStart={(ev) => {
              ev.dataTransfer.setData(DRAG_MAP, b.map);
              ev.dataTransfer.effectAllowed = "move";
            }}
          >
            <IconGripVertical className="size-4" />
          </span>
        ) : (
          <span className="w-4 shrink-0" aria-hidden />
        )}
        <button type="button" className="flex min-w-0 flex-[1_1_12rem] items-center gap-1.5 rounded-md py-1 text-left focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none" aria-expanded={open} aria-controls={id} onClick={() => { setOpen(!open); }}>
          {open ? <IconChevronDown className="size-4 shrink-0" aria-hidden /> : <IconChevronRight className="size-4 shrink-0" aria-hidden />}
          <span className="min-w-0">
            <span className="block truncate font-medium">{b.title}</span>
            <span className="block truncate text-xs text-muted-foreground">
              {b.project !== "" && `${b.project} · `}
              <span data-testid="counts">{b.line}</span>
            </span>
          </span>
        </button>
        <div className="ml-auto flex shrink-0 items-center">
          {!isJobs && b.at >= 0 && (
            <>
              <Button variant="ghost" size="icon-sm" disabled={!can || b.at <= 0} aria-label={`Move ${b.title} up`} onClick={() => { reorder(b.at - 1); }}>
                <IconChevronUp aria-hidden />
              </Button>
              <Button variant="ghost" size="icon-sm" disabled={!can || b.at >= queued.length - 1} aria-label={`Move ${b.title} down`} onClick={() => { reorder(b.at + 1); }}>
                <IconChevronDown aria-hidden />
              </Button>
            </>
          )}
          {!isJobs && hasNext && (
            <Button variant="ghost" size="xs" disabled={!can} aria-label={`Unqueue this map: ${b.title}`} onClick={unqueueMap}>
              <IconArrowBackUp aria-hidden />
              Unqueue this map
            </Button>
          )}
        </div>
        {!isJobs && pair !== undefined && (
          <p data-testid="in-charge" className="basis-full pl-6 text-xs text-muted-foreground">
            {pair.charge === null ? (
              <span className="inline-flex items-center gap-1">
                <IconRobot className="size-3.5" aria-hidden />
                {pair.head}
              </span>
            ) : (
              <SessionButton c={pair.charge} label="Session in charge: ">
                <IconMessages className="size-3.5 shrink-0" aria-hidden />
                <span className="truncate">{pair.head}</span>
                {pair.charge.silent && <IconZzz className="size-3.5 shrink-0 text-warn" aria-hidden />}
              </SessionButton>
            )}
          </p>
        )}
        {!isJobs && pair?.charge && <BranchTag branch={state.branches?.[pair.charge.id]} className="basis-full pl-6" />}
      </header>
      {open && (
        <>
          <ul id={id} className="flex flex-col divide-y border-t">
            {b.rows.map((r) => (
              <Row key={`${r.item.key}@${String(r.item.ended ?? r.item.started ?? "")}${r.mark}`} r={r} worker={pair?.workers.get(r.item.key)} />
            ))}
          </ul>
          {pair !== undefined && pair.helpers.length > 0 && <Helpers list={pair.helpers} />}
        </>
      )}
    </section>
  );
}

function Row({ r, worker }: { r: NightRow; worker: SessionCard | undefined }): React.JSX.Element {
  const { state, ix, openMessage, queueWrite, unqueue, down, busy } = useBoard();
  const i = r.item;
  const t = ix.byKey.get(i.key);
  const title = itemTitle(i, t);
  // its worker finished and the hub has not moved it on yet: no running ring
  const over = r.mark === "running" && worker !== undefined && healthOf(worker) === "ended";
  // a finished run reads by its outcome: its own icon, colour and words
  const own = i.outcome === undefined ? null : itemStatus(i);
  const [Ic, tone] = over ? [IconHourglass, HEALTH_TONE.finished] as const : own !== null ? [endedIcon(i.outcome, own.kind), own.tone] as const : MARKS[r.mark];
  const can = !down && !busy;
  const account = i.runner ?? i.agent ?? state.queue.agent ?? "";
  return (
    <li data-key={i.key} data-mark={r.mark} {...(worker ? { "data-worker": healthOf(worker) } : {})} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2 text-sm">
      {r.mark === "next" && <TickBox itemKey={i.key} title={title} />}
      <ToneIcon icon={Ic} tone={tone} label={over ? HEALTH_WORDS.finished : (own?.words ?? MARK_WORDS[r.mark])} spin={r.mark === "running" && !over} />
      <div className={cn("min-w-0 flex-1", bundleOf(i) === null ? "basis-48" : "basis-[calc(100%-4rem)] sm:basis-64")}>
        <RowTitle item={i} title={title} className="line-clamp-2" />
        <BranchTag branch={state.branches?.[i.key]} />
        {(r.mark === "short" || r.mark === "landed" || r.mark === "stopped" || r.mark === "recheck" || r.mark === "unclean") && <p data-testid="row-reason" className={cn("line-clamp-2 text-xs break-words", (own === null ? r.mark === "short" : own.tone === "bad") ? "text-destructive" : "text-warn")}>{plainReason(i)}</p>}
        {r.mark === "next" && <WaitReason item={i} />}
        {holdWords(i) !== null && <p className="truncate text-xs text-muted-foreground">{`Review waits: ${holdWords(i) ?? ""}`}</p>}
        {r.mark === "running" && worker === undefined && (
          <p className="truncate text-xs text-muted-foreground" title={firstLine(i.note)}>
            {(agentNote(state, i.key) || firstLine(i.note) || "starting")}
          </p>
        )}
      </div>
      <div className="flex max-w-full shrink-0 items-center gap-2 text-xs text-muted-foreground">
        {tryOf(i) !== "" && <span className="text-warn tabular-nums">{tryOf(i)}</span>}
        {worker !== undefined && <WorkerChip c={worker} item={i} title={title} />}
        {r.mark === "running" && (
          <>
            {worker === undefined && <span className="tabular-nums">{`${String(Math.floor((state.now - (i.started ?? state.now)) / 60))} min`}</span>}
            <Button variant="ghost" size="icon-sm" disabled={down} aria-label={`Message the worker on ${title}`} title="Message this worker" onClick={() => { openMessage(sessionOf(i)); }}>
              <IconMail aria-hidden />
            </Button>
          </>
        )}
        {r.mark === "next" && (
          <>
            <span className="tabular-nums" title="its place in the whole line">{`#${String(r.place ?? 0)}`}</span>
            <RowMenu item={i} title={title} />
            <Button
              variant="ghost"
              size="icon-sm"
              disabled={!can}
              aria-label={i.kind === "ticket" ? `Unqueue ${title}` : `Remove the job ${title}`}
              title={i.kind === "ticket" ? "Unqueue" : "Remove the job"}
              onClick={() => {
                if (i.kind === "ticket") void unqueue(i.key);
                else void queueWrite("POST /api/queue/remove_job", { key: i.key, version: state.queue.version }, "Job removed. You can queue it again, corrected.");
              }}
            >
              {i.kind === "ticket" ? <IconArrowBackUp aria-hidden /> : <IconX aria-hidden />}
            </Button>
          </>
        )}
        {(r.mark === "done" || r.mark === "landed" || r.mark === "short" || r.mark === "stopped" || r.mark === "recheck" || r.mark === "unclean") && (
          <>
            <span data-outcome={i.outcome}>{own?.words ?? MARK_WORDS[r.mark]}</span>
            <NextStep i={i} />
            <FileLinks item={i} />
            {i.ended != null && <span className="tabular-nums">{ago(state.now, i.ended)}</span>}
          </>
        )}
        {r.mark === "checking" && <Badge>{i.state === "review" ? "second pass" : i.state === "landed" ? "waits for review" : "in checks"}</Badge>}
        {r.mark === "checking" && i.state === "landed" && (i.landed_at ?? i.ended) != null && <span className="tabular-nums">{ago(state.now, i.landed_at ?? i.ended)}</span>}
        {r.mark === "next" && account !== "" && <span className="sr-only">{`on ${account}`}</span>}
      </div>
    </li>
  );
}

/** A button that opens the session panel (?sess=). */
export function SessionButton({ c, label, children, className }: { c: SessionCard; label: string; children: React.ReactNode; className?: string }): React.JSX.Element {
  return (
    <button
      type="button"
      title="Open the session"
      onClick={() => {
        setLink({ sess: c.id });
      }}
      className={cn("inline-flex min-w-0 max-w-full items-center gap-1 rounded-md hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none", className)}
    >
      <span className="sr-only">{label}</span>
      {children}
    </button>
  );
}

/** The worker on a ticket: account, last step, minutes, and a mark when it is silent or ended. */
function WorkerChip({ c, item, title }: { c: SessionCard; item: NightRow["item"]; title: string }): React.JSX.Element {
  const { state } = useBoard();
  const h = healthOf(c);
  const mins = Math.floor(((item.ended ?? state.now) - (item.started ?? state.now)) / 60);
  const step = c.now || firstLine(item.note);
  return (
    <SessionButton c={c} label={`Open the worker on ${title}: `} className="max-w-48 flex-col items-end gap-0 py-0.5 sm:max-w-72">
      <span className="flex max-w-full items-center gap-1">
        <IconRobot className="size-3.5 shrink-0" aria-hidden />
        <span className="truncate">{c.account || "worker"}</span>
        <span className="tabular-nums">{`${String(mins)} min`}</span>
        {h === "silent" && (
          <span data-testid="silent" className="inline-flex items-center gap-0.5 text-warn">
            <IconZzz className="size-3.5" aria-hidden />
            {`silent ${dur(c.quiet)}`}
          </span>
        )}
        {h === "ended" && <span>ended</span>}
        {h === "live" && <span className="sr-only">live</span>}
      </span>
      {step !== "" && <span className="max-w-full truncate" title={step}>{step}</span>}
    </SessionButton>
  );
}

/** What the session in charge started that belongs to no ticket. */
function Helpers({ list }: { list: readonly SessionCard[] }): React.JSX.Element {
  return (
    <details data-testid="helpers" className="border-t px-3 py-2 text-sm">
      <summary className="cursor-pointer text-xs text-muted-foreground">{`Helpers (${String(list.length)})`}</summary>
      <HelperList list={list} />
    </details>
  );
}

export function HelperList({ list }: { list: readonly SessionCard[] }): React.JSX.Element {
  const { state } = useBoard();
  return (
    <ul className="mt-1 flex flex-col divide-y">
      {list.map((h) => (
        <li key={h.id} data-worker={healthOf(h)} className="flex items-center gap-2 py-1.5 text-xs">
          <SessionButton c={h} label="Open the helper: " className="flex-1 justify-between gap-2">
            <span className="truncate text-sm">{h.title}</span>
            <span className="inline-flex shrink-0 items-center gap-1 text-muted-foreground">
              {healthOf(h) === "silent" && <IconZzz className="size-3.5 text-warn" aria-hidden />}
              {healthOf(h) === "ended" ? "ended" : healthOf(h) === "silent" ? `silent ${dur(h.quiet)}` : ago(state.now, h.agent.at)}
            </span>
          </SessionButton>
        </li>
      ))}
    </ul>
  );
}

function agentNote(state: { agents: Record<string, { note?: string | undefined } | undefined>; aliases: Record<string, string> }, key: string): string {
  return state.agents[state.aliases[key] ?? key]?.note ?? "";
}

// ---- queue a map ----

function QueueAMap(): React.JSX.Element | null {
  const { state, tickets, ix, scope, queueWrite, down, busy } = useBoard();
  const can = !down && !busy;
  const queuedMaps = new Set(state.queue.maps ?? []);
  const groups = new Map<string, { title: string; add: number }>();
  for (const t of tickets ?? []) {
    if (!ticketInScope(scope, t)) continue;
    const g = groups.get(t.map) ?? { title: mapTitle(t), add: 0 };
    if (showOf(t, ix) === "ready") g.add += 1;
    groups.set(t.map, g);
  }
  const rows = [...groups].filter(([m, g]) => g.add > 0 && !queuedMaps.has(m) && !state.queue.items.some((i) => i.kind === "ticket" && i.key.startsWith(`${m}#`) && (i.state === "queued" || i.state === "running")));
  if (rows.length === 0) return null;
  return (
    <section aria-label="Queue a map" className="flex flex-col gap-2">
      <SectionTitle>Queue a map</SectionTitle>
      <ul className="flex flex-col divide-y rounded-xl border bg-card">
        {rows.map(([map, g]) => (
          <li key={map} data-map={map} className="flex items-center gap-3 px-3 py-2 text-sm">
            <div className="min-w-0 flex-1">
              <p className="truncate font-medium">{g.title}</p>
              <p className="truncate text-xs text-muted-foreground">{`${projOf(map)} · would add ${plural(g.add, "ticket")}`}</p>
            </div>
            <Button
              size="sm"
              variant="outline"
              disabled={!can}
              aria-label={`Queue ${g.title}`}
              onClick={() => {
                void queueWrite("POST /api/queue/map", { map, version: state.queue.version }, (a) => {
                  const left = a.left_out.length;
                  const added = a.queue.items.filter((i) => i.state === "queued" && i.key.startsWith(`${map}#`)).length;
                  return `Queued ${plural(added, "ticket")} of ${g.title}${left > 0 ? `; left out ${String(left)}: ${[...new Set(a.left_out.map((x) => x.reason))].join("; ")}` : ""}.`;
                });
              }}
            >
              <IconPlus aria-hidden />
              Queue
            </Button>
          </li>
        ))}
      </ul>
    </section>
  );
}
