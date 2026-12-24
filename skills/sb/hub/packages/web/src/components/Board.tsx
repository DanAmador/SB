/** The board: the header with the views and the toolbar, what needs you, one view at a time, the panel and the dialogs. */
import { IconAlertTriangle, IconCircleCheck, IconCircleX, IconWifiOff } from "@tabler/icons-react";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type * as React from "react";
import type { RouteBody, State } from "@sb-hub/contract";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { sidebarTree } from "@/lib/sidebar.ts";
import { itemInScope, itemProject, plural, projOf, queueView, scopeWaits, splitAgents, ticketIndex, tkey, waitsFor, withBlockers, withCleared } from "@/lib/board.ts";
import { liveItems } from "@/lib/night.ts";
import { resetAt } from "@/lib/pace.ts";
import { READONLY } from "@/lib/api.ts";
import { useCleared, useHubState, useTickets, useWrites, type Outcome } from "@/lib/hub.ts";
import { setLink, useLink, VIEWS, type View } from "@/lib/link.ts";
import { dismiss, say, useNotices } from "@/lib/notice.ts";
import { useProblem } from "@/lib/problem.ts";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { CommandMenu, JobDialog, MessageDialog, type Dialogs } from "./CommandMenu.tsx";
import { tally } from "./bits.tsx";
import { BoardContext, type BoardData } from "./context.tsx";
import { Breadcrumb, MenuButton, SidebarColumn, SidebarSheet, useOpenRest } from "./Sidebar.tsx";
import { HistoryView } from "./HistoryView.tsx";
import { HomeView } from "./HomeView.tsx";
import { NowPanel } from "./NowPanel.tsx";
import { SessionSheet } from "./SessionPanel.tsx";
import { RunView } from "./RunView.tsx";
import { DetailSheet } from "./TicketSheet.tsx";
import { Toolbar } from "./Toolbar.tsx";

/** The list rows of the view on screen, in reading order. */
const rows = (): HTMLElement[] => [...document.querySelectorAll<HTMLElement>("main [role=tabpanel]:not([hidden]) li")].filter((li) => li.querySelector("a, button") !== null && li.closest("details:not([open])") === null);

/** j and k: move the row cursor; it is real focus, so the page scrolls to it and the ring shows. */
function stepRow(by: 1 | -1): void {
  const list = rows();
  if (list.length === 0) return;
  const now = list.findIndex((li) => li === document.activeElement || li.contains(document.activeElement));
  const next = list[Math.min(list.length - 1, Math.max(0, now < 0 ? (by === 1 ? 0 : list.length - 1) : now + by))];
  if (!next) return;
  next.tabIndex = -1;
  next.focus();
  next.scrollIntoView({ block: "nearest" });
}

/**
 * Enter on a focused row opens its panel (the Show details button), else its first link or button. The row takes the key
 * for itself: the panel can take the focus at once, and the same press would go on to its Close button and shut it.
 */
function openRow(ev: KeyboardEvent, el: HTMLElement | null): void {
  const li = el?.closest("li") ?? null;
  if (li === null || el !== li) return;
  ev.preventDefault();
  // Home's rows keep Show details in their menu: the row names its ticket itself
  if (li.dataset.details !== undefined) {
    setLink({ t: li.dataset.details });
    return;
  }
  const go = li.querySelector<HTMLElement>("button[aria-label='Show details']") ?? li.querySelector<HTMLElement>("a, button");
  go?.click();
}

const VIEW_WORDS: Readonly<Record<View, string>> = { home: "Home", run: "Run", history: "History" };

export function Board(): React.JSX.Element {
  const stateQ = useHubState();
  const clearedQ = useCleared();
  const ticketsQ = useTickets();
  // finished items cleared off the list come from history.db, on a route of their own (ticket 243)
  const state = stateQ.data === undefined ? undefined : withCleared(stateQ.data, clearedQ.data?.items);
  const down = stateQ.isError;
  // the phone page's server says why the hub is down when it knows (ticket 287): "hub down: <why>"
  const why = down && stateQ.error.message.startsWith("hub down: ") ? stateQ.error.message.slice("hub down: ".length) : undefined;
  if (state === undefined) {
    return down ? <Offline first why={why} /> : <BoardSkeleton />;
  }
  const unread = ticketsQ.isError ? { at: ticketsQ.dataUpdatedAt / 1000 } : null;
  return <Loaded state={state} tickets={ticketsQ.data ?? null} unread={unread} down={down} why={why} lastOk={stateQ.dataUpdatedAt} />;
}

