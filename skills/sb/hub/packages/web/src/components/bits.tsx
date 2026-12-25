/** Small pieces the views share: state icons, section headings, empty lines, checks and pictures. */
import {
  IconBan,
  IconBell,
  IconChevronRight,
  IconCircleCheck,
  IconHelpCircle,
  IconLayoutSidebarRight,
  IconLoader2,
  IconMessage,
  IconNotebook,
  IconPhoto,
  IconPlayerPause,
  IconPlayerPlay,
  IconPlayerTrackNext,
  IconX,
  IconZzz,
  type Icon,
  IconGitBranch,
} from "@tabler/icons-react";
import { useEffect, useRef, useState } from "react";
import type * as React from "react";
import type { Branch, CheckRun, Links, QueueItem } from "@sb-hub/contract";
import { Badge } from "@/components/ui/badge";
import { mediaUrl } from "@/lib/api.ts";
import { plural, projOf } from "@/lib/board.ts";
import { setLink, useLink } from "@/lib/link.ts";
import { cn } from "@/lib/utils";
import type { ProgramKind, Who } from "@/lib/who.ts";
import { isClip, PictureViewer } from "./PictureViewer.tsx";

type Tone = "brand" | "ok" | "warn" | "bad" | "muted";
const TONE: Readonly<Record<Tone, string>> = {
  brand: "text-brand",
  ok: "text-ok",
  warn: "text-warn",
  bad: "text-destructive",
  muted: "text-muted-foreground",
};

/** An agent's state: icon, word and tone. A needs-you bell and a your-turn bubble never read as the same thing. */
const AGENT: Readonly<Record<string, [Icon, string, Tone]>> = {
  working: [IconLoader2, "working", "brand"],
  done: [IconCircleCheck, "done", "ok"],
  blocked: [IconBan, "blocked", "bad"],
  "needs you": [IconBell, "needs you", "bad"],
  "your turn": [IconMessage, "your turn", "brand"],
  waiting: [IconPlayerPause, "waiting", "muted"],
  idle: [IconZzz, "idle", "muted"],
};

export function StateIcon({ state, className }: { state: string | undefined; className?: string }): React.JSX.Element {
  const [Ic, word, tone] = AGENT[state ?? ""] ?? [IconHelpCircle, state ?? "unknown", "muted"];
  return (
    <span role="img" aria-label={word} title={word} className={cn("inline-flex shrink-0", TONE[tone], className)}>
      <Ic className={cn("size-4", state === "working" && "animate-spin [animation-duration:1.6s]")} aria-hidden />
    </span>
  );
}

export function ToneIcon({ icon: Ic, tone, label, spin }: { icon: Icon; tone: Tone; label: string; spin?: boolean }): React.JSX.Element {
  return (
    <span role="img" aria-label={label} title={label} className={cn("inline-flex shrink-0", TONE[tone])}>
      <Ic className={cn("size-4", spin === true && "animate-spin [animation-duration:1.6s]")} aria-hidden />
    </span>
  );
}

export const RunIcon = ({ paused }: { paused: boolean }): React.JSX.Element =>
  paused ? <IconPlayerPlay aria-hidden /> : <IconPlayerPause aria-hidden />;

export function SectionTitle({ children, aside, className }: { children: React.ReactNode; aside?: React.ReactNode; className?: string }): React.JSX.Element {
  return (
    <div className={cn("flex min-h-8 items-center gap-2", className)}>
      <h2 className="text-sm font-semibold">{children}</h2>
      {aside !== undefined && <div className="ml-auto flex items-center gap-1">{aside}</div>}
    </div>
  );
}

export function Empty({ children }: { children: React.ReactNode }): React.JSX.Element {
  return <p className="py-3 text-sm text-muted-foreground">{children}</p>;
}

