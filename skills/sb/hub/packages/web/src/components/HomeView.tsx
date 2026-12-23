/**
 * Home, the view a bare link opens (tickets 334, 347): one sentence on how the run is going, then the one list of what
 * waits for you, each thing once: finished but not landed, fell short, questions, accounts in trouble; then, folded with
 * their count, the tickets that need a decision and what landed. Above the list, the box for plain words. Last, finished work stuck on a branch.
 */
import { IconAlertTriangle, IconArrowRight, IconChecks, IconGitBranch, IconLock, IconPlayerPlay } from "@tabler/icons-react";
import { useEffect, useRef } from "react";
import type * as React from "react";
import { Button } from "@/components/ui/button";
import { folder, isScoped, plural, projOf, seenKey, tkey, type Waits } from "@/lib/board.ts";
import { READONLY } from "@/lib/api.ts";
import { homeOf, type Unlanded } from "@/lib/home.ts";
import { useNights } from "@/lib/hub.ts";
import { setLink, wantsList } from "@/lib/link.ts";
import { say } from "@/lib/notice.ts";
import { AskBox } from "./AskBox.tsx";
import { Empty, Fold, ProjectChips, SectionTitle, ToneIcon } from "./bits.tsx";
import { useBoard } from "./context.tsx";
import { DecideLine } from "./DecideLine.tsx";
import { groupBy, MarkSeen, RunList, RunSection } from "./EndedRuns.tsx";
import { QuestionCard, TakeDefaults } from "./QuestionCard.tsx";

export function HomeView({ w, projects }: { w: Waits; projects: readonly [string, number][] }): React.JSX.Element {
  const { state, scope, tickets, writes, down, busy } = useBoard();
  const nights = useNights();
  const h = homeOf(state, w, nights.data?.nights ?? null, scope);
  const list = useRef<HTMLDivElement>(null);
  // an old link to the list (?view=waits): go to it, again once what sits above and in it has loaded
  const loaded = tickets !== null && !nights.isPending;
  useEffect(() => {
    if (wantsList()) list.current?.scrollIntoView({ block: "start" });
  }, [loaded]);
  const trouble = w.signedOut.length + w.badWidgets.length;
  const nothing = h.runs.length + h.questions.length + h.decisions.length + trouble === 0;
  return (
    <div className="mx-auto flex w-full max-w-4xl flex-col gap-4 sm:gap-3" data-testid="home">
      <section aria-label="How the run is going" className="flex flex-col gap-1 rounded-xl border bg-card px-4 py-2.5 sm:flex-row sm:items-center sm:justify-between sm:gap-4">
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          <p data-testid="home-sentence" data-run={h.run} className="text-base font-medium text-balance">
            {h.sentence}
          </p>
          {h.quiet && <p className="text-sm text-muted-foreground">Nothing is running and nothing waits for you.</p>}
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-2">
          {h.run === "none" && (
            <Button size="sm" data-testid="home-start" disabled={down || busy} onClick={() => { void writes.night("POST /api/night/start", {}, "Run started."); }}>
              <IconPlayerPlay aria-hidden />
              Start a run
            </Button>
          )}
          <Button size="sm" variant="ghost" className="-ml-3 text-brand sm:ml-0" onClick={() => { setLink({ view: "run" }); }}>
            {h.run === "none" ? "Queue work in Run" : "See the run"}
            <IconArrowRight aria-hidden />
          </Button>
        </div>
      </section>

      {!READONLY && <AskBox />}

      <div ref={list} data-testid="home-list" className="flex scroll-mt-36 flex-col gap-4 sm:scroll-mt-20 sm:gap-3">
        <div className="flex flex-wrap items-center gap-2 empty:hidden">
          <div className="min-w-0 flex-1">
            <ProjectChips counts={projects} label="Projects with something waiting" />
          </div>
          {h.runs.length > 0 && (
            <Button
              variant="outline"
              size="xs"
              disabled={down}
              title="Moves every run listed here to History; nothing in the queue or the vault changes"
              onClick={() => { void writes.seen(h.runs.map(seenKey)).then(say); }}
            >
              <IconChecks aria-hidden />
              Mark all seen
            </Button>
          )}
        </div>
        {nothing && !h.quiet && <Empty>{isScoped(scope) ? "Nothing waits for you in this project." : "Nothing waits for you."}</Empty>}
        <RunSection id="unlanded" title="Finished but not landed" rows={h.unlanded} />
        <RunSection id="short" title={h.short.some((r) => r.item.state === "skipped") ? "Fell short or stopped" : "Fell short"} rows={h.short} />
        {h.questions.length > 0 && (
          <section aria-labelledby="questions-title" className="flex flex-col gap-2">
            <SectionTitle aside={<TakeDefaults />}>
              <span id="questions-title">Questions</span>
            </SectionTitle>
            <div className="grid gap-3 md:grid-cols-2">
              {h.questions.map(([id, q]) => (
                <QuestionCard key={id} id={id} q={q} />
              ))}
            </div>
          </section>
        )}
        {trouble > 0 && <Trouble w={w} />}
        {h.decisions.length > 0 && (
          <Folded id="decide" title="Tickets that need a decision" count={h.decisions.length}>
            <p className="pb-2 text-sm text-muted-foreground">Design questions no worker can settle. They wait days, not minutes, so the tab does not count them.</p>
            <div className="flex flex-col divide-y border-t">
              {groupBy(h.decisions, (t) => projOf(t.map)).map(([p, ts]) => (
                <Fold key={p} className="py-1.5" summary={<><span className="font-medium">{p}</span><span className="text-muted-foreground tabular-nums">{String(ts.length)}</span></>}>
                  <ul className="flex flex-col divide-y pb-2">
                    {ts.map((t) => (
                      <DecideLine key={tkey(t)} t={t} />
                    ))}
                  </ul>
                </Fold>
              ))}
            </div>
          </Folded>
        )}
        {h.landed.length > 0 && (
          <Folded id="landed" title="Landed" count={h.landed.length} note={h.look > 0 ? `${String(h.look)} ${h.look === 1 ? "needs" : "need"} your look` : undefined}>
            <div className="flex justify-end pb-1">
              <MarkSeen runs={h.landed.flatMap((r) => [r.item, ...r.behind])} title="Landed" />
            </div>
            <RunList rows={h.landed} />
          </Folded>
        )}
      </div>

      {h.stuck.length > 0 && <Stuck rows={h.stuck} />}
    </div>
  );
}