function Loaded({ state, tickets, unread, down, why, lastOk }: { state: State; tickets: BoardData["tickets"]; unread: { at: number } | null; down: boolean; why?: string | undefined; lastOk: number }): React.JSX.Element {
  const link = useLink();
  const writes = useWrites();
  const [busy, setBusy] = useState(false);
  const [dialog, setDialog] = useState<Dialogs>({ kind: "none" });
  const [menu, setMenu] = useState(false);
  const openRest = useOpenRest();
  const scope = { project: link.project || projOf(link.map), map: link.map };

  const agents = splitAgents(state);
  const qv = queueView(state);
  const ix = ticketIndex(tickets ?? [], state);
  const allWaits = waitsFor(state, tickets, ix, new Set(state.seen));
  const tree = sidebarTree(state, tickets, scope, openRest);
  const waits = scopeWaits(allWaits, scope, state);
  const alerts = waits.count;
  // the projects with something waiting, counted before the page is narrowed, for Home's project chips
  const waitProjects = tally([...allWaits.failed, ...allWaits.done].map((i) => itemProject(i, ix.byKey.get(i.key))).concat([...new Map([...allWaits.tickets, ...allWaits.talk].map((t) => [tkey(t), t])).values()].map((t) => projOf(t.map))));
  const counts: Readonly<Record<View, number>> = {
    home: alerts,
    run: liveItems(state.queue, state).filter((i) => i.state === "running" && itemInScope(scope, i)).length,
    history: 0,
  };

  const queueWrite: BoardData["queueWrite"] = async (route, body, done, opts) => {
    setBusy(true);
    const out = await writes.queue(route, body, done, opts?.retry);
    setBusy(false);
    if (!(out.ok && opts?.quiet === true)) say(out, opts?.action);
    return out;
  };
  const setKeys = (keys: string[], done: string): Promise<Outcome> =>
    queueWrite("POST /api/queue/set", { keys, version: state.queue.version } satisfies RouteBody<"POST /api/queue/set">, done);
  const data: BoardData = {
    state,
    scope,
    tickets,
    ix,
    qv,
    agents,
    writes,
    down,
    // a read-only page (the phone, the chat widget) has every control off, as when a change is in flight
    busy: busy || READONLY,
    queueWrite,
    async enqueue(key, at) {
      const keys = [...qv.queuedKeys];
      const add = withBlockers(key, ix).filter((k) => !keys.includes(k));
      const words = add.length > 1 ? `Queued with ${plural(add.length - 1, "ticket")} it waits on.` : "Queued.";
      if (at === undefined) {
        await setKeys([...keys, ...add], words);
        return;
      }
      // dropped at a place: the blockers go just before it, so the order stays runnable
      const before = add.slice(0, -1);
      const rest = keys.slice(at);
      await setKeys([...keys.slice(0, at), ...before, key, ...rest], words);
    },
    async unqueue(key) {
      await setKeys(
        qv.queuedKeys.filter((k) => k !== key),
        "Unqueued: back with the open tickets.",
      );
    },
    async move(key, to) {
      await queueWrite("POST /api/queue/move", { key, to, version: state.queue.version }, "Moved.");
    },
    openMessage(to) {
      setDialog({ kind: "message", to });
    },
  };

  // a new view starts at its top, not where the last one was scrolled to; a view's own jump (an old link to Home's
  // list) runs after this and still wins
  const shown = useRef(link.view);
  useLayoutEffect(() => {
    if (shown.current === link.view) return;
    shown.current = link.view;
    window.scrollTo(0, 0);
  }, [link.view]);

  useEffect(() => {
    document.title = allWaits.count > 0 ? `(${String(allWaits.count)}) sb hub` : "sb hub";
  }, [allWaits.count]);

  useEffect(() => {
    const onKey = (ev: KeyboardEvent): void => {
      const el = ev.target as HTMLElement | null;
      const typing = el !== null && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT" || el.isContentEditable);
      if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === "k") {
        ev.preventDefault();
        setDialog((d) => (d.kind === "command" ? { kind: "none" } : { kind: "command" }));
      } else if (typing || ev.metaKey || ev.ctrlKey || ev.altKey || document.querySelector("[role=dialog], [data-row-menu]")) {
        return;
      } else if (ev.key === "/") {
        // the search sits in Run's Queue tab: with none on the page, open that tab first
        ev.preventDefault();
        // the tab can take a while to draw on a busy machine: look again for up to a second
        const focus = (n = 0): void => {
          const box = document.querySelector<HTMLInputElement>("input[data-find]");
          if (box) box.focus();
          else if (n < 40) setTimeout(() => { focus(n + 1); }, 25);
        };
        if (!document.querySelector("input[data-find]")) setLink({ view: "run", rt: "queue" });
        focus();
      } else if (ev.key >= "1" && ev.key <= String(VIEWS.length)) {
        const view = VIEWS[Number(ev.key) - 1];
        if (view) setLink({ view });
      } else if (ev.key === "j" || ev.key === "k") {
        stepRow(ev.key === "j" ? 1 : -1);
      } else if (ev.key === "Enter") {
        openRow(ev, el);
      }
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
    };
  }, []);

  const close = (): void => {
    setDialog({ kind: "none" });
  };
  return (
    <BoardContext value={data}>
      <Tabs
        value={link.view}
        onValueChange={(v) => {
          const view = VIEWS.find((x) => x === v);
          if (view) setLink({ view });
        }}
        className="min-h-dvh"
      >
        <ProblemBanner />
        <header className="sticky top-0 z-30 border-b bg-background/85 backdrop-blur supports-[backdrop-filter]:bg-background/70">
          <div className="flex w-full flex-wrap items-center gap-x-4 gap-y-2 px-4 py-2.5 sm:px-6">
            <div className="flex items-center gap-2">
              <MenuButton onClick={() => { setMenu(true); }} />
              <span className="text-sm font-semibold tracking-tight">sb hub</span>
              {READONLY && <span className="rounded-full border px-2 py-0.5 text-xs text-muted-foreground">read-only</span>}
              <span
                className={cn("size-2 rounded-full", down ? "bg-muted-foreground" : "bg-ok")}
                role="img"
                aria-label={down ? "offline" : "live"}
                title={down ? "offline" : "live"}
              />
            </div>
            <TabsList aria-label="Views" className="order-3 w-full max-w-full justify-start overflow-x-auto sm:order-none sm:w-auto">
              {VIEWS.map((v) => (
                <TabsTrigger key={v} value={v}>
                  {VIEW_WORDS[v]}
                  {v === "home" ? (
                    alerts > 0 && (
                      <span className="min-w-5 rounded-full bg-destructive px-1.5 text-xs leading-5 font-medium text-white tabular-nums" aria-label={`${String(alerts)} waiting`}>
                        {alerts}
                      </span>
                    )
                  ) : (
                    counts[v] > 0 && <span className="text-xs text-muted-foreground tabular-nums">{counts[v]}</span>
                  )}
                </TabsTrigger>
              ))}
            </TabsList>
            <div className="ml-auto">
              <Toolbar
                onCommand={() => {
                  setDialog({ kind: "command" });
                }}
              />
            </div>
          </div>
        </header>
        <div className="flex w-full">
        <SidebarColumn tree={tree} scope={scope} />
        <main className={cn("flex min-w-0 flex-1 flex-col gap-6 px-4 py-5 sm:px-6", down && "opacity-60")}>
          <Breadcrumb scope={scope} items={state.queue.items} />
          {down && <Offline lastOk={lastOk} why={why} />}
          {/* Home says how the run goes in its own first line: the phone's Now panel there would push what needs you off the first screen */}
          {/* Run has it under its graph: what needs you and what runs come first there */}
          {link.view === "history" && <NowPanel at="top" />}
          {state.queue_lock?.mine === false && (
            <div role="alert" className="flex items-center gap-2 rounded-lg border border-warn/40 bg-warn-soft px-3 py-2 text-sm text-warn">
              <IconAlertTriangle className="size-4 shrink-0" aria-hidden />
              This hub is read-only: {state.queue_lock.holder} holds the queue lock and runs the queue, not the server answering here.
            </div>
          )}
          <TicketsUnread read={state.tickets_read} unread={down ? null : unread} now={state.now} />
          <TabsContent value="home" className="outline-none">
            <HomeView w={waits} projects={waitProjects} />
          </TabsContent>
          <TabsContent value="run" className="flex flex-col gap-6 outline-none">
            <RunView w={waits} />
          </TabsContent>
          <TabsContent value="history" className="outline-none">
            <HistoryView />
          </TabsContent>
        </main>
        <NowPanel at="side" />
        </div>
      </Tabs>
      <SidebarSheet tree={tree} scope={scope} open={menu} onOpenChange={setMenu} />
      <DetailSheet />
      <SessionSheet />
      <CommandMenu open={dialog.kind === "command"} onClose={close} go={setDialog} tree={tree} />
      <JobDialog open={dialog.kind === "job"} onClose={close} />
      {dialog.kind === "message" && <MessageDialog key={dialog.to} to={dialog.to} onClose={close} />}
      <Notices />
    </BoardContext>
  );
}

