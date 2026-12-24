/**
 * Run's Flow tab: the graph (the run's, or the picked map's) with one panel beside it. The panel lists the agents and
 * what each did; a click on any ticket, in the graph or in the list, turns it into that ticket's own panel, so a ticket
 * is reviewed with the graph still in view. The arrows step through what runs now. A narrow screen has no room beside
 * the graph: the agents fold above it and a ticket opens as a sheet.
 */
import { IconArrowLeft, IconChevronLeft, IconChevronRight, IconRobot } from "@tabler/icons-react";
import * as DialogPrimitive from "@radix-ui/react-dialog";
import { useMemo, useState } from "react";
import type * as React from "react";
import { Button } from "@/components/ui/button";
import { itemInScope, runRows } from "@/lib/board.ts";
import { crewOf, keysOfMember } from "@/lib/crew.ts";
import { useDockWide } from "@/lib/dock.ts";
import { setLink, useLink } from "@/lib/link.ts";
import { liveItems } from "@/lib/night.ts";
import { cn } from "@/lib/utils";
import { Crew } from "./Crew.tsx";
import { useBoard } from "./context.tsx";
import { MapView } from "./MapView.tsx";
import { NightGraph } from "./NightGraph.tsx";
import { TicketPanel } from "./TicketSheet.tsx";
import { TickedBar } from "./TicketTable.tsx";

export function FlowDesk(): React.JSX.Element {
  const { state, scope } = useBoard();
  const link = useLink();
  const wide = useDockWide();
  const [picked, setPicked] = useState<string | null>(null);
  const members = useMemo(() => crewOf(state, liveItems(state.queue, state).filter((i) => itemInScope(scope, i))), [state, scope]);
  const agent = members.find((m) => m.name === picked);
  const lit = useMemo(() => (agent === undefined ? null : keysOfMember(agent)), [agent]);
  if (scope.map !== "" && link.mv === "table") return <MapView map={scope.map} />;
  const crew = <Crew members={members} lit={agent?.name ?? null} onLit={setPicked} />;
  const graph = (
    <div className="flex min-w-0 flex-1 flex-col gap-4">
      {scope.map !== "" ? <MapView map={scope.map} lit={lit} /> : <NightGraph lit={lit} empty={<NoGraph />} />}
      {scope.map !== "" && <TickedBar />}
    </div>
  );
  if (!wide) {
    const busy = members.filter((m) => m.now.length > 0).length;
    return (
      <div className="flex flex-col gap-4">
        <details data-testid="crew-fold" className="group/crew rounded-xl border bg-card">
          <summary className="flex items-center gap-2 px-3 py-2.5 text-sm">
            <IconChevronRight className="size-4 shrink-0 transition-transform group-open/crew:rotate-90" aria-hidden />
            <IconRobot className="size-4 shrink-0 text-muted-foreground" aria-hidden />
            <span className="font-semibold">Agents</span>
            <span className="text-muted-foreground">{busy === 0 ? "none working now" : `${String(busy)} working now`}</span>
          </summary>
          <div className="border-t">{crew}</div>
        </details>
        {graph}
      </div>
    );
  }
  const ticket = link.t !== "" && !link.t.startsWith("p:") ? link.t : null;
  return (
    <div className="flex items-start gap-4">
      {graph}
      <aside aria-label="Agents and tickets" data-testid="flow-dock" className={cn("sticky top-[73px] flex min-h-96 w-96 shrink-0 flex-col overflow-hidden rounded-xl border bg-card", scope.map === "" ? "h-[calc(100dvh-16.5rem)]" : "h-[calc(100dvh-89px)]")}>
        {/* kept while a ticket is open, so going back finds the list as it was left */}
        <div className={cn("min-h-0 flex-1 overflow-y-auto", ticket !== null && "hidden")}>{crew}</div>
        {ticket !== null && <DockedTicket itemKey={ticket} />}
      </aside>
    </div>
  );
}

const NoGraph = (): React.JSX.Element => (
  <p className="rounded-xl border border-dashed px-4 py-10 text-center text-sm text-muted-foreground">Nothing has run or is queued here yet. Queue a ticket in the Queue tab and it shows up as a box.</p>
);

/** The ticket's panel inside the dock: a dialog that leaves the graph usable, so Escape closes it and a box switches it. */
function DockedTicket({ itemKey }: { itemKey: string }): React.JSX.Element {
  const { state, ix, scope } = useBoard();
  const running = runRows(state, ix).filter((r) => itemInScope(scope, r.item)).map((r) => r.item.key).toSorted();
  const at = running.indexOf(itemKey);
  const step = (by: 1 | -1): void => {
    const to = at < 0 ? (by === 1 ? 0 : running.length - 1) : (at + by + running.length) % running.length;
    const key = running[to];
    if (key !== undefined) setLink({ t: key });
  };
  const alone = running.length === 0 || (running.length === 1 && at === 0);
  return (
    <DialogPrimitive.Root open modal={false} onOpenChange={(o) => { if (!o) setLink({ t: "" }); }}>
      <DialogPrimitive.Content
        aria-describedby={undefined}
        data-docked=""
        data-testid="docked-ticket"
        onInteractOutside={(ev) => { ev.preventDefault(); }}
        className="flex min-h-0 flex-1 flex-col outline-none"
      >
        <div className="flex h-11 shrink-0 items-center gap-1 border-b px-2">
          <Button variant="ghost" size="sm" onClick={() => { setLink({ t: "" }); }}>
            <IconArrowLeft aria-hidden />
            Agents
          </Button>
          {!alone && (
            <div role="group" aria-label="Running tickets" className="ml-auto flex items-center gap-1 text-xs text-muted-foreground">
              <span className="tabular-nums">{at < 0 ? `${String(running.length)} running` : `Running ${String(at + 1)} of ${String(running.length)}`}</span>
              <Button variant="ghost" size="icon-sm" aria-label="Previous running ticket" title="Previous running ticket" onClick={() => { step(-1); }}>
                <IconChevronLeft aria-hidden />
              </Button>
              <Button variant="ghost" size="icon-sm" aria-label="Next running ticket" title="Next running ticket" onClick={() => { step(1); }}>
                <IconChevronRight aria-hidden />
              </Button>
            </div>
          )}
        </div>
        <div key={itemKey} className="min-h-0 flex-1 overflow-y-auto">
          <TicketPanel itemKey={itemKey} />
        </div>
      </DialogPrimitive.Content>
    </DialogPrimitive.Root>
  );
}
