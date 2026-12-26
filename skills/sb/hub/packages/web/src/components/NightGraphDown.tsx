/**
 * The run's graph, what Everything (or a project) shows where a map's own graph would. It opens on a card per map with
 * arrows between them (lib/mapCards.ts); a card opens that map's tickets: a row per step, each ticket below what it
 * waits for, its times on its box (lib/nightGraphLayers.ts). A dashed tag on a box names the other map it is linked
 * to and opens it. The open map is the link's `fm`. With the Vertical
 * setting it is a timeline instead: oldest at the top, the now line, the rows still to come dashed, one Done box.
 * Map chips above it show or hide each map. Below 768 px it is a list grouped by map. It reads the queue the page
 * already polls, so a box changes in place when its ticket does.
 */
import { IconArrowLeft, IconArrowUpRight, IconChevronDown, IconChevronRight, IconFilter, IconFlag, IconFocus2, IconFocusCentered, IconLoader2, IconRobot, IconStack2, IconTopologyStar3 } from "@tabler/icons-react";
import { Background, BaseEdge, Controls, Handle, MarkerType, MiniMap, Panel, Position, ReactFlow, useReactFlow, useStore, type Edge, type EdgeProps, type Node, type NodeProps, type ReactFlowInstance } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { useEffect, useMemo, useRef, useState } from "react";
import type * as React from "react";
import type { MapTicket } from "@sb-hub/contract";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { agentLabel, workerOf } from "@/lib/crew.ts";
import { useMapRoutes } from "@/lib/hub.ts";
import { setLink, useLink } from "@/lib/link.ts";
import { liveItems } from "@/lib/night.ts";
import { NODE_H, NODE_W, type MapNode } from "@/lib/map.ts";
import { atOnceOf, CLOCK_W, DONE_ID, focusOf, frozenInfo, HEAD, infoOf, nightGraph, spanOf, stageTip, type NightBox, type NightDone, type NightFold, type NightFoldable, type NightFrame, type NightMemo } from "@/lib/nightGraph.ts";
import { roundedPath, chainOf, type Point } from "@/lib/layers.ts";
import { mapCardGraph, nearCards, CARD_H, CARD_W, type MapCard, type MapEdge } from "@/lib/mapCards.ts";
import { groupOf, LAYER_H, layerGraph, STEP_W, TAG_ASIDE, TAG_DOWN, TAG_H, TAG_UP, type LayerBox, type LayerEdge, type LayerStep, type LayerTag } from "@/lib/nightGraphLayers.ts";
import { useGraphLayout } from "@/lib/layout.ts";
import { useWheelZoom } from "@/lib/wheel.ts";
import { cn } from "@/lib/utils";
import { itemInScope, itemProject } from "@/lib/board.ts";
import { ProjectChips, ScrollRow, tally } from "./bits.tsx";
import { Apart, Card, CARD_HANDLES, type CardData } from "./MapCards.tsx";
import { Box, StateGlyph, TONE, useWide, type Data } from "./MapView.tsx";
import { useNow } from "./QuestionCard.tsx";
import { useBoard } from "./context.tsx";
import { Follow, pickedClass } from "./graphPick.tsx";
import type { NightGraphProps } from "./NightGraph.tsx";

