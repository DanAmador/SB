/** Does the open ticket sit beside the graph (Run's Flow tab on a wide screen), or over the page as a sheet. */
import { useSyncExternalStore } from "react";
import { useLink, type Link } from "./link.ts";

/** The sidebar, a graph worth looking at and the panel all fit from here on. */
const WIDE = "(min-width: 80rem)";
const has = (): boolean => typeof matchMedia === "function";
const subscribe = (fn: () => void): (() => void) => {
  if (!has()) return () => undefined;
  const m = matchMedia(WIDE);
  m.addEventListener("change", fn);
  return () => { m.removeEventListener("change", fn); };
};
export const useDockWide = (): boolean => useSyncExternalStore(subscribe, () => has() && matchMedia(WIDE).matches, () => true);

/** A project's panel ("p:<path>") is no ticket: it stays a sheet. A map's table needs the page's width. */
export const docks = (l: Pick<Link, "view" | "rt" | "t" | "map" | "mv">): boolean => l.view === "run" && l.rt === "flow" && !(l.map !== "" && l.mv === "table") && !l.t.startsWith("p:");

export function useDocked(): boolean {
  const wide = useDockWide();
  return docks(useLink()) && wide;
}
