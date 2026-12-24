/**
 * The agents of the run, beside its graph: each one's program, what it works on now and what it is doing there, and the
 * tickets it worked on and reviewed. A ticket opens in the same place; an agent's button lights its boxes in the graph.
 */
import { IconBan, IconChevronRight, IconCircleCheck, IconCircleDashed, IconFocus2, IconGitCommit, IconHourglass, IconLoader2, IconMessages, IconRobot, IconX, type Icon } from "@tabler/icons-react";
import { useState } from "react";
import type * as React from "react";
import type { QueueItem } from "@sb-hub/contract";
import { itemTitle, plural, sessionOf } from "@/lib/board.ts";
import { agentLabel, tookPart, type Member, type Work } from "@/lib/crew.ts";
import { useTrail } from "@/lib/hub.ts";
import { setLink } from "@/lib/link.ts";
import { liveLine, took } from "@/lib/nightGraph.ts";
import { long } from "@/lib/now.ts";
import { itemStatus, type StatusKind } from "@/lib/status.ts";
import { cn } from "@/lib/utils";
import { ToneIcon } from "./bits.tsx";
import { useBoard } from "./context.tsx";

const STATUS_ICON: Readonly<Record<StatusKind, Icon>> = {
  done: IconCircleCheck, landed: IconGitCommit, running: IconLoader2, asks: IconMessages, checking: IconHourglass, waiting: IconHourglass, next: IconCircleDashed, short: IconX, stopped: IconBan,
};
/** How many finished tickets an agent shows before Show all. */
const SHOWN = 5;
const ROW = "flex w-full min-w-0 items-start gap-2 rounded-md px-2 py-1.5 text-left text-sm hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none";
const open = (key: string): void => { setLink({ t: key }); };

export function Crew({ members, lit, onLit }: { members: readonly Member[]; lit: string | null; onLit: (name: string | null) => void }): React.JSX.Element {
  const on = members.filter(tookPart);
  const idle = members.filter((m) => !tookPart(m));
  const busy = on.filter((m) => m.now.length > 0).length;
  return (
    <section aria-label="Agents" data-testid="crew" className="flex flex-col">
      <h2 className="flex items-baseline gap-2 border-b px-4 py-3 text-sm font-semibold">
        Agents
        <span className="text-xs font-normal text-muted-foreground">{busy === 0 ? "none working now" : `${String(busy)} working now`}</span>
      </h2>
      {on.length === 0 && <p className="px-4 py-3 text-sm text-muted-foreground">No agent has worked in this run yet.</p>}
      <ul className="flex flex-col divide-y">
        {on.map((m) => <Agent key={m.name} m={m} lit={lit === m.name} onLit={onLit} />)}
      </ul>
      {idle.length > 0 && (
        <p data-testid="crew-idle" className="border-t px-4 py-3 text-xs text-muted-foreground">
          {`No part in this run: ${idle.map((m) => (m.away === null ? agentLabel(m.name) : `${agentLabel(m.name)} (${m.away})`)).join(", ")}`}
        </p>
      )}
    </section>
  );
}

function Agent({ m, lit, onLit }: { m: Member; lit: boolean; onLit: (name: string | null) => void }): React.JSX.Element {
  const [all, setAll] = useState(false);
  const name = agentLabel(m.name);
  const did = all ? m.did : m.did.slice(0, SHOWN);
  const parts = [m.now.length > 0 ? `${String(m.now.length)} running` : "", m.reviewing.length > 0 ? `reviewing ${String(m.reviewing.length)}` : "", m.away ?? ""].filter(Boolean);
  return (
    <li data-testid="crew-agent" data-agent={m.name} className={cn("flex flex-col gap-1 px-2 py-3", lit && "bg-brand-soft/40")}>
      <div className="flex items-start gap-2 px-2">
        <IconRobot className={cn("mt-0.5 size-4 shrink-0", m.now.length > 0 ? "text-brand" : "text-muted-foreground")} aria-hidden />
        <div className="min-w-0 flex-1">
          <h3 className="truncate text-sm font-semibold">
            {name}
            {m.program !== "" && <span className="ml-1.5 text-xs font-normal text-muted-foreground">{m.program}</span>}
          </h3>
          <p className="text-xs text-muted-foreground">{parts.length === 0 ? "idle" : parts.join(" · ")}</p>
        </div>
        <button
          type="button"
          aria-pressed={lit}
          title={lit ? "Show every agent's tickets in the graph again" : `Show only ${name}'s tickets in the graph`}
          onClick={() => { onLit(lit ? null : m.name); }}
          className={cn("hidden h-7 shrink-0 items-center gap-1 rounded-full border px-2.5 text-xs focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none md:inline-flex", lit ? "border-foreground bg-foreground text-background" : "text-muted-foreground hover:text-foreground")}
        >
          <IconFocus2 className="size-3.5" aria-hidden />
          Highlight
          <span className="sr-only">{` ${name}'s tickets`}</span>
        </button>
      </div>
      {m.now.length > 0 && (
        <ul aria-label={`${name} works on`}>
          {m.now.map((w) => <li key={w.key}><NowRow w={w} /></li>)}
        </ul>
      )}
      {m.did.length > 0 && (
        <>
          <h4 className="px-2 pt-1 text-xs text-muted-foreground">{`Worked on ${plural(m.did.length, "ticket")}`}</h4>
          <ul aria-label={`${name} worked on`}>
            {did.map((w) => <li key={w.key}><DidRow w={w} /></li>)}
          </ul>
          {m.did.length > SHOWN && (
            <button type="button" aria-expanded={all} onClick={() => { setAll(!all); }} className="self-start rounded-md px-2 py-1 text-xs text-brand hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none">
              {all ? "Show fewer" : `Show all ${String(m.did.length)}`}
            </button>
          )}
        </>
      )}
      {m.reviewing.length + m.reviewed.length > 0 && <Reviewed name={name} items={[...m.reviewing, ...m.reviewed]} />}
    </li>
  );
}

