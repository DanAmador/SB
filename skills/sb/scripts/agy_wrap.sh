#!/bin/sh
# One agy worker's bwrap, started by hub_bwrap.wrap: agy_wrap.sh <box> <bwrap> <bwrap's arguments...>
#
# <box> is the run's own folder (its /tmp, its ~/.gemini copy, its ~/.cache, the D-Bus proxy's socket). The run is
# live while <box>/live names this shell (hub_bwrap.sweep keeps the box of a live run). When SB_AGY_BUS names the
# session bus, a D-Bus proxy that talks to the keyring only (agy keeps its sign-in there) listens on <box>/bus; its
# stderr is dropped so its exit warning is not read as agy's output. On exit or TERM the proxy stops and the box goes,
# its folders made writable first (a worker's Go module cache is read-only). A SIGKILL leaves the box: the hub sweeps
# it when it next starts.
box=$1
shift
echo $$ > "$box/live"
proxy=
cleanup() {
    [ -n "$proxy" ] && kill "$proxy" 2>/dev/null
    chmod -R u+rwX "$box" 2>/dev/null
    rm -rf "$box"
}
trap cleanup EXIT
trap 'exit 143' TERM INT HUP
if [ -n "$SB_AGY_BUS" ]; then
    xdg-dbus-proxy "$SB_AGY_BUS" "$box/bus" --filter --talk=org.freedesktop.secrets 2>/dev/null &
    proxy=$!
    i=0
    while [ ! -S "$box/bus" ] && [ $i -lt 100 ]; do
        sleep 0.05
        i=$((i + 1))
    done
fi
"$@"
