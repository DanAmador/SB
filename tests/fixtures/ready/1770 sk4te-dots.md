---
wayfinder: ticket
operonId: f1060c1
number: 1770
title: "A side-by-side film shows the character on the new physics next to main: stand, jump, run, swing"
why: "The gate before any more areas move: you judge from one clip whether the seat on the new physics feels like main"
project: sk4te
aliases:
  - "#1770"
  - "1770"
status: Project.InProgress
type: task
priority: A
tier: opus
check: tests
created: 2026-12-03
filed_during: "front-doors: one front door per feature"
map: "[[wayfinder/sk4te/dots/map|Map: the whole fight runs on entities — capsules, hands, weapons, ropes, zones and level objects in one data-oriented physics world, effects as systems]]"
blocked_by:
  - "[[wayfinder/sk4te/dots/issues/1766 The look reads the new body as completely as it read the old one every value the capsule, face,|1766]]"
  - "[[wayfinder/sk4te/dots/issues/done/1767 On the new physics the capsule looks as solid as it does on main|1767]]"
  - "[[wayfinder/sk4te/dots/issues/done/1768 Both arms on the new physics read like main's each reaches its own hand, follows a swing and stays|1768]]"
  - "[[wayfinder/sk4te/dots/issues/done/1769 A swing on the new physics moves as loosely as on main the wind-up, the follow-through and the|1769]]"
claimed_by: "hub assembio, 2026-12-04 15:39"
paths:
  - video/
  - Assets/Scripts/Editor/Cli/Shots/
  - tools/dots-vs-main-check.py
tags:
  - project/sk4te
  - status/claimed
  - type/task
  - wayfinder/map/sk4te-dots
  - wayfinder/ticket
checks:
  - "after-landing: python3 .sb/checks-compile.py"
  - "after-landing: python3 tools/dots-vs-main-check.py"
run_minutes: 23.2952
check_minutes: 0
tries: 2
tokens_in: 158
tokens_out: 66151
cache_read: 7538981
cost_usd: 4.203
model: opus
account: assembio
night: night-20261203-170505
outcome: failed
---
> Owner, 2026-12-03: Owner, 2026-12-03, after playing the dots branch: "it looks weird, the capsule is too translucent, the animation for the arms is not readable and doesn't seem to work with both of them, i haven tested weapons but swinging looks very stiff, animation in the capsule is not really viewable. [...] i feel the chracter went into a regression now". Ruling the same night: stay fully on the new physics, but port no more areas until a real seat feels like main.

## Not this ticket

No game code changes here; a difference it finds goes on the ticket that owns it

## Question

Next to main's reference clips, does the character on the new physics stand, jump, run and swing the same?

## Done when

1. In Play: stand-jump-swing and the 1184 capsule-look recipes (breathe, jump-dip, run-lean) filmed on this branch with sk4te_film into video/shots/dots-vs-main-<recipe>/.
2. One clip, video/shots/dots-vs-main-character-1204.mp4, each take beside main's reference (video/shots/combat-check-stand-jump-bat, video/shots/1184-*), labelled main / new physics, made with ffmpeg.
3. A table on the ticket: per take, every number both data tracks share (and for the 1184 takes the alive shape and face ranges, measured as video/shots/1184-capsule-look.md measures them), main against new.
4. Every number of every take is within a fifth of main's (|new - main| <= 0.2 × |main|). One number outside it means this ticket is not done: name the number, the take and the fix ticket that owns it on the ticket, and leave it open.
5. tools/dots-vs-main-check.py (Python standard library only) reads each new take's data.json and its main reference, prints the table of item 3, and exits 0 only when every take exists and every shared number is within a fifth; a missing take or any number outside it exits 1 (never 75). It is this ticket's after-landing check, so the ticket cannot land on a mismatch.

## Comments

- **2026-12-03**: Owner, 2026-12-03: the fifteen held tickets wait on this one, and the hub starts them once it lands. So its landing is gated: the after-landing check tools/dots-vs-main-check.py fails on a missing take or any number outside a fifth of main, which backs the landing out.

