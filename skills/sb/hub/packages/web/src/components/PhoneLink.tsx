/** The phone link block inside Settings: inline SVG QR code, link with Copy, and start command when the LAN server is down. */
import { IconCheck, IconCopy } from "@tabler/icons-react";
import { useEffect, useState } from "react";
import type * as React from "react";
import { encode } from "uqr";
import type { PhoneAnswer } from "@sb-hub/contract";
import { Button } from "@/components/ui/button";
import { get } from "@/lib/api.ts";

const START_COMMAND = "python3 skills/sb/scripts/sbhub_lan.py serve";

function QrSvg({ value }: { value: string }): React.JSX.Element {
  const { size, data } = encode(value, { ecc: "M", border: 2 });
  const parts: string[] = [];
  for (let y = 0; y < size; y++) {
    const row = data[y];
    if (row === undefined) continue;
    for (let x = 0; x < size; x++) {
      if (row[x] === true) parts.push(`M${String(x)} ${String(y)}h1v1h-1z`);
    }
  }
  return (
    <svg
      data-testid="phone-qr"
      role="img"
      aria-label="QR code for the phone link"
      viewBox={`0 0 ${String(size)} ${String(size)}`}
      shapeRendering="crispEdges"
      className="size-40 shrink-0 rounded-md border bg-white p-1.5"
    >
      <rect width={size} height={size} fill="#ffffff" />
      <path d={parts.join("")} fill="#000000" />
    </svg>
  );
}

/** Mounted while Settings is open so every open reads the current Wi-Fi address and LAN server status. */
export function PhoneLink(): React.JSX.Element {
  const [info, setInfo] = useState<PhoneAnswer | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    let alive = true;
    void get("GET /api/phone")
      .then((ans) => {
        if (!alive) return;
        setInfo(ans);
        setError(null);
      })
      .catch((e: unknown) => {
        if (!alive) return;
        setError(e instanceof Error ? e.message : "could not read the phone link");
      });
    return () => {
      alive = false;
    };
  }, []);

  const copyLink = (): void => {
    if (info === null) return;
    void navigator.clipboard.writeText(info.url).then(() => {
      setCopied(true);
      setTimeout(() => { setCopied(false); }, 1800);
    }).catch(() => {
      // clipboard unavailable (e.g. non-secure context): leave silently without logging the secret link
    });
  };

  return (
    <div data-testid="phone-block" className="mt-3 flex flex-col gap-2.5 border-t pt-3">
      <div className="flex items-center justify-between gap-2">
        <p className="text-sm font-semibold">Phone</p>
        {info !== null && (
          <span
            className={
              info.up
                ? "text-xs font-medium text-emerald-700 dark:text-emerald-400"
                : "text-xs font-medium text-amber-700 dark:text-amber-400"
            }
          >
            {info.up ? "Server running" : "Server stopped"}
          </span>
        )}
      </div>

      {error !== null ? (
        <p className="text-xs text-destructive">{error}</p>
      ) : info === null ? (
        <p className="text-xs text-muted-foreground">Reading phone link…</p>
      ) : (
        <>
          <div className="flex justify-center">
            <QrSvg value={info.url} />
          </div>

          <div className="flex items-center gap-1.5">
            <code
              data-testid="phone-url"
              className="min-w-0 flex-1 truncate rounded-md border bg-muted/50 px-2 py-1 font-mono text-xs select-all"
              title={info.url}
            >
              {info.url}
            </code>
            <Button size="sm" variant="outline" onClick={copyLink} className="shrink-0 gap-1">
              {copied ? <IconCheck className="size-3.5" aria-hidden /> : <IconCopy className="size-3.5" aria-hidden />}
              {copied ? "Copied" : "Copy"}
            </Button>
          </div>

          <p className="text-xs text-muted-foreground">
            Same Wi-Fi only. The phone can look, not change anything.
          </p>

          {!info.up && (
            <div data-testid="phone-down" className="flex flex-col gap-1 rounded-md border border-amber-500/30 bg-amber-500/10 p-2">
              <p className="text-xs font-medium text-amber-900 dark:text-amber-200">
                Phone server is down. Start it with:
              </p>
              <code className="block overflow-x-auto rounded bg-background/80 px-1.5 py-1 font-mono text-[11px] select-all">
                {START_COMMAND}
              </code>
            </div>
          )}
        </>
      )}
    </div>
  );
}