/** A folding group: native details, so it works with the keyboard and keeps its state across polls. */
export function Fold({
  summary,
  children,
  defaultOpen,
  className,
}: {
  summary: React.ReactNode;
  children: React.ReactNode;
  defaultOpen?: boolean;
  className?: string;
}): React.JSX.Element {
  return (
    <details className={cn("group/fold", className)} open={defaultOpen === true}>
      <summary className="flex min-h-8 items-center gap-1.5 rounded-md text-sm select-none hover:text-foreground">
        <IconChevronRight className="size-3.5 shrink-0 text-muted-foreground transition-transform group-open/fold:rotate-90" aria-hidden />
        {summary}
      </summary>
      {children}
    </details>
  );
}

/** A check exits 75 (EX_TEMPFAIL) when the tool it needs did not answer: it could not run, it did not fail. */
const EX_TEMPFAIL = 75;

/** How one check reads: a skipped one did not run (its commit was already compiled clean), and one that says NOT JUDGED
 * exited 0 without judging the code (ticket 256). */
export function CheckIcon({ check: c }: { check: CheckRun }): React.JSX.Element {
  if (c.skipped !== undefined) return <ToneIcon icon={IconPlayerTrackNext} tone="muted" label="skipped" />;
  if (c.not_judged !== undefined) return <ToneIcon icon={IconHelpCircle} tone="warn" label="not judged" />;
  if (c.code === 0) return <ToneIcon icon={IconCircleCheck} tone="ok" label="passed" />;
  if (c.code === EX_TEMPFAIL) return <ToneIcon icon={IconBan} tone="warn" label="could not run" />;
  return <ToneIcon icon={IconX} tone="bad" label="failed" />;
}

/** What a check's line says after its command: why it was skipped, or its exit code and time. */
export const checkWords = (c: CheckRun): string =>
  c.skipped !== undefined
    ? `skipped: ${c.skipped}`
    : `${c.not_judged !== undefined ? "not judged, " : ""}${c.code === null ? "timed out" : `exit ${String(c.code)}`} · ${String(Math.round(c.secs))} s`;

export function Checks({ checks }: { checks: readonly CheckRun[] }): React.JSX.Element | null {
  if (checks.length === 0) return null;
  const notRun = checks.filter((c) => c.code === EX_TEMPFAIL).length;
  const bad = checks.filter((c) => c.code !== 0 && c.code !== EX_TEMPFAIL).length;
  const skipped = checks.filter((c) => c.skipped !== undefined).length;
  const unjudged = checks.filter((c) => c.not_judged !== undefined).length;
  const passed = checks.length - skipped - unjudged;
  return (
    <Fold
      summary={
        bad > 0 ? (
          <span className="font-medium text-destructive">{`${String(bad)} of ${plural(checks.length, "check")} failed`}</span>
        ) : notRun > 0 ? (
          <span className="font-medium text-warn">{`${String(notRun)} of ${plural(checks.length, "check")} could not run`}</span>
        ) : (
          <span className="text-ok">
            {[`${plural(passed, "check")} passed`, ...(unjudged > 0 ? [`${String(unjudged)} not judged`] : []), ...(skipped > 0 ? [`${String(skipped)} skipped`] : [])].join(", ")}
          </span>
        )
      }
    >
      <ul className="mt-1 flex flex-col gap-2 pl-5">
        {checks.map((c, n) => (
          <li key={`${c.cmd}-${String(n)}`} className="flex flex-col gap-1 text-xs">
            <div className="flex flex-wrap items-center gap-1.5">
              <CheckIcon check={c} />
              <code className="font-mono break-all">{c.cmd}</code>
              <span className="text-muted-foreground">{checkWords(c)}</span>
            </div>
            {c.tail && <pre className="max-h-48 overflow-auto rounded-md bg-muted p-2 font-mono text-[11px] whitespace-pre-wrap text-muted-foreground">{c.tail}</pre>}
          </li>
        ))}
      </ul>
    </Fold>
  );
}

const MEDIA = /\.(png|jpe?g|gif|webp|mp4|webm)$/i;