/** The queue item as the map graph's node: the same box, drawn by the same code. */
function nodeOf(b: NightBox, w: number, h: number): MapNode {
  const item = b.item;
  const num = Number(/#(\d+)$/.exec(b.id)?.[1] ?? 0);
  const ticket: MapTicket = {
    num, title: b.title, type: item.kind === "job" ? "other" : "task", status: "open", state: "ready", why: "", priority: null, tier: "", place: b.place,
    last_run: null, blocked_by: [], file: "", links: item.links,
  };
  return { id: b.id, ticket, title: b.title, state: b.state, other: b.map, x: 0, y: 0, w, h };
}

interface TextData extends Record<string, unknown> {
  text: string;
  now?: boolean;
}
/** A row's clock time, at its left. */
function Clock({ data }: NodeProps<Node<TextData>>): React.JSX.Element {
  return (
    <div className={cn("flex size-full items-center text-xs whitespace-nowrap tabular-nums", data.now === true ? "font-semibold text-brand" : "text-muted-foreground")}>{data.text}</div>
  );
}
interface FrameData extends Record<string, unknown> {
  text: string;
  ids: string[];
}
/**
 * A project's column as one framed group behind its boxes: its name and box count on top, and a button that fits the
 * view to just that column. The frame lets clicks through to the boxes; only its label takes them.
 */
function Head({ data }: NodeProps<Node<FrameData>>): React.JSX.Element {
  const rf = useReactFlow();
  return (
    <div className="size-full rounded-xl border border-dashed border-muted-foreground/30 bg-muted/25">
      <div className="pointer-events-auto flex h-9 items-center gap-2 px-3 text-sm">
        <span className="truncate font-semibold">{data.text}</span>
        <span className="text-xs text-muted-foreground tabular-nums">{data.ids.length}</span>
        <button
          type="button"
          aria-label={`Fit ${data.text} in view`}
          title="Fit this project in view"
          onClick={() => { void rf.fitView({ nodes: data.ids.map((id) => ({ id })), padding: 0.15, duration: 300 }); }}
          className="ml-auto inline-flex size-6 items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
        >
          <IconFocus2 className="size-3.5" aria-hidden />
        </button>
      </div>
    </div>
  );
}
/** The now line, across every column. */
function Now(): React.JSX.Element {
  return (
    <div className="relative size-full" aria-hidden>
      <div className="absolute inset-x-0 top-1/2 border-t-2 border-brand" />
    </div>
  );
}
interface DoneData extends Record<string, unknown> {
  d: NightDone;
}
/** Where every project's last ticket points: finished out of the night's total. */
function Done({ data }: NodeProps<Node<DoneData>>): React.JSX.Element {
  return (
    <>
      <Handle type="target" position={Position.Top} isConnectable={false} className="!pointer-events-none !opacity-0" />
      <div data-testid="night-done" className="flex size-full flex-col justify-center gap-0.5 rounded-lg border-2 border-foreground bg-card px-3 text-sm">
        <span className="flex items-center gap-1.5 font-semibold">
          <IconFlag className="size-4" aria-hidden />
          Done
        </span>
        <span className="text-xs text-muted-foreground tabular-nums">{data.d.line}</span>
      </div>
    </>
  );
}
interface FoldData extends Record<string, unknown> {
  f: NightFold;
  open: (map: string) => void;
}
/** A map's queued tickets as one box: its name, how many wait, and the first to start. A click shows them one by one. */
function Fold({ data }: NodeProps<Node<FoldData>>): React.JSX.Element {
  const { f } = data;
  return (
    <>
      <Handle type="target" position={Position.Top} isConnectable={false} className="!pointer-events-none !opacity-0" />
      <button
        type="button"
        data-testid="night-fold"
        aria-expanded={false}
        aria-label={`${f.title}: ${String(f.count)} queued, next ${f.next}. Show them`}
        title={`Show the ${String(f.count)} queued tickets of ${f.title}`}
        onClick={() => { data.open(f.map); }}
        className="relative flex size-full flex-col justify-between rounded-lg border-2 border-dashed border-border bg-muted/40 px-2.5 py-1.5 text-left text-xs shadow-sm hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:outline-none"
        style={{ borderLeftColor: f.hue, borderLeftWidth: 6, borderLeftStyle: "solid" }}
      >
        <span className="flex items-start gap-1.5">
          <IconStack2 className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" aria-hidden />
          <span className="line-clamp-2 leading-snug font-semibold">{f.title}</span>
        </span>
        <span className="flex items-center gap-1.5 text-[10px] leading-none text-muted-foreground">
          <span className="shrink-0 rounded-full bg-foreground/10 px-1.5 py-0.5 font-semibold text-foreground tabular-nums">{f.count} queued</span>
          <span className="truncate">Next: {f.next}</span>
          <IconChevronRight className="ml-auto size-3 shrink-0" aria-hidden />
        </span>
      </button>
      <Handle type="source" position={Position.Bottom} isConnectable={false} className="!pointer-events-none !opacity-0" />
    </>
  );
}
interface RunData extends Data {
  /** The agent of its newest try, and the model it ran. */
  worker?: { readonly name: string; readonly model: string | null } | null;
}
/** One step's row behind its boxes: its number, when it ran and how much of it is done, at the frame's left. */
function Step({ data }: NodeProps<Node<{ s: LayerStep }>>): React.JSX.Element {
  const { s } = data;
  return (
    <div data-testid="night-step" className="flex size-full flex-col justify-center gap-0.5 rounded-lg bg-foreground/5 px-4 text-xs text-muted-foreground tabular-nums">
      <span className="text-sm font-semibold text-foreground">{s.name}</span>
      {s.times.map((t) => <span key={t} className="whitespace-nowrap">{t}</span>)}
      <span className="whitespace-nowrap">{`${String(s.done)} of ${String(s.total)} done`}</span>
    </div>
  );
}
/** An arrow on the way the layout found for it: down, sideways between two rows, down again. */
function Way({ id, data, style, markerStart, markerEnd }: EdgeProps<Edge<{ points: Point[] }>>): React.JSX.Element {
  return <BaseEdge id={id} path={roundedPath(data?.points ?? [])} {...(style && { style })} {...(markerStart !== undefined && { markerStart })} {...(markerEnd !== undefined && { markerEnd })} />;
}
/** A box's own lines in the steps: its map, then its times and its agent (a running one's live line names it). */
function About({ b, worker }: { b: LayerBox; worker: RunData["worker"] }): React.JSX.Element {
  return (
    <>
      {b.mapTitle !== "" && (
        <span className="flex items-center gap-1 text-[10px] leading-3 opacity-80">
          <span className="size-1.5 shrink-0 rounded-full" style={{ backgroundColor: b.hue }} aria-hidden />
          <span className="truncate">{b.mapTitle}</span>
        </span>
      )}
      <span className="flex items-center gap-1 text-[10px] leading-3 tabular-nums">
        {b.time !== "" && <span data-testid="box-time" className="shrink-0 font-medium">{b.time}</span>}
        {worker != null && b.item.state !== "running" && <span data-testid="box-agent" className="truncate opacity-80">{[agentLabel(worker.name), worker.model].filter(Boolean).join(" · ")}</span>}
      </span>
    </>
  );
}
/** The box every graph draws, with the agent that works (or worked) on it on its top edge. */
function RunBox(p: NodeProps<Node<RunData>>): React.JSX.Element {
  const w = p.data.worker ?? null;
  return (
    <>
      <Box {...p} />
      {w !== null && p.data.about === undefined && (
        <span data-testid="box-agent" className={cn("pointer-events-none absolute -top-2.5 right-2 inline-flex h-5 max-w-[80%] items-center gap-1 rounded-full border bg-card px-1.5 text-[11px] leading-none text-foreground", p.data.dim === true && "opacity-25")}>
          <IconRobot className="size-3 shrink-0" aria-hidden />
          <span className="truncate">{[agentLabel(w.name), w.model].filter(Boolean).join(" · ")}</span>
        </span>
      )}
    </>
  );
}
/** The other map a ticket comes from or leads to, with a short dashed arrow into the ticket or out of it; a click opens that map with the linked ticket picked. */
function Tag({ data }: NodeProps<Node<{ t: LayerTag; dim: boolean; open: (t: LayerTag) => void }>>): React.JSX.Element {
  const { t } = data;
  const from = t.side === "from";
  const word = from ? "From" : "To";
  return (
    <div className={cn("relative flex size-full items-center", data.dim && "opacity-25")}>
      <svg aria-hidden className="pointer-events-none absolute top-0 left-0 overflow-visible text-muted-foreground" width={1} height={1} fill="none" stroke="currentColor" strokeWidth={1.5}>
        {/* from: down into the box's left corner; to: down out of the box's middle, then across */}
        <path d={from ? `M10 ${String(TAG_H)}V${String(TAG_UP - 5)}` : `M${String(-TAG_ASIDE)} ${String(-TAG_DOWN)}V${String(TAG_H / 2)}H-5`} strokeDasharray="4 3" />
        <path d={from ? `M6 ${String(TAG_UP - 6)}L10 ${String(TAG_UP)}L14 ${String(TAG_UP - 6)}z` : `M-6 ${String(TAG_H / 2 - 4)}L0 ${String(TAG_H / 2)}L-6 ${String(TAG_H / 2 + 4)}z`} fill="currentColor" stroke="none" />
      </svg>
      <button
        type="button"
        data-testid="map-tag"
        title={t.hover}
        aria-label={`${word} ${t.name}${t.more > 0 ? ` and ${String(t.more)} more` : ""}: open it`}
        onClick={() => { data.open(t); }}
        className="nopan pointer-events-auto inline-flex h-full max-w-full items-center gap-1 rounded-md border border-dashed border-muted-foreground/60 bg-card px-1.5 text-[11px] leading-none text-muted-foreground hover:border-foreground hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
      >
        <span className="truncate">{`${word} ${t.name}`}</span>
        {t.more > 0 && <span className="shrink-0 font-semibold">{`+${String(t.more)}`}</span>}
      </button>
    </div>
  );
}
const nodeTypes = { tag: Tag, box: RunBox, clock: Clock, head: Head, now: Now, done: Done, fold: Fold, step: Step, card: Card, apart: Apart };
const edgeTypes = { way: Way };
/** Where a step's box takes and gives its arrows, said outright: they draw at once, before any box is measured. */
const HANDLES = [
  { type: "target" as const, position: Position.Top, x: NODE_W / 2, y: 0, width: 1, height: 1 },
  { type: "source" as const, position: Position.Bottom, x: NODE_W / 2, y: LAYER_H, width: 1, height: 1 },
];
/** A row's name at the graph's left edge, in the gap above the row, once its own label has scrolled out on that side. */
function StepNames({ steps }: { steps: readonly LayerStep[] }): React.JSX.Element {
  const [x, y, zoom] = useStore((s) => s.transform);
  const height = useStore((s) => s.height);
  const left = -x / zoom;
  return (
    <div aria-hidden className="pointer-events-none absolute inset-0 z-4 overflow-hidden">
      {steps.filter((s) => s.x + STEP_W / 2 < left && s.x + s.w > left && s.y * zoom + y > 0 && s.y * zoom + y < height).map((s) => (
        <span key={s.id} data-testid="step-name" className="absolute left-1 rounded bg-foreground px-1.5 text-[11px] leading-4 whitespace-nowrap text-background tabular-nums" style={{ top: s.y * zoom + y - 18 }}>
          <span className="font-semibold">{s.name}</span>
          {s.times.length > 0 && ` · ${s.times.join(" ")}`}
        </span>
      ))}
    </div>
  );
}
/** Centres again as each map's links come in, which moves boxes to their steps; not once the owner has moved the view. */
function Recentre({ read, moved, centre }: { /** How many maps have been read. */ read: number; moved: React.RefObject<boolean>; centre: (rf: ReactFlowInstance) => void }): null {
  const rf = useReactFlow();
  const last = useRef(centre);
  useEffect(() => { last.current = centre; }, [centre]);
  useEffect(() => {
    // after the graph has taken the new boxes
    const t = setTimeout(() => { if (!moved.current) last.current(rf); }, 50);
    return () => { clearTimeout(t); };
  }, [read, moved, rf]);
  return null;
}

/** One switch per map with two or more queued tickets: folded into one box, or shown one by one. */
function FoldChips({ maps, toggle }: { maps: readonly NightFoldable[]; toggle: (map: string) => void }): React.JSX.Element {
  return (
    <ScrollRow label="Queued" className="flex-wrap text-xs">
      <span className="px-1 font-semibold text-muted-foreground">Queued</span>
      {maps.map((m) => (
        <button
          key={m.map}
          type="button"
          aria-pressed={m.open}
          title={m.open ? `Fold the ${String(m.count)} queued tickets of ${m.title} into one box` : `Show the ${String(m.count)} queued tickets of ${m.title}`}
          onClick={() => { toggle(m.map); }}
          className="inline-flex h-7 shrink-0 items-center gap-1.5 rounded-full border bg-card pr-2.5 pl-2 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
        >
          {m.open ? <IconChevronDown className="size-3.5" aria-hidden /> : <IconChevronRight className="size-3.5" aria-hidden />}
          <span className="size-2.5 rounded-full" style={{ backgroundColor: m.hue }} aria-hidden />
          <span className="max-w-40 truncate">{m.title}</span>
          <span className="text-muted-foreground tabular-nums">{m.count}</span>
        </button>
      ))}
    </ScrollRow>
  );
}

/** One chip per map (spans, not list rows, so j and k skip them): pressed shows it, unpressed hides it with its arrows; the arrow opens the map's own graph. */
function Chips({ frames, hide, fit }: { frames: readonly NightFrame[]; hide: (map: string) => void; fit?: (project: string) => void }): React.JSX.Element {
  // grouped by project, each group led by the project's name
  const projectOf = (f: NightFrame): string => (f.map === "" ? "" : (f.map.split("/")[0] ?? ""));
  const order = [...new Set(frames.map(projectOf))];
  const sorted = order.flatMap((p) => frames.filter((f) => projectOf(f) === p));
  return (
    <ScrollRow label="Maps" className={cn("text-xs", fit !== undefined && "flex-wrap")}>
      {sorted.map((f, n) => (
        <span key={f.id} className="inline-flex shrink-0 items-center gap-1.5">
          {projectOf(f) !== "" && (n === 0 || projectOf(sorted[n - 1] ?? f) !== projectOf(f)) && (
            <span className={cn("inline-flex shrink-0 items-center", n > 0 && "ml-2 border-l pl-2")}>
              {fit === undefined ? (
                <span className="px-1 font-semibold text-muted-foreground">{projectOf(f)}</span>
              ) : (
                <button
                  type="button"
                  title={`Fit ${projectOf(f)} in view`}
                  onClick={() => { fit(projectOf(f)); }}
                  className="inline-flex h-7 items-center gap-1 rounded-md px-1 font-semibold text-muted-foreground hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
                >
                  <IconFocus2 className="size-3.5" aria-hidden />
                  {projectOf(f)}
                </button>
              )}
            </span>
          )}
        <span className="inline-flex shrink-0 items-center rounded-full border bg-card">
          <button
            type="button"
            aria-pressed={!f.hidden}
            title={`${f.title}: ${f.line}. ${f.hidden ? "Show" : "Hide"} this map`}
            onClick={() => { hide(f.map); }}
            className={cn(
              "inline-flex h-7 items-center gap-1.5 rounded-full pr-1.5 pl-2.5 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none",
              f.hidden ? "text-muted-foreground line-through" : "text-foreground",
            )}
          >
            <span className={cn("size-2.5 rounded-full", f.hidden && "opacity-40")} style={{ backgroundColor: f.hue }} aria-hidden />
            <span className="max-w-56 truncate">{f.title}</span>
            <span className="text-muted-foreground tabular-nums">{f.boxes.length}</span>
          </button>
          {f.map !== "" && (
            <button
              type="button"
              aria-label={`Open the map ${f.title}`}
              title="Show this map's own graph"
              onClick={() => { setLink({ project: f.map.split("/")[0] ?? "", map: f.map }); }}
              className="inline-flex size-7 items-center justify-center rounded-full text-muted-foreground hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
            >
              <IconArrowUpRight className="size-3.5" aria-hidden />
            </button>
          )}
        </span>
        </span>
      ))}
    </ScrollRow>
  );
}

/** The map chips inside the graph: a project's name fits the view to that project's boxes. */
function FlowChips({ frames, hide, boxes }: { frames: readonly NightFrame[]; hide: (map: string) => void; boxes: readonly Pick<Spot, "id" | "map">[] }): React.JSX.Element {
  const rf = useReactFlow();
  const fit = (project: string): void => {
    const ids = boxes.filter((b) => b.map.split("/")[0] === project).map((b) => ({ id: b.id }));
    if (ids.length > 0) void rf.fitView({ nodes: ids, padding: 0.15, maxZoom: 1, duration: 300 });
  };
  return <Chips frames={frames} hide={hide} fit={fit} />;
}

/** A box or a card on the canvas: what the view is moved by. */
type Spot = Pick<NightBox, "id" | "map" | "project" | "x" | "y"> & { w: number; h: number };

/** The narrowest zoom a box still reads at: the graph opens no smaller. */
const READ_ZOOM = 0.75;

/** The graph's own size on the page. */
interface Room {
  w: number;
  h: number;
}
/**
 * Brings what runs now into view, big enough to read: every running box when they fit, else the project with the most,
 * else its first. Of two projects with as many, the one whose tickets have arrows. Counted from the boxes themselves: the graph may still hold the places of the build before.
 */
function showRunning(rf: Pick<ReactFlowInstance, "setCenter">, running: readonly Spot[], linked: ReadonlySet<string>, room: Room, duration = 0): void {
  const by = new Map<string, Spot[]>();
  for (const b of running) by.set(b.project, [...(by.get(b.project) ?? []), b]);
  const joined = (bs: readonly Spot[]): number => bs.filter((b) => linked.has(b.id)).length;
  const most = [...by.values()].reduce((a, b) => (b.length > a.length || (b.length === a.length && joined(b) > joined(a)) ? b : a), []);
  const around = (bs: readonly Spot[]) => {
    const [x, y] = [Math.min(...bs.map((b) => b.x)), Math.min(...bs.map((b) => b.y))];
    const [w, h] = [Math.max(...bs.map((b) => b.x + b.w)) - x, Math.max(...bs.map((b) => b.y + b.h)) - y];
    return { x: x + w / 2, y: y + h / 2, zoom: room.w > 0 && room.h > 0 ? Math.min(1, (0.8 * room.w) / w, (0.8 * room.h) / h) : 0.85 };
  };
  const views = [running, most, most.slice(0, 1)].map(around);
  const v = views.find((o) => o.zoom >= READ_ZOOM) ?? views[2];
  if (v !== undefined) void rf.setCenter(v.x, v.y, { zoom: Math.max(READ_ZOOM, v.zoom), duration });
}

/** The graph's own bar: the way back up from one map, what runs now, and which maps show. */
function GraphBar({ up, unread, running, linked, room, frames, hide, boxes, chips, folds }: { /** The open map's name, when a card opened it. */ up: string | null; /** Maps whose links are still on their way. */ unread: number; running: readonly Spot[]; linked: ReadonlySet<string>; room: () => Room; frames: readonly NightFrame[]; hide: (map: string) => void; boxes: readonly Spot[]; chips: React.JSX.Element; folds: React.JSX.Element | null }): React.JSX.Element {
  const rf = useReactFlow();
  const off = frames.filter((f) => f.hidden).length;
  const pill = "inline-flex h-8 items-center gap-1.5 rounded-full border bg-card px-3 text-xs shadow-sm hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none";
  return (
    <Panel position="top-left" className="!m-3 flex items-center gap-2">
      {up !== null && (
        <>
          {/* an open ticket holds its own map open: it closes with the map */}
          <button type="button" className={pill} onClick={() => { setLink({ fm: "", t: "" }); }}>
            <IconArrowLeft className="size-3.5" aria-hidden />
            All maps
          </button>
          <span data-testid="open-map" className="max-w-72 truncate rounded-full bg-card px-2 text-sm leading-8 font-semibold">{up}</span>
        </>
      )}
      {running.length > 0 && (
        <button type="button" className={pill} onClick={() => { showRunning(rf, running, linked, room(), 300); }}>
          <IconFocusCentered className="size-3.5" aria-hidden />
          Show running
        </button>
      )}
      {up === null && <Popover>
        <PopoverTrigger className={pill}>
          <IconFilter className="size-3.5" aria-hidden />
          Choose maps
          {off > 0 && <span className="text-warn">{`${String(off)} hidden`}</span>}
        </PopoverTrigger>
        <PopoverContent align="start" aria-label="Choose maps" className="flex max-h-[60dvh] w-[min(44rem,calc(100vw-2rem))] flex-col gap-3 overflow-y-auto">
          {chips}
          <FlowChips frames={frames} hide={hide} boxes={boxes} />
          {folds}
        </PopoverContent>
      </Popover>}
      {unread > 0 && (
        <span role="status" className="inline-flex h-8 items-center gap-1.5 rounded-full border bg-card px-3 text-xs text-muted-foreground shadow-sm">
          <IconLoader2 className="size-3.5 motion-safe:animate-spin" aria-hidden />
          {`Reading the links of ${String(unread)} ${unread === 1 ? "map" : "maps"}`}
        </span>
      )}
    </Panel>
  );
}

function List({ frames }: { frames: readonly NightFrame[] }): React.JSX.Element {
  return (
    <div data-testid="night-list" className="flex flex-col gap-4">
      {frames.filter((f) => !f.hidden).map((f) => (
        <section key={f.id} aria-label={f.title} className="flex flex-col gap-1.5">
          <h3 className="flex flex-wrap items-baseline gap-x-2 text-sm font-semibold">
            {f.map === "" ? (
              f.title
            ) : (
              <button type="button" className="text-left hover:underline" onClick={() => { setLink({ project: f.map.split("/")[0] ?? "", map: f.map }); }}>
                {f.title}
              </button>
            )}
            <span className="text-xs font-normal text-muted-foreground">{f.line}</span>
          </h3>
          <ol className="flex flex-col gap-1.5">
            {f.boxes.map((b) => (
              <li key={b.id} className="relative">
                <button
                  type="button"
                  onClick={() => { setLink({ t: b.id }); }}
                  className={cn("flex w-full flex-col gap-0.5 rounded-lg border-2 px-3 py-2 text-left text-sm focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none", TONE[b.state])}
                >
                  <span className="font-medium">{b.title}</span>
                  <span className="flex items-center gap-1 text-xs">
                    <StateGlyph s={b.state} />
                    {b.foot}
                  </span>
                </button>
                {b.report !== null && (
                  <a href={b.report} className="absolute right-3 bottom-2 text-xs text-brand underline-offset-2 hover:underline">
                    Report
                  </a>
                )}
              </li>
            ))}
          </ol>
        </section>
      ))}
    </div>
  );
}

const ARROW = { type: MarkerType.ArrowClosed, width: 16, height: 16 } as const;
const NO_BOXES: readonly NightBox[] = [];
/** The cards' first view: the room at its sides, and above it for the graph's own bar. */
const CARDS_PAD = 16;
const BAR_ROOM = 56;
/** The room a project's frame leaves around its boxes. */
const FRAME_PAD = 12;

/**
 * The live run's graph, or the graph of the run it is given (History's). An ended run is `frozen`: it draws from what
 * it kept (its maps' order, its repos' limits, its end time and each ticket's arrows), never from today's queue.
 * Either narrows to the sidebar's pick.
 */
export function NightGraphDown({ items: given, title, frozen, empty, ...rest }: NightGraphProps): React.JSX.Element | null {
  const lit = rest.lit ?? null;
  const wheel = useWheelZoom();
  const { t: picked, fm } = useLink();
  const { state, tickets, scope, ix } = useBoard();
  const wide = useWide();
  const live = liveItems(state.queue, state);
  const items = given ?? live;
  const order = frozen === undefined ? state.queue.maps : frozen.maps;
  const maps = useMemo(() => [...new Set([...(order ?? []), ...items.filter((i) => i.kind === "ticket").map((i) => i.key.replace(/#\d+$/, ""))])], [order, items]);
  // a frozen run reads today's map routes only for the tickets that kept nothing (runs from before ticket 169)
  const needRoutes = frozen === undefined || items.some((i) => i.kind === "ticket" && i.after === undefined);
  const routes = useMapRoutes(needRoutes ? maps : []);
  const data = routes.map((r) => r.data);
  const read = routes.filter((r) => !r.isPending).length;
  const moved = useRef(false);
  // a live ticket whose map is not read yet tells the links it kept when it started, as every ticket of an ended run does
  const info = useMemo(() => {
    const known = new Set(data.flatMap((m) => (m === undefined ? [] : [m.map])));
    return frozenInfo(frozen === undefined ? items.filter((i) => i.kind === "ticket" && !known.has(i.key.replace(/#\d+$/, ""))) : items, infoOf(data, tickets ?? []));
  }, [frozen, items, data, tickets]);
  const repos = frozen === undefined ? state.queue.repos : frozen.repos;
  const atOnce = useMemo(() => atOnceOf(repos), [repos]);
  // the clock of the steps to come moves once a minute; an ended run's stands at its end
  const ticking = Math.floor(useNow() / 60) * 60;
  const minute = frozen?.ended ?? ticking;
  const [hidden, setHidden] = useState<ReadonlySet<string>>(() => new Set());
  // queued tickets fold into one box per map; a map opened here stays open while the page is
  const [open, setOpen] = useState<ReadonlySet<string>>(() => new Set());
  const toggle = (map: string): void => {
    setOpen((o) => {
      const n = new Set(o);
      if (!n.delete(map)) n.add(map);
      return n;
    });
  };
  const frame = useRef<HTMLDivElement>(null);
  const hide = (map: string): void => {
    setHidden((h) => {
      const n = new Set(h);
      if (!n.delete(map)) n.add(map);
      return n;
    });
  };
  // the columns (bands) keep their order and size, so an update moves nothing that stays
  const steps = useGraphLayout() !== "timeline";
  const [memo] = useState(() => new Map<boolean, NightMemo>());
  // the steps open on the maps' cards. The open ticket's map wins over the one in the link; a map this run does not hold opens nothing
  const here = steps && scope.map === "" ? items.filter((i) => itemInScope(scope, i)) : [];
  const own = here.find((i) => i.key === picked);
  const pickedMap = own === undefined ? "" : groupOf(own);
  const opened = pickedMap !== "" ? pickedMap : here.some((i) => groupOf(i) === fm) ? fm : "";
  // the ticket's map stays open once the ticket closes, and in a copied link
  useEffect(() => {
    if (wide && pickedMap !== "" && pickedMap !== fm) setLink({ fm: pickedMap }, true);
  }, [wide, pickedMap, fm]);
  // a map picked in the sidebar is one map already: its steps, as before
  const cards = steps && scope.map === "" && opened === "";
  const drawn = useMemo(() => {
    const input = { items, maps: order ?? [], info, scope, hidden, atOnce, now: minute };
    if (cards) return { is: "cards" as const, g: mapCardGraph({ ...input, prev: memo.get(true) }) };
    if (steps) return { is: "steps" as const, g: layerGraph({ ...input, prev: memo.get(true), ...(opened !== "" && { only: opened }) }) };
    return { is: "timeline" as const, g: nightGraph({ ...input, fold: true, open, prev: memo.get(false) }) };
  }, [cards, steps, opened, items, order, info, scope, hidden, open, atOnce, minute, memo]);
  const g = drawn.g;
  const boxes: readonly NightBox[] = drawn.is === "cards" ? NO_BOXES : drawn.g.boxes;
  useEffect(() => {
    memo.set(steps, g.memo);
  }, [steps, g, memo]);
  // a box flashes when its state changes after the graph has shown
  const [settled, setSettled] = useState(false);
  useEffect(() => {
    const t = setTimeout(() => { setSettled(true); }, 600);
    return () => { clearTimeout(t); };
  }, []);
  const [last] = useState(() => new Map<string, string>());
  const changed = new Set<string>();
  if (settled) for (const b of boxes) if (last.has(b.id) && last.get(b.id) !== b.item.state) changed.add(b.id);
  useEffect(() => {
    for (const b of boxes) last.set(b.id, b.item.state);
  }, [boxes, last]);

  // the arrows of the ticket pointed at, else of the open one: the whole chain before it and after it; of a card, its own arrows
  const [over, setOver] = useState("");
  const chain = useMemo(() => {
    if (drawn.is === "timeline") return null;
    if (drawn.is === "cards") return nearCards(drawn.g.edges, over);
    const id = drawn.g.boxes.some((b) => b.id === over) ? over : picked;
    // the path runs through other maps too, so it counts every link of the run, not only the arrows drawn
    const links = drawn.g.links;
    return links.some((l) => l.includes(id)) ? chainOf(links, id) : null;
  }, [drawn, over, picked]);

  // every project of the run, whatever the page is narrowed to, so another one is a click away
  const projects = tally(items.map((i) => itemProject(i, ix.byKey.get(i.key))));
  // a wide screen's sidebar is always open and picks the project: the chips are for a screen without it
  const chips = <div className="contents lg:hidden"><ProjectChips counts={projects} label="Projects in the run" /></div>;
  if (g.frames.length === 0) return scope.project !== "" && projects.length > 0 ? <div className="flex flex-col gap-3">{chips}{empty}</div> : (empty ?? null);
  const fixed = { draggable: false, connectable: false, selectable: false, focusable: false } as const;
  const boxNode = (b: NightBox, w: number, h: number): Node<RunData> => ({
    id: b.id, type: "box", position: { x: b.x, y: b.y }, width: w, height: h, draggable: false, connectable: false, focusable: false, style: { pointerEvents: "all" }, className: pickedClass(picked === b.id),
    data: { dim: lit !== null && !lit.has(b.id), worker: workerOf(b.item, minute), n: nodeOf(b, w, h), map: b.map, ...(b.place === null && { foot: b.foot }), key: b.id, report: b.report, flash: changed.has(b.id), hue: b.hue, dashed: b.phase === "next", bands: b.bands, tip: stageTip(b.item, minute), ...(frozen === undefined && { item: b.item }) },
  });
  const doneNode = (d: NightDone): Node => ({ id: DONE_ID, type: "done", position: { x: d.x, y: d.y }, width: NODE_W, height: NODE_H, data: { d }, ...fixed });
  const headNode = (project: string, ids: string[], x: number, width: number, height: number): Node => ({
    id: `head:${project}`, type: "head", position: { x, y: 0 }, width, height, data: { text: project, ids }, zIndex: -1, style: { pointerEvents: "none" }, ...fixed,
  });
  const stepBox = (b: LayerBox): Node<RunData> => {
    const n = boxNode(b, NODE_W, LAYER_H);
    return { ...n, handles: HANDLES, data: { ...n.data, about: <About b={b} worker={n.data.worker} /> } };
  };
  // the linked ticket's map opens with it picked; one of another project than the sidebar's pick takes the pick along
  const openTag = (t: LayerTag): void => {
    setLink({ fm: t.map, t: t.target, ...(scope.project !== "" && scope.project !== t.project && { project: t.project }) });
  };
  const tagNode = (t: LayerTag): Node => ({
    id: t.id, type: "tag", position: { x: t.x, y: t.y }, width: t.w, height: t.h, data: { t, dim: chain !== null && !chain.has(t.ticket), open: openTag }, ...fixed, style: { pointerEvents: "none" },
  });
  const cardNode = (c: MapCard): Node<CardData> => ({
    id: c.id, type: "card", position: { x: c.x, y: c.y }, width: CARD_W, height: CARD_H, handles: CARD_HANDLES, draggable: false, connectable: false, selectable: false, focusable: false, style: { pointerEvents: "all" },
    data: { c, hue: c.hue, dim: chain !== null ? !chain.has(c.id) : over !== c.id && lit !== null && !c.bars.flat().some((b) => lit.has(b.key)) },
  });
  const nodes: Node[] = drawn.is === "cards" ? [
    ...drawn.g.columns.map((c): Node => headNode(c.project, c.ids, c.x, c.w, c.h)),
    ...drawn.g.notes.map((n): Node => ({ id: n.id, type: "apart", position: { x: n.x, y: n.y }, width: n.w, height: n.h, data: { text: n.text }, ...fixed })),
    ...drawn.g.cards.map(cardNode),
  ] : drawn.is === "steps" ? [
    ...drawn.g.columns.map((c): Node => headNode(c.project, c.ids, c.x, c.w, c.h)),
    ...drawn.g.steps.map((s): Node => ({ id: `step:${s.id}`, type: "step", position: { x: s.x, y: s.y }, width: s.w, height: s.h, data: { s }, zIndex: -1, style: { pointerEvents: "none" }, ...fixed })),
    ...drawn.g.boxes.map(stepBox),
    ...drawn.g.tags.map(tagNode),
  ] : [
    ...drawn.g.columns.map((c): Node => {
      const its = drawn.g.boxes.filter((b) => b.project === c.project);
      const folds = drawn.g.folds.filter((f) => f.project === c.project);
      const bottom = Math.max(HEAD, ...its.map((b) => b.y + b.h), ...folds.map((f) => f.y + NODE_H)) + FRAME_PAD;
      return {
        id: `head:${c.project}`, type: "head", position: { x: c.x - FRAME_PAD, y: 0 }, width: c.w + 2 * FRAME_PAD, height: bottom,
        data: { text: c.project, ids: [...its.map((b) => b.id), ...folds.map((f) => f.id)] }, zIndex: -1, style: { pointerEvents: "none" }, ...fixed,
      };
    }),
    ...drawn.g.rows.map((r): Node => ({ id: `clock:${String(r.row)}`, type: "clock", position: { x: 0, y: r.y }, width: CLOCK_W - 12, height: NODE_H, data: { text: r.clock, now: r.phase === "now" }, ...fixed })),
    ...(drawn.g.nowY !== null ? [{ id: "now", type: "now", position: { x: 0, y: drawn.g.nowY - 6 }, width: Math.max(CLOCK_W + NODE_W, spanOf(drawn.g)), height: 12, data: {}, zIndex: -1, ...fixed } satisfies Node] : []),
    ...drawn.g.boxes.map((b) => boxNode(b, NODE_W, b.h)),
    ...drawn.g.folds.map((f): Node<FoldData> => ({ id: f.id, type: "fold", position: { x: f.x, y: f.y }, width: NODE_W, height: NODE_H, draggable: false, connectable: false, focusable: false, style: { pointerEvents: "all" }, data: { f, open: toggle, hue: f.hue } })),
    ...(drawn.g.done !== null ? [doneNode(drawn.g.done)] : []),
  ];
  // what still holds a ticket back stands out from what is done; the pointed-at ticket's own chain from both
  const stepEdge = (e: LayerEdge | MapEdge): Edge => {
    const mine = chain !== null && (drawn.is === "cards" ? e.from === over || e.to === over : chain.has(e.from) && chain.has(e.to));
    const away = chain !== null ? !mine : drawn.is === "steps" && lit !== null && !(lit.has(e.from) && lit.has(e.to));
    const stroke = mine ? "var(--brand)" : e.holds ? "var(--foreground)" : "var(--muted-foreground)";
    return {
      id: e.id, source: e.from, target: e.to, focusable: false, markerEnd: { ...ARROW, color: stroke }, ...("both" in e && e.both && { markerStart: { ...ARROW, color: stroke, orient: "auto-start-reverse" } }), zIndex: mine ? 1 : 0,
      ...(mine && { className: "in-chain" }),
      ...(e.points === null ? { type: "smoothstep" } : { type: "way", data: { points: e.points } }),
      style: { stroke, strokeWidth: mine ? 2.5 : 1.5, opacity: away ? 0.15 : mine || e.holds ? 1 : 0.6, ...(e.across && { strokeDasharray: "5 4" }) },
    };
  };
  const edges: Edge[] = drawn.is !== "timeline" ? drawn.g.edges.map(stepEdge) : drawn.g.edges.map((e) => ({
    id: e.id, source: e.from, target: e.to, focusable: false, markerEnd: ARROW,
    style: e.to === DONE_ID
      ? { stroke: "var(--border)", strokeWidth: 1.5 }
      : { stroke: "var(--muted-foreground)", strokeWidth: 1.5, ...(e.across ? { strokeDasharray: "5 4" } : {}), ...(lit !== null && !(lit.has(e.from) && lit.has(e.to)) ? { opacity: 0.2 } : {}) },
  }));
  const spots: readonly Spot[] = drawn.is === "cards" ? drawn.g.cards.map((c) => ({ ...c, w: CARD_W, h: CARD_H })) : boxes.map((b) => ({ ...b, w: NODE_W }));
  const busy = new Set(drawn.is === "cards" ? drawn.g.cards.filter((c) => c.active > 0).map((c) => c.id) : boxes.filter((b) => b.item.state === "running").map((b) => b.id));
  const running = spots.filter((b) => busy.has(b.id));
  const linked = new Set(g.edges.flatMap((e) => [e.from, e.to]));
  const room = (): Room => ({ w: frame.current?.clientWidth ?? 0, h: frame.current?.clientHeight ?? 0 });
  // opens on what runs now, at a size that reads; with nothing running, on the now line, every column across the page
  // where that still reads. A past run opens whole columns wide
  const centre = (rf: ReactFlowInstance): void => {
    // a link to a ticket: that ticket
    const at1 = steps ? spots.filter((b) => b.id === picked) : [];
    if (at1.length > 0) {
      showRunning(rf, at1, linked, room());
      return;
    }
    if (drawn.is === "cards") {
      // the whole run where its names still read, else the maps at work, else the top left
      const w = Math.max(0, ...drawn.g.columns.map((c) => c.x + c.w));
      const h = Math.max(0, ...drawn.g.columns.map((c) => c.h));
      const zoom = Math.min(1, room().w / (w + 2 * CARDS_PAD), (room().h - BAR_ROOM) / (h + CARDS_PAD));
      if (zoom >= READ_ZOOM) void rf.setViewport({ x: (room().w - w * zoom) / 2, y: BAR_ROOM, zoom });
      else if (running.length > 0) showRunning(rf, running, linked, room());
      else void rf.setViewport({ x: CARDS_PAD, y: BAR_ROOM, zoom: READ_ZOOM });
      return;
    }
    if (frozen === undefined && running.length > 0) {
      showRunning(rf, running, linked, room());
      return;
    }
    if (drawn.is === "steps") {
      // nothing runs: what starts next; an ended run whole
      const first = new Set(drawn.g.boxes.filter((b) => b.place === 1).map((b) => b.id));
      const next = spots.filter((b) => first.has(b.id));
      if (frozen === undefined && next.length > 0) showRunning(rf, next, linked, room());
      else void rf.fitView({ padding: 0.05 });
      return;
    }
    const at = focusOf(drawn.g);
    if (at === null) {
      void rf.fitView();
      return;
    }
    const span = spanOf(drawn.g);
    const zoom = room().w > 0 && span > 0 ? Math.min(1, Math.max(frozen === undefined ? 0.6 : 0.35, (room().w - 32) / span)) : 0.85;
    void rf.setCenter(span > 0 ? span / 2 : at.x, at.y, { zoom });
  };
  return (
    <section aria-label="The run" className="flex flex-col gap-2">
      <h2 className={frozen === undefined ? "sr-only" : "flex items-center gap-2 text-sm font-semibold"}>
        <IconTopologyStar3 className="size-4 text-muted-foreground" aria-hidden />
        {title ?? "The run"}
        {/* the live run's counts are in its head, above; a past run has no head here */}
        {frozen !== undefined && <span className="text-xs font-normal text-muted-foreground" data-testid="run-counts">{g.line}</span>}
      </h2>
      {wide ? (
        <div ref={frame} data-testid="night-graph" className={cn("flex min-h-96 w-full flex-col overflow-hidden rounded-xl border bg-card", frozen === undefined ? "h-[calc(100dvh-16.5rem)]" : "h-[calc(100dvh-17rem)]")}>
          <div className="min-h-0 flex-1">
          <ReactFlow
            {...wheel}
            key={steps ? `steps:${opened}` : "timeline"}
            nodes={nodes}
            edges={edges}
            nodeTypes={nodeTypes}
            edgeTypes={edgeTypes}
            onMoveStart={(ev) => { if (ev !== null) moved.current = true; }}
            onNodeMouseEnter={(_, n) => { setOver(n.id); }}
            onNodeMouseLeave={() => { setOver(""); }}
            onInit={(rf) => {
              // another layer is another drawing: nothing is pointed at in it yet, and its view is its own
              moved.current = false;
              setOver("");
              centre(rf);
            }}
            minZoom={0.1}
            maxZoom={1.5}
            nodesDraggable={false}
            nodesConnectable={false}
            nodesFocusable={false}
            edgesFocusable={false}
            elementsSelectable={false}
            colorMode={document.documentElement.classList.contains("dark") ? "dark" : "light"}
          >
            <Background gap={24} />
            <GraphBar
              up={opened === "" ? null : (g.frames.find((f) => f.map === opened)?.title.replace(/^Map: /, "") ?? "Jobs")}
              unread={steps ? routes.length - read : 0} linked={linked}
              running={frozen === undefined ? running : []} room={room} frames={g.frames} hide={hide} boxes={spots} chips={chips}
              folds={drawn.is === "timeline" && drawn.g.foldable.length > 0 ? <FoldChips maps={drawn.g.foldable} toggle={toggle} /> : null}
            />
            {drawn.is === "steps" && <StepNames steps={drawn.g.steps} />}
            {steps && <Recentre read={read} moved={moved} centre={centre} />}
            <Follow id={picked} />
            <Controls showInteractive={false} />
            <MiniMap
              pannable
              zoomable
              ariaLabel="Overview of the run"
              className="!bg-card"
              style={{ width: 150, height: 100 }}
              maskColor="color-mix(in oklab, var(--background) 70%, transparent)"
              nodeColor={(n) => (n.type === "box" || n.type === "fold" || n.type === "card" ? ((n.data as { hue?: string }).hue ?? "var(--muted-foreground)") : n.type === "head" ? "var(--muted)" : "transparent")}
              nodeStrokeWidth={0}
            />
          </ReactFlow>
          </div>
        </div>
      ) : (
        <>
          {chips}
          <Chips frames={g.frames} hide={hide} />
          <List frames={g.frames} />
        </>
      )}
    </section>
  );
}
