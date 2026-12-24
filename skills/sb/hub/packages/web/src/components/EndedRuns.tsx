/**
 * An ended run as a row, for Home's sections: what it is and why it ended, one main button from its status, and a menu
 * for the rest. Also the two main buttons the ticket sheet and the run viewer share.
 */
import { IconBan, IconCheck, IconChecks, IconCircleCheck, IconCircleDashedCheck, IconCircleHalf2, IconCircleX, IconClockX, IconDots, IconExternalLink, IconFileOff, IconFolderX, IconGitCommit, IconHandStop, IconHelpCircle, IconHistory, IconPlayerTrackNext, IconLayoutSidebarRight, IconMessageReply, IconNotebook, IconPlugOff, IconRefresh, IconX } from "@tabler/icons-react";
import { useState } from "react";
import type * as React from "react";
import type { Outcome, QueueItem } from "@sb-hub/contract";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { ago, canTickAgain, hm, itemProject, itemTitle, plainReason, plural, seenKey, type FailedRow } from "@/lib/board.ts";
import { canQueueAgain, hasLanded, itemStatus, workKept, type MainAction, type StatusKind, type StatusTone } from "@/lib/status.ts";
import { cn } from "@/lib/utils";
import { setLink, useLink, writeLink } from "@/lib/link.ts";
import { say } from "@/lib/notice.ts";
import { Checks, Fold, Pictures, SectionTitle, ToneIcon } from "./bits.tsx";
import { useBoard } from "./context.tsx";

/** An ended run's icon; its words and colour are the one status function's. */
const ENDED_ICON: Partial<Record<StatusKind, typeof IconCircleCheck>> = { done: IconCircleCheck, landed: IconGitCommit, short: IconX, stopped: IconBan };

const TONE_TEXT: Readonly<Record<StatusTone, string>> = { ok: "text-ok", warn: "text-warn", bad: "text-destructive", brand: "text-brand", muted: "text-muted-foreground" };

/** Each outcome's own icon (ticket 056). */
const OUTCOME_ICON: Readonly<Record<Outcome, typeof IconCircleCheck>> = {
  done: IconCircleCheck,
  unproven: IconCircleDashedCheck,
  already_done: IconHistory,
  needs_you: IconHandStop,
  partly: IconCircleHalf2,
  not_met: IconCircleX,
  failed: IconX,
  no_commit: IconFileOff,
  timeout: IconClockX,
  broken_checkout: IconFolderX,
  no_check: IconHelpCircle,
  interrupted: IconPlugOff,
  not_run: IconBan,
};

/** An ended run's icon: its outcome's, else its status's. */
export const endedIcon = (outcome: Outcome | "unknown" | undefined, kind: StatusKind): typeof IconCircleCheck =>
  outcome === undefined || outcome === "unknown" ? (ENDED_ICON[kind] ?? IconX) : OUTCOME_ICON[outcome];

/** The next steps only an outcome has; null for any other. */
export function OutcomeStep({ i, action }: { i: Pick<QueueItem, "key" | "ended">; action: MainAction }): React.JSX.Element | null {
  const { writes, down, busy } = useBoard();
  if (action === "recheck") {
    return (
      <Button size="xs" variant="brand" disabled={down || busy} title="Runs the check or review that could not run; the worker does not run again" onClick={() => { void writes.ticket("recheck", { key: i.key }, "Its checks run again now.").then(say); }}>
        <IconRefresh aria-hidden />
        Recheck
      </Button>
    );
  }
  if (action === "mark finished") {
    return (
      <Button size="xs" variant="outline" title="Moves it to History" onClick={() => { void writes.seen([seenKey(i)]); }}>
        <IconCheck aria-hidden />
        Mark finished
      </Button>
    );
  }
  if (action === "answer") {
    return (
      <Button size="xs" variant="brand" title="Opens its ticket: say what it asks for there" onClick={() => { setLink({ t: i.key }); }}>
        <IconMessageReply aria-hidden />
        Answer
      </Button>
    );
  }
  return null;
}

