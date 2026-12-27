# ValOP Profiler: submission text

> Draft for the submission form. ✏️ marks what only you can fill in or confirm.
> Category: **Category 1, VALORANT Tactical Scouting: Utility Placement & Operator Profiler**

## Tagline

Operator and utility scouting from GRID match data: where the Op player will be, when they fight, which setups the team repeats, and the exact rounds to check in the VOD.

## Inspiration

Before every match, analysts scout the other team's Operator player and their utility. Today that means hours of VOD and a box score. Neither answers the questions a coach actually asks: where will the Op be ten seconds into the round? Does he take early picks or wait? Which smokes and traps does the team throw in the same place every round? We wanted a tool that answers those questions from GRID's official data, and shows its evidence so nobody has to take it on trust.

## What it does

ValOP Profiler turns GRID's event feeds into a one-page scouting brief, plus an interactive dashboard for digging deeper.

- **Scouting brief (one page, downloadable).** For any player: Op rate, Op kills per Op round, K/D, opening-duel win rate, save and rebuy rates, and pick timing. Tendencies are written in plain language ("Op setup on defense, 10 s in: Site A defender side in half the located rounds"), and each one carries:
  - **a sample size and a confidence badge** (high, medium, low), so analysts know which claims to trust;
  - **a league comparison**: the median, middle 50% and percentile against other Op players on the same map and side;
  - **the rounds behind it**: each with a map timestamp, and a one-click link to that moment in the broadcast VOD once a video is linked.
  
  It ends with rule-based counter-play recommendations.
- **Team brief.** Op and utility in one opponent brief, per side: who holds the Op, on which buys, their kill zones, and, on a chosen map, the team's repeated utility setups and the usage and timing that stand out from the league.
- **Minimap with data-derived zones.** GRID ships no map art or callouts, so the app rebuilds each map from the data: it finds the walkable outline from recorded positions, sites from plant locations and spawns from round-start positions, then splits the map into named zones along walking paths. On it: Op kill and death positions, a heatmap, and **Op setup spots** (where the Op holder stands when the buy phase ends and 5, 10 and 20 seconds later), with wins and losses marked.
- **Utility placement.** Every ability cast on a map and side, with **repeated setups** (same player, same ability, within 2.5 m, in 3+ rounds) numbered on the minimap. Each setup has an arrow estimating where it's aimed, its timing ("12 s before barriers drop"), how often it's used, and links to its rounds. A league table shows who uses an ability more or less often, or earlier or later, than other players on the same agent.
- **Team Op overview and League leaderboard.** Who holds the Op for each team, by map and side, and every Op player in the league side by side.

Filters: matches since a date, team, player, map and side.

## How we built it

- **Streaming pipeline (Python).** It reads GRID's compressed `.jsonl.zst` feeds **in memory**, never decompressing them to disk, and **replays every event**, including GRID's rollbacks, where the feed takes back earlier events. It rebuilds each round's buy, duel, plant and utility story into Parquet tables.
- **Validation.** Built on 289 series (VCT Americas 2025 and Game Changers NA): 709 maps, 14,699 rounds, about 103,000 kills and 488,000 ability casts. Round counts and scores match GRID's official results on **every map, with 0 mismatches**, and every round has exactly 10 players.
- **Analytics.**
  - Op metrics with league baselines.
  - Geodesic map zones: k-means for sites, and a Dijkstra-based Voronoi split along walking paths.
  - Setup checkpoints from recorded positions, with a freshness rule so stale positions are left out.
  - Lineup clustering, plus a wall-aware aim estimate for utility.
  - VOD sync from GRID's round-start timestamps, producing YouTube and Twitch deep links.
- **Dashboard.** Streamlit and Plotly, with a dark, dense console theme for analysts.
- **Tests.** 37 unit tests, on synthetic data only, so no licensed data is ever in the repo.
- **Demo mode for judges.** A seeded simulation of a fictional league writes tables with exactly the real pipeline's columns, so the app can be tried without GRID data.

## JetBrains tools used ✏️

> ✏️ Keep only what you actually used.

- **PyCharm** as the main IDE.
  - Shared **run configurations** are committed in `.run/`, so they appear as soon as the repo is opened. They cover the dashboard (real or demo data, local or home network), the dataset builds (VCT Americas and Game Changers NA), the demo-data build, and the test suite.
  - The **test runner** ran all 37 tests. ✏️
  - The **debugger** stepped through GRID's rollback handling: the *Debug rollbacks* configuration replays a series with 94 rollbacks in-process, so a breakpoint in `EventLog.apply` shows a rollback removing a kill. ✏️
  - The **Local Changes diff view** was used to review the AI coding agent's changes before staging. ✏️
- ✏️ **Junie / JetBrains AI Assistant:** add one or two sentences only if you used them, for example to explain a function or give a second-opinion review.
- The workflow is written up in `WORKFLOW.md`.

## Challenges we ran into

- **No map geometry or callouts in GRID's data.** We derived walkable outlines, sites, spawns and named zones from the positions themselves, and let analysts rename sites once per map.
- **Rollbacks.** GRID can take back events after sending them, so a naive count is wrong. We replay the feed as a log that undoes events, and checked the totals against official results.
- **No continuous movement feed.** Positions come from nearby events, so setup spots only count a position seen within 3 s (or a player holding still). The app says how many rounds could be located.
- **No landing spots for utility.** We estimate where an ability is aimed from the caster's view direction, stopped at walls, and label it as an estimate.
- **Licensed data.** Nothing derived from GRID's data is committed or hosted. That's why the repo ships a synthetic demo league.

## Accomplishments we're proud of

- Every claim is checkable: sample size, league context, and the exact round, one click away in the VOD.
- 0 mismatches against official results across 709 maps.
- Map zones that work on any map, with no hand-drawn art.
- Op and utility scouting in one brief, ready for the team meeting.

## What we learned

- Coaches trust a number only when they can see the rounds behind it, so the receipts matter as much as the stats.
- Comparing against the league on the same map and side is what turns "62%" into a tendency.
- Validating against official results early caught rollback and session bugs that unit tests alone would have missed.

## What's next

- Utility landing positions, once GRID provides them, and post-plant setups.
- Opponent comparison: how a setup fares against a specific team's executes.
- Coach feedback on the counter-play rules. ✏️ *Add a pro or coach quote if you get one.*

## Try it (judges)

**Hosted demo, nothing to install:** ✏️ *Streamlit Community Cloud URL*. It runs on the synthetic demo league; the first visit after a quiet spell can take up to a minute to wake the app.

Or run it locally:

```bash
git clone ✏️<repo URL> && cd val-op-profiler
uv sync
DEMO=1 ./start.sh        # synthetic demo league, no GRID data needed → http://localhost:8501
```

With GRID data, follow the Quick start in the README. Demo video: ✏️ *YouTube link*.

## Built with

Python 3.14 (built-in zstd streaming) · pandas · PyArrow · NumPy · Pydantic · orjson · Streamlit · Plotly · pytest · uv · PyCharm · GRID esports data
