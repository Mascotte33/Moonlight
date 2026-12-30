---
name: Moonlight-make-route
description: Build a new cavebot route from data/waypoints/route_steps.txt with the repo's route tools, then open the bot on it.
argument-hint: <HuntName> <minLevel>-<maxLevel>
disable-model-invocation: true
---

Make the route `"<HuntName> <min>-<max>"` (the name carries the level range that
`cavebot_rotate` reads). The order of its parts is `data/waypoints/route_steps.txt`:
0 point 0, 1 hunt, 2 check, 3 to town, 4 refill, 5 back, 6 before use.

**Rule: stairs, ladder or rope is looked up, never guessed and never asked.** The world map knows it:
`python tools/world_map.py fix "<Name> <min>-<max>"` after every change to a route sets each one right,
and `python tools/map.py check` fails on one that is not. A spot confirmed in the game
(`data/floor_changes.csv`) wins over the map. Look at a place with the game's own pictures:
`python tools/world_map.py open --at x,y,z`. Ask the owner only where the map knows nothing, or a
route goes down on a ladder or rope spot with no hole beside it.

## 0. Fast path: a first draft from the spawn data

For a hunt that is a known spawn (`python tools/map.py monsters <Monster>` names its place),
write a one-hunt spec and let the tool draft the whole route and its profile:

```
python tools/make_hunt.py hunt.json --report made.json
python tools/floor_pictures.py show "<Name> <min>-<max>"    # numbered pictures in logs/floors/
```

Run `python tools/world_map.py fix "<Name> <min>-<max>"` first; only for what it cannot settle, send
the pictures with `SendUserFile` and ask per picture "stairs, ladder, rope or step?" (the
owner answers "picture 3: ladder"); apply with `python tools/floor_pictures.py set ROUTE N KIND
[KEY]`. Then step 4 (check). The route's Works mark stays `?` until the owner ran it; they set it
in the Rotation tab or `python tools/route_status.py set "<Profile>" works`. Use steps 1-3 when
the tool says NOT MADE, or for a hunt that needs special scripts, lures or a hand-picked loop.

NOT MADE with "no city depot reachable": run `python tools/find_gaps.py hunts.json --only NAME`.
Look the place up on TibiaWiki first (gate mechanisms, guards, ferries, dives, quest doors). Ask
the owner only what the wiki can't settle, and before any video ask the owner (name the video).
Every question: send the `logs/gaps/NN_*.png` picture and write `x y z note` to
`logs/map_goto.txt` (the bot's Map tab rings it). Put the answer in `data/extra_links.csv`
(format in README "When the walk map has no way in") and run make_hunt again.

## 1. Locate the hunt

The owner names the hunt loosely ("venore amazon camp"). Find it yourself:
`python tools/map.py monsters <Monster>`, `data/spawns.json`, `python tools/map.py find depot --near x,y,z`,
`python tools/map.py stairs x,y,z`, `python tools/map.py area x,y,z` (PNG in `logs/`), and the saved routes in
`data/waypoints/` (same city or hunt = reuse their spots and actions). Done when you hold a
spawn area, the nearest depot, bank and shop sqm, and every floor change between them. A
name that matches two places or none goes into the grill as a question.

## 2. Grill the owner

Use `mattpocock-skills:grilling`, in this session. Every question carries your recommended
answer, built from step 1. A question about a place shows a picture instead of
coordinates: `python tools/map.py area x,y,z --size 40 --scale 12 --out logs/grill/<place>.png` (the
× is the spot), sent with `SendUserFile`; name the place in words ("the depot", "the camp's
north ladder") and keep the coordinates in your own notes. Cover:

- city and depot sqm; bank sqm; shop NPC and sqm
- hunt: the loop's walk/stand spots, its floor changes (stairs, ladder, rope, shovel)
- doors, levers, boats, NPC talk on the way (existing `scripts/*.py` such as `door_up` first)
- a needed script that does not exist yet: its steps one by one (what to press, say, wait for, check)
- buy list (`item, percent`)
- special spots: lure, avoid, pz, a place the bot got stuck before (`python tools/stuck_spots.py`)

Done when the owner confirms the whole plan.

## 3. Build

Hand the build to one Sonnet agent with the confirmed plan. It uses only the repo tools:

```
python tools/route.py path A B                      # walk lines between confirmed spots
python tools/route.py block refill CHECK --depot D --bank B --shop S
python tools/route.py new "<Name> <min>-<max>" < route.txt
```

`route.txt` is parts 1-5 of `route_steps.txt` in order: the refill keeps `label Depot`,
`finddepo`, `deposit`, `script account_rotate`, `script cavebot_rotate`, `label Depo_Break`,
`trade`. The agent returns the route's file and every `# guess` line.

Right after `new`, before point 0 is inserted (its walks from every city make the picture
map-sized), show the owner the route:

- the whole route: `python tools/map.py show "<Name> <min>-<max>" --floor Z`, one picture per
  floor it uses (`--out logs/grill/route_<Z>.png`), sent with `SendUserFile`;
- each `# guess` floor change the world map does not know (rule at the top): an `area` picture of its sqm and the question "stairs, ladder,
  rope, shovel or step on it?" with your guess as the recommended answer.

Fix what the owner says with `route.py insert|move|delete` and show the changed floor again.
Done when the owner says the loop and every floor change look right. Then insert point 0:

```
python tools/route.py block travel --depot D > travel.txt
python tools/route.py insert "<Name> <min>-<max>" 0 < travel.txt
```

New scripts go in `scripts/<name>.py` (`def run(bot): yield ...`, see `scripts/door_up.py`)
on branch `claude/route-<slug>`, with `docs/prs/route-<slug>.md` and a `# doc:` link (R9).
A script with logic (a branch, a loop, a check) gets a test in `tests/` (R8); a plain
key/say script gets none. Commit per RULESET R3/R4 and open a PR.

## 4. Check

`python tools/map.py check "<Name> <min>-<max>"` until it reports 0 bad legs; fix with
`route.py insert|move|delete`. Then `python tools/route.py buy "<Name> <min>-<max>" < buy.txt`.

## 5. Open

`python -m moonlight --route "<Name> <min>-<max>"` in the background: Map tab on the route,
bot Stopped.

## 6. Report

Route name, waypoint count, scripts created (PR link), check result, then a numbered test
checklist (R22): setup, what to do, what to expect, for each part 0-5 in the client. Add a
step for each new script (watch it run once, the log line it writes) and one for the first
`cavebot_rotate` (the log names the route it picked for the level it read).