/** One line while the ticket list cannot be read, by the hub or by this page, with when it was last read: without it the rows show keys for titles and no word why. */
function TicketsUnread({ read, unread, now }: { read: State["tickets_read"]; unread: { at: number } | null; now: number }): React.JSX.Element | null {
  const hub = typeof read?.failing_since === "number" ? read : null;
  if (hub === null && unread === null) return null;
  const at = hub !== null ? hub.at : unread !== null && unread.at > 0 ? unread.at : null;
  return (
    <div role="alert" data-testid="tickets-read" className="flex items-center gap-2 rounded-lg border border-warn/40 bg-warn-soft px-3 py-2 text-sm text-warn">
      <IconAlertTriangle className="size-4 shrink-0" aria-hidden />
      <span className="min-w-0 break-words">
        {at === null ? "The ticket list could not be read yet, trying again." : `The ticket list could not be read, trying again. Last read ${resetAt(at, now)}.`}
        {typeof hub?.why === "string" && <span className="block text-xs">The read failed: {hub.why}</span>}
      </span>
    </div>
  );
}

function Offline({ first, lastOk, why }: { first?: boolean; lastOk?: number; why?: string | undefined }): React.JSX.Element {
  const at = lastOk !== undefined && lastOk > 0 ? new Date(lastOk).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "";
  return (
    <div role="alert" className={cn("flex items-center gap-2 rounded-lg border border-warn/40 bg-warn-soft px-3 py-2 text-sm text-warn", first === true && "m-6")}>
      <IconWifiOff className="size-4 shrink-0" aria-hidden />
      <span className="min-w-0 break-words">
        {first === true ? "The hub is not answering. The board appears once it does." : `The hub is not answering. Showing the board as it was at ${at}; every change waits until it is back.`}
        {why !== undefined && <span className="block font-medium">Hub down: {why}</span>}
      </span>
    </div>
  );
}

