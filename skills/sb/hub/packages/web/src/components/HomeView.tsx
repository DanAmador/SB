/**
 * Home, the view a bare link opens (ticket 334): one sentence on how the run is going, what needs you (a line each with
 * its main button), what landed since you last looked with its pictures, and finished work stuck on a branch as a
 * count that opens the list. With nothing running and nothing waiting it says so and offers Start a run.
 */
import { IconAlertTriangle, IconArrowRight, IconBan, IconChecklist, IconChecks, IconCircleCheck, IconExternalLink, IconGitBranch, IconGitCommit, IconHelpCircle, IconLock, IconPlayerPlay, IconRefresh, IconX } from "@tabler/icons-react";
import type * as React from "react";
import type { QueueItem } from "@sb-hub/contract";
import { Button } from "@/components/ui/button";
import { ago, canTickAgain, folder, hm, itemProject, itemTitle, plainReason, plural, seenKey, type Waits } from "@/lib/board.ts";
import { homeOf, type Need, type Unlanded } from "@/lib/home.ts";
import { useNights } from "@/lib/hub.ts";
import { setLink } from "@/lib/link.ts";
import { say } from "@/lib/notice.ts";
import { canQueueAgain, itemStatus } from "@/lib/status.ts";
import { cn } from "@/lib/utils";
import { Empty, Fold, Pictures, SectionTitle, TicketTitle, ToneIcon } from "./bits.tsx";
import { useBoard } from "./context.tsx";
import { GoodEnough, LandAgain } from "./WaitsView.tsx";

/** Landed runs shown on Home; the rest are one click away in Waits for you. */
const LANDED_MAX = 8;

export function HomeView({ w }: { w: Waits }): React.JSX.Element {
  const { state, writes, down, busy } = useBoard();
  const nights = useNights();
  const h = homeOf(state, w, nights.data?.nights ?? null);
  const landed = h.landed.slice(0, LANDED_MAX);
  return (
    <div className="mx-auto flex w-full max-w-4xl flex-col gap-6" data-testid="home">
      <section aria-label="How the run is going" className="flex flex-col gap-2 rounded-xl border bg-card px-4 py-3">
        <p data-testid="home-sentence" data-run={h.run} className="text-base font-medium text-balance">
          {h.sentence}
        </p>
        {h.quiet && <p className="text-sm text-muted-foreground">Nothing is running and nothing waits for you.</p>}
        <div className="flex flex-wrap items-center gap-2">
          {h.run === "none" && (
            <Button size="sm" data-testid="home-start" disabled={down || busy} onClick={() => { void writes.night("POST /api/night/start", {}, "Run started."); }}>
              <IconPlayerPlay aria-hidden />
              Start a run
            </Button>
          )}
          <Button size="sm" variant="ghost" className="text-brand" onClick={() => { setLink({ view: "run" }); }}>
            {h.run === "none" ? "Queue work in Run" : "See the run"}
            <IconArrowRight aria-hidden />
          </Button>
        </div>
      </section>

      <section aria-labelledby="home-needs" className="flex flex-col gap-2">
        <SectionTitle
          aside={
            h.needs.length > 0 && (
              <Button size="xs" variant="ghost" onClick={() => { setLink({ view: "waits" }); }}>
                All in Waits for you
              </Button>
            )
          }
        >
          <span id="home-needs">Needs you</span>
          {h.needs.length > 0 && <span className="ml-2 text-xs font-normal text-muted-foreground tabular-nums">{` ${String(h.needs.length)}`}</span>}
        </SectionTitle>
        {h.needs.length === 0 ? (
          <Empty>Nothing needs you.</Empty>
        ) : (
          <ul className="flex flex-col divide-y rounded-xl border bg-card" data-testid="home-needs">
            {h.needs.map((n) => (
              <NeedLine key={needKey(n)} n={n} />
            ))}
          </ul>
        )}
      </section>

      <section aria-labelledby="home-landed" className="flex flex-col gap-2">
        <SectionTitle
          aside={
            h.landed.length > 0 && (
              <Button
                size="xs"
                variant="ghost"
                disabled={down}
                title="Moves these runs to History; nothing in the queue or the vault changes"
                onClick={() => { void writes.seen(h.landed.map(seenKey)).then(say); }}
              >
                <IconChecks aria-hidden />
                Mark all seen
              </Button>
            )
          }
        >
          <span id="home-landed">Landed since you last looked</span>
          {h.landed.length > 0 && <span className="ml-2 text-xs font-normal text-muted-foreground tabular-nums">{` ${String(h.landed.length)}`}</span>}
        </SectionTitle>
        {landed.length === 0 ? (
          <Empty>Nothing new has landed.</Empty>
        ) : (
          <ul className="flex flex-col divide-y rounded-xl border bg-card" data-testid="home-landed">
            {landed.map((i) => (
              <LandedLine key={seenKey(i)} i={i} />
            ))}
          </ul>
        )}
        {h.landed.length > LANDED_MAX && (
          <Button size="xs" variant="ghost" className="w-fit text-brand" onClick={() => { setLink({ view: "waits" }); }}>
            {`${String(h.landed.length - LANDED_MAX)} more in Waits for you`}
          </Button>
        )}
      </section>

      {h.stuck.length > 0 && <Stuck rows={h.stuck} />}
    </div>
  );
}

