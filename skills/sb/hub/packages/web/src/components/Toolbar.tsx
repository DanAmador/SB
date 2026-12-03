/** The one toolbar: pause, the run's status (when it should be done, what runs, accounts and usage), then the command menu, settings and the theme. */
import { IconCommand, IconMoon, IconSearch, IconSettings, IconSun } from "@tabler/icons-react";
import type * as React from "react";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { setGraphLayout, useGraphLayout, type GraphLayout } from "@/lib/layout.ts";
import { setTheme, useTheme } from "@/lib/theme.ts";
import { cn } from "@/lib/utils";
import { RunIcon } from "./bits.tsx";
import { Status } from "./Status.tsx";
import { useBoard } from "./context.tsx";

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
      <Status />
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

const LAYOUTS: readonly [GraphLayout, string, string][] = [
  ["vertical", "Vertical", "Time runs down; a ticket's box is as tall as its run took."],
  ["horizontal", "Horizontal", "Time runs across; a ticket's box is as wide as its run took."],
];

/** The board's settings, for this browser: how the run's graph and a map's graph are laid out. */
function Settings(): React.JSX.Element {
  const layout = useGraphLayout();
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button variant="ghost" size="icon-sm" aria-label="Settings" title="Settings">
          <IconSettings aria-hidden />
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-72">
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
