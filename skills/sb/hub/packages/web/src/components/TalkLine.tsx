/** A ticket that needs a talk before it can run alone: its title (opens its sheet), its map, each reason on a line. */
import { IconMessages, IconPoint } from "@tabler/icons-react";
import type * as React from "react";
import type { TicketRow } from "@sb-hub/contract";
import { mapTitle, tkey } from "@/lib/board.ts";
import { MapName, TicketTitle, ToneIcon } from "./bits.tsx";

export function TalkLine({ t }: { t: TicketRow }): React.JSX.Element {
  return (
    <li className="flex gap-3 py-3">
      <div className="pt-0.5">
        <ToneIcon icon={IconMessages} tone="warn" label="needs a talk" />
      </div>
      <div className="flex min-w-0 flex-1 flex-col gap-1.5">
        <div className="flex min-w-0 flex-col gap-0.5">
          <div className="flex items-start gap-1">
            <TicketTitle itemKey={tkey(t)} links={t.links} className="leading-snug text-pretty break-words">
              {t.title}
            </TicketTitle>
          </div>
          <p className="text-xs break-words text-muted-foreground">
            <MapName links={t.links} name={mapTitle(t)} title={t.map} />
            {` · #${String(t.num)}`}
          </p>
        </div>
        <ul aria-label={`Why ${t.title} cannot run alone`} className="flex flex-col gap-1">
          {(t.not_ready ?? []).map((r) => (
            <li key={r} className="flex items-start gap-1.5 text-sm leading-snug text-foreground/85">
              <IconPoint className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden />
              <span className="min-w-0 break-words text-pretty">{r}</span>
            </li>
          ))}
        </ul>
      </div>
    </li>
  );
}
