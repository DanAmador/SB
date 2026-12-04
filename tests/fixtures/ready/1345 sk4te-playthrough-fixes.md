---
wayfinder: ticket
operonId: 4be46ae
number: 1345
title: "The screen splits much later, moves gently, and frames where a jumper lands"
why: "The adaptive split screen splits too early and too eagerly, and a body in the air drags the camera up and out with it. After this, players must be much further apart before the screen splits and much closer before it joins again, the change is slow and soft, and the camera frames the spot a jumping body will land on, so being in the air does not move the view."
project: sk4te
aliases:
  - "#1345"
  - "1345"
status: Project.Finished
type: task
priority: C
tier: opus
check: tests
created: 2026-11-19
filed_during: "Night of 2026-11-19, 10:32"
completed: 2026-11-19
review: met
review_note: "[[wayfinder/sk4te/runs/2026-11-19-playthrough-fixes/1345-review|review]]"
map: "[[wayfinder/sk4te/archive/playthrough-fixes/map|Map: fix what the playthrough found — the last nights' work, cleaned up to the owner's notes]]"
paths:
  - Assets/Scripts/PlayerCore/Stage/StageCamera.cs
repo: DanAmador/sk4te
commit: e076299a0296afe458a6735fc6711effdb79ecd9
ref: main
tags:
  - project/sk4te
  - status/resolved
  - type/task
  - wayfinder/map/sk4te-playthrough-fixes
  - wayfinder/ticket
run_minutes: 32.4216
check_minutes: 0.2333
tries: 2
tokens_in: 192
tokens_out: 90080
cache_read: 8759277
cost_usd: 5.5927
model: opus
account: personal
night: night-20261119-103242
outcome: done
---
> Owner, 2026-11-19: make sure the doll house fix and the camera fix always try to show where the character will land so that being in the air doesn't ruin the camera, make the camera separation from the adaptive split screen much bigger (bigger gap between splitting), smoother and less aggressive. The doll house also should show a bit of wall higher than the characters so that it doesn't grow while jumping / changing height

## Not this ticket

The dollhouse cut. Splitting by floor height (its own ticket). The knockout close-up.

## Question

Three changes to the stage camera. One: frame each body at its standing point (the ground under it while airborne, the landing helper from the dollhouse ticket if it exists, else add it here). Two: raise the distance at which the screen splits and widen the gap between the split distance and the join distance, at least double each, as tuning sliders; film three candidates. Three: slow and soften the split and join movement and the zoom so nothing snaps. Report the old and new numbers.

## Done when

1. tools/compile exits 0.
2. The report lists split distance, join distance and movement time, before and after.
3. In Play: two bodies 2 m apart, one jumps five times; the camera height read each frame moves less than 0.2 m.
4. In Play: two bodies walk apart and back three times; the screen splits once and joins once per trip, never flickering at the edge. A film of it is in the ticket's media folder for the owner to judge.

## Answer

Checked by the sb hub in code: commit e076299a0296afe458a6735fc6711effdb79ecd9 carries `Ticket: sk4te/playthrough-fixes/1345` and every check exited 0 (1 of 1): `/Users/danamador/.sb-hub/checks/sk4te-compile.py`. The integrator's verdict: works. Model: opus on agent personal (try 1). Worker's report: /Users/danamador/Documents/Second Brain/wayfinder/sk4te/runs/2026-11-19-playthrough-fixes/1345.md; its log: /Users/danamador/Documents/Second Brain/wayfinder/sk4te/runs/2026-11-19-playthrough-fixes/1345.log. The Opus review judged it finished: /Users/danamador/Documents/Second Brain/wayfinder/sk4te/runs/2026-11-19-playthrough-fixes/1345-review.md.

## Comments

- **2026-11-19**: Owner, 19 Nov: frame rate was the main reason the adaptive split screen was taken out. Any change here must not cost frame time: report frame time with one view and with the screen split, before and after. The full measurement is health-check ticket 1354.

- **2026-11-19**: Owner, 19 Nov, a fourth change for this ticket: 'the camera is super close by right now'. Pull the resting camera back. Today the camera sits 10 m away with a 40 degree lens and frames the group at 0.7 of the screen (Assets/Data/Camera/CameraTuning.asset). Film three candidates that show more of the stage around the players (for example 14, 18 and 22 m, or a smaller framing size) from the same two-player walk, side by side, for the owner to pick; set the middle one until he does. Add to the done-when: the report gives the old and new resting distance, and the three films are in the media folder.

- **2026-11-19**: R: two players still never split (owner rule from 932); the walk-apart check uses two pairs, or three bodies, not two. Cost if wrong: if the owner wants two players to split, SplitGroups' n<3 rule changes, one line.

- **2026-11-19**: R: the split now waits until the groups are 2x what one camera holds at its usual zoom-out limit (new Split Distance slider), and the one camera keeps zooming out up to that, so bodies can draw at half the smallest-body floor (about 30 rows instead of 60) just before a split. Cost if wrong: bodies too small near the split; lower Split Distance toward 1.5.

- **2026-11-19**: R: rejoin at 0.4 of the new split distance, which is the same metres as the old join (0.8 x the old hold); the gap between split and join grew from 0.2 to 1.2 of the old hold. Cost if wrong: one slider.

- **2026-11-19**: R: no dollhouse landing helper existed, so the camera adds its own standing point (public StandingPoint on the stage camera) for the dollhouse ticket to reuse. Bodies are framed through a per-body anchor object instead of the body itself. Cost if wrong: anything that looked a player up in the camera group by its own transform would miss; nothing in the code does today.

- **2026-11-19**: R: resting distance set to 18 m, the middle of 14/18/22; the three films and the frame-time numbers could not be taken here (no Unity for workers) and are left to the integrator. Cost if wrong: one slider.
