/**
 * The toolbar's Devices popup: the computers the hub can run tickets on, what each still needs, a way to connect one
 * more, and which computer each project runs on.
 */
import { IconCopy, IconDeviceDesktop, IconDeviceLaptop, IconDevices, IconPlus, IconRefresh, IconTrash } from "@tabler/icons-react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type * as React from "react";
import type { Device, DeviceProject, DevicesAnswer } from "@sb-hub/contract";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { get, post, READONLY, type PostResult } from "@/lib/api.ts";
import { plural } from "@/lib/board.ts";
import { say } from "@/lib/notice.ts";
import { cn } from "@/lib/utils";
import { SectionTitle, Toggle } from "./bits.tsx";

export function Devices(): React.JSX.Element {
  const [open, setOpen] = useState(false);
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button variant="outline" size="sm" data-testid="devices-button" aria-label="Devices" title="The computers your projects run on">
          <IconDevices aria-hidden />
          <span className="hidden lg:inline">Devices</span>
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" data-testid="devices" className="flex max-h-[min(80dvh,48rem)] w-[min(34rem,calc(100vw-1rem))] flex-col gap-4 overflow-y-auto p-3">
        {open && <DeviceList />}
      </PopoverContent>
    </Popover>
  );
}

type Change = (send: () => Promise<PostResult<"POST /api/devices/add">>, words?: string) => Promise<boolean>;

/** Read while the popup is open: every second while the hub looks at a device, else every ten. */
function DeviceList(): React.JSX.Element {
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [adding, setAdding] = useState(false);
  const { data, error } = useQuery({
    queryKey: ["devices"],
    queryFn: () => get("GET /api/devices"),
    refetchInterval: (q) => (q.state.data?.devices.some((d) => d.looking) === true ? 1000 : 10_000),
  });
  const change: Change = async (send, words) => {
    setBusy(true);
    const out = await send();
    setBusy(false);
    if (out.ok) {
      await qc.cancelQueries({ queryKey: ["devices"] }); // a read already under way would draw the list as it was
      qc.setQueryData<DevicesAnswer>(["devices"], out.data);
      if (words !== undefined) say({ ok: true, words });
    } else {
      say({ ok: false, words: out.error });
    }
    return out.ok;
  };
  if (data === undefined) return <p className="text-sm text-muted-foreground">{error === null ? "Reading the devices…" : error.message}</p>;
  const off = busy || READONLY;
  const none = data.devices.length === 0;
  return (
    <>
      <section aria-label="Devices" className="flex flex-col gap-2">
        <SectionTitle
          aside={!READONLY && !none && !adding && (
            <Button variant="outline" size="xs" onClick={() => { setAdding(true); }}>
              <IconPlus aria-hidden />
              Connect a device
            </Button>
          )}
        >
          Devices
        </SectionTitle>
        <ul className="flex flex-col divide-y rounded-xl border bg-card">
          <li className="flex flex-wrap items-center gap-x-2 gap-y-0.5 px-3 py-2.5 text-sm">
            <IconDeviceDesktop className="size-4 shrink-0 text-muted-foreground" aria-hidden />
            <span className="min-w-0 truncate font-medium">{data.here}</span>
            <span className="text-xs text-muted-foreground">This Mac: the hub and your notes live here</span>
          </li>
          {data.devices.map((d) => <DeviceCard key={d.name} d={d} pub={data.key} projects={data.projects.filter((p) => p.device === d.name).length} off={off} change={change} />)}
        </ul>
        {!READONLY && (none || adding) && <Connect pub={data.key} off={off} change={change} onDone={() => { setAdding(false); }} />}
      </section>
      {!none && <Projects data={data} off={off} change={change} />}
    </>
  );
}

// ---- one device ----

const DOTS: Record<Device["state"], string> = { ready: "bg-ok", setup: "bg-warn", resting: "bg-warn", off: "bg-destructive", new: "bg-muted-foreground" };
const STATES: Record<Device["state"], string> = { ready: "Ready", setup: "Needs a step", resting: "Resting", off: "Not reachable", new: "Not checked yet" };

