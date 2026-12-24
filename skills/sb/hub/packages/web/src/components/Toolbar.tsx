/** The one toolbar: pause, the run's status (when it should be done, what runs, accounts and usage), then restart, the command menu, settings and the theme. */
import { IconCommand, IconMoon, IconRefresh, IconSearch, IconSettings, IconSun } from "@tabler/icons-react";
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import type * as React from "react";
import { RestartLanding, type State } from "@sb-hub/contract";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { get, IN_PHONE, IN_WIDGET, post } from "@/lib/api.ts";
import { plural } from "@/lib/board.ts";
import { setGraphLayout, useGraphLayout, type GraphLayout } from "@/lib/layout.ts";
import { say } from "@/lib/notice.ts";
import { setTheme, useTheme } from "@/lib/theme.ts";
import { cn } from "@/lib/utils";
import { RunIcon } from "./bits.tsx";
import { Devices } from "./Devices.tsx";
import { KeptFolders } from "./KeptFolders.tsx";
import { PhoneLink } from "./PhoneLink.tsx";
import { Status } from "./Status.tsx";
import { useBoard } from "./context.tsx";
import { WindowFigure } from "./WindowFigure.tsx";

export function Toolbar({ onCommand }: { onCommand: () => void }): React.JSX.Element {
  const { state, queueWrite, down, busy } = useBoard();
  const q = state.queue;
  const off = down || busy;
  return (
    <div className="flex items-center gap-1.5">
      <Button
        size="sm"
        variant={q.paused ? "brand" : "outline"}
        disabled={off}
        onClick={() => {
          void queueWrite("POST /api/queue/pause", { paused: !q.paused }, q.paused ? "Resumed: the queue runs." : "Paused: nothing new starts.");
        }}
      >
        <RunIcon paused={q.paused} />
        {q.paused ? "Resume" : "Pause"}
      </Button>
      <WindowFigure />
      <Status />
      {!IN_WIDGET && <Devices />}
      {!IN_WIDGET && <RestartHub />}
      <Button variant="outline" size="sm" onClick={onCommand} aria-label="Commands" aria-keyshortcuts="Meta+K" className="hidden gap-1 text-muted-foreground sm:inline-flex">
        <IconSearch aria-hidden />
        <kbd className="flex items-center font-sans text-xs">
          <IconCommand className="size-3!" aria-hidden />K
        </kbd>
      </Button>
      <Button variant="ghost" size="icon-sm" onClick={onCommand} aria-label="Commands" className="sm:hidden">
        <IconSearch aria-hidden />
      </Button>
      <Settings />
      <ThemeToggle />
    </div>
  );
}

/** Tickets or repo locks currently in a landing. */
export function activeLandings(state: State): string[] {
  const out: string[] = [];
  for (const [k, v] of Object.entries(state.locks)) {
    if (v.landing !== undefined) {
      if (!out.includes(v.landing.key)) out.push(v.landing.key);
    } else if (k.startsWith("land:") && !out.includes(k)) {
      out.push(k);
    }
  }
  for (const k of Object.keys(state.queue.checking ?? {})) {
    if (!out.includes(k)) out.push(k);
  }
  for (const i of state.queue.items) {
    if (i.state === "landing" && !out.includes(i.key)) out.push(i.key);
  }
  return out;
}

type RestartPhase = "idle" | "waiting" | "restarting" | "asked";

const sleep = (ms: number): Promise<void> => new Promise((r) => { setTimeout(r, ms); });

async function waitForHubReturn(
  beforeItems: number,
  beforeRunning: number,
  qc: QueryClient,
  alive: React.RefObject<boolean>,
  setPhase: (v: RestartPhase) => void,
): Promise<void> {
  // Give the old hub time to exit (150 ms) before polling for the restarted one.
  await sleep(350);
  const deadline = Date.now() + 35_000;
  while (alive.current && Date.now() < deadline) {
    try {
      const next = await get("GET /api/state");
      qc.setQueryData<State>(["state"], next);
      void qc.invalidateQueries({ queryKey: ["tickets"] });
      void qc.invalidateQueries({ queryKey: ["nights"] });
      const afterItems = next.queue.items.length;
      const afterRunning = next.queue.items.filter((i) => i.state === "running").length;
      say({
        ok: true,
        words: `Hub restarted: ${plural(afterItems, "queue item")}, ${String(afterRunning)} running (was ${String(beforeItems)} ${beforeItems === 1 ? "item" : "items"}, ${String(beforeRunning)} running).`,
      });
      setPhase("idle");
      return;
    } catch {
      await sleep(500);
    }
  }
  if (alive.current) {
    say({ ok: false, words: "The hub did not answer within 35 s; check its log." });
    setPhase("idle");
  }
}

/** The hub took the restart into its own safe restart (POST /api/restart answered `waits`): it waits for anything a
 * restart would cut, builds the page, restarts through the service and checks the new hub. The board watches for a
 * new hub process (its queue lock's holder changes), for up to three hours. */