/** A finished run's next step by its outcome, for the views that have no row button of their own. Nothing for a run
 * without an outcome, one with no next step, or one already marked finished. */
export function NextStep({ i }: { i: QueueItem }): React.JSX.Element | null {
  const { state, ix, enqueue, down, busy } = useBoard();
  if (i.outcome === undefined) return null;
  const { action } = itemStatus(i);
  if (action === "mark finished") return state.seen.includes(seenKey(i)) ? null : <OutcomeStep i={i} action={action} />;
  if (i.kind !== "ticket") return null;
  if (action === "recheck" || action === "answer") return <OutcomeStep i={i} action={action} />;
  if (!canTickAgain(i, ix)) return null;
  if (action === "finish it") return <FinishIt itemKey={i.key} size="xs" />;
  if (action === "good enough") return <GoodEnough i={i} size="xs" />;
  if (action === "land again") return <LandAgain itemKey={i.key} size="xs" />;
  if (action !== "queue it" || !canQueueAgain(i)) return null;
  return (
    <Button size="xs" variant="brand" disabled={down || busy} onClick={() => { void enqueue(i.key); }}>
      <IconRefresh aria-hidden />
      Run again
    </Button>
  );
}

/** Every run in some rows, the folded ones too: what a Mark seen marks. */
const runsOf = (rows: readonly FailedRow[]): QueueItem[] => rows.flatMap((r) => [r.item, ...r.behind]);

const openRun = (key: string): void => {
  setLink({ view: "history", night: "", run: key, pic: "" });
};

/** Moves a section's runs to History. */
export function MarkSeen({ runs, title }: { runs: readonly QueueItem[]; title: string }): React.JSX.Element {
  const { writes, down } = useBoard();
  return (
    <Button
      variant="ghost"
      size="xs"
      disabled={down}
      title={`Moves ${plural(runs.length, "run")} to History; nothing in the queue or the vault changes`}
      aria-label={`Mark seen: the ${title} runs`}
      onClick={() => {
        void writes.seen(runs.map(seenKey)).then(say);
      }}
    >
      <IconChecks aria-hidden />
      Mark seen
    </Button>
  );
}

/** A section of runs that need you, a row each, always open. Nothing when there are none. */
export function RunSection({ title, id, rows }: { title: string; id: string; rows: readonly FailedRow[] }): React.JSX.Element | null {
  if (rows.length === 0) return null;
  return (
    <section aria-labelledby={`${id}-title`} className="flex flex-col gap-2">
      <SectionTitle
        aside={
          <>
            <span className="text-xs text-muted-foreground tabular-nums">{String(rows.length)}</span>
            <MarkSeen runs={runsOf(rows)} title={title} />
          </>
        }
      >
        <span id={`${id}-title`}>{title}</span>
      </SectionTitle>
      <ul className="flex flex-col divide-y rounded-xl border bg-card">
        {rows.map((r) => (
          <RunLine key={seenKey(r.item)} row={r} project />
        ))}
      </ul>
    </section>
  );
}

/** A long list of runs: with more than one project, a fold per project, the busiest first; shut once it is long. */
const OPEN_UP_TO = 4;
export function RunList({ rows }: { rows: readonly FailedRow[] }): React.JSX.Element {
  const { ix } = useBoard();
  // a job names its folder as typed, a ticket its project in lower case: one group for both
  const groups = groupBy(rows, (r) => itemProject(r.item, ix.byKey.get(r.item.key)).toLowerCase());
  const list = (rs: readonly FailedRow[], project: boolean, className?: string): React.JSX.Element => (
    <ul className={cn("-mx-4 flex flex-col divide-y border-t", className)}>
      {rs.map((r) => (
        <RunLine key={seenKey(r.item)} row={r} project={project} />
      ))}
    </ul>
  );
  if (groups.length === 1) return list(rows, true);
  return (
    <div className="flex flex-col divide-y border-t">
      {groups.map(([p, rs]) => (
        <Fold
          key={p}
          className="py-1"
          defaultOpen={rows.length <= OPEN_UP_TO}
          summary={
            <>
              <span className="font-medium">{p}</span>
              <span className="text-muted-foreground tabular-nums">{String(rs.length)}</span>
            </>
          }
        >
          {list(rs, false)}
        </Fold>
      ))}
    </div>
  );
}