function BoardSkeleton(): React.JSX.Element {
  return (
    <div className="flex w-full flex-col gap-6 px-6 py-4" aria-busy="true" aria-label="Loading the board">
      <div className="flex items-center gap-4">
        <Skeleton className="h-5 w-16" />
        <Skeleton className="h-9 w-64" />
        <Skeleton className="ml-auto h-8 w-72" />
      </div>
      <div className="grid gap-6 lg:grid-cols-3">
        {[0, 1, 2].map((n) => (
          <div key={n} className="flex flex-col gap-2">
            <Skeleton className="h-5 w-24" />
            <Skeleton className="h-20 w-full" />
            <Skeleton className="h-20 w-full" />
          </div>
        ))}
      </div>
    </div>
  );
}

function Notices(): React.JSX.Element {
  const notices = useNotices();
  return (
    <div aria-live="polite" className="pointer-events-none fixed inset-x-0 bottom-4 z-50 flex flex-col items-center gap-2 px-4">
      {notices.map((n) => (
        <div
          key={n.id}
          role={n.ok ? "status" : "alert"}
          className="pointer-events-auto flex max-w-md items-center gap-2 rounded-lg border bg-popover px-3 py-2 text-sm shadow-lg animate-in fade-in-0 slide-in-from-bottom-2"
        >
          {n.ok ? <IconCircleCheck className="size-4 shrink-0 text-ok" aria-hidden /> : <IconCircleX className="size-4 shrink-0 text-destructive" aria-hidden />}
          {n.words}
          {n.action !== undefined && (
            <Button
              variant="outline"
              size="xs"
              onClick={() => {
                dismiss(n.id);
                n.action?.run();
              }}
            >
              {n.action.label}
            </Button>
          )}
        </div>
      ))}
    </div>
  );
}

/** A quiet line when the hub sent a field this page does not know: the board still draws what it can. */
function ProblemBanner(): React.JSX.Element | null {
  const words = useProblem();
  if (words === null) return null;
  return (
    <p role="status" className="border-b bg-muted px-4 py-1 text-center text-xs text-muted-foreground">
      {words}
    </p>
  );
}
