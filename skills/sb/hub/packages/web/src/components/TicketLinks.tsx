/**
 * The head of a ticket's panel: the minutes worked, large, how much of start to finish was not work, and the tickets
 * it needs and unblocks, across maps. A click on a row opens that ticket and moves the flow to it.
 */
import type * as React from "react";
import type { MapTicket, QueueItem } from "@sb-hub/contract";
import { Badge } from "@/components/ui/badge";
import { itemMapKey, itemTitle, projOf } from "@/lib/board.ts";
import { useMapRoute, useMapRoutes } from "@/lib/hub.ts";
import { setLink } from "@/lib/link.ts";
import { liveItems } from "@/lib/night.ts";
import { took } from "@/lib/nightGraph.ts";
import { collator, groupOf, nameOf } from "@/lib/nightGraphLayers.ts";
import { BADGE_TONE, type StatusTone } from "@/lib/status.ts";
import { workedMinutes } from "@/lib/work.ts";
import { useBoard } from "./context.tsx";

export interface RowBadge {
  words: string;
  tone: StatusTone;
}
interface Row {
  key: string;
  title: string;
  map: string;
  badge: RowBadge | null;
  minutes: number | null;
  /** Its queue item when it is in the run. */
  run: QueueItem | undefined;
}

const mapOf = (key: string): string => (key.includes("#") ? key.slice(0, key.lastIndexOf("#")) : "");

interface Props {
  itemKey: string;
  /** The ticket's last queue item, one cleared off the list too. */
  itemOf: (key: string) => QueueItem | null;
  /** The state as the panel's own badge says it. */
  badgeOf: (key: string, ticket: MapTicket | undefined, status: string | undefined) => RowBadge | null;
}