/** A row's title: the ticket in Obsidian, or with no note to open, its panel. A link either way, never a second button. */
function RowTitle({ i, children }: { i: QueueItem; children: string }): React.JSX.Element {
  const link = useLink();
  const href = i.links.ticket;
  const cls = "line-clamp-2 min-w-0 text-sm leading-snug font-medium break-words hover:underline focus-visible:underline focus-visible:outline-none";
  if (href !== null) {
    return (
      <a href={href} title="Open in Obsidian" className={cls}>
        {children}
      </a>
    );
  }
  return (
    <a
      href={writeLink({ ...link, t: i.key })}
      title="Show details"
      className={cls}
      onClick={(ev) => {
        if (ev.metaKey || ev.ctrlKey || ev.shiftKey) return;
        ev.preventDefault();
        setLink({ t: i.key });
      }}
    >
      {children}
    </a>
  );
}

/**
 * An ended run: its title with its one main button and its menu; its project, commit, age and reason on one line (the
 * full reason folds open under it); its checks and pictures; and the tickets that only wait on it, folded.
 * `brief` is Run's Needs you: the title, button, menu and reason only; the rest is Home's. `land` is Home's Not landed
 * list: its button is the row's main one, or with Finish it leading, `press` in the menu; its line says what sits on the
 * branch.
 */
