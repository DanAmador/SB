/**
 * Run's first block (ticket 158): the first few things that wait for you, out of Home's list and in its order, one main
 * button and a menu each, and the way to the rest. Home stays the whole list.
 */
import { IconArrowRight, IconHelpCircle, IconLock } from "@tabler/icons-react";
import type * as React from "react";
import { Button } from "@/components/ui/button";
import { plural, seenKey, type Waits } from "@/lib/board.ts";
import { homeOf } from "@/lib/home.ts";
import { useNights } from "@/lib/hub.ts";
import { setLink } from "@/lib/link.ts";
import { SectionTitle, ToneIcon } from "./bits.tsx";
import { useBoard } from "./context.tsx";
import { RunLine } from "./EndedRuns.tsx";

/** As many as leave what runs on a phone's first screen. */
const SHOWN = 3;
const home = (): void => {
  setLink({ view: "home" });
};

export function NeedsYou({ w }: { w: Waits }): React.JSX.Element {
  const { state, scope } = useBoard();
  const nights = useNights();
  const h = homeOf(state, w, nights.data?.nights ?? null, scope);
  const rows: React.JSX.Element[] = [
    ...[...h.unlanded, ...h.short].map((r) => <RunLine key={seenKey(r.item)} row={r} project brief />),
    ...h.questions.map(([id, q]) => (
      <li key={id} data-testid="needs-question" className="flex items-center gap-3 px-4 py-2 text-sm">
        <ToneIcon icon={IconHelpCircle} tone="brand" label="question" />
        <span className="line-clamp-2 min-w-0 flex-1 font-medium">{q.q}</span>
        <Button size="xs" variant="brand" onClick={home}>
          Answer
        </Button>
      </li>
    )),
    ...w.signedOut.map((n) => (
      <li key={`out-${n}`} className="flex items-center gap-3 px-4 py-2 text-sm">
        <ToneIcon icon={IconLock} tone="bad" label="signed out" />
        <span>{`${n} is signed out: sign in again.`}</span>
      </li>
    )),
  ];
  const more = Math.max(0, rows.length - SHOWN);
  const also = [
    more > 0 ? `${String(more)} more` : "",
    w.badWidgets.length > 0 ? plural(w.badWidgets.length, "failing widget") : "",
    h.look > 0 ? `${String(h.look)} landed ${h.look === 1 ? "needs" : "need"} your look` : "",
    h.decisions.length > 0 ? `${plural(h.decisions.length, "ticket")} ${h.decisions.length === 1 ? "needs" : "need"} a decision` : "",
  ].filter(Boolean);
  return (
    <section aria-labelledby="needs-title" data-testid="run-needs" className="mx-auto flex w-full max-w-4xl flex-col gap-1">
      <SectionTitle>
        <span id="needs-title">Needs you</span>
      </SectionTitle>
      {rows.length > 0 && <ul className="flex flex-col divide-y rounded-xl border bg-card">{rows.slice(0, SHOWN)}</ul>}
      {rows.length === 0 && also.length === 0 && <p className="text-sm text-muted-foreground">Nothing needs you.</p>}
      {also.length > 0 && (
        <Button variant="ghost" size="sm" className="h-auto justify-start self-start px-1 py-0.5 text-left whitespace-normal text-brand" onClick={home}>
          {`${also.join(" · ")}: see Home`}
          <IconArrowRight aria-hidden />
        </Button>
      )}
    </section>
  );
}
