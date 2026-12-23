/**
 * The run's graph, what Everything (or a project) shows where a map's own graph would: a timeline, a column per
 * project and a row per step, oldest at the top; the now line; the rows still to come drawn dashed; one Done box.
 * With the Horizontal graph layout setting it runs across instead: a band per project, oldest at the left.
 * Map chips above it show or hide each map. Below 768 px it is a list grouped by map. It reads the queue the page
 * already polls, so a box changes in place when its ticket does.
 */
import { IconArrowUpRight, IconChevronDown, IconChevronRight, IconFlag, IconFocus2, IconStack2, IconTopologyStar3 } from "@tabler/icons-react";
import { Background, Controls, Handle, MarkerType, MiniMap, Panel, Position, ReactFlow, useReactFlow, type Edge, type Node, type NodeProps, type ReactFlowInstance } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { useEffect, useMemo, useRef, useState } from "react";
import type * as React from "react";
import type { MapTicket, Night, QueueItem } from "@sb-hub/contract";
import { useMapRoutes } from "@/lib/hub.ts";
import { setLink } from "@/lib/link.ts";
import { liveItems } from "@/lib/night.ts";
import { NODE_H, NODE_W, type MapNode } from "@/lib/map.ts";
import { atOnceOf, CLOCK_W, DONE_ID, focusOf, frozenInfo, HEAD, infoOf, nightGraph, spanOf, stageTip, type NightBox, type NightDone, type NightFold, type NightFoldable, type NightFrame, type NightMemo } from "@/lib/nightGraph.ts";
import * as A from "@/lib/nightGraphAcross.ts";
import { useGraphLayout } from "@/lib/layout.ts";
import { useWheelZoom } from "@/lib/wheel.ts";
import { cn } from "@/lib/utils";
import { itemProject } from "@/lib/board.ts";
import { ProjectChips, ScrollRow, tally } from "./bits.tsx";
import { Box, StateGlyph, TONE, useWide, type Data } from "./MapView.tsx";
import { useNow } from "./QuestionCard.tsx";
import { useBoard } from "./context.tsx";
import { MapReviews } from "./RunControls.tsx";

