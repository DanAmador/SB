# Which model runs what

**Tier by the work's shape, model by the tier.** Recommend one per ticket in every proposal.

| tier | the work | Claude (2026-11) | Antigravity / Gemini | effort |
|---|---|---|---|---|
| **capable** | charting and grilling a map, a spec or plan, architecture tickets, the orchestrator, the final whole-branch review, and **complex** implementation (below) | Opus 5.5; Fable 5.2 when the weekly allotment allows and the work is judgement-heavy (charting, specs, the final review) | `claude-opus-5-5-high` or `gemini-4-neon-high` / `xhigh` | high |
| **mid** | the preferred tier for implementation, design-heavy included when the ticket or its architecture ticket holds the design; per-task reviews and re-reviews; research reading; Explore; re-reading a broken wiki article in the code | Sonnet 5.5 | `gemini-4-neon-medium` | medium |
| **cheap** | the brief already holds the full code or an exact recipe; mechanical sweeps; cold-reading a handoff; judging a drifted wiki article against its diff | Haiku 5.5 | `gemini-4-hydrogen-medium` or `gemini-4-hydrogen-low` | low |

- **Sonnet by default; Opus for complex implementation.** The orchestrator judges each ticket when
  it is queued and writes the tier and a few words of reason on it. Signs of complex (judgement,
  not a count; one strong sign can be enough):
  - it changes how data is stored or shared (serialized assets, a migration, a save format, an API);
  - it changes many callers at once, or the ticket itself calls it the risky one;
  - concurrency, timing, physics, game feel, or anything that fails only sometimes;
  - no ticket or architecture ticket holds the design yet, so the implementer must decide it;
  - it already failed once on Sonnet.

  In doubt: Sonnet. A night that is mostly Opus tickets is a hint the map wants an architecture
  ticket first.
- **Retry up a tier.** A Sonnet ticket that fails its checks is retried once on Opus with the failed
  report in the brief; a second failure stops it.
- **Plan high, execute lower.** A ticket charted by the capable tier is written so a mid-tier agent
  can run it from the ticket alone.
- **A second model checks the first** when the owner doubts a result: re-review on another tier.
- **Budget:** when the owner names what is left ("10% of the week"), spend it on the capable tier's
  work only and queue the rest for cheaper sessions.
- Record the model on the ticket's Answer and in the checkpoint, so a wrong model is caught in the morning.

Update the *today* column when the line-up changes; the tiers stay.