/**
 * A run's pictures: three thumbnails in a row, every one full width, or (compact) one small link that names how many.
 * A click opens the picture viewer over the page (Esc closes it), so nothing leaves the board; Cmd- or Ctrl-click
 * still opens the file in its own tab.
 */
export function Pictures({ item, full, compact }: { item: QueueItem; full?: boolean; compact?: boolean }): React.JSX.Element | null {
  const [open, setOpen] = useState("");
  const ms = (item.media ?? []).filter((n) => MEDIA.test(n));
  if (ms.length === 0) return null;
  const show = (n: string) => (ev: React.MouseEvent): void => {
    if (ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.button !== 0) return;
    ev.preventDefault();
    setOpen(n);
  };
  const viewer = open !== "" && <PictureViewer runKey={item.key} names={ms} name={open} onPick={setOpen} onClose={() => { setOpen(""); }} />;
  if (compact === true) {
    const first = ms[0] ?? "";
    return (
      <>
        <a
          href={mediaUrl(item.key, first)}
          onClick={show(first)}
          aria-label={`${plural(ms.length, "picture")}: open ${first}${ms.length > 1 ? ` and ${String(ms.length - 1)} more` : ""}`}
          title={ms.join(", ")}
          className="inline-flex h-6 items-center gap-1 rounded-md px-1.5 text-xs text-muted-foreground hover:text-foreground hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
        >
          <IconPhoto className="size-3.5" aria-hidden />
          {plural(ms.length, "picture")}
        </a>
        {viewer}
      </>
    );
  }
  if (full === true) {
    return (
      <div className="flex flex-col gap-3">
        {ms.map((n) => (
          <figure key={n} className="min-w-0">
            {isClip(n) ? (
              <video src={`${mediaUrl(item.key, n)}#t=0.1`} controls preload="metadata" playsInline aria-label={n} className="w-full rounded-md border bg-muted" />
            ) : (
              <a href={mediaUrl(item.key, n)} onClick={show(n)} aria-label={`Open ${n}`}>
                <img loading="lazy" src={mediaUrl(item.key, n)} alt={n} className="max-h-[60vh] w-full rounded-md border bg-muted object-contain" />
              </a>
            )}
            <figcaption className="mt-1 text-xs break-all text-muted-foreground">{n}</figcaption>
          </figure>
        ))}
        {viewer}
      </div>
    );
  }
  const more = ms.length - 3;
  return (
    <div className="grid max-w-72 grid-cols-3 gap-1.5">
      {ms.slice(0, 3).map((n) => (
        <a key={n} href={mediaUrl(item.key, n)} onClick={show(n)} aria-label={`Open ${n}`} title={n} className="relative block aspect-[3/2] overflow-hidden rounded-md border bg-muted">
          {isClip(n) ? (
            <video src={`${mediaUrl(item.key, n)}#t=0.1`} preload="metadata" muted playsInline aria-label={n} className="size-full object-cover" />
          ) : (
            <img loading="lazy" src={mediaUrl(item.key, n)} alt={n} className="size-full object-cover" />
          )}
        </a>
      ))}
      {more > 0 && (
        <button type="button" onClick={() => { setOpen(ms[3] ?? ""); }} className="col-span-3 text-left text-xs text-muted-foreground hover:text-foreground hover:underline">
          {plural(more, "more picture")}
        </button>
      )}
      {viewer}
    </div>
  );
}

/**
 * A ticket's title: it opens the ticket in Obsidian (the hub renders no ticket text), and a small button beside it opens the
 * panel (digest and actions). With no note to open, the title opens the panel itself. `stretch` makes the whole row the link.
 */