/** The queue item as the map graph's node: the same box, drawn by the same code. */
function nodeOf(b: NightBox | A.NightBox, w: number, h: number): MapNode {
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
  /** Horizontal layout: the time sits in the strip along the top, centred on its line. */
  across?: boolean;
}
/** A row's clock time, at its left (or, horizontal, a step's time along the top). */
function Clock({ data }: NodeProps<Node<TextData>>): React.JSX.Element {
  return (
    <div className={cn("flex size-full items-center text-xs whitespace-nowrap tabular-nums", data.across === true && "justify-center", data.now === true ? "font-semibold text-brand" : "text-muted-foreground")}>{data.text}</div>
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
/** The now line, across every column (or, horizontal, down through every band). */
function Now({ data }: NodeProps<Node<{ across?: boolean }>>): React.JSX.Element {
  return (
    <div className="relative size-full" aria-hidden>
      <div className={data.across === true ? "absolute inset-y-0 left-1/2 border-l-2 border-brand" : "absolute inset-x-0 top-1/2 border-t-2 border-brand"} />
    </div>
  );
}
interface DoneData extends Record<string, unknown> {
  d: NightDone;
  across?: boolean;
}
/** Where every project's last ticket points: finished out of the night's total. */
function Done({ data }: NodeProps<Node<DoneData>>): React.JSX.Element {
  return (
    <>
      <Handle type="target" position={data.across === true ? Position.Left : Position.Top} isConnectable={false} className="!pointer-events-none !opacity-0" />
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
const nodeTypes = { box: Box, clock: Clock, head: Head, now: Now, done: Done, fold: Fold };

/** One switch per map with two or more queued tickets: folded into one box, or shown one by one. */
function FoldChips({ maps, toggle }: { maps: readonly NightFoldable[]; toggle: (map: string) => void }): React.JSX.Element {
  return (
    <ScrollRow label="Queued" className="text-xs">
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
    <ScrollRow label="Maps" className="text-xs">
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
function FlowChips({ frames, hide, boxes }: { frames: readonly NightFrame[]; hide: (map: string) => void; boxes: readonly Pick<NightBox, "id" | "map">[] }): React.JSX.Element {
  const rf = useReactFlow();
  const fit = (project: string): void => {
    const ids = boxes.filter((b) => b.map.split("/")[0] === project).map((b) => ({ id: b.id }));
    if (ids.length > 0) void rf.fitView({ nodes: ids, padding: 0.15, maxZoom: 1, duration: 300 });
  };
  return <Chips frames={frames} hide={hide} fit={fit} />;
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
/** The room a project's frame leaves around its boxes. */
const FRAME_PAD = 12;
/** Horizontal: a clock label's width, centred on its time. */
const TICK_W = 88;

/**
 * The live run's graph, or the graph of the run it is given (History's). An ended run is `frozen`: it draws from what
 * it kept (its maps' order, its repos' limits, its end time and each ticket's arrows), never from today's queue.
 * Either narrows to the sidebar's pick.
 */
export function NightGraphDown({ items: given, title, frozen }: { items?: readonly QueueItem[]; title?: string; frozen?: Pick<Night, "maps" | "repos" | "ended"> }): React.JSX.Element | null {
  const wheel = useWheelZoom();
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
  const info = useMemo(() => (frozen === undefined ? infoOf(data, tickets ?? []) : frozenInfo(items, infoOf(data, tickets ?? []))), [frozen, items, data, tickets]);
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
  const across = useGraphLayout() === "horizontal";
  const [memo] = useState(() => new Map<"v" | "h", NightMemo | A.NightMemo>());
  const g = useMemo(() => {
    const input = { items, maps: order ?? [], info, scope, hidden, atOnce, now: minute };
    return across ? { across: true as const, ...A.nightGraph({ ...input, prev: memo.get("h") }) } : { across: false as const, ...nightGraph({ ...input, fold: true, open, prev: memo.get("v") }) };
  }, [across, items, order, info, scope, hidden, open, atOnce, minute, memo]);
  useEffect(() => {
    memo.set(g.across ? "h" : "v", g.memo);
  }, [g, memo]);
  // a box flashes when its state changes after the graph has shown
  const [settled, setSettled] = useState(false);
  useEffect(() => {
    const t = setTimeout(() => { setSettled(true); }, 600);
    return () => { clearTimeout(t); };
  }, []);
  const [last] = useState(() => new Map<string, string>());
  const changed = new Set<string>();
  if (settled) for (const b of g.boxes) if (last.has(b.id) && last.get(b.id) !== b.item.state) changed.add(b.id);
  useEffect(() => {
    for (const b of g.boxes) last.set(b.id, b.item.state);
  }, [g, last]);

  // every project of the run, whatever the page is narrowed to, so another one is a click away
  const projects = tally(items.map((i) => itemProject(i, ix.byKey.get(i.key))));
  const chips = <ProjectChips counts={projects} label="Projects in the run" />;
  if (g.frames.length === 0) return scope.project !== "" && projects.length > 0 ? chips : null;
  const fixed = { draggable: false, connectable: false, selectable: false, focusable: false } as const;
  const boxNode = (b: NightBox | A.NightBox, w: number, h: number): Node<Data> => ({
    id: b.id, type: "box", position: { x: b.x, y: b.y }, width: w, height: h, draggable: false, connectable: false, focusable: false, style: { pointerEvents: "all" },
    data: { n: nodeOf(b, w, h), map: b.map, ...(b.place === null && { foot: b.foot }), key: b.id, report: b.report, flash: changed.has(b.id), hue: b.hue, dashed: b.phase === "next", ...("bands" in b && { bands: b.bands }), tip: stageTip(b.item, minute), ...(frozen === undefined && { item: b.item }) },
  });
  const doneNode = (d: NightDone): Node => ({ id: DONE_ID, type: "done", position: { x: d.x, y: d.y }, width: NODE_W, height: NODE_H, data: { d, across: g.across }, ...fixed });
  const nodes: Node[] = g.across ? [
    ...g.bands.map((c): Node => {
      const its = g.boxes.filter((b) => b.project === c.project);
      return {
        id: `head:${c.project}`, type: "head", position: { x: A.LEFT - FRAME_PAD, y: c.y }, width: g.right - A.LEFT + 2 * FRAME_PAD, height: c.h,
        data: { text: c.project, ids: its.map((b) => b.id) }, zIndex: -1, style: { pointerEvents: "none" }, ...fixed,
      };
    }),
    ...g.ticks.map((r): Node => ({ id: `clock:${String(r.tick)}`, type: "clock", position: { x: r.x - TICK_W / 2, y: 0 }, width: TICK_W, height: A.CLOCK_H - 8, data: { text: r.clock, now: r.phase === "now", across: true }, ...fixed })),
    ...(g.nowX !== null ? [{ id: "now", type: "now", position: { x: g.nowX - 6, y: A.CLOCK_H - 8 }, width: 12, height: g.bottom - A.CLOCK_H + 8, data: { across: true }, zIndex: -1, ...fixed } satisfies Node] : []),
    ...g.boxes.map((b) => boxNode(b, b.w, NODE_H)),
    ...(g.done !== null ? [doneNode(g.done)] : []),
  ] : [
    ...g.columns.map((c): Node => {
      const its = g.boxes.filter((b) => b.project === c.project);
      const folds = g.folds.filter((f) => f.project === c.project);
      const bottom = Math.max(HEAD, ...its.map((b) => b.y + b.h), ...folds.map((f) => f.y + NODE_H)) + FRAME_PAD;
      return {
        id: `head:${c.project}`, type: "head", position: { x: c.x - FRAME_PAD, y: 0 }, width: c.w + 2 * FRAME_PAD, height: bottom,
        data: { text: c.project, ids: [...its.map((b) => b.id), ...folds.map((f) => f.id)] }, zIndex: -1, style: { pointerEvents: "none" }, ...fixed,
      };
    }),
    ...g.rows.map((r): Node => ({ id: `clock:${String(r.row)}`, type: "clock", position: { x: 0, y: r.y }, width: CLOCK_W - 12, height: NODE_H, data: { text: r.clock, now: r.phase === "now" }, ...fixed })),
    ...(g.nowY !== null ? [{ id: "now", type: "now", position: { x: 0, y: g.nowY - 6 }, width: Math.max(CLOCK_W + NODE_W, spanOf(g)), height: 12, data: {}, zIndex: -1, ...fixed } satisfies Node] : []),
    ...g.boxes.map((b) => boxNode(b, NODE_W, b.h)),
    ...g.folds.map((f): Node<FoldData> => ({ id: f.id, type: "fold", position: { x: f.x, y: f.y }, width: NODE_W, height: NODE_H, draggable: false, connectable: false, focusable: false, style: { pointerEvents: "all" }, data: { f, open: toggle, hue: f.hue } })),
    ...(g.done !== null ? [doneNode(g.done)] : []),
  ];
  const edges: Edge[] = g.edges.map((e) => ({
    id: e.id, source: e.from, target: e.to, focusable: false, markerEnd: ARROW,
    style: e.to === DONE_ID
      ? { stroke: "var(--border)", strokeWidth: 1.5 }
      : { stroke: "var(--muted-foreground)", strokeWidth: 1.5, ...(e.across ? { strokeDasharray: "5 4" } : {}) },
  }));
  // opens on the now line: vertical, zoomed so every column fits across the page (never larger than life, never
  // unreadable); horizontal, beside what runs now, the timeline scrolling sideways
  const centre = (rf: ReactFlowInstance): void => {
    if (g.across) {
      const now = A.focusOf(g);
      if (now === null) void rf.fitView();
      else void rf.setCenter(now.x, now.y, { zoom: 0.85 });
      return;
    }
    const at = focusOf(g);
    if (at === null) {
      void rf.fitView();
      return;
    }
    const span = spanOf(g);
    const room = frame.current?.clientWidth ?? 0;
    const zoom = room > 0 && span > 0 ? Math.min(1, Math.max(0.35, (room - 32) / span)) : 0.85;
    void rf.setCenter(span > 0 ? span / 2 : at.x, at.y, { zoom });
  };
  return (
    <section aria-label="The run" className="flex flex-col gap-2">
      <h2 className="flex items-center gap-2 text-sm font-semibold">
        <IconTopologyStar3 className="size-4 text-muted-foreground" aria-hidden />
        {title ?? "The run"}
        <span className="text-xs font-normal text-muted-foreground" data-testid="run-counts">{g.line}</span>
      </h2>
      {frozen === undefined && <MapReviews frames={g.frames} />}
      {wide ? (
        <div ref={frame} data-testid="night-graph" className="flex h-[calc(100dvh-17rem)] min-h-96 w-full flex-col overflow-hidden rounded-lg border bg-card">
          <div className="min-h-0 flex-1">
          <ReactFlow
            {...wheel}
            key={across ? "horizontal" : "vertical"}
            nodes={nodes}
            edges={edges}
            nodeTypes={nodeTypes}
            onInit={centre}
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
            <Panel position="top-left" className="!m-2 flex max-w-[calc(100%-1rem)] flex-col gap-1.5 rounded-lg border bg-card/90 p-1.5 shadow-sm backdrop-blur">
              {chips}
              <FlowChips frames={g.frames} hide={hide} boxes={g.boxes} />
              {!g.across && g.foldable.length > 0 && <FoldChips maps={g.foldable} toggle={toggle} />}
            </Panel>
            <Controls showInteractive={false} />
            <MiniMap
              pannable
              zoomable
              ariaLabel="Overview of the run"
              className="!bg-card"
              maskColor="color-mix(in oklab, var(--background) 70%, transparent)"
              nodeColor={(n) => (n.type === "box" || n.type === "fold" ? ((n.data as { hue?: string }).hue ?? "var(--muted-foreground)") : n.type === "head" ? "var(--muted)" : "transparent")}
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