export function RunLine({ row, project, brief, land }: { row: FailedRow; project: boolean; brief?: boolean; land?: { facts: React.ReactNode; button: React.ReactNode; press: (() => void) | null } }): React.JSX.Element {
  const { state, ix, enqueue, down, busy, writes } = useBoard();
  const { item: i, behind } = row;
  const st = itemStatus(i);
  const t = ix.byKey.get(i.key);
  const title = itemTitle(i, t);
  const done = st.kind === "done";
  const open = canTickAgain(i, ix); // its ticket is still open and nothing works on it
  // never offers to pay for finished work: only a run that ended without landed work runs again
  const again = open && canQueueAgain(i);
  // a run that fell short with work to go on from: closing, landing and starting afresh are in the menu
  const finish = open && st.action === "finish it";
  const own = st.action === "mark finished" || st.action === "recheck" || (st.action === "answer" && i.kind === "ticket");
  const main = finish ? "finish it" : land !== undefined ? "land" : own ? "outcome" : done ? "looks good" : open && st.action === "good enough" ? "good enough" : open && st.action === "land again" ? "land again" : again ? "run again" : "open";
  const reason = done ? "" : plainReason(i);
  const meta = (
    <span className="shrink-0 text-muted-foreground">
      {i.outcome !== undefined && (
        <>
          <span data-outcome={i.outcome} className={cn("font-medium", TONE_TEXT[st.tone])}>{st.words}</span>
          {" · "}
        </>
      )}
      {project && `${itemProject(i, t)} · `}
      {i.commit !== null && (
        <>
          <IconGitCommit className="inline size-3.5 align-[-2px]" aria-hidden /> <code className="font-mono">{i.commit.slice(0, 9)}</code>
          {" · "}
        </>
      )}
      <span title={`${st.words} at ${hm(i.ended ?? 0)}`}>{ago(state.now, i.ended)}</span>
    </span>
  );
  const line = (
    <span className="flex min-w-0 items-baseline gap-1.5" title={reason || undefined}>
      {meta}
      {reason !== "" && <span className="text-muted-foreground">·</span>}
      {reason !== "" && <span className={cn("min-w-0 truncate", st.tone === "bad" ? "text-destructive" : "text-warn")}>{reason}</span>}
    </span>
  );
  return (
    <li data-key={i.key} data-status={st.kind} data-details={i.key} className="flex gap-3 px-4 py-2">
      <div className="pt-1">
        <ToneIcon icon={endedIcon(i.outcome, st.kind)} tone={st.tone} label={st.words} />
      </div>
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
          {/* on a phone a title too long to sit beside the button takes the whole width, the button under it */}
          <div className="flex min-w-0 flex-auto sm:flex-1">
            <RowTitle i={i}>{title}</RowTitle>
          </div>
          <div className="flex shrink-0 items-center gap-1">
            {main === "outcome" && <OutcomeStep i={i} action={st.action} />}
            {main === "finish it" && <FinishIt itemKey={i.key} size="xs" />}
            {main === "land" && land?.button}
            {main === "good enough" && <GoodEnough i={i} size="xs" />}
            {main === "land again" && <LandAgain itemKey={i.key} size="xs" />}
            {main === "run again" && (
              <Button size="xs" variant="brand" disabled={down || busy} onClick={() => { void enqueue(i.key); }}>
                <IconRefresh aria-hidden />
                Run again
              </Button>
            )}
            {main === "looks good" && (
              <Button size="xs" variant="outline" title="Moves it to History" onClick={() => { void writes.seen([seenKey(i)]); }}>
                <IconCheck aria-hidden />
                Looks good
              </Button>
            )}
            {main === "open" && (
              <Button size="xs" variant="outline" onClick={() => { openRun(i.key); }}>
                <IconExternalLink aria-hidden />
                Open the run
              </Button>
            )}
            <RowMenu row={row} title={title} again={finish || (again && main !== "run again")} opens={main !== "open"} rest={finish} land={finish ? land?.press : undefined} />
          </div>
        </div>
        {!brief && reason !== "" && i.note.trim() !== "" ? (
          <Fold className="text-xs [&>summary]:min-h-5 [&>summary]:text-xs" summary={line}>
            <pre className="mt-1 max-h-60 overflow-auto rounded-md bg-muted p-2 font-mono text-[11px] whitespace-pre-wrap">{i.note}</pre>
          </Fold>
        ) : (
          <div className="text-xs">{line}</div>
        )}
        {land?.facts}
        {!brief && <Checks checks={i.checks ?? []} />}
        {!brief && <Pictures item={i} compact />}
        {!brief && behind.length > 0 && (
          <Fold className="text-xs [&>summary]:min-h-5 [&>summary]:text-xs" summary={<span className="text-muted-foreground">{`${plural(behind.length, "ticket")} ${behind.length === 1 ? "waits" : "wait"} on it`}</span>}>
            <p className="pl-5 text-muted-foreground">Nothing to do here: the queue takes them again once this one is closed.</p>
            <ul className="flex flex-col divide-y pl-5">
              {behind.map((b) => (
                <BehindLine key={seenKey(b)} i={b} />
              ))}
            </ul>
          </Fold>
        )}
      </div>
    </li>
  );
}

/** A ticket that only waits on the failed one above it: its title and a menu, no button to press. */
function BehindLine({ i }: { i: QueueItem }): React.JSX.Element {
  const { ix } = useBoard();
  const title = itemTitle(i, ix.byKey.get(i.key));
  return (
    <li data-key={i.key} data-status={itemStatus(i).kind} data-details={i.key} className="flex items-center gap-2 py-1">
      <div className="flex min-w-0 flex-1">
        <RowTitle i={i}>{title}</RowTitle>
      </div>
      <RowMenu row={{ item: i, behind: [] }} title={title} again={canTickAgain(i, ix) && canQueueAgain(i)} opens />
    </li>
  );
}

const ITEM = "flex h-8 w-full items-center gap-2 rounded-md px-2 text-left text-sm hover:bg-accent focus-visible:bg-accent focus-visible:outline-none disabled:pointer-events-none disabled:opacity-50 [&_svg]:size-4 [&_svg]:text-muted-foreground";

