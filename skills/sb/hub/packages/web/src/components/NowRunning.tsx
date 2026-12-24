/**
 * The Now rail's running list and joined chats (they were the Run view's Now tab). A worker and a ticket in its checks
 * or second pass share one row: who runs it and its state, its title, then what it does now (a button that opens its
 * session) or why it waits. A worker also has a button that messages it. Then the chats in charge of no map.
 */
import { IconHourglass, IconMail, IconMessages, IconRobot } from "@tabler/icons-react";
import type * as React from "react";
import type { QueueItem, State } from "@sb-hub/contract";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { accountOf, ago, dur, EVERYTHING, firstLine, itemInScope, itemTitle, runRows, sessionOf, tryOf, type RunRow, type Scope, type TicketIndex } from "@/lib/board.ts";
import { useTrail } from "@/lib/hub.ts";
import { setLink } from "@/lib/link.ts";
import { liveState, nightBlocks, pairNight, type Pairing } from "@/lib/night.ts";
import { long } from "@/lib/now.ts";
import { actionWords, helperCards, sessionCards } from "@/lib/sessions.ts";
import { BADGE_TONE, HEALTH_TONE, HEALTH_WORDS, itemStatus, pulses, type StatusTone } from "@/lib/status.ts";
import { cn } from "@/lib/utils";
import { who } from "@/lib/who.ts";
import { BranchTag, WhoLabels } from "./bits.tsx";
import { RowTitle } from "./BundleTitle.tsx";
import { useBoard } from "./context.tsx";
import { HelperList, SessionButton } from "./RunView.tsx";
import { StuckFlag } from "./StuckFlag.tsx";

/** The dot's colour; which one a worker gets, its words and whether it pulses are the one worker-health function's. */
const DOT: Readonly<Record<StatusTone, string>> = { ok: "bg-ok", warn: "bg-warn", bad: "bg-destructive", brand: "bg-brand", muted: "bg-muted-foreground" };

const CHECKING: readonly QueueItem["state"][] = ["checking", "landing", "landed", "review", "recheck"];

/** What the Running heading counts: the workers and the tickets in their checks, in the given pick. */
export function runningOf(state: State, ix: TicketIndex, scope: Scope): { rows: RunRow[]; between: QueueItem[] } {
  return {
    rows: runRows(state, ix).filter((r) => itemInScope(scope, r.item)),
    between: state.queue.items.filter((i) => CHECKING.includes(i.state) && itemInScope(scope, i)),
  };
}

/** Every worker of the queue and every ticket in its checks (`workers`: the workers alone), in the sidebar's pick (or the whole hub's, `all`). */
export function RunningNow(props: { all?: boolean; workers?: boolean }): React.JSX.Element {
  const all = props.all === true;
  const board = useBoard();
  const { state, ix } = board;
  const scope = all ? EVERYTHING : board.scope;
  const { rows, between: checks } = runningOf(state, ix, scope);
  const between = props.workers === true ? [] : checks;
  if (rows.length === 0 && between.length === 0) {
    // the pick has none, but the hub does: say so, so "No worker" never reads as the whole hub idle
    const rest = runRows(state, ix).length;
    return <p className="text-sm text-muted-foreground">{rest > 0 && !all ? `None in this pick · ${String(rest)} running elsewhere.` : "No worker is running."}</p>;
  }
  return (
    <ul aria-label="Running now" className="-mx-2 flex flex-col">
      {rows.map((r) => (
        <RunLine key={r.item.key} r={r} />
      ))}
      {between.map((i) => (
        <CheckLine key={i.key} item={i} />
      ))}
    </ul>
  );
}

/** How long it has been in its checks: from when it landed, else from when its worker started. */
function waitedFor(i: QueueItem, now: number): string {
  const since = i.landed_at ?? i.started;
  return since == null ? "" : long(now - since);
}

/**
 * The one row of a worker and of a ticket in its checks: the labels for its model, program and state, then the account
 * and the time; the title; what it does now.
 */
function TicketLine(props: {
  item: QueueItem;
  title: string;
  state: React.ReactNode;
  meta: readonly string[];
  action?: React.ReactNode;
  className?: string | false;
  children?: React.ReactNode;
}): React.JSX.Element {
  const { state } = useBoard();
  return (
    <li data-key={props.item.key} className={cn("flex flex-col gap-1 rounded-lg px-2 py-1.5 text-sm", props.className)}>
      <span className="flex flex-wrap items-center gap-1">
        <WhoLabels who={who(state.installed, props.item)} />
        {props.state}
        <span data-testid="row-meta" className="ml-auto text-right text-xs text-muted-foreground tabular-nums">
          {props.meta.filter(Boolean).join(" · ")}
        </span>
      </span>
      <span className="flex items-start gap-1">
        <RowTitle item={props.item} title={props.title} className="line-clamp-2 flex-1" />
        {props.action}
      </span>
      <BranchTag branch={state.branches?.[props.item.key]} />
      {props.children}
    </li>
  );
}

export function CheckLine({ item }: { item: QueueItem }): React.JSX.Element {
  const { state, ix } = useBoard();
  const st = itemStatus(item);
  const why = firstLine(item.note);
  return (
    <TicketLine
      item={item}
      title={itemTitle(item, ix.byKey.get(item.key))}
      state={
        <Badge data-testid="row-state" tone={BADGE_TONE[st.tone]} className="whitespace-normal">
          <IconHourglass aria-hidden />
          {st.words}
        </Badge>
      }
      meta={[accountOf(item, state.queue.agent), waitedFor(item, state.now)]}
    >
      {why !== "" && (
        <span data-testid="row-doing" title={why} className="line-clamp-2 text-xs text-muted-foreground">
          {why}
        </span>
      )}
      <StuckFlag item={item} />
    </TicketLine>
  );
}

