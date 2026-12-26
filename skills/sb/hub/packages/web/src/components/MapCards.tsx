/** The nodes of the run's graph from above (lib/mapCards.ts): a card per map, which a click opens, and the line over the maps that stand apart. */
import { Handle, Position, type Node, type NodeProps } from "@xyflow/react";
import type * as React from "react";
import { setLink } from "@/lib/link.ts";
import { CARD_H, CARD_W, type MapCard } from "@/lib/mapCards.ts";
import type { StatusKind } from "@/lib/status.ts";
import { cn } from "@/lib/utils";

const BAR: Readonly<Record<StatusKind, string>> = {
  done: "bg-ok",
  landed: "bg-warn",
  running: "bg-brand",
  asks: "bg-warn",
  checking: "bg-brand",
  waiting: "bg-warn",
  next: "border border-muted-foreground/70",
  short: "bg-destructive",
  stopped: "bg-muted-foreground/50",
};

export interface CardData extends Record<string, unknown> {
  c: MapCard;
  dim: boolean;
  hue: string;
}
/** A map of the run: its name, its title on one line, how far it is, and a bar per ticket with a gap between two steps. */
export function Card({ data }: NodeProps<Node<CardData>>): React.JSX.Element {
  const { c } = data;
  const many = c.bars.flat().length > 40;
  return (
    <>
      <Handle type="target" position={Position.Top} isConnectable={false} className="!pointer-events-none !opacity-0" />
      <button
        type="button"
        data-testid="map-card"
        data-map={c.id}
        onClick={() => { setLink({ fm: c.id }); }}
        className={cn(
          "flex size-full flex-col rounded-xl border bg-card px-3 py-2.5 text-left shadow-sm transition-opacity hover:border-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:outline-none motion-reduce:transition-none",
          data.dim && "opacity-25",
        )}
      >
        <span className="flex w-full items-center gap-1.5">
          <span className="size-2.5 shrink-0 rounded-full" style={{ backgroundColor: c.hue }} aria-hidden />
          <span className="truncate text-base leading-5 font-semibold">{c.name}</span>
        </span>
        <span className="w-full truncate text-sm leading-5 text-muted-foreground" title={c.title}>{c.title}</span>
        <span className="flex gap-2 text-sm leading-5 whitespace-nowrap tabular-nums">
          <span className="font-semibold">{`${String(c.done)} of ${String(c.total)} done`}</span>
          {c.active > 0 && <span className="font-semibold text-brand">{`${String(c.active)} active`}</span>}
        </span>
        <span className={cn("mt-auto flex h-6 w-full", many ? "gap-1" : "gap-1.5")} aria-hidden>
          {c.bars.map((step, n) => (
            <span key={n} className={cn("flex min-w-0", many ? "gap-px" : "gap-0.5")} style={{ flex: `${String(step.length)} 1 0`, maxWidth: step.length * 14 }}>
              {step.map((b) => <span key={b.key} data-testid="card-bar" className={cn("min-w-0 flex-1 rounded-[2px]", BAR[b.status])} />)}
            </span>
          ))}
        </span>
      </button>
      <Handle type="source" position={Position.Bottom} isConnectable={false} className="!pointer-events-none !opacity-0" />
    </>
  );
}

/** Where a card takes and gives its arrows, said outright: they draw at once, before any card is measured. */
export const CARD_HANDLES = [
  { type: "target" as const, position: Position.Top, x: CARD_W / 2, y: 0, width: 1, height: 1 },
  { type: "source" as const, position: Position.Bottom, x: CARD_W / 2, y: CARD_H, width: 1, height: 1 },
];

/** The line above the maps no arrow touches. */
export function Apart({ data }: NodeProps<Node<{ text: string }>>): React.JSX.Element {
  return <div className="flex size-full items-start text-sm font-medium text-muted-foreground">{data.text}</div>;
}