function NowRow({ w }: { w: Work }): React.JSX.Element {
  const { state, ix } = useBoard();
  const trail = useTrail(sessionOf(w.item)).data;
  const line = liveLine(w.item, trail?.actions ?? [], state.now, state.queue.agent);
  // before its first action the line is the hub's "running on <agent>", which the agent's own heading says already
  const live = line?.words.startsWith("running on ") === true ? null : line;
  const meta = [w.model ?? "", w.item.started == null ? "" : long(state.now - w.item.started), w.item.tries > 0 ? `try ${String(w.item.tries + 1)}` : ""].filter(Boolean).join(" · ");
  return (
    <button type="button" data-key={w.key} onClick={() => { open(w.key); }} className={ROW}>
      <ToneIcon icon={IconLoader2} tone="brand" label="running" spin />
      <span className="min-w-0 flex-1">
        <span className="line-clamp-2 font-medium">{itemTitle(w.item, ix.byKey.get(w.key))}</span>
        <span className="block text-xs text-muted-foreground tabular-nums">{meta}</span>
        {live !== null && (
          <span className={cn("flex gap-1 text-xs", live.old ? "text-warn" : "text-muted-foreground")} title={live.words}>
            <span className="truncate">{live.words}</span>
            {live.age !== "" && <span className="shrink-0">{`· ${live.age}`}</span>}
          </span>
        )}
      </span>
    </button>
  );
}

function DidRow({ w }: { w: Work }): React.JSX.Element {
  const { ix } = useBoard();
  const st = itemStatus(w.item);
  const meta = [w.model ?? "", w.secs === null ? "" : took(w.secs), w.tries > 1 ? `${String(w.tries)} tries` : "", w.end].filter(Boolean).join(" · ");
  return (
    <button type="button" data-key={w.key} onClick={() => { open(w.key); }} className={ROW}>
      <ToneIcon icon={STATUS_ICON[st.kind]} tone={st.tone} label={`now ${st.words}`} />
      <span className="min-w-0 flex-1">
        <span className="line-clamp-2">{itemTitle(w.item, ix.byKey.get(w.key))}</span>
        <span className="block truncate text-xs text-muted-foreground" title={meta}>{meta}</span>
      </span>
    </button>
  );
}

function Reviewed({ name, items }: { name: string; items: readonly QueueItem[] }): React.JSX.Element {
  const { ix } = useBoard();
  return (
    <details className="group/rev">
      <summary className="flex w-fit items-center gap-1 rounded-md px-2 py-1 text-xs text-muted-foreground hover:text-foreground">
        <IconChevronRight className="size-3.5 transition-transform group-open/rev:rotate-90" aria-hidden />
        {`Reviewed ${plural(items.length, "ticket")}`}
      </summary>
      <ul aria-label={`${name} reviewed`}>
        {items.map((i) => {
          const st = itemStatus(i);
          return (
            <li key={i.key}>
              <button type="button" data-key={i.key} onClick={() => { open(i.key); }} className={ROW}>
                <ToneIcon icon={STATUS_ICON[st.kind]} tone={st.tone} label={i.state === "review" ? "in review now" : st.words} />
                <span className="line-clamp-2 min-w-0 flex-1">{itemTitle(i, ix.byKey.get(i.key))}</span>
              </button>
            </li>
          );
        })}
      </ul>
    </details>
  );
}
