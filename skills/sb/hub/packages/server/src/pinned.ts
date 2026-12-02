/**
 * The previous build the hub runs after a failed switch (ticket 135): sbhub.py's switch check writes
 * $SB_HUB_HOME/hub-pinned.json naming a worktree of it, and the service's server hands over to that copy's server
 * (redirect.ts) until the next hub change that lands drops the pin.
 */
import { existsSync, readFileSync, realpathSync } from "node:fs";
import { join, resolve } from "node:path";

const real = (p: string): string => {
  try {
    return realpathSync(p);
  } catch {
    return resolve(p);
  }
};

/** The pinned copy's server to run instead of the one in `here` (the repo this server is in), or undefined. */
export function pinnedServer(home: string, here: string): string | undefined {
  let pin: unknown;
  try {
    pin = JSON.parse(readFileSync(join(home, "hub-pinned.json"), "utf8"));
  } catch {
    return undefined;
  }
  const dir = typeof pin === "object" && pin !== null && "dir" in pin ? pin.dir : undefined;
  if (typeof dir !== "string" || dir === "" || real(dir) === real(here)) return undefined;
  const server = join(dir, "skills/sb/hub/packages/server/src/index.ts");
  return existsSync(server) ? server : undefined;
}