function RunLine({ r }: { r: RunRow }): React.JSX.Element {
  const { state, openMessage, down } = useBoard();
  const word = HEALTH_WORDS[r.tone];
  const st = itemStatus(r.item);
  const id = sessionOf(r.item);
  const trail = useTrail(id).data;
  const doing = trail === null || trail === undefined ? null : actionWords(trail.actions);
  // the hub's note is often just the tool's name ("Bash"): the trail says what it did
  const bare = r.last === "starting" || /^[A-Za-z]+$/.test(r.last);
  const last = r.tone === "blocked" || doing === null || !bare ? r.last : doing;
  return (
    <TicketLine
      item={r.item}
      title={r.title}
      className={(r.tone === "blocked" && "bg-destructive/5") || ((r.tone === "silent" || r.tone === "stuck") && "bg-warn-soft/50")}
      state={
        <Badge data-testid="row-state" tone={BADGE_TONE[st.tone]} className="whitespace-normal">
          <span role="img" data-testid="worker-dot" data-health={r.tone} aria-label={word} title={word} className={cn("size-2 shrink-0 rounded-full", DOT[HEALTH_TONE[r.tone]], pulses(r.tone) && "motion-safe:animate-pulse")} />
          {st.words}
        </Badge>
      }
      meta={[r.account, long(r.runFor), tryOf(r.item)]}
      action={
        <Button
          variant="ghost"
          size="icon-sm"
          disabled={down}
          className="-my-1.5 shrink-0"
          aria-label={`Message the worker on ${r.title}`}
          title="Message this worker"
          onClick={() => {
            openMessage(id);
          }}
        >
          <IconMail aria-hidden />
        </Button>
      }
    >
      <button
        type="button"
        data-testid="row-doing"
        title={`Open the worker: ${last}`}
        onClick={() => {
          setLink({ sess: id });
        }}
        className={cn(
          "flex w-full min-w-0 items-center gap-1 rounded-md text-left text-xs hover:text-foreground hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none",
          r.tone === "blocked" ? "text-destructive" : r.tone === "silent" ? "text-warn" : "text-muted-foreground",
        )}
      >
        <IconRobot className="size-3.5 shrink-0" aria-hidden />
        <span className="sr-only">Open the worker: </span>
        <span className="truncate">{last}</span>
        <span className="shrink-0 text-muted-foreground">· {ago(state.now, r.lastAt)}</span>
      </button>
      <StuckFlag item={r.item} />
    </TicketLine>
  );
}

/** A chat heard from longer ago than this folds away under "Quiet for over an hour". */
const QUIET_CHAT = 3600;

/** Chats in charge of no map, each with its helpers folded under it; the quiet ones folded away. */
export function JoinedChats(): React.JSX.Element | null {
  const { state, ix, scope, agents } = useBoard();
  const night = nightBlocks(liveState(state), ix, scope, true);
  const pairing = pairNight(state, night, sessionCards(state, ix, agents), helperCards(state, ix, agents));
  if (pairing.chats.length === 0) return null;
  const awake = pairing.chats.filter((c) => c.chat.quiet < QUIET_CHAT);
  const quiet = pairing.chats.filter((c) => c.chat.quiet >= QUIET_CHAT);
  return (
    <section aria-label="Joined chats" data-testid="other-chats" className="flex flex-col gap-1">
      <h3 className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground uppercase">
        <IconMessages className="size-3.5" aria-hidden />
        {`Chats (${String(pairing.liveChats)} live)`}
      </h3>
      {awake.length > 0 && <ChatList list={awake} />}
      {quiet.length > 0 && (
        <details data-testid="quiet-chats">
          <summary className="cursor-pointer py-1 text-xs text-muted-foreground">{`Quiet for over an hour (${String(quiet.length)})`}</summary>
          <ChatList list={quiet} />
        </details>
      )}
    </section>
  );
}

function ChatList({ list }: { list: Pairing["chats"] }): React.JSX.Element {
  const { state } = useBoard();
  return (
    <ul className="flex flex-col gap-1.5">
      {list.map(({ chat, helpers }) => (
        <li key={chat.id} className="text-sm">
          <SessionButton c={chat} label="Open the chat: " className="w-full flex-col items-start gap-0">
            <span className="max-w-full truncate font-medium">{chat.title}</span>
            <span className="max-w-full truncate text-xs text-muted-foreground">{`${chat.agent.joined?.role ?? "chat"} · ${chat.project !== "" ? `${chat.project} · ` : ""}${chat.agent.state ?? "working"}${chat.silent ? ` · silent ${dur(chat.quiet)}` : ""}`}</span>
          </SessionButton>
          <BranchTag branch={state.branches?.[chat.id]} />
          {helpers.length > 0 && (
            <details className="mt-0.5">
              <summary className="cursor-pointer text-xs text-muted-foreground">{`Helpers (${String(helpers.length)})`}</summary>
              <HelperList list={helpers} />
            </details>
          )}
        </li>
      ))}
    </ul>
  );
}