async function waitForNewHub(
  holder: string | undefined,
  beforeItems: number,
  beforeRunning: number,
  qc: QueryClient,
  alive: React.RefObject<boolean>,
  setPhase: (v: RestartPhase) => void,
): Promise<void> {
  const deadline = Date.now() + 3 * 3600_000;
  while (alive.current && Date.now() < deadline) {
    await sleep(3000);
    try {
      const next = await get("GET /api/state");
      if (next.queue_lock?.holder === undefined || next.queue_lock.holder === holder) continue;
      qc.setQueryData<State>(["state"], next);
      void qc.invalidateQueries({ queryKey: ["tickets"] });
      void qc.invalidateQueries({ queryKey: ["nights"] });
      const afterRunning = next.queue.items.filter((i) => i.state === "running").length;
      say({
        ok: true,
        words: `Hub restarted: ${plural(next.queue.items.length, "queue item")}, ${String(afterRunning)} running (was ${String(beforeItems)} ${beforeItems === 1 ? "item" : "items"}, ${String(beforeRunning)} running).`,
      });
      setPhase("idle");
      return;
    } catch {
      // the hub is between processes: look again
    }
  }
  if (alive.current) {
    say({ ok: false, words: "The hub has not restarted in three hours; the Run tab says what it waits for." });
    setPhase("idle");
  }
}

async function runRestart(
  force: boolean,
  snapItems: number,
  snapRunning: number,
  qc: QueryClient,
  alive: React.RefObject<boolean>,
  setServerLandings: (v: readonly string[] | null) => void,
  setOpen: (v: boolean) => void,
  setPhase: (v: RestartPhase) => void,
  holder?: string,
): Promise<void> {
  const out = await post("POST /api/restart", force ? { force: true } : {});
  if (!alive.current) return;
  if (out.ok && out.data.waits !== undefined) {
    const waits = out.data.waits;
    setServerLandings(null);
    setOpen(false);
    setPhase("asked");
    say({
      ok: true,
      words: waits === null
        ? "Restart asked: the page builds, then the hub restarts. Workers keep running."
        : `Restart asked: the hub restarts once ${waits} ends. Workers keep running.`,
    });
    void waitForNewHub(holder, out.data.items, out.data.running, qc, alive, setPhase);
    return;
  }
  if (out.ok) {
    setServerLandings(null);
    setOpen(false);
    setPhase("restarting");
    void waitForHubReturn(out.data.items, out.data.running, qc, alive, setPhase);
    return;
  }
  const landing = out.status === 409 ? RestartLanding.safeParse(out.data) : null;
  if (landing?.success === true) {
    setServerLandings(landing.data.landings);
    setOpen(true);
    setPhase("idle");
    return;
  }
  setOpen(false);
  setPhase("idle");
  say({ ok: false, words: out.error || `could not restart (had ${String(snapItems)} items, ${String(snapRunning)} running)` });
}