- **2026-12-04**: R: No capsule-look take on this branch ever ran on the new physics. The film studio has no stage, and the new physics takes no body until one exists (DotsSessionSystem: stageReady = StageBounds.Current != null). Only stand-jump-swing added one. So 1766's look films, which matched main to the fourth decimal, were the old physics. capsule-look now takes physics=new|old, default new, adds the same bare StageBounds stand-jump-swing adds, and writes a physics column on every row. The check refuses any new take with a row not on the new physics. This is film code, not game code. Cost if wrong: a capsule-look film made without physics=old now runs on the new physics, where before it silently ran on the old.

- **2026-12-04**: R: Each shared column is compared as one number for the whole clip, read by what it means, never frame by frame (the two clips do not share a clock). Level columns (tuning readouts, pools) compare low and high. Positions, the gap and the dummy's position compare how far they travelled, since where a stage puts a body is not the character. Held maxima, counts and blows compare their peak. shapeRange and faceRange compare their maximum, as alive shape and face, as 1184-capsule-look.md does. Left out: the clock (frame, t, tick), booleans, text and the screen regions. A number under 0.01 in both takes counts as still in both and matches. Cost if wrong: a difference only in timing, or under 0.01, is not gated.

- **2026-12-04**: R: stand-jump-swing is filmed at main's reference timing (jumpAt 0.8, swingAt 2.6, as combat-check-stand-jump-bat was) and at clearance 0.92, main's gap at the press (#1769's matched comparison). At the default 0.6 the new physics stands 1.42 m off against main's 1.80, and the planner then draws a tighter swing. Each recipe is also filmed once on the old physics (dots-vs-main-<id>-old) as an 'old today' column. That column is not gated: it shows when a miss is main having moved since its reference was filmed. The gate stays against the ticket's references. Cost if wrong: the default-distance stand-off is not gated here, and a reference that has aged (the dummy's lift and starting stamina, see the preview) fails the gate until it is refilmed, which is the operator's call.

- **2026-12-04**: Preview, not the gate: tools/dots-vs-main-check.py run on the closest takes already filmed, because I cannot film from my folder. The swing is 1769-new-try10 (new physics, e950e8ea8, clearance 0.92 but jumpAt 1 / swingAt 3), and old today is 1769-old-try10. The three look takes (1766-i5-*) are refused as not on the new physics (see the first ruling), so they have no new-physics numbers yet. Expected misses and who owns each: (1) the jump: peakRise 1.79 m against main's 1.32 and old today's 1.34, +35%. No ticket owns jump height; opening one is the operator's call. (2) damage: targetPercent 7.38 against 3.40 (old today 3.37), x2.17, goes to 1774. (3) swingReach 0 and targetHits 0 on the new physics: the recipe reads main's Swing.SampledReach and Absorbed.Hits, which the new physics never writes. The swing reading goes to 1769 and the hit count to 1774. (4) the dummy's push (gap, targetX/Z travel, targetPushed) differs from both main and old today, and goes to 1774. (5) targetY travel and targetStamina: old today agrees with the new physics, so main has moved since the 16 Oct reference. Refilming it is the operator's call.

### stand-jump-swing: new 1769-new-try10 @e950e8ea8 vs main combat-check-stand-jump-bat @320fb933a, old today 1769-old-try10 @e950e8ea8

| number | main | new | new/main | within a fifth | old today | owner if out |
|---|---|---|---|---|---|---|
| radius | 0.400 | 0.400 | 1.00 | yes | 0.400 |  |
| height | 2.129 | 2.129 | 1.00 | yes | 2.129 |  |
| muscleTone | 1.058 | 1.058 | 1.00 | yes | 1.058 |  |
| mass | 13.95 | 13.95 | 1.00 | yes | 12.95..13.95 |  |
| weight | 136.86 | 136.86 | 1.00 | yes | 127.07..136.82 |  |
| muscleScale | 0.378 | 0.378 | 1.00 | yes | 0.360..0.378 |  |
| forceBudgetKnob | 2400 | 2400 | 1.00 | yes | 2400 |  |
| forceBudget | 907.52 | 907.52 | 1.00 | yes | 863.68..907.33 |  |
| accel | 65.05 | 65.05 | 1.00 | yes | 65.06..66.68 |  |
| topSpeed | 8.000 | 8.000 | 1.00 | yes | 8.000..8.100 |  |
| jumpApex | 1.800 | 1.800 | 1.00 | yes | 1.800..1.845 |  |
| jumpLaunchVelocity | 5.943 | 5.943 | 1.00 | yes | 5.943..6.017 |  |
| armLength | 0.933 | 0.933 | 1.00 | yes | 0.933 |  |
| x travel | 0.089 | 0.076 | 0.85 | yes | 0.057 |  |
| y travel | 1.868 | 2.344 | 1.26 | OUT | 1.809 | none yet: the jump (operator opens one) |
| z travel | 0.135 | 0.111 | 0.82 | yes | 0.105 |  |
| rise low | -0.545 | -0.557 | 1.02 | yes | -0.468 |  |
| rise high | 1.322 | 1.788 | 1.35 | OUT | 1.342 | none yet: the jump (operator opens one) |
| peakRise peak | 1.322 | 1.788 | 1.35 | OUT | 1.342 | none yet: the jump (operator opens one) |
| swingReach peak | 2.362 | 0 | 0.00 | OUT | 2.363 | 1769 (the swing) |
| gap travel | 0.149 | 0.439 | 2.94 | OUT | 0.670 | 1774 (a held weapon hits bodies) |
| targetPercent peak | 3.399 | 7.384 | 2.17 | OUT | 3.374 | 1774 (a held weapon hits bodies) |
| targetStamina | 1.000 | 0.700 | 0.70 | OUT | 0.759..1.000 | 1774 (a held weapon hits bodies) |
| targetX travel | 0.149 | 0.357 | 2.39 | OUT | 0.679 | 1774 (a held weapon hits bodies) |
| targetY travel | 0.017 | 1.247 | 72.31 | OUT | 1.270 | main moved since its reference (old today agrees with new): refilm the reference |
| targetZ travel | 0.029 | 0.510 | 17.57 | OUT | 0.194 | 1774 (a held weapon hits bodies) |
| targetHitImpulse peak | 58.18 | 56.47 | 0.97 | yes | 57.76 |  |
| targetHits peak | 1.000 | 0 | 0.00 | OUT | 1.000 | 1774 (a held weapon hits bodies) |
| targetPushed peak | 0.152 | 0.510 | 3.35 | OUT | 0.367 | 1774 (a held weapon hits bodies) |
| targetBlow peak | 58.18 | 56.47 | 0.97 | yes | 57.76 |  |

- **2026-12-04**: R: Try 2. The integrator's filming of try 1 is real and the check was right to fail: 12 numbers outside a fifth on stand-jump-swing, none on the three look takes. One of the 12 was the film misreading. The bat landed on the dummy on the new physics (frame 86, impulse 56.5, damage 7.38%), but targetHits read 0, because the hit count was read off the old body. The film now reads the count off the new body's own record (commit 0da9d396d). From the next filming 11 remain, and none is film code: the jump +35% (y travel, rise high, peakRise; no ticket, the operator opens one), swingReach 0 (1769: the new physics keeps no reach number, and working one out beside the body would be a second, different measurement), and the dummy's response to the bat (gap, targetPercent x2.17, targetStamina, targetX/Z travel, targetPushed; 1774). targetY travel and targetPushed also differ from main's 16 Oct reference on the old physics today, so the reference is stale; refilming it is the operator's call. This ticket stays open and its after-landing check exits 1 until those land. Making it pass here would take game code or a weaker gate, and the ticket rules out both. Cost if wrong: the hub backs this landing out again, and tries 3-5 hit the same wall unless 1774 and a jump ticket are put before 1770.