/** Everything a row can do besides its main button. Arrow keys move, Esc closes. */
function RowMenu({ row, title, again, opens, rest, land }: { row: FailedRow; title: string; again: boolean; opens: boolean; rest?: boolean; land?: (() => void) | null | undefined }): React.JSX.Element {
  const { enqueue, writes, down, busy } = useBoard();
  const { item: i, behind } = row;
  const done = i.state === "done";
  const notes: [string, string | null][] = [["Report", i.links.report], ["Review", i.links.review ?? null], ["Log", i.links.log]];
  return (
    <Menu title={title}>
      {(act) => (
        <>
          <button type="button" role="menuitem" className={ITEM} onClick={act(() => { setLink({ t: i.key }); })}>
            <IconLayoutSidebarRight aria-hidden />
            Show details
          </button>
          {opens && (
            <button
              type="button"
              role="menuitem"
              className={ITEM}
              onClick={act(() => {
                if (done) void writes.seen([seenKey(i)]); // opening a done run is looking at it
                openRun(i.key);
              })}
            >
              <IconExternalLink aria-hidden />
              Open the run
            </button>
          )}
          {rest && <RestItems i={i} act={act} land={land} />}
          {again && (
            <button type="button" role="menuitem" disabled={down || busy} title={rest ? AFRESH : undefined} className={ITEM} onClick={act(() => { void enqueue(i.key); })}>
              <IconRefresh aria-hidden />
              Run again
            </button>
          )}
          {!done && (
            <button
              type="button"
              role="menuitem"
              disabled={down}
              title={`Moves it to History without opening it${behind.length > 0 ? `, with the ${plural(behind.length, "ticket")} waiting on it` : ""}`}
              className={ITEM}
              onClick={act(() => { void writes.seen(runsOf([row]).map(seenKey)); })}
            >
              <IconChecks aria-hidden />
              Set aside
            </button>
          )}
          {notes.map(([word, href]) =>
            href === null ? null : (
              <a key={word} role="menuitem" href={href} title={`Open the ${word.toLowerCase()} in Obsidian`} className={ITEM} onClick={act(() => undefined)}>
                <IconNotebook aria-hidden />
                {word}
              </a>
            ),
          )}
        </>
      )}
    </Menu>
  );
}

type Act = (fn: () => void) => () => void;

/** The three-dot menu. `children` gets `act`: it closes the menu, then does the thing. Arrow keys move, Esc closes. */
function Menu({ title, children }: { title: string; children: (act: Act) => React.ReactNode }): React.JSX.Element {
  const [open, setOpen] = useState(false);
  const act: Act = (fn) => () => {
    setOpen(false);
    fn();
  };
  const step = (ev: React.KeyboardEvent<HTMLDivElement>): void => {
    if (ev.key !== "ArrowDown" && ev.key !== "ArrowUp") return;
    ev.preventDefault();
    const all = [...ev.currentTarget.querySelectorAll<HTMLElement>("[role=menuitem]:not([disabled])")];
    const at = all.findIndex((x) => x === document.activeElement);
    all[(at + (ev.key === "ArrowDown" ? 1 : -1) + all.length) % all.length]?.focus();
  };
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button size="icon-sm" variant="ghost" aria-haspopup="menu" aria-label={`More for ${title}`} title="More">
          <IconDots aria-hidden />
        </Button>
      </PopoverTrigger>
      <PopoverContent role="menu" data-row-menu aria-label={`More for ${title}`} className="w-52 p-1" onKeyDown={step}>
        {children(act)}
      </PopoverContent>
    </Popover>
  );
}

/** What Finish it leaves to the menu besides Run again: Good enough for landed work, landing it as it is for kept work.
 * `land`: the list's own Land (null: it cannot land now); absent, Land again. */
function RestItems({ i, act, land }: { i: QueueItem; act: Act; land?: (() => void) | null | undefined }): React.JSX.Element | null {
  const { writes, down, busy } = useBoard();
  const close = useGoodEnough(i);
  if (hasLanded(i)) {
    return (
      <button type="button" role="menuitem" disabled={down || busy} title={GOOD_TITLE} className={ITEM} onClick={act(close)}>
        <IconCheck aria-hidden />
        Good enough, close it
      </button>
    );
  }
  if (!workKept(i)) return null;
  return (
    <button type="button" role="menuitem" disabled={down || busy || land === null} title={LAND_TITLE} className={ITEM} onClick={act(land ?? (() => { void writes.ticket("recheck", { key: i.key }, LANDS).then(say); }))}>
      <IconGitCommit aria-hidden />
      {land === undefined ? "Land again" : "Land"}
    </button>
  );
}

