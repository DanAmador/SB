/** How much of each 5-hour window was used (ticket 205): one number on the top line, the windows behind it. */
import type { UsageWindow } from "@sb-hub/contract";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { useBoard } from "./context.tsx";

const percent = (share: number): string => `${String(Math.round(share * 100))}%`;

const when = (end: number): string =>
  new Date((end - 5 * 3600) * 1000).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" });

/** One window in words: the column's tooltip and its accessible name. */
export function windowWords(w: UsageWindow): string {
  const ran = w.queued_h > 0 ? `a session ran ${String(w.busy_h)} of ${String(w.queued_h)} h with work queued` : "nothing was queued";
  return `${w.current ? "Current window" : "Window"} from ${when(w.end)}: ${ran}; ${percent(w.used)} of the limit used.`;
}

function Bar({ share, className }: { share: number; className: string }): React.JSX.Element {
  // a share of 0 keeps a sliver, so an empty window still shows as one
  return <span className={className} style={{ height: `${String(Math.max(3, Math.min(100, share * 100)))}%` }} />;
}

export function WindowFigure(): React.JSX.Element | null {
  const use = useBoard().state.windows;
  if (use === undefined) return null;
  const shown = use.share === null ? "–" : percent(use.share);
  const words = use.share === null
    ? "Nothing was queued in the 5-hour windows shown."
    : `A session ran for ${shown} of the hours with work queued (${String(use.busy_h)} of ${String(use.queued_h)} h).`;
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button variant="ghost" size="sm" className="gap-1 tabular-nums" aria-label={`5-hour windows: ${shown} busy`} title={words}>
          {shown}
          <span className="hidden text-muted-foreground sm:inline">busy</span>
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" className="max-h-[70dvh] w-80 overflow-y-auto">
        <div className="flex flex-col gap-3">
          <div className="flex flex-col gap-1">
            <p className="text-sm font-semibold">5-hour windows</p>
            <p className="text-xs text-muted-foreground">{words}</p>
          </div>
          {use.accounts.map((a) => (
            <div key={a.name} className="flex flex-col gap-1">
              <p className="text-xs font-medium">{a.name}</p>
              <ul aria-label={`Windows of ${a.name}`} className="flex h-14 items-end gap-1 border-b">
                {a.windows.map((w) => (
                  <li key={w.end} aria-label={windowWords(w)} title={windowWords(w)} className={`flex h-full w-4 items-end gap-px ${w.current ? "rounded-t-sm bg-muted" : ""}`}>
                    <Bar className="flex-1 bg-brand" share={w.queued_h > 0 ? w.busy_h / w.queued_h : 0} />
                    <Bar className="flex-1 bg-muted-foreground/50" share={w.used} />
                  </li>
                ))}
              </ul>
            </div>
          ))}
          <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
            <span className="flex items-center gap-1"><span className="size-2 bg-brand" aria-hidden />busy while work was queued</span>
            <span className="flex items-center gap-1"><span className="size-2 bg-muted-foreground/50" aria-hidden />limit used</span>
            <span>Oldest first; the shaded one runs now.</span>
          </p>
        </div>
      </PopoverContent>
    </Popover>
  );
}