export function TicketLinks({ itemKey, itemOf, badgeOf }: Props): React.JSX.Element {
  const { state, ix, scope } = useBoard();
  // the run: what the flow draws, one item per key
  const run = new Map(liveItems(state.queue, state).map((i) => [i.key, i]));
  const own = mapOf(itemKey);
  const ownRoute = useMapRoute(own).data;
  const mine = ownRoute === undefined ? undefined : ownRoute.tickets.find((t) => `${own}#${String(t.num)}` === itemKey);
  const blockerMaps = mine === undefined ? [] : mine.blocked_by.map((b) => b.map);
  // the run's maps (the flow reads the same), and those of a ticket outside them that this one needs or unblocks
  const maps = [...new Set([
    ...(state.queue.maps ?? []),
    ...[...run.values()].filter((i) => i.kind === "ticket").map(itemMapKey),
    ...blockerMaps,
    ...[...ix.byKey.values()].filter((t) => t.blocked_by.some((b) => (typeof b === "number" ? `${t.map}#${String(b)}` : b) === itemKey)).map((t) => t.map),
    own,
  ])].filter((m) => m !== "");
  const routes = useMapRoutes(maps).flatMap((r) => (r.data === undefined ? [] : [r.data]));

  const tickets = new Map<string, MapTicket>(routes.flatMap((m) => m.tickets.map((t): [string, MapTicket] => [`${m.map}#${String(t.num)}`, t])));
  const named = new Map(routes.flatMap((m) => m.tickets.flatMap((t) => t.blocked_by.map((b): [string, { title: string; status: string }] => [`${b.map}#${String(b.num)}`, b]))));
  // today's map says what a ticket comes after; a map not read leaves what the item kept when it started
  const after = (key: string): string[] => {
    const known = tickets.get(key);
    if (known !== undefined) return known.blocked_by.flatMap((b) => (b.num === null ? [] : [`${b.map}#${String(b.num)}`]));
    const kept = run.get(key);
    return kept?.kind === "ticket" ? (kept.after ?? []) : [];
  };

  const row = (key: string): Row => {
    const ticket = tickets.get(key);
    const item = itemOf(key);
    const kept = run.get(key);
    return {
      key,
      title: ticket?.title ?? ix.byKey.get(key)?.title ?? (item !== null ? itemTitle(item, null) : (named.get(key)?.title ?? key)),
      map: mapOf(key),
      badge: badgeOf(key, ticket, named.get(key)?.status),
      minutes: workedMinutes(ticket, item, state.now),
      run: kept,
    };
  };
  const rows = (keys: readonly string[]): Row[] => [...new Set(keys)].filter((k) => k !== itemKey).sort(collator.compare).map(row);
  const needs = rows(after(itemKey));
  const unblocks = rows([...new Set([...tickets.keys(), ...run.keys()])].filter((k) => after(k).includes(itemKey)));

  const open = ({ key, map, run: item }: Row): void => {
    const project = item !== undefined ? groupOf(item).replace(/^jobs:/, "") : map;
    setLink({
      t: key,
      ...(item !== undefined && scope.map === "" && { fm: groupOf(item) }),
      // the sidebar's pick goes along, else the flow would not hold the ticket
      ...(scope.project !== "" && map !== "" && scope.project !== projOf(project) && { project: projOf(project) }),
      ...(scope.map !== "" && map !== "" && scope.map !== map && { map }),
    });
  };

  const list = (name: string, its: readonly Row[]): React.JSX.Element | null =>
    its.length === 0 ? null : (
      <section className="flex flex-col gap-1.5" aria-label={name}>
        <h3 className="text-xs font-medium text-muted-foreground">{name}</h3>
        <ul className="flex flex-col gap-1">
          {its.map((r) => (
            <li key={r.key}>
              <button type="button" data-key={r.key} className="flex w-full flex-col gap-1 rounded-lg border bg-card px-2.5 py-2 text-left hover:bg-muted" onClick={() => { open(r); }}>
                <span className="line-clamp-2 text-sm leading-snug">{r.title}</span>
                <span className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
                  {r.badge !== null && <Badge tone={BADGE_TONE[r.badge.tone]}>{r.badge.words}</Badge>}
                  {r.minutes !== null && <span className="tabular-nums">{took(r.minutes * 60)}</span>}
                  {r.map !== own && r.map !== "" && <span>{nameOf(r.map)}</span>}
                  {r.run === undefined && <span>not in this run</span>}
                </span>
              </button>
            </li>
          ))}
        </ul>
      </section>
    );

  return (
    <>
      <WorkTime ticket={tickets.get(itemKey)} item={itemOf(itemKey)} now={state.now} />
      {list("Needs", needs)}
      {list("Unblocks", unblocks)}
    </>
  );
}

/** Whole minutes, as said, so the three numbers add up; under one says one. Outside the component: the React compiler
 * fails on this arithmetic inside it. */
const wholeMinutes = (m: number): number => Math.max(1, Math.round(m));

function WorkTime({ ticket, item, now }: { ticket: MapTicket | undefined; item: QueueItem | null; now: number }): React.JSX.Element | null {
  const worked = workedMinutes(ticket, item, now);
  if (worked === null) return null;
  const work = wholeMinutes(worked);
  // start to end of the last try; a new try moves the start, so this can be shorter than the work
  const whole = item?.started != null && item.ended != null ? wholeMinutes((item.ended - item.started) / 60) : 0;
  return (
    <section className="flex flex-col gap-2" data-testid="work-time">
      <p className="flex items-baseline gap-2">
        <span className="text-3xl font-semibold tracking-tight tabular-nums">{took(work * 60)}</span>
        <span className="text-sm text-muted-foreground">of work</span>
      </p>
      {whole > work && (
        <>
          <div className="flex h-2 gap-0.5 overflow-hidden rounded-full" aria-hidden>
            <span className="bg-foreground" style={{ width: `${String((work / whole) * 100)}%` }} />
            <span className="flex-1 bg-muted-foreground/25" />
          </div>
          <p className="text-sm text-muted-foreground">{`${took(whole * 60)} from start to finish, so ${took((whole - work) * 60)} was checks, review and waiting.`}</p>
        </>
      )}
    </section>
  );
}