const needKey = (n: Need): string =>
  n.kind === "question" ? `q-${n.id}` : n.kind === "landed" || n.kind === "failed" ? `r-${seenKey(n.item)}` : n.kind === "signed-out" ? `a-${n.account}` : n.kind === "widget" ? `w-${n.project}-${n.label}` : "decide";

/** One thing that needs you: what it is in a line, and the one button that deals with it. */
function NeedLine({ n }: { n: Need }): React.JSX.Element {
  const { state, ix, writes, enqueue, down, busy } = useBoard();
  const off = down || busy;
  const row = (icon: React.ReactNode, text: React.ReactNode, buttons?: React.ReactNode): React.JSX.Element => (
    <li className="flex flex-wrap items-center gap-x-3 gap-y-1.5 px-4 py-2.5 text-sm">
      {icon}
      <div className="flex min-w-0 flex-[1_1_14rem] flex-col">{text}</div>
      {buttons !== undefined && <div className="flex flex-wrap items-center gap-1.5">{buttons}</div>}
    </li>
  );
  const openRun = (i: QueueItem): React.JSX.Element => (
    <Button size="xs" variant="outline" onClick={() => { void writes.seen([seenKey(i)]); setLink({ view: "history", run: i.key, pic: "" }); }}>
      <IconExternalLink aria-hidden />
      Open the run
    </Button>
  );
  switch (n.kind) {
    case "question":
      return row(
        <ToneIcon icon={IconHelpCircle} tone="brand" label="question" />,
        <span className="font-medium">{n.q}</span>,
        n.options.map((o) => (
          <Button key={o} size="xs" variant={o === n.fallback ? "brand" : "outline"} disabled={off} title={o === n.fallback ? "The answer it takes at its deadline" : undefined} onClick={() => { void writes.answer(n.id, o).then(say); }}>
            {o}
          </Button>
        )),
      );
    case "landed":
    case "failed": {
      const i = n.item;
      const t = ix.byKey.get(i.key);
      const st = itemStatus(i);
      const open = canTickAgain(i, ix); // its ticket is still open and nothing works on it
      return row(
        <ToneIcon icon={st.kind === "landed" ? IconGitCommit : st.kind === "stopped" ? IconBan : IconX} tone={st.tone} label={st.words} />,
        <>
          <div className="flex min-w-0 items-center gap-1">
            <TicketTitle itemKey={i.key} links={i.links} className="truncate">
              {itemTitle(i, t)}
            </TicketTitle>
          </div>
          <span className={cn("truncate text-xs", st.tone === "bad" ? "text-destructive" : "text-warn")} title={plainReason(i)}>
            {`${plainReason(i)} · ${ago(state.now, i.ended)}`}
          </span>
        </>,
        open && st.action === "good enough" ? (
          <>
            <GoodEnough i={i} size="xs" />
            {openRun(i)}
          </>
        ) : open && st.action === "land again" ? (
          <LandAgain itemKey={i.key} size="xs" />
        ) : open && canQueueAgain(i) ? (
          <Button size="xs" variant="brand" disabled={off} onClick={() => { void enqueue(i.key); }}>
            <IconRefresh aria-hidden />
            Run again
          </Button>
        ) : (
          openRun(i)
        ),
      );
    }
    case "signed-out":
      return row(<ToneIcon icon={IconLock} tone="bad" label="signed out" />, <span><span className="font-medium">{n.account}</span> is signed out: sign in again; until then it runs nothing.</span>);
    case "widget":
      return row(
        <ToneIcon icon={IconAlertTriangle} tone="bad" label="failing" />,
        <>
          <span className="font-medium">{`${folder(n.project)} · ${n.label}`}</span>
          <span className="truncate text-xs text-muted-foreground">{n.value.slice(0, 160)}</span>
        </>,
      );
    case "decide":
      return row(
        <ToneIcon icon={IconChecklist} tone="muted" label="tickets that need a decision" />,
        <span>{`${plural(n.tickets.length, "ticket")} ${n.tickets.length === 1 ? "waits" : "wait"} for a decision no worker can make.`}</span>,
        <Button size="xs" variant="outline" onClick={() => { setLink({ view: "waits" }); }}>
          See them
        </Button>,
      );
  }
}