function RestartHub(): React.JSX.Element {
  const { state, down } = useBoard();
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [phase, setPhase] = useState<RestartPhase>("idle");
  const [serverLandings, setServerLandings] = useState<readonly string[] | null>(null);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);

  const liveLandings = activeLandings(state);
  const landings = serverLandings !== null && serverLandings.length > 0 ? serverLandings : liveLandings;
  const itemCount = state.queue.items.length;
  const running = state.queue.items.filter((i) => i.state === "running").length;

  const holder = state.queue_lock?.holder;
  const trigger = (force: boolean): void => {
    void runRestart(force, itemCount, running, qc, alive, setServerLandings, setOpen, setPhase, holder);
  };

  // When waiting for a landing to finish, start the restart as soon as the lock clears.
  useEffect(() => {
    if (phase === "waiting" && liveLandings.length === 0) {
      void runRestart(false, itemCount, running, qc, alive, setServerLandings, setOpen, setPhase, holder);
    }
  }, [phase, liveLandings.length, itemCount, running, qc, holder]);

  const busyRestart = phase === "restarting";
  const asked = phase === "asked";
  const waitsFor = state.queue.hub_update?.waits ?? null;
  const label = phase === "restarting" ? "Restarting…" : phase === "waiting" ? "Waiting…" : asked ? "Restart asked" : "Restart";

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        if (busyRestart) return;
        setOpen(next);
        if (!next) setServerLandings(null);
      }}
    >
      <PopoverTrigger asChild>
        <Button
          size="sm"
          variant="outline"
          disabled={busyRestart || (down && phase === "idle")}
          aria-label={label}
          title="Restart the hub"
        >
          <IconRefresh className={cn(busyRestart && "animate-spin")} aria-hidden />
          <span className={cn(phase === "idle" && "hidden sm:inline")}>{label}</span>
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-88">
        {asked ? (
          <div className="flex flex-col gap-3">
            <div className="flex flex-col gap-1">
              <p className="text-sm font-semibold">Restart asked</p>
              <p className="text-xs text-muted-foreground">
                {waitsFor === null
                  ? "The hub builds its page, then restarts. Workers keep running."
                  : `It waits for ${waitsFor} to end, so nothing is cut. Workers keep running.`}
              </p>
            </div>
            <div className="flex items-center justify-end gap-2">
              <Button
                size="sm"
                variant="outline"
                onClick={() => {
                  setOpen(false);
                }}
              >
                Close
              </Button>
              <Button
                size="sm"
                variant="destructive"
                onClick={() => {
                  trigger(true);
                }}
              >
                Restart now
              </Button>
            </div>
          </div>
        ) : phase === "waiting" ? (
          <div className="flex flex-col gap-3">
            <div className="flex flex-col gap-1">
              <p className="text-sm font-semibold">Waiting for landing</p>
              <p className="text-xs text-muted-foreground">
                A landing holds a repo lock ({landings.join(", ")}). The hub will restart as soon as it finishes.
              </p>
            </div>
            <div className="flex items-center justify-end gap-2">
              <Button
                size="sm"
                variant="outline"
                onClick={() => {
                  setPhase("idle");
                  setServerLandings(null);
                  setOpen(false);
                }}
              >
                Cancel
              </Button>
              <Button
                size="sm"
                variant="destructive"
                onClick={() => {
                  trigger(true);
                }}
              >
                Restart anyway
              </Button>
            </div>
          </div>
        ) : landings.length > 0 ? (
          <div className="flex flex-col gap-3">
            <div className="flex flex-col gap-1">
              <p className="text-sm font-semibold">Landing in progress</p>
              <p className="text-xs text-muted-foreground">
                A landing holds a repo lock ({landings.join(", ")}). Wait for it to finish, or confirm again to restart anyway.
              </p>
            </div>
            <div className="flex flex-wrap items-center justify-end gap-2">
              <Button
                size="sm"
                variant="outline"
                onClick={() => {
                  setServerLandings(null);
                  setOpen(false);
                }}
              >
                Cancel
              </Button>
              <Button
                size="sm"
                variant="brand"
                onClick={() => {
                  setPhase("waiting");
                }}
              >
                Wait and restart
              </Button>
              <Button
                size="sm"
                variant="destructive"
                onClick={() => {
                  trigger(true);
                }}
              >
                Restart anyway
              </Button>
            </div>
          </div>
        ) : (
          <div className="flex flex-col gap-3">
            <div className="flex flex-col gap-1">
              <p className="text-sm font-semibold">Restart the hub?</p>
              <p className="text-xs text-muted-foreground">
                {running === 1 ? "1 worker keeps running." : `${String(running)} workers keep running.`}
              </p>
            </div>
            <div className="flex items-center justify-end gap-2">
              <Button
                size="sm"
                variant="outline"
                onClick={() => {
                  setOpen(false);
                }}
              >
                Cancel
              </Button>
              <Button
                size="sm"
                variant="brand"
                onClick={() => {
                  trigger(false);
                }}
              >
                Restart hub
              </Button>
            </div>
          </div>
        )}
      </PopoverContent>
    </Popover>
  );
}

const LAYOUTS: readonly [GraphLayout, string, string][] = [
  ["steps", "Steps", "A row per step: each ticket sits below what it waits for, with its times on its box."],
  ["timeline", "Vertical", "Time runs down; a ticket's box is as tall as its run took."],
  ["horizontal", "Horizontal", "Time runs across; a ticket's box is as wide as its run took."],
];

/** The board's settings: how the run's graph and a map's graph are laid out (for this browser), the work folders the
 * hub kept, and the phone link. */
function Settings(): React.JSX.Element {
  const layout = useGraphLayout();
  const [open, setOpen] = useState(false);
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button variant="ghost" size="icon-sm" aria-label="Settings" title="Settings">
          <IconSettings aria-hidden />
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-80">
        <div role="radiogroup" aria-label="Graph layout" className="flex flex-col gap-1.5">
          <p className="text-sm font-semibold">Graph layout</p>
          {LAYOUTS.map(([value, label, hint]) => (
            <button
              key={value}
              type="button"
              role="radio"
              aria-checked={layout === value}
              onClick={() => {
                setGraphLayout(value);
              }}
              className={cn(
                "flex flex-col items-start gap-0.5 rounded-md border px-2.5 py-1.5 text-left text-sm focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none",
                layout === value ? "border-brand bg-brand/10" : "hover:bg-muted",
              )}
            >
              <span className="font-medium">{label}</span>
              <span className="text-xs text-muted-foreground">{hint}</span>
            </button>
          ))}
        </div>
        <KeptFolders />
        {!IN_PHONE && !IN_WIDGET && open && <PhoneLink />}
      </PopoverContent>
    </Popover>
  );
}

function ThemeToggle(): React.JSX.Element {
  const theme = useTheme();
  const dark = theme === "dark" || (theme === "system" && document.documentElement.classList.contains("dark"));
  return (
    <Button
      variant="ghost"
      size="icon-sm"
      aria-label={dark ? "Use the light theme" : "Use the dark theme"}
      title={dark ? "Light theme" : "Dark theme"}
      onClick={() => {
        setTheme(dark ? "light" : "dark");
      }}
    >
      {dark ? <IconSun aria-hidden /> : <IconMoon aria-hidden />}
    </Button>
  );
}