function DeviceCard({ d, pub, projects, off, change }: { d: Device; pub: string | null; projects: number; off: boolean; change: Change }): React.JSX.Element {
  const [removing, setRemoving] = useState(false);
  return (
    <li data-testid="device" data-device={d.name} className="flex flex-col gap-2 px-3 py-2.5 text-sm">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="inline-flex min-w-0 items-center gap-2">
          <IconDeviceLaptop className="size-4 shrink-0 text-muted-foreground" aria-hidden />
          <span className="truncate font-medium" title={d.host}>{d.name}</span>
        </span>
        <span data-testid="device-state" className="inline-flex items-center gap-1.5 text-xs font-medium">
          <span className={cn("size-2 rounded-full", !d.on ? DOTS.new : d.looking ? "animate-pulse bg-brand" : DOTS[d.state])} aria-hidden />
          {!d.on ? "Switched off" : d.looking ? "Checking…" : STATES[d.state]}
        </span>
        <span className="ml-auto flex shrink-0 items-center gap-1">
          <Button variant="ghost" size="icon-sm" aria-label={`Check ${d.name} now`} title="Check it now" disabled={off || !d.on || d.looking} onClick={() => { void change(() => post("POST /api/devices/check", { name: d.name })); }}>
            <IconRefresh className={cn(d.looking && "animate-spin")} aria-hidden />
          </Button>
          <Button variant="ghost" size="icon-sm" aria-label={`Remove ${d.name}`} title="Take it off the list" disabled={off} onClick={() => { setRemoving(true); }}>
            <IconTrash aria-hidden />
          </Button>
          <Toggle
            on={d.on}
            label={`${d.name} takes work`}
            title={d.on ? "Switch it off: nothing new starts there" : "Switch it on"}
            disabled={READONLY} // not while it is sent: a disabled button loses the keyboard's focus
            onFlip={() => { if (!off) void change(() => post("POST /api/devices/switch", { name: d.name, on: !d.on }), d.on ? `${d.name} is off: nothing new starts there.` : `${d.name} is on again.`); }}
          />
        </span>
      </div>
      <p className="text-xs text-muted-foreground">
        {[d.host, d.claude === null ? null : `Claude ${d.claude}`, d.accounts.length > 0 ? `account ${d.accounts.join(", ")}` : null, plural(projects, "project"), d.running > 0 ? `${String(d.running)} running` : null].filter((w) => w !== null).join(" · ")}
      </p>
      {!d.on && (
        <p className="text-xs">
          Nothing new starts there.
          {projects > 0 && ` Its ${plural(projects, "project")} ${projects === 1 ? "runs" : "run"} on this Mac until it is on again.`}
          {d.running > 0 && " What runs there now finishes first."}
        </p>
      )}
      {d.on && !d.looking && d.state !== "ready" && <p className="text-xs">{d.words}</p>}
      {d.on && !d.looking && d.fix !== null && (
        <Command text={d.fix} label={d.where === "here" ? "Run this in a terminal on this Mac, then check again:" : `Run this in a terminal on ${d.name}, then check again:`} />
      )}
      {d.on && !d.looking && d.where === "key" && <LetIn pub={pub} />}
      {removing && (
        <div role="group" aria-label={`Remove ${d.name}?`} className="flex flex-wrap items-center gap-2 rounded-md bg-muted px-2 py-1.5 text-xs">
          <span className="min-w-0 flex-1">
            {projects > 0 ? `Remove it? Its ${plural(projects, "project")} will run on this Mac again.` : "Remove it from the list?"}
            {d.running > 0 && " What runs there now finishes first."}
          </span>
          <Button variant="outline" size="xs" onClick={() => { setRemoving(false); }}>Keep</Button>
          <Button variant="destructive" size="xs" disabled={off} onClick={() => { void change(() => post("POST /api/devices/remove", { name: d.name }), `${d.name} is off the list.`); }}>Remove</Button>
        </div>
      )}
    </li>
  );
}

function Command({ text, label }: { text: string; label: string }): React.JSX.Element {
  return (
    <div className="flex flex-col gap-1 text-xs text-muted-foreground">
      <p>{label}</p>
      <div className="flex items-start gap-1 rounded-md bg-muted py-1 pr-1 pl-2">
        <code className="max-h-24 min-w-0 flex-1 overflow-y-auto py-1.5 break-all text-foreground">{text}</code>
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label="Copy the command"
          title="Copy"
          onClick={() => {
            void navigator.clipboard.writeText(text).then(() => { say({ ok: true, words: "Copied." }); }, () => { say({ ok: false, words: "Could not copy: select the command instead." }); });
          }}
        >
          <IconCopy aria-hidden />
        </Button>
      </div>
    </div>
  );
}

// ---- connect one ----

/** Turns the SSH server on and lets this Mac's key in, for an administrator as for anyone else; the groups are named by
 * number, as Windows names them in its own language. */
const forWindows = (pub: string): string => [
  "Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0",
  "Set-Service sshd -StartupType Automatic",
  "Start-Service sshd",
  '$f = "$env:ProgramData\\ssh\\administrators_authorized_keys"',
  `Add-Content $f '${pub}'`,
  "icacls $f /inheritance:r /grant '*S-1-5-32-544:F' /grant '*S-1-5-18:F'",
  'New-Item -ItemType Directory -Force "$HOME\\.ssh"',
  `Add-Content "$HOME\\.ssh\\authorized_keys" '${pub}'`,
].join("; ");
const forUnix = (pub: string): string => `mkdir -p ~/.ssh && chmod 700 ~/.ssh && echo '${pub}' >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys`;

