/** A ticket only the owner can decide, answered in place. */
import { IconChecklist, IconHelpCircle, IconThumbUp } from "@tabler/icons-react";
import { useState } from "react";
import type * as React from "react";
import type { TicketRow } from "@sb-hub/contract";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { IN_WIDGET, READONLY } from "@/lib/api.ts";
import { mapTitle, tkey } from "@/lib/board.ts";
import { say } from "@/lib/notice.ts";
import { cn } from "@/lib/utils";
import { Markdown } from "./Markdown.tsx";
import { MapName, TicketTitle, ToneIcon } from "./bits.tsx";
import { useBoard } from "./context.tsx";

/** One decision ticket: its question, its options as buttons (the recommended one filled), and a line for the owner's own answer. */
export function DecideLine({ t }: { t: TicketRow }): React.JSX.Element {
  const { writes, down } = useBoard();
  const [sending, setSending] = useState<string | null>(null);
  const [own, setOwn] = useState("");
  const options = t.options ?? [];
  const off = down || sending !== null || (READONLY && !IN_WIDGET);
  const rule = async (text: string): Promise<void> => {
    setSending(text);
    const out = await writes.ticket("rule", { key: tkey(t), text }, "Answer saved on the ticket.");
    setSending(null);
    say(out);
    if (out.ok) setOwn("");
  };
  const asks = options.length > 0;
  return (
    <li className="flex gap-3 py-4 pr-1 pl-5">
      <div className="pt-0.5">
        <ToneIcon icon={asks ? IconHelpCircle : IconChecklist} tone={asks ? "brand" : "muted"} label={asks ? "a question for you" : "a task for you"} />
      </div>
      <div className="flex min-w-0 flex-1 flex-col gap-3">
        <div className="flex min-w-0 flex-col gap-0.5">
          <div className="flex items-start gap-1">
            <TicketTitle itemKey={tkey(t)} links={t.links} className="leading-snug text-pretty">
              {t.title}
            </TicketTitle>
          </div>
          <p className="truncate text-xs text-muted-foreground">
            <MapName links={t.links} name={t.map.split("/").pop() ?? ""} title={mapTitle(t)} />
            {` · ${t.type}`}
          </p>
        </div>
        {asks && (
          <>
            {t.question !== "" && <Markdown text={t.question} className="text-sm leading-relaxed text-foreground/85" />}
            <div role="group" aria-label="Options" className="flex flex-col gap-2">
              {options.map((o) => (
                <button
                  key={o.text}
                  type="button"
                  disabled={off}
                  className={cn(
                    "flex w-full flex-col-reverse items-start gap-1 rounded-lg border px-3 py-2.5 sm:flex-row sm:gap-3 text-left text-sm leading-snug transition-colors hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none disabled:pointer-events-none disabled:opacity-50",
                    o.recommended && "border-brand/50 bg-brand-soft/60 hover:bg-brand-soft",
                  )}
                  onClick={() => {
                    void rule(o.text);
                  }}
                >
                  <span className="min-w-0 text-pretty sm:flex-1">{sending === o.text ? "Saving…" : o.text}</span>
                  {o.recommended && (
                    <span className="flex shrink-0 items-center gap-1 pt-px text-xs font-medium text-brand">
                      <IconThumbUp className="size-3.5" aria-hidden />
                      Recommended
                    </span>
                  )}
                </button>
              ))}
            </div>
            <form
              className="flex gap-2"
              onSubmit={(e) => {
                e.preventDefault();
                if (own.trim()) void rule(own.trim());
              }}
            >
              <Input
                value={own}
                onChange={(e) => {
                  setOwn(e.target.value);
                }}
                placeholder="Or answer in your own words"
                aria-label={`Your own answer to: ${t.title}`}
                disabled={off}
                className="h-9 min-w-0 flex-1 text-sm"
              />
              <Button type="submit" size="sm" variant="outline" disabled={off || !own.trim()} className="h-9">
                {sending === own.trim() && own.trim() ? "Saving…" : "Answer"}
              </Button>
            </form>
          </>
        )}
      </div>
    </li>
  );
}
