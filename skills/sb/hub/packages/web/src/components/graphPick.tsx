/** What the run's graph and a map's graph share about the open ticket: the ring on its box, and moving to it when it is out of view. */
import { useReactFlow, useStore, useStoreApi } from "@xyflow/react";
import { useEffect } from "react";
import { cn } from "@/lib/utils";

/** The node's own class: a ring on the open ticket's box. */
export const pickedClass = (picked: boolean): string => cn(picked && "rounded-lg outline-3 outline-offset-3 outline-foreground");

/** Brings the open ticket's box into view when the ticket changes and its box is not on screen; a box already in view stays where it is. */
export function Follow({ id }: { id: string }): null {
  const rf = useReactFlow();
  const store = useStoreApi();
  const ready = useStore((s) => s.width > 0 && s.height > 0);
  useEffect(() => {
    const n = id === "" || !ready ? undefined : rf.getNode(id);
    if (n === undefined) return;
    // read when the ticket changes: a later resize moves nothing
    const { width: w, height: h } = store.getState();
    const { x, y, zoom } = rf.getViewport();
    const [nw, nh] = [n.width ?? 0, n.height ?? 0];
    const [left, top] = [n.position.x * zoom + x, n.position.y * zoom + y];
    if (zoom >= 0.6 && left >= 0 && top >= 0 && left + nw * zoom <= w && top + Math.min(nh, 120) * zoom <= h) return;
    void rf.setCenter(n.position.x + nw / 2, n.position.y + Math.min(nh / 2, 160), { zoom: Math.max(zoom, 0.85), duration: 300 });
  }, [id, ready, rf, store]);
  return null;
}
