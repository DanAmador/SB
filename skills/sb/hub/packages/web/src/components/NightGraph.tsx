/** The run's graph in the layout chosen in Settings: by steps (what waits for what, the default the owner asked for on
 * 2026-12-24), vertical (time down) or horizontal (15-minute columns, time across). */
import type * as React from "react";
import type { Night, QueueItem } from "@sb-hub/contract";
import { useGraphLayout } from "@/lib/layout.ts";
import { NightGraphAcross } from "./NightGraphAcross.tsx";
import { NightGraphDown } from "./NightGraphDown.tsx";

export interface NightGraphProps {
  items?: readonly QueueItem[];
  title?: string;
  frozen?: Pick<Night, "maps" | "repos" | "ended">;
  /** One agent's tickets: every other box steps back. */
  lit?: ReadonlySet<string> | null;
  /** What stands here when there is no box to draw. */
  empty?: React.JSX.Element;
}

export function NightGraph(props: NightGraphProps): React.JSX.Element | null {
  return useGraphLayout() === "horizontal" ? <NightGraphAcross {...props} /> : <NightGraphDown {...props} />;
}
