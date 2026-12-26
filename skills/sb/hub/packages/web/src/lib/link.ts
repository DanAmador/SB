/** The page link holds the view, the filters and the open ticket, so a reload or a shared link opens the same board. */
import { useSyncExternalStore } from "react";
import { SHOWS, type Show } from "./board.ts";
import { Store } from "./store.ts";

/**
 * Home is the landing view: how the run goes and the one list of what waits for you (tickets 334, 347); the old
 * ?view=waits lands on that list. Run is the night map by map;
 * the old ?view=runs and ?view=queue land on it, and so does a link with no view that names something only Run shows
 * (a Run tab, a session, a project or map, the ticket table's filters), as every such link did before Home.
 */
export const VIEWS = ["home", "run", "history"] as const;
export type View = (typeof VIEWS)[number];
export const DEFAULT_VIEW: View = "home";
/** The link keys only the Run view reads: a link with one of them and no view opens Run, not Home. */
const RUN_KEYS = ["rt", "fm", "sess", "project", "map", "mv", "ms", "ts", "tt", "tp", "sort", "page", "s"] as const;

/** The Run view's own tabs: the graph (the main one), what runs now, the night map by map, and the queue. */
export const RUN_TABS = ["flow", "running", "maps", "queue"] as const;
export type RunTab = (typeof RUN_TABS)[number];
export const DEFAULT_RUN_TAB: RunTab = "flow";

export interface Link {
  readonly view: View;
  /** The Run view's open tab. The old ?view=queue lands on Queue, ?view=sessions on Running. */
  readonly rt: RunTab;
  /** The map opened from its card in the run's graph (groupOf in nightGraphLayers.ts); "" shows the cards. */
  readonly fm: string;
  /** The Queue's search words, and which open tickets. */
  readonly q: string;
  /** The sidebar's pick: a project, and one of its maps. Both empty is Everything. */
  readonly project: string;
  readonly map: string;
  readonly s: Show;
  /** The open ticket's key, "p:<path>" for a project, or "". */
  readonly t: string;
  /** History: the open run's key, and the open picture's name. */
  readonly run: string;
  readonly pic: string;
  /** History's filters: time range, outcome, has pictures ("1"), account, model. */
  readonly range: string;
  readonly out: string;
  readonly pics: string;
  readonly acct: string;
  readonly model: string;
  /** History: the open run's id (a night). */
  readonly night: string;
  /** The open session's id: the Run tab opens its panel. */
  readonly sess: string;
  /** A map's landing: "table" for the ticket table, else the graph. */
  readonly mv: string;
  /** The map graph's picked state chip: boxes of another state dim. Empty picks none. */
  readonly ms: string;
  /** The ticket table's chosen state, type and priority, its sort ("-title" is descending) and its page. */
  readonly ts: string;
  readonly tt: string;
  readonly tp: string;
  readonly sort: string;
  readonly page: string;
}

const KEYS = ["view", "rt", "fm", "q", "project", "map", "s", "t", "run", "night", "pic", "range", "out", "pics", "acct", "model", "sess", "mv", "ms", "ts", "tt", "tp", "sort", "page"] as const;

export function readLink(search: string): Link {
  const s = new URLSearchParams(search);
  const v = s.get("view");
  const show = s.get("s");
  const rt = s.get("rt");
  return {
    view: v === "waits" ? "home" : v === "runs" || v === "queue" || v === "sessions" ? "run" : (VIEWS.find((x) => x === v) ?? (RUN_KEYS.some((k) => s.has(k)) ? "run" : DEFAULT_VIEW)),
    rt: RUN_TABS.find((x) => x === rt) ?? (v === "queue" ? "queue" : v === "sessions" ? "running" : DEFAULT_RUN_TAB),
    fm: s.get("fm") ?? "",
    q: s.get("q") ?? "",
    project: s.get("project") ?? "",
    map: s.get("map") ?? "",
    s: SHOWS.find((x) => x === show) ?? "ready",
    t: s.get("t") ?? "",
    run: s.get("run") ?? "",
    night: s.get("night") ?? "",
    pic: s.get("pic") ?? "",
    range: s.get("range") ?? "",
    out: s.get("out") ?? "",
    pics: s.get("pics") ?? "",
    acct: s.get("acct") ?? "",
    model: s.get("model") ?? "",
    sess: s.get("sess") ?? "",
    mv: s.get("mv") === "table" ? "table" : "",
    ms: s.get("ms") ?? "",
    ts: s.get("ts") ?? "",
    tt: s.get("tt") ?? "",
    tp: s.get("tp") ?? "",
    sort: s.get("sort") ?? "",
    page: s.get("page") ?? "",
  };
}

export function writeLink(link: Link): string {
  const s = new URLSearchParams();
  for (const k of KEYS) {
    const v = link[k];
    if (v && !(k === "view" && v === DEFAULT_VIEW) && !(k === "rt" && v === DEFAULT_RUN_TAB) && !(k === "s" && v === "ready")) s.set(k, v);
  }
  // Home with a Run key kept (a project picked before) names itself, or the link would reopen on Run
  if (link.view === DEFAULT_VIEW && RUN_KEYS.some((k) => s.has(k))) s.set("view", DEFAULT_VIEW);
  const qs = s.toString();
  return qs ? `?${qs}` : "";
}

/** Did the page open from an old link to the Waits for you tab: Home then scrolls to its list. */
export const wantsList = (): boolean => new URLSearchParams(location.search).get("view") === "waits";

const link = new Store<Link>(typeof location === "undefined" ? readLink("") : readLink(location.search));

function subscribe(fn: () => void): () => void {
  const off = link.subscribe(fn);
  const pop = (): void => {
    link.set(readLink(location.search));
  };
  window.addEventListener("popstate", pop);
  return () => {
    off();
    window.removeEventListener("popstate", pop);
  };
}

/** Changes the link. `quiet` never adds a step for Back (the page settling its own address). */
export function setLink(change: Partial<Link>, quiet = false): void {
  const now = link.get();
  // a new project drops the map, which belonged to the old one
  const pChanged = change.project !== undefined && change.project !== now.project && change.map === undefined;
  // a project or map picked on Home (the sidebar, the menu) is shown by Run: go there
  const picks = (change.project !== undefined && change.project !== "") || (change.map !== undefined && change.map !== "");
  const toRun = picks && change.view === undefined && now.view === "home" ? { view: "run" as const } : {};
  const to: Link = { ...now, ...change, ...(pChanged ? { map: "" } : {}), ...toRun };
  // the map opened in the graph belongs to one run seen one way: another view, run, project or map starts at the cards
  const next: Link = change.fm === undefined && (["view", "night", "project", "map"] as const).some((k) => to[k] !== now[k]) ? { ...to, fm: "" } : to;
  // Going somewhere (another view, opening a run, a ticket or a picture) is a step Back returns from; a filter is not.
  const opens = (k: "run" | "t" | "pic"): boolean => now[k] === "" && next[k] !== "";
  const step = !quiet && (next.view !== now.view || next.fm !== now.fm || next.rt !== now.rt || opens("run") || opens("t") || opens("pic"));
  try {
    history[step ? "pushState" : "replaceState"](null, "", `${location.pathname}${writeLink(next)}${location.hash}`);
  } catch {
    // a widget's frame (about:srcdoc, a blob) has no address to change: the view still switches in memory
  }
  link.set(next);
}

export function useLink(): Link {
  return useSyncExternalStore(subscribe, link.get, link.get);
}
