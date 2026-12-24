/** Settings' list of resolved tickets' work folders the hub could not remove, per project, with their size and why. */
import type * as React from "react";
import { plural } from "@/lib/board.ts";
import { useBoard } from "./context.tsx";

export function diskSize(bytes: number): string {
  if (bytes >= 1e9) return `${(bytes / 1e9).toFixed(1)} GB`;
  return `${String(Math.round(bytes / 1e6))} MB`;
}

const last = (path: string): string => path.split("/").filter(Boolean).pop() ?? path;

export function KeptFolders(): React.JSX.Element | null {
  const { state } = useBoard();
  const repos = Object.entries(state.kept_folders ?? {});
  if (repos.length === 0) return null;
  return (
    <section aria-label="Kept folders" data-testid="kept-folders" className="flex flex-col gap-2 border-t pt-3">
      <p className="text-sm font-semibold">Kept work folders</p>
      <p className="text-xs text-muted-foreground">Their tickets are resolved, but removing them would lose work.</p>
      <div className="flex max-h-72 flex-col gap-2 overflow-y-auto">
        {repos.map(([repo, r]) => (
          <div key={repo} data-testid="kept-repo">
            <p className="text-sm font-medium" title={repo}>
              {last(repo)}
              <span className="ml-1.5 text-xs font-normal text-muted-foreground tabular-nums">
                {r.count === 0 ? `${plural(r.items.length, "branch", "branches")}, no folder` : `${plural(r.count, "folder")}, ${diskSize(r.bytes)}`}
              </span>
            </p>
            <ul className="mt-1 flex flex-col gap-1 text-xs">
              {r.items.map((i) => (
                <li key={`${i.key} ${i.branch}`} title={i.tree ?? i.branch}>
                  <span className="font-medium">{i.key}</span>
                  {i.tree === null && <span className="text-muted-foreground"> (branch only)</span>}
                  <span className="block break-words text-muted-foreground">{i.reason}</span>
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>
    </section>
  );
}
