/**
 * A queue row's title (ticket 118): a bundle's row is named for the bundle and its ticket count, and opens to each of
 * its tickets with its state; each ticket's title opens its sheet as any ticket's does. A single item keeps its
 * ticket's title.
 */
import { IconChevronRight, IconStack2 } from "@tabler/icons-react";
import type * as React from "react";
import type { QueueItem } from "@sb-hub/contract";
import { Badge } from "@/components/ui/badge";
import { bundleOf, bundleTitle, type BundleState } from "@/lib/bundle.ts";
import { cn } from "@/lib/utils";
import { TicketTitle } from "./bits.tsx";
import { useBoard } from "./context.tsx";

const TONE: Readonly<Record<BundleState, "neutral" | "brand" | "ok" | "warn" | "bad">> = {
  waiting: "neutral",
  working: "brand",
  landed: "ok",
  "back in queue": "warn",
  dropped: "neutral",
};

/** "repo/one#2" in words when the ticket list does not have it: "repo/one ticket 2". */
const keyWords = (key: string): string => key.replace(/#(\d+)$/, " ticket $1");

export function RowTitle({ item, title, className }: { item: QueueItem; title: string; className: string }): React.JSX.Element {
  const { ix } = useBoard();
  const b = bundleOf(item);
  if (b === null) {
    return (
      <TicketTitle itemKey={item.key} links={item.links} className={className}>
        {title}
      </TicketTitle>
    );
  }
  return (
    <details data-testid="bundle" data-key={item.key} className="group/bundle min-w-0 flex-1">
      <summary className="flex cursor-pointer list-none items-start gap-1 rounded-md text-sm font-medium hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none [&::-webkit-details-marker]:hidden">
        <IconChevronRight className="mt-0.5 size-4 shrink-0 text-muted-foreground transition-transform group-open/bundle:rotate-90" aria-hidden />
        <IconStack2 className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-label="bundle" />
        <span className={cn("min-w-0", className)}>{bundleTitle(b)}</span>
      </summary>
      <ol aria-label={`The tickets of ${b.name}`} className="mt-1 ml-2 flex flex-col gap-1 border-l pl-3">
        {b.tickets.map((t, n) => {
          const row = ix.byKey.get(t.key);
          return (
            <li key={t.key} data-testid="bundle-ticket" data-key={t.key} data-state={t.state} className="flex items-start gap-2 text-sm">
              <span className="w-3 shrink-0 pt-px text-xs text-muted-foreground tabular-nums">{n + 1}</span>
              <span className="flex min-w-0 flex-1 items-start gap-1">
                <TicketTitle itemKey={t.key} links={row?.links} className="line-clamp-2 flex-1 font-normal">
                  {row?.title ?? (t.key === item.key && item.title ? item.title : keyWords(t.key))}
                </TicketTitle>
              </span>
              <Badge tone={TONE[t.state]} {...(t.note !== "" && { title: t.note })}>
                {t.state}
              </Badge>
            </li>
          );
        })}
      </ol>
    </details>
  );
}
