/** The tickets a worker finished that are in their checks or wait for their review, a group per map with its review button. */
import type * as React from "react";
import type { QueueItem } from "@sb-hub/contract";
import { itemMapKey, mapTitle, plural } from "@/lib/board.ts";
import { Fold, SectionTitle } from "./bits.tsx";
import { useBoard } from "./context.tsx";
import { CheckLine, runningOf } from "./NowRunning.tsx";
import { MapReview } from "./RunControls.tsx";

/** More tickets than this and each map folds its own: the maps and their review buttons stay on one screen. */
const LONG = 8;

export function InChecks(): React.JSX.Element | null {
  const { state, ix, scope, tickets } = useBoard();
  const { between } = runningOf(state, ix, scope);
  if (between.length === 0) return null;
  const maps = new Map<string, QueueItem[]>();
  for (const i of between) maps.set(itemMapKey(i), [...(maps.get(itemMapKey(i)) ?? []), i]);
  const nameOf = (map: string, first: QueueItem | undefined): string => {
    const t = tickets?.find((x) => x.map === map);
    return t !== undefined ? mapTitle(t) : first?.kind === "ticket" && first.map_title ? first.map_title : map || "Jobs";
  };
  return (
    <section aria-labelledby="checks-title" data-testid="run-checks" className="flex flex-col gap-1">
      <SectionTitle>
        <span id="checks-title">Finished, in checks or review</span>
        <span className="ml-2 font-normal text-muted-foreground tabular-nums">{between.length}</span>
      </SectionTitle>
      <div className="flex flex-col gap-3">
        {[...maps].map(([map, its]) => {
          const name = nameOf(map, its[0]);
          return (
            <section key={map} aria-label={name} data-testid="map-frame" className="flex flex-col gap-2 rounded-xl border bg-card px-4 py-3">
              <h3 className="text-sm font-semibold">{name}</h3>
              {map !== "" && <MapReview map={map} />}
              <Fold defaultOpen={between.length <= LONG} summary={<span className="text-muted-foreground">{plural(its.length, "ticket")}</span>}>
                <ul aria-label={`In checks: ${name}`} className="-mx-2 flex flex-col">
                  {its.map((i) => <CheckLine key={i.key} item={i} />)}
                </ul>
              </Fold>
            </section>
          );
        })}
      </div>
    </section>
  );
}