export function TicketTitle({ itemKey, links, className, stretch, children }: { itemKey: string; links: Links | undefined; className?: string; stretch?: boolean; children: React.ReactNode }): React.JSX.Element {
  const href = links?.ticket ?? null;
  const open = (): void => {
    setLink({ t: itemKey });
  };
  const cls = cn("min-w-0 text-left text-sm font-medium hover:underline focus-visible:underline focus-visible:outline-none", stretch === true && "after:absolute after:inset-0 after:content-['']", className);
  return (
    <>
      {href === null ? (
        <button type="button" onClick={open} className={cls}>
          {children}
        </button>
      ) : (
        <a href={href} title="Open in Obsidian" className={cls}>
          {children}
        </a>
      )}
      {href !== null && (
        <button
          type="button"
          aria-label="Show details"
          title="Show details and actions"
          onClick={open}
          className="relative z-10 -my-1 inline-flex size-7 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
        >
          <IconLayoutSidebarRight className="size-4" aria-hidden />
        </button>
      )}
    </>
  );
}

/** A map's name, opening its map note in Obsidian when it has one. */
export function MapName({ links, name, title }: { links: Links | undefined; name: string; title?: string }): React.JSX.Element {
  const href = links?.map ?? null;
  if (href === null) return <span title={title}>{name}</span>;
  return (
    <a href={href} title={title === undefined ? "Open the map in Obsidian" : `${title} · open the map in Obsidian`} className="relative z-10 underline-offset-2 hover:underline">
      {name}
    </a>
  );
}

/** A colour per program, clear of the status tones; the words carry the meaning. */
const PROGRAM_COLOUR: Readonly<Record<ProgramKind, string>> = {
  claude: "border-transparent bg-pink-100 text-pink-800 dark:bg-pink-950 dark:text-pink-200",
  codex: "border-transparent bg-cyan-100 text-cyan-800 dark:bg-cyan-950 dark:text-cyan-200",
  agy: "border-transparent bg-violet-100 text-violet-800 dark:bg-violet-950 dark:text-violet-200",
};

/** The labels that say who runs a ticket: its model, then its program; each left out while unknown. */
export function WhoLabels({ who }: { who: Who }): React.JSX.Element {
  // a long model name wraps in its label; it is never cut
  const whole = "whitespace-normal break-all";
  return (
    <>
      {who.model !== null && (
        <Badge data-testid="who-model" className={cn(whole, "text-foreground")}>
          {who.model}
        </Badge>
      )}
      {who.program !== null && who.kind !== null && (
        <Badge data-testid="who-program" className={cn(whole, PROGRAM_COLOUR[who.kind])}>
          {who.program}
        </Badge>
      )}
    </>
  );
}

/** The worker's report and log, which open in Obsidian: a link is there only when the note is. */
/** The branch an agent works in (ticket 217); the repo's main folder says so by name. Nothing when the hub knows none. */
export function BranchTag({ branch, className }: { branch: Branch | undefined; className?: string }): React.JSX.Element | null {
  if (branch === undefined) return null;
  const words = branch.main ? `main folder · ${branch.name}` : branch.name;
  return (
    <span data-testid="branch" title={words} className={cn("flex max-w-full min-w-0 items-center gap-1 text-xs text-muted-foreground", className)}>
      <IconGitBranch className="size-3.5 shrink-0" aria-hidden />
      <span className="sr-only">Branch: </span>
      <span className="truncate">{words}</span>
    </span>
  );
}

export function FileLinks({ item }: { item: QueueItem }): React.JSX.Element | null {
  const found: [string, string | null][] = [["Report", item.links.report], ["Review", item.links.review ?? null], ["Log", item.links.log]];
  const shown = found.filter((x): x is [string, string] => x[1] !== null);
  if (shown.length === 0) return null;
  return (
    <div className="relative z-10 flex flex-wrap gap-3 text-xs">
      {shown.map(([word, href]) => (
        <a key={word} className="inline-flex items-center gap-1 text-brand underline-offset-2 hover:underline" href={href} title={`Open the ${word.toLowerCase()} in Obsidian`}>
          <IconNotebook className="size-3.5" aria-hidden />
          {word}
        </a>
      ))}
    </div>
  );
}