/** A section that starts shut: its title and count are the line that opens it. */
function Folded({ id, title, count, note, children }: { id: string; title: string; count: number; note?: string | undefined; children: React.ReactNode }): React.JSX.Element {
  return (
    <section aria-labelledby={`${id}-title`} data-testid={`home-${id}`} className="rounded-xl border bg-card px-4 py-1">
      <Fold
        summary={
          <>
            <h2 id={`${id}-title`} className="text-sm font-semibold">{title}</h2>
            <span className="text-xs text-muted-foreground tabular-nums">{String(count)}</span>
            {note !== undefined && <span className="ml-auto text-xs font-medium text-warn">{note}</span>}
          </>
        }
      >
        {children}
      </Fold>
    </section>
  );
}

/** Accounts signed out and widgets that fail: nothing to press here, but work stops on them. */
function Trouble({ w }: { w: Waits }): React.JSX.Element {
  return (
    <section aria-labelledby="trouble-title" className="flex flex-col gap-2">
      <SectionTitle>
        <span id="trouble-title">Accounts and projects</span>
      </SectionTitle>
      <ul className="flex flex-col divide-y rounded-xl border bg-card">
        {w.signedOut.map((n) => (
          <li key={`out-${n}`} className="flex items-center gap-3 px-4 py-2.5 text-sm">
            <ToneIcon icon={IconLock} tone="bad" label="signed out" />
            <span><span className="font-medium">{n}</span> is signed out: sign in again; until then it runs nothing.</span>
          </li>
        ))}
        {w.badWidgets.map((b) => (
          <li key={`w-${b.project}-${b.panel}-${b.label}`} className="flex items-center gap-3 px-4 py-2.5 text-sm">
            <ToneIcon icon={IconAlertTriangle} tone="bad" label="failing" />
            <span className="shrink-0 font-medium">{`${folder(b.project)} · ${b.label}`}</span>
            <span className="truncate text-muted-foreground">{b.value.slice(0, 160)}</span>
          </li>
        ))}
      </ul>
    </section>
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