function LetIn({ pub }: { pub: string | null }): React.JSX.Element {
  const [mac, setMac] = useState(false);
  if (pub === null) return <Command text="ssh-keygen -t ed25519" label="This Mac has no SSH key yet. Make one in a terminal here, then open this again:" />;
  return (
    <div className="flex flex-col gap-2">
      <div role="radiogroup" aria-label="The device runs" className="flex gap-1">
        {([["Windows", false], ["Mac or Linux", true]] as const).map(([label, value]) => (
          <button
            key={label}
            type="button"
            role="radio"
            aria-checked={mac === value}
            onClick={() => { setMac(value); }}
            className={cn("rounded-md border px-2 py-1 text-xs focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none", mac === value ? "border-brand bg-brand/10 font-medium" : "hover:bg-muted")}
          >
            {label}
          </button>
        ))}
      </div>
      {mac
        ? <Command text={forUnix(pub)} label="On that device: turn on Remote Login (System Settings, General, Sharing), then run this in a terminal:" />
        : <Command text={forWindows(pub)} label="On that device: open PowerShell as administrator and run this:" />}
    </div>
  );
}

function Connect({ pub, off, change, onDone }: { pub: string | null; off: boolean; change: Change; onDone: () => void }): React.JSX.Element {
  const [host, setHost] = useState("");
  const [help, setHelp] = useState(false);
  return (
    <form
      data-testid="connect"
      className="flex flex-col gap-2 rounded-xl border p-3"
      onSubmit={(ev) => {
        ev.preventDefault();
        void change(() => post("POST /api/devices/add", { host: host.trim() }), "On the list. Checking it now.").then((ok) => { if (ok) onDone(); });
      }}
    >
      <label htmlFor="device-host" className="text-sm font-medium">Connect a device</label>
      <div className="flex gap-2">
        <Input id="device-host" className="flex-1" value={host} placeholder="you@laptop.local" autoComplete="off" autoCapitalize="none" spellCheck={false} onChange={(ev) => { setHost(ev.currentTarget.value); }} />
        <Button type="submit" variant="brand" size="sm" disabled={off || host.trim() === ""}>Connect</Button>
      </div>
      <p className="text-xs text-muted-foreground">Your user name on that device, then @, then its name or address on this network.</p>
      {help ? <LetIn pub={pub} /> : (
        <Button type="button" variant="ghost" size="xs" className="-ml-2 self-start" onClick={() => { setHelp(true); }}>First time? Prepare the device</Button>
      )}
    </form>
  );
}

// ---- which project runs where ----

function Projects({ data, off, change }: { data: DevicesAnswer; off: boolean; change: Change }): React.JSX.Element {
  return (
    <section aria-label="Where projects run" className="flex flex-col gap-2">
      <SectionTitle>Where projects run</SectionTitle>
      {data.projects.length === 0 ? <p className="text-sm text-muted-foreground">No project has tickets yet.</p> : (
        <ul className="flex flex-col divide-y rounded-xl border bg-card">
          {data.projects.map((p) => <ProjectLine key={p.path} p={p} data={data} off={off} change={change} />)}
        </ul>
      )}
      <p className="text-xs text-muted-foreground">New tickets of a project start on its device while that is switched on. Finished work comes back to this Mac by itself.</p>
    </section>
  );
}

function ProjectLine({ p, data, off, change }: { p: DeviceProject; data: DevicesAnswer; off: boolean; change: Change }): React.JSX.Element {
  return (
    <li data-testid="device-project" data-project={p.name} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2 text-sm">
      <span className="min-w-0 flex-1 truncate" title={p.path}>{p.name}</span>
      {p.why_not !== null && p.device === null ? (
        <span className="text-xs text-muted-foreground" title={`It stays here: ${p.why_not}`}>This Mac only</span>
      ) : (
        <select
          aria-label={`Where ${p.name} runs`}
          value={p.device ?? ""}
          disabled={off}
          onChange={(ev) => {
            const name = ev.currentTarget.value === "" ? null : ev.currentTarget.value;
            void change(() => post("POST /api/devices/home", { repo: p.path, name }), data.devices.some((d) => d.name === name && !d.on) ? `${p.name} runs on ${name ?? ""} once that is on again.` : `${p.name} runs on ${name ?? "this Mac"} from its next ticket.`);
          }}
          className="h-8 max-w-44 shrink-0 rounded-md border bg-background px-2 text-xs disabled:opacity-50"
        >
          <option value="">This Mac</option>
          {data.devices.map((d) => <option key={d.name} value={d.name}>{d.on ? d.name : `${d.name} (off)`}</option>)}
        </select>
      )}
    </li>
  );
}