/** Names counted, the most first. */
export function tally(names: readonly string[]): [string, number][] {
  const by = new Map<string, number>();
  for (const n of names) if (n !== "") by.set(n, (by.get(n) ?? 0) + 1);
  return [...by].sort(([a, x], [b, y]) => y - x || a.localeCompare(b));
}

/**
 * A chip per project, and All: a click narrows the page to that project, as the sidebar does, so the filter is at hand
 * where the sidebar is folded away. It keeps the view on screen, Home too. Nothing when there is only one project and none is picked.
 */
export function ProjectChips({ counts, label }: { counts: readonly [string, number][]; label: string }): React.JSX.Element | null {
  const link = useLink();
  const current = link.project || projOf(link.map);
  if (counts.length < 2 && current === "") return null;
  const chip = (on: boolean): string =>
    cn(
      "inline-flex h-7 shrink-0 items-center gap-1.5 rounded-full border px-2.5 text-xs focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none",
      on ? "border-foreground bg-foreground text-background" : "text-muted-foreground hover:text-foreground",
    );
  return (
    <ScrollRow label={label}>
      <button type="button" aria-pressed={current === ""} className={chip(current === "")} onClick={() => { setLink({ project: "", map: "", view: link.view }); }}>
        All projects
      </button>
      {counts.map(([p, n]) => (
        <button
          key={p}
          type="button"
          aria-pressed={current === p}
          className={chip(current === p)}
          onClick={() => { setLink({ project: current === p ? "" : p, map: "", view: link.view }); }}
        >
          {p}
          <span className="tabular-nums opacity-70">{n}</span>
        </button>
      ))}
    </ScrollRow>
  );
}

/**
 * A row of chips that scrolls sideways with no scrollbar: an edge fades while there is more past it, and the mouse
 * wheel scrolls it sideways.
 */
export function ScrollRow({ children, className, label }: { children: React.ReactNode; className?: string; label: string }): React.JSX.Element {
  const ref = useRef<HTMLDivElement>(null);
  const [edges, setEdges] = useState({ left: false, right: false });
  useEffect(() => {
    const el = ref.current;
    if (el === null) return;
    const measure = (): void => {
      const left = el.scrollLeft > 1;
      const right = el.scrollLeft + el.clientWidth < el.scrollWidth - 1;
      setEdges((e) => (e.left === left && e.right === right ? e : { left, right }));
    };
    const wheel = (ev: WheelEvent): void => {
      if (el.scrollWidth <= el.clientWidth || Math.abs(ev.deltaX) > Math.abs(ev.deltaY)) return;
      ev.preventDefault();
      el.scrollLeft += ev.deltaY;
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    el.addEventListener("scroll", measure, { passive: true });
    el.addEventListener("wheel", wheel, { passive: false });
    return () => {
      ro.disconnect();
      el.removeEventListener("scroll", measure);
      el.removeEventListener("wheel", wheel);
    };
  }, []);
  const fade = `linear-gradient(to right, ${edges.left ? "transparent, black 2rem" : "black"}, ${edges.right ? "black calc(100% - 2rem), transparent" : "black"})`;
  return (
    <div
      ref={ref}
      role="group"
      aria-label={label}
      style={{ maskImage: fade, WebkitMaskImage: fade }}
      className={cn("flex items-center gap-1.5 overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden", className)}
    >
      {children}
    </div>
  );
}

/** An on/off switch; `label` says what is on when it is. */
export function Toggle({ on, label, title, disabled, onFlip }: { on: boolean; label: string; title: string; disabled: boolean; onFlip: () => void }): React.JSX.Element {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-label={label}
      title={title}
      disabled={disabled}
      onClick={onFlip}
      className={cn("relative inline-flex h-5 w-9 shrink-0 items-center rounded-full border transition-colors focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none disabled:opacity-50", on ? "bg-brand" : "bg-muted")}
    >
      <span className={cn("block size-3.5 rounded-full bg-background shadow transition-transform", on ? "translate-x-4.5" : "translate-x-0.5")} />
    </button>
  );
}