/** A run that landed: its title, project, commit and age, its pictures as thumbnails, and Looks good. */
function LandedLine({ i }: { i: QueueItem }): React.JSX.Element {
  const { state, ix, writes } = useBoard();
  const t = ix.byKey.get(i.key);
  return (
    <li className="flex gap-3 px-4 py-2.5">
      <div className="pt-0.5">
        <ToneIcon icon={IconCircleCheck} tone="ok" label="done" />
      </div>
      <div className="flex min-w-0 flex-1 flex-col gap-1.5">
        <div className="flex items-baseline gap-2">
          <div className="flex min-w-0 flex-1 items-center gap-1">
            <TicketTitle itemKey={i.key} links={i.links} className="truncate">
              {itemTitle(i, t)}
            </TicketTitle>
          </div>
          <span className="shrink-0 text-xs text-muted-foreground" title={`landed at ${hm(i.ended ?? 0)}`}>
            {ago(state.now, i.ended)}
          </span>
        </div>
        <p className="flex min-w-0 items-baseline gap-1.5 text-xs text-muted-foreground">
          {itemProject(i, t)}
          {i.commit !== null && (
            <>
              {" · "}
              <IconGitCommit className="inline size-3.5 self-center" aria-hidden />
              <code className="font-mono">{i.commit.slice(0, 9)}</code>
            </>
          )}
        </p>
        <Pictures item={i} />
        <div className="flex flex-wrap items-center gap-1.5">
          <Button size="xs" variant="outline" onClick={() => { void writes.seen([seenKey(i)]); setLink({ view: "history", run: i.key, pic: "" }); }}>
            <IconExternalLink aria-hidden />
            Open the run
          </Button>
          <Button size="xs" variant="ghost" onClick={() => { void writes.seen([seenKey(i)]); }}>
            Looks good
          </Button>
        </div>
      </div>
    </li>
  );
}

/** Finished work whose commits never reached the session branch: a count that opens the list. */
function Stuck({ rows }: { rows: readonly Unlanded[] }): React.JSX.Element {
  return (
    <section aria-label="Finished work stuck on a branch" data-testid="home-stuck" className="rounded-xl border bg-card px-4 py-1.5">
      <Fold
        summary={
          <>
            <IconGitBranch className="size-4 shrink-0 text-warn" aria-hidden />
            <span className="font-medium">{`${plural(rows.length, "finished branch", "finished branches")} not on the session branch`}</span>
          </>
        }
      >
        <ul className="flex flex-col divide-y border-t pb-1">
          {rows.map((u) => (
            <li key={`${u.repo}:${u.branch}`} className="flex flex-wrap items-baseline gap-x-2 py-2 text-sm">
              <span className="font-medium">{u.ticket ?? u.branch}</span>
              <code className="font-mono text-xs text-muted-foreground">{u.branch}</code>
              <span className="text-xs text-muted-foreground">{`${folder(u.repo)} · ${plural(u.commits, "commit")} · ${u.reason}`}</span>
            </li>
          ))}
        </ul>
      </Fold>
    </section>
  );
}