/** Finish it with the menu beside it, as the ticket panel shows them. */
export function FinishActions({ i, title }: { i: QueueItem; title: string }): React.JSX.Element {
  const { enqueue, down, busy } = useBoard();
  return (
    <div className="flex items-center gap-1">
      <FinishIt itemKey={i.key} size="sm" />
      <Menu title={title}>
        {(act) => (
          <>
            <RestItems i={i} act={act} />
            <button type="button" role="menuitem" disabled={down || busy} title={AFRESH} className={ITEM} onClick={act(() => { void enqueue(i.key); })}>
              <IconRefresh aria-hidden />
              Run again
            </button>
          </>
        )}
      </Menu>
    </div>
  );
}

const AFRESH = "Starts it as if new, with none of what the last tries were told";

/** One more try from the work that is there, told only what the review found missing or which check failed. */
export function FinishIt({ itemKey, size }: { itemKey: string; size: "xs" | "sm" }): React.JSX.Element {
  const { writes, down, busy } = useBoard();
  const [sending, setSending] = useState(false); // the hub reads the ticket and git before it answers
  return (
    <Button
      size={size}
      variant="brand"
      disabled={down || busy || sending}
      title="One more try on Opus from the work that is there, told only what is missing"
      onClick={() => {
        setSending(true);
        void writes.finish(itemKey).then(say).finally(() => { setSending(false); });
      }}
    >
      <IconPlayerTrackNext aria-hidden />
      {sending ? "Sending…" : "Finish it"}
    </Button>
  );
}

const GOOD_TITLE = "Closes the ticket with the commit that landed; what the review found missing stays in its comments";
const LAND_TITLE = "Its work is kept: rebase it, run its checks, land it and review it, without running the worker again";
const LANDS = "It lands again: its checks run now.";

/** Closes a ticket with the commit that landed. */
function useGoodEnough(i: Pick<QueueItem, "key" | "ended" | "commit">): () => void {
  const { writes } = useBoard();
  return () => {
    void writes
      .ticket("done", { key: i.key, text: "Good enough: its work landed and the owner closed it; the review's open items are in its comments.", commit: i.commit ?? undefined }, "Closed: its work stays as it landed.")
      .then((o) => {
        say(o);
        if (o.ok) void writes.seen([seenKey(i)]);
      });
  };
}

/**
 * A landed run's main button when there is nothing to finish: close the ticket with the commit that landed; what the review found missing stays in
 * its comments. Home and the ticket sheet both lead with it.
 */
export function GoodEnough({ i, size }: { i: Pick<QueueItem, "key" | "ended" | "commit">; size: "xs" | "sm" }): React.JSX.Element {
  const { down, busy } = useBoard();
  const close = useGoodEnough(i);
  return (
    <Button size={size} variant="brand" disabled={down || busy} title={GOOD_TITLE} onClick={close}>
      <IconCheck aria-hidden />
      Good enough, close it
    </Button>
  );
}

/** A run whose commit waits in its kept worktree: land it, without paying for its worker again. */
export function LandAgain({ itemKey, size }: { itemKey: string; size: "xs" | "sm" }): React.JSX.Element {
  const { writes, down, busy } = useBoard();
  return (
    <Button
      size={size}
      variant="brand"
      disabled={down || busy}
      title={LAND_TITLE}
      onClick={() => {
        void writes.ticket("recheck", { key: itemKey }, LANDS).then(say);
      }}
    >
      <IconGitCommit aria-hidden />
      Land again
    </Button>
  );
}

/** Rows per group, the group with the most first. */
export function groupBy<T>(rows: readonly T[], keyOf: (r: T) => string): [string, T[]][] {
  const by = new Map<string, T[]>();
  for (const r of rows) by.set(keyOf(r), [...(by.get(keyOf(r)) ?? []), r]);
  return [...by].sort(([a, x], [b, y]) => y.length - x.length || a.localeCompare(b));
}
