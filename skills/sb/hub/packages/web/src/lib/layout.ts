/** The graph layout setting. The run's graph runs by steps (what waits for what, the default), or to scale with time
 * down or across; a map's graph runs down, or across with "horizontal". Kept in localStorage for this browser. A stored
 * "vertical" is from before the steps, when it was the default: it reads as the default still. */
import { useSyncExternalStore } from "react";
import { Store } from "./store.ts";

export type GraphLayout = "steps" | "timeline" | "horizontal";
const LAYOUTS: readonly GraphLayout[] = ["steps", "timeline", "horizontal"];
const KEY = "sbhub.graphLayout";

function stored(): GraphLayout {
  try {
    const kept = typeof window === "undefined" ? null : localStorage.getItem(KEY);
    return LAYOUTS.find((l) => l === kept) ?? "steps";
  } catch {
    return "steps";
  }
}
const layout = new Store<GraphLayout>(stored());

export function setGraphLayout(l: GraphLayout): void {
  try {
    localStorage.setItem(KEY, l);
  } catch {
    /* a private window: this view only */
  }
  layout.set(l);
}

export function useGraphLayout(): GraphLayout {
  return useSyncExternalStore(layout.subscribe, layout.get, layout.get);
}
