/**
 * Home's Not landed list (ticket 163): each ticket whose work sits on a hub branch, newest first, with how many
 * commits and why, a Land button each and one Land all. Landing is `queue/land`: no worker runs again.
 */
import { IconGitBranch, IconGitCommit } from "@tabler/icons-react";
import { useState } from "react";
import type * as React from "react";
import { Button } from "@/components/ui/button";
import { folder, isScoped, plural } from "@/lib/board.ts";
import type { NotLanded } from "@/lib/home.ts";
import { say } from "@/lib/notice.ts";
import { setLink } from "@/lib/link.ts";
import { SectionTitle, ToneIcon } from "./bits.tsx";
import { useBoard } from "./context.tsx";
import { MarkSeen, RunLine } from "./EndedRuns.tsx";

export function NotLandedSection({ rows }: { rows: readonly NotLanded[] }): React.JSX.Element | null {
  const { writes, down, busy, scope, ix } = useBoard();
  // the call reads git and claims the tickets before it answers: one at a time, and the button says so
  const [landing, setLanding] = useState<string | null>(null);
  if (rows.length === 0) return null;
  const landable = rows.flatMap((r) => (r.canLand && r.key !== null ? [r.key] : []));
  const runs = rows.flatMap((r) => (r.run ? [r.run.item, ...r.run.behind] : []));
  const land = (id: string, keys: string[] | undefined): void => {
    setLanding(id);
    void writes.land(keys).then(say).finally(() => { setLanding(null); });
  };
  const button = (r: NotLanded): React.ReactNode =>
    r.key === null ? null : (
      <Button
        size="xs"
        variant="brand"
        disabled={down || busy || landing !== null || !r.canLand}
        title={r.canLand ? "Rebases it, runs its checks, lands it and reviews it; no worker runs again" : "It is already in the queue"}
        onClick={() => { land(r.id, [r.key ?? ""]); }}
      >
        <IconGitCommit aria-hidden />
        {landing === r.id ? "Landing…" : "Land"}
      </Button>
    );
  const facts = (r: NotLanded): React.ReactNode => {
    // a run with an outcome says in its own line why: "failed" under "checkout broken" would contradict it
    const why = r.run?.item.outcome === undefined ? r.reason : "";
    if (why === "" && r.commits === 0) return null;
    return (
      <span className="min-w-0 text-xs break-words text-muted-foreground">
        {why !== "" && <span data-testid="not-landed-why" className={why === "failed" ? "font-medium text-destructive" : "font-medium text-warn"}>{why}</span>}
        {r.commits > 0 && `${why === "" ? "" : " · "}${plural(r.commits, "commit")} on `}
        {r.commits > 0 && <code className="font-mono">{r.branches.join(", ")}</code>}
      </span>
    );
  };
  return (
    <section aria-labelledby="not-landed-title" data-testid="home-not-landed" className="flex flex-col gap-2">
      <SectionTitle
        aside={
          <>
            <span className="text-xs text-muted-foreground tabular-nums">{String(rows.length)}</span>
            {runs.length > 0 && <MarkSeen runs={runs} title="Not landed" />}
            {landable.length > 0 && (
              <Button
                size="xs"
                variant="outline"
                disabled={down || busy || landing !== null}
                title="Lands every finished branch that waits, one after the other; no worker runs again"
                // with a project picked, only what is listed here; else the hub finds them all
                onClick={() => { land("all", isScoped(scope) ? landable : undefined); }}
              >
                <IconGitCommit aria-hidden />
                {landing === "all" ? "Landing…" : "Land all"}
              </Button>
            )}
          </>
        }
      >
        <span id="not-landed-title">Not landed</span>
      </SectionTitle>
      <ul className="flex flex-col divide-y rounded-xl border bg-card">
        {rows.map((r) =>
          r.run !== null ? (
            <RunLine key={r.id} row={r.run} project land={{ facts: facts(r), button: button(r), press: r.canLand && landing === null ? () => { land(r.id, [r.key ?? ""]); } : null }} />
          ) : (
            <li key={r.id} data-key={r.key ?? r.id} className="flex gap-3 px-4 py-2">
              <div className="pt-1">
                <ToneIcon icon={IconGitBranch} tone="warn" label="not landed" />
              </div>
              <div className="flex min-w-0 flex-1 flex-col gap-1">
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
                  <div className="min-w-0 flex-auto text-sm font-medium break-words sm:flex-1">
                    {r.key !== null && ix.byKey.has(r.key) ? (
                      <button type="button" className="text-left hover:underline" onClick={() => { setLink({ t: r.key ?? "" }); }}>
                        {ix.byKey.get(r.key)?.title}
                      </button>
                    ) : (
                      (r.title ?? r.key ?? r.branches[0])
                    )}
                  </div>
                  {button(r)}
                </div>
                <span className="text-xs text-muted-foreground">{[r.key, folder(r.repo)].filter(Boolean).join(" · ")}</span>
                {facts(r)}
              </div>
            </li>
          ),
        )}
      </ul>
    </section>
  );
}
