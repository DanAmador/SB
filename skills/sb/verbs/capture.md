# /sb capture [map]

The owner hands over findings, playtest notes or "add these as todos". Each lands on a map as a
ticket an agent can later run from the ticket alone.

1. **Pick the map**: the one the owner named, else the open map of this repo whose Destination the
   items serve. Items serving none: say so and offer `chart`; never stretch a map to fit.
2. **Split** the input into items, one behaviour each. An item that states what is true (a
   measurement, a gotcha, how a tool behaves) rather than work to do is knowledge: learn it as
   pasted text through *Learn a source* in [learn.md](learn.md), not as a ticket.
3. **Match before you create** (`sbmap show <map> <NNN>`; `sbmap new` also refuses an item that
   reads like an open ticket and names it: [search.md](../reference/search.md)). An open ticket covering it gets
   `sbmap comment <map> <NNN> --text "<note>"`; a resolved ticket it contradicts is reopened with
   `sbmap set <map> <NNN> status=open`.
4. **Say it back, then ask, before anything is filed.** For each item that will become a ticket, one
   line: "You will see <this>. It leaves <that> alone." Then ask the questions whose answer changes
   what is built, **one at a time**, each with your recommendation (➡️) applied on a bare "ok".
   What the owner leaves open goes in the ticket's `--not-decided "<open question>"` (repeatable);
   the worker never settles it. A ticket you inferred (the owner did not say it) is confirmed on its
   own, never inside a batch "go". Nothing is filed before the owner has answered. Unattended (no
   owner to answer): file nothing inferred; file only what is clear, with the rest as `--not-decided`.
5. **Create the rest:**
   `sbmap new <map> --title "<sentence stating the behaviour>" --why "<the problem in one plain line>" --said "<the owner's words, verbatim>" --type task --question "<question>" --done-when "<done-when>" [--blocked-by 624,625] [--paths a,b] [--check owner] [--tier smart] [--not-decided "<open question>"]`
   Done when, title and `--check` follow [chart](chart.md) step 5: a numbered list, each item starting
   `Command:`, `In Play:`, `Picture:` or `Owner:` (one label an item; `sbmap new` refuses a line without one; in a Unity repo anything seen, felt or happening in a match is `In Play:` unless the line says why not), two to four items of one claim each, every `Command:` item naming the test or command to run, a real-data line that names its file or command where it applies, no scope rule as an item, and anything only the owner can check as its own `--check owner` ticket. `--paths` as in chart: every file it may edit, found with `sem find <name> --callers`.
   (`--type architecture` for a structural question; the flags as in [SKILL.md](../SKILL.md#every-ticket-and-map-says-why-in-the-owners-words)).
6. `sbmap check <map>` clean, `sbmap verify <map>`, then `sbmap ready <map>`: a ticket it calls not ready
   gets its missing line written or its question asked now, not left for the night.
7. Chat: one line of counts ("🆕 3 · 💬 1 · ♻️ 1 · 1 learned · R ready", R from `sbmap ready`) and the map's link; the tickets say
   the rest.
