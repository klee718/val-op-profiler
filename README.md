# ValOP Profiler

**VALORANT Operator tendency & sniper scouting from GRID esports data.**
Built for the Cloud9 × JetBrains *Sky's The Limit 2026* Hackathon, Category 1 (VALORANT / Game Changers).

Before a match, a coach wants quick answers about the other team's Op player:
*How often do they Op? On what economy? Do they take the opening duel or anchor late?
Where do they get their picks? Do they save the gun when the round is lost? Do they rebuy it after losing it?*
ValOP Profiler replays every GRID event feed, rebuilds each round's buy and duel story,
and turns it into a **one-page Pre-Match Scouting Brief** plus an interactive Streamlit dashboard with a minimap view.

![architecture](https://img.shields.io/badge/pipeline-GRID%20feeds%20→%20parquet%20→%20metrics%20→%20brief-00AEEF)

---

## Try it in two minutes, without GRID data (judges start here)

GRID's data is licensed to hackathon participants only, so it isn't in this repo.
To try the app anyway, run it on a **synthetic demo league**: 12 made-up teams, two made-up maps
and about 2,000 simulated rounds, generated on your machine in roughly 15 seconds by a seeded
simulation (`src/demo/make_demo.py`). Its tables have exactly the columns the real pipeline writes,
so every tab works unchanged, and the tendencies it finds (favourite Op spots, timing, repeated
utility lineups) were planted on purpose. A banner marks the app as demo data.

```bash
git clone <this repo> && cd val-op-profiler
uv sync                      # or: python -m venv .venv && .venv/bin/pip install -e .
DEMO=1 ./start.sh            # builds data/demo/ on first run, then opens http://localhost:8501
```

Without the script: `uv run python -m src.demo.make_demo`, then
`VALOP_PROCESSED_DIR=data/demo uv run streamlit run app/dashboard.py`.
In PyCharm, pick the **Dashboard (demo data)** run configuration (port 8502), which builds the demo data first.
Nothing in the demo is derived from GRID data: names are generated and every number is simulated.

### Hosted demo (Streamlit Community Cloud)

The app can be hosted as-is, because it never needs the licensed data: when no processed GRID data is
present it builds the demo league on the first visit (about 15 s) and opens it with the demo banner.
`VALOP_DEMO=1` forces demo mode even where real data exists.

1. Sign in at [share.streamlit.io](https://share.streamlit.io) with GitHub and choose **Create app**.
2. Repository: this repo; branch `master`; main file `streamlit_app.py` (the default; it runs `app/dashboard.py`).
3. Under *Advanced settings*, pick Python 3.12 or newer (tested on 3.12 and 3.14). Dependencies come
   from `requirements.txt` (or `pyproject.toml` / `uv.lock`), and the theme from `.streamlit/config.toml`.
4. Deploy. ✏️ *Hosted demo: add the app URL here.*

Never upload `data/processed/` or any GRID file to a host: the license only allows local use.

---

## Quick start (with GRID data)

```bash
# 0. Data: clone the starter repo NEXT TO this project (never inside it)
#    git clone https://github.com/cloud9esports/stl-hackathon-2026-grid-starter.git
export STL_DATA_DIR=/path/to/stl-hackathon-2026-grid-starter   # optional, see "Configuration"

# 1. Install (uv recommended; plain venv + pip works too: pip install -e . pytest)
uv sync

# 2. Build the derived dataset (streams .zst in memory; nothing decompressed to disk)
uv run python -m src.pipeline.build_dataset --team Cloud9 --limit 5   # quick smoke run (~20 s)
uv run python -m src.pipeline.build_dataset                           # all VCT Americas (106 series, ~2–3 min on 4 cores)
uv run python -m src.pipeline.build_dataset --event "Game Changers NA" # add GC NA (189 series, ~3 min; cached series skipped)
uv run python -m src.pipeline.build_dataset --all                     # everything (856 valid series)

# 3. Launch the dashboard
uv run streamlit run app/dashboard.py

# Or: ./start.sh in one terminal, ./stop.sh from any other (PORT=8600 ./start.sh to change port)

# PyCharm: open the folder and pick a shared run configuration (.run/): App / Data / Tests.

# 4. Tests
uv run pytest -q
```

### CLI options (`src/pipeline/build_dataset.py`)

| Flag | Meaning |
|---|---|
| `--series ID [ID …]` | Explicit GRID series IDs |
| `--team NAME` | Substring match on `val/series.csv` `teams` (e.g. `Cloud9`, `Cloud9 GC`) |
| `--event NAME` | Substring match on the event name |
| `--all` | Every VALORANT series |
| *(none of the above)* | **Default: every `VCT Americas` series**, i.e. Cloud9 and all of its opponents |
| `--limit N` | Process at most N series (most recent first) |
| `--workers N` | Parallel worker processes (default `min(4, cpus)`) |
| `--no-casts` | Skip the ability-supplement join (faster) |
| `--force` | Re-process series that are already cached in `data/processed/parts/` |

### Configuration

| Env var | Default |
|---|---|
| `STL_DATA_DIR` | `/home/klee/Documents/GitHub/stl-hackathon-2026-grid-starter` (the author's local clone; set it to your clone) |
| `VALOP_PROCESSED_DIR` | `./data/processed` (gitignored) |

---

## What you get

### 📋 Pre-Match Scouting Brief (one page)
`src/analytics/brief_gen.py → generate_brief(ds, player_id, map_name=None, side=None)` returns a structured dict
(KPIs, tendencies with sample size and confidence, counter-play recommendations) plus a `markdown` one-pager.
The dashboard has a download button for it. Example headings:

> **Pre-Match Scouting Brief: OXY (Cloud9)**. KPI row: Op rate · Op KPR · Op K/D · opening-duel W% · Op-round win % · save % · rebuy % · median pick time.
> **Tendencies** (🟢/🟡/⚪ by sample size, each with *Review* rounds) · **Against the league** (median, middle 50%, percentile) ·
> **How to play against it** (rule-based counter-play) · Op rate by economy and by map.

### 🗺️ Dashboard (`app/dashboard.py`)
* **Scouting brief** tab: KPI tiles, tendencies with *Rounds to review* (map clock, plus a VOD deep link once a video is linked),
  recommendations, an **Against the league** table, Op rate by team economy, and a histogram of when Op kills happen.
  The *Link a VOD to a map* panel stores a YouTube/Twitch URL and the video time of one round's barriers dropping.
* **Team brief** tab: a downloadable opponent brief per side: Op round rate, buys, who holds it, kill zones, and, on a chosen map,
  **utility setups** (repeated lineups) plus usage and timing that stand out from the league.
* **Minimap** tab: one map at a time over a **data-derived outline** split into **named zones** (A Site, A Main, A Defender side, Mid, spawns).
  Three views: Op-kill shooter positions and "died holding the Op" positions as a scatter, a density heatmap, or
  **Setup spots** (the Op holder's position at buy end / +5 / +10 / +20 s, wins vs losses) with a per-zone table.
  A *Name the sites* panel lets an analyst label site clusters A/B/C once per map.
* **Utility** tab: the selected team's ability casts on one map and side, as a minimap of cast positions plus
  numbered **repeated setups** with aim arrows. Filter by round phase (buy phase, opening, mid-round, late) and ability.
  It also has a setups table with *rounds to review* (VOD links), and a *who uses what* table next to the league median for the same agent.
* **Team Op overview** tab: who holds the Op for the team, share of rounds with at least one Op, by map and side.
* **League leaderboard** tab: every Op player above a minimum sample, plus an opening-duel vs Op-KPR scatter.

Filters: matches since a date → team → player → map → side. The team brief uses date, team and map.

Brief tendencies list the rounds behind them for VOD review (where a tendency maps to specific rounds).
Some also say how the player ranks against other Op players (same map and side; needs 10+ peers with 20+ Op rounds).
The opening-duel style label uses that rank (top/bottom quarter), falling back to fixed cutoffs.

---

## Architecture

```text
stl-hackathon-2026-grid-starter/ (read-only, outside this repo)
  val/events_{sid}_grid.jsonl.zst ─┐
  val-ability-supplements/{sid}…  ─┤  src/ingest/stream_reader.py
  meta/*.csv, val/series.csv      ─┘   • zstd streamed in memory (compression.zstd on 3.14+, zstandard fallback)
                                        • byte-level pre-filter on event type before JSON decode (orjson)
                                        • meta loaders, valid-game index (session_valid)
                     │
                     ▼
  src/pipeline/build_dataset.py   (multiprocess, one series per worker, incremental parts)
    EventLog: append committed events; "!" rollbacks pop the latest record with
              the same base type + undo key (LIFO, the way GRID unwinds history)
    per grid-started-feed session → fold into games → rounds:
       game-started-round   (full state)  → pre-buy credits & inventory
       round-ended-freezetime (full state) → post-buy inventory, loadout, side, agent, positions
       player-killed-player               → weapon, killer/victim, positions, timing, first blood
       player-damaged-player (Operator)   → Op hit volume
       team-won-round / game-ended-round  → winner, win type, survivors, end inventory
       player-used-ability ⨝ supplement on grid_event_id → 3D cast position and aim
    rows validated by Pydantic v2 (src/pipeline/schemas.py)
                     │
                     ▼
  data/processed/{games,player_rounds,kills,casts}.parquet   (gitignored)
                     │
                     ▼
  src/analytics/op_metrics.py  → usage / duels / timing / economy / setup / hotspots / team / leaderboard
  src/analytics/brief_gen.py   → tendencies + counter-play + markdown one-pager
  app/dashboard.py             → Streamlit + Plotly UI
```

### Processed tables

| Table | Grain | Key columns |
|---|---|---|
| `games` | map | `series_id, session, game_id, map_name, bounds_*, team1/2, winner_team_id, rounds_played, low_rate_positions` |
| `player_rounds` | player × round | `side, agent, money_start, money_after_buy, spent, team_loadout_value, econ, has_op_start, op_source, round_won, alive_end, has_op_end, op_saved, kills, deaths, op_kills, first_kill, first_death, first_engagement(_t), start_* (round-start/spawn position), freeze_* (end of buy phase), pos5_* / pos10_* / pos20_* (+ `_age`)` |
| `kills` | committed kill | `t_round, killer/victim id·team·side, weapon, is_first_kill, killer_had_op, victim_had_op, positions (cm + normalised), distance` |
| `casts` | GRID ability event ⨝ supplement | `ability, slot, t_round, x/y/z, nx/ny, view_*, quality, has_op_start` |
| `plants` | committed spike plant | `round_num, t_round, player_id, team_id, x/y, nx/ny` |

---

## Metric definitions

| Metric | Definition |
|---|---|
| **Op round** | Player has `operator` in inventory when **freeze time ends** (`round-ended-freezetime` full state). |
| **Op source** | `carried`: had it at round start (or survived the previous round with it). `bought`: spent ≥ 4,700 credits during the buy phase. `dropped`: got it from a teammate (spent less than an Op costs). `midround`: not held at freeze end, but got an Op kill or ended the round alive holding one (picked up). |
| **Op rate** | Op rounds ÷ rounds played (by side, map, economy, round phase). |
| **Econ bucket** | Team's summed loadout value after the buy phase: `eco` < 5k ≤ `semi-eco` < 10k ≤ `semi-buy` < 20k ≤ `full-buy`; rounds 1 and 13 are `pistol`. |
| **Op KPR / K/D** | Operator kills ÷ Op rounds; Operator kills ÷ deaths in Op rounds. |
| **Opening duel** | The first committed kill of the round. Involvement = Op holder was killer or victim; W% = first kills ÷ (first kills + first deaths). |
| **First contact** | The player's first kill-or-death in an Op round, and its time. |
| **Pick timing** | Seconds from the end of freeze time to each Op kill; "early" = before 20 s. |
| **Saved** | Op round lost, but the holder is **alive** with the Op at round end. Dead players keep their inventory in GRID snapshots, so being alive is required. |
| **Op lost** | Op round in which the holder died. |
| **Rebuy after loss** | After an Op round where the holder died, do they hold an Op again next round? Rounds 12 and 24 are excluded (half and overtime resets). |
| **Utility setup** | The Op killer cast one of their own abilities ≤ 4 s before the Op kill (GRID `player-used-ability` events joined to the supplement). |
| **Zones / hotspots** | Data-derived named zones per map (see *Map zones* below). Fallback for a map with fewer than 20 plants: a 3×3 grid (A–C, 1–3). Across several maps, names are prefixed with the map. |
| **League baseline** | Peers = other players with ≥ 20 Op rounds under the **same map, side and date filter**. The player needs ≥ 8 Op rounds and there must be ≥ 10 peers, otherwise the metric is left out. Shows the peer median, middle 50% (p25–p75) and percentile (share of peers below). Kill-timing metrics also need ≥ 8 Op kills per peer. For setup spots: how often other Ops on the filter set up in the same zone. |
| **Utility setup (lineup)** | Same player, same ability, cast within 2.5 m of the same spot in ≥ 3 rounds on a map and side. Movement abilities, self-buffs and weapon ultimates are excluded. Share = those rounds ÷ the player's rounds on that agent. |
| **Aimed toward (estimate)** | GRID has no landing spots. The caster's 2D aim ray is marched over walkable cells until it reaches a wall or 25 m, and the zone at its end is reported. Map-placed abilities (Brimstone smokes, Astra stars, …) get none. |
| **Utility vs league** | Use rate = rounds with ≥ 1 cast ÷ rounds on that agent. The league is the median over other players on the same agent, map and side (≥ 15 rounds, ≥ 5 players). First-cast timing is flagged when it is ≥ 6 s from the league median. |
| **Map clock / VOD time** | `round_start_at` is the UTC moment barriers drop. Map clock = time since round 1's barriers dropped. A review moment is the kill (kill evidence) or barriers dropping (round evidence), minus 5 s. VOD time = anchor video time + UTC difference. |
| **Setup spot** | The Op holder's latest observed position at buy end and +5/10/20 s, labelled with a zone. Kept only if seen within 3 s, or holding still (samples either side ≤ 8 s apart and ≤ 3 m apart), and alive. |
| **Confidence** | ⚪ low n < 8 · 🟡 medium 8–23 · 🟢 high ≥ 24; Wilson 95% intervals are available in `op_metrics`. |

---

## Map zones

GRID provides positions and map bounds but no geometry or callouts, and Riot map art is not bundled. `src/analytics/map_zones.py` rebuilds a usable map from the data:

1. **Outline**: a 96×96 histogram of every recorded position on the map (about 500k ability casts, kills, spawns, buy-end positions, plants). Cells nobody stood in are walls.
2. **Sites**: k-means over spike-plant positions (3 sites on Haven and Lotus, otherwise 2).
3. **Spawns**: positions in the **round-start** snapshot, which are tight clusters. Buy-end positions are not used, because players walk up to ~20 m inside their barrier area.
4. **Approaches**: points along the *walkable* shortest path from each spawn to each site, named "Main" from the attacker side and "Defender side" from the defender side. **Mid** is the midpoint of the spawn-to-spawn path.
5. **Assignment**: each cell is assigned to the nearest anchor by walking distance (multi-source Dijkstra), so zone borders follow corridors instead of cutting through walls.

`config/callouts.json` (written by the dashboard, editable by hand):

```json
{"maps": {"haven": {
  "sites": [{"centroid": [0.11, 0.40], "name": "A"}],
  "polygons": [{"name": "Garage", "points": [[0.40, 0.55], [0.47, 0.55], [0.47, 0.63], [0.40, 0.63]]}]
}}}
```

Polygons use normalised coordinates (x→right, y→up, as on the minimap) and override derived zones. Use them to add real callouts.

## Data handling and caveats

All starter-repo rules (`AGENTS.md`) are implemented:

* **Streaming only.** `.jsonl.zst` files are read line by line in memory. Nothing is decompressed to disk.
* **Full vs partial state.** Round facts come only from `includesFullState: true` snapshots (round start, freeze end, round end).
  Per-event facts (kills, damage, casts) come from the event's own `actor`/`target` and `seriesStateDelta`, so partial states are never mistaken for deletions.
* **Rollbacks (`!`).** GRID unwinds history in reverse with the same actor and target. `EventLog` pops the most recent matching record
  (keyed by base type + actor + target (+ weapon / damage source)). Round restarts after tech pauses and undone kills are therefore replayed correctly.
  Games whose `series-started-game` was rolled back are dropped.
* **Sessions.** Each `grid-started-feed` starts a fresh log and session number. Games are kept only if `(game_id, session)` is `session_valid` in `meta/games.csv`.
  Series `2855902` is skipped outright. Both VALORANT multi-session files (`2855006`, `2890336`) are marked invalid in meta, so they produce no rows; the code path is unit-tested.
* **IDs, never names.** Joins use string IDs. Display names come from `meta/players.csv` / `meta/teams.csv` (latest name) joined on ID.
* **Supplement join** on `grid_event_id == events[].id`, only for committed (not rolled-back) GRID ability events.
  Cast position follows the supplement's quality flags (`interpolated` for ok/missing_*, nearest frame for `gap_exceeded`).
* **Positions** are centimetres. They are normalised to [0,1] with each game's `map.bounds` (clamped).
* **UTC** timestamps throughout.

**Validation (VCT Americas + Game Changers NA: 289 series with valid games, 709 maps, 14,699 rounds):** per-map round counts match
`meta/games.csv` scores on 709 of 709 maps, per-team round wins match on every map, every round has exactly 10 players, and every
Operator kill is attributed to a known Op holder (start-of-round or mid-round). Six GC NA series have no valid games in meta and are skipped.

### Assumptions (decided autonomously; revisit as needed)

1. **Op round = Operator held at freeze end.** Mid-round pickups are tracked separately (`op_source = midround`) and excluded from Op-rate denominators.
   GRID emits no weapon pickup or drop events (only the spike), so pickups are inferred from Op kills or end-of-round inventory.
2. **Bought vs dropped** uses pre-buy credits (round-start snapshot) minus post-buy credits. Spending less than 4,700 while holding a new Op means a teammate dropped it.
3. **`victim_had_op`** means the victim *started the round* with an Op. A victim who picked one up mid-round is not counted.
4. **Kills with no weapon** (`weaponKills` empty in GRID, about 4% of kills) are labelled `unknown`.
5. **Orphan rounds** (no `team-won-round`, e.g. abandoned without a rollback) are dropped. With this rule, round counts match meta exactly.
6. **Damage events** are decoded only if the raw line mentions `operator` (a big speed-up). Only Operator damage is used.
7. **Default scope** is VCT Americas (Cloud9 and its opponents). VCT Americas 2025 positions are sampled at 1 Hz (flagged in `games.low_rate_positions`), so cast positions there are approximate.
8. **Minimap** has no Riot map art (copyright). The outline is every position recorded on the map, and zones are derived from the data (see *Map zones*).
9. **Sniper class** (`operator`, `outlaw`, `marshal`) is tracked via `has_sniper_start` / `sniper_kills`. The brief focuses on the Operator.
10. **Sixth roster member.** Some GC feeds list a sub or coach with no agent and no loadout. Agent-less players are dropped when a team lists more than 5.
11. **Site letters are not in GRID.** Plant clusters are named *Site 1/2/3* (left to right on the minimap) until an analyst names them in the dashboard.
    Names are stored in `config/callouts.json`, keyed by cluster centroid (a few map coordinates, no match data).
12. **Setup positions** come from event partial states, because GRID has no movement feed. Positions update every ~1.8 s on median. About 60–80% of alive player-rounds get a position per checkpoint (fewer for a static Op). Every claim shows its *located* sample size.
13. **VOD sync** assumes the video runs in real time from the anchor (true for full broadcast VODs, pauses included). Edited highlight videos, or Twitch VODs with cut segments, drift. Anchor each map separately when unsure. Anchors live in `config/vods.json` (URLs and times only; no match data).
14. **Buy-phase utility.** Players walk up to ~50 m from spawn to their barrier during the buy phase (measured), so a buy-phase cast keeps its zone and is tagged *(behind barrier)*, e.g. a Viper wall placed from the barrier at the mouth of A Main.
15. **Python ≥ 3.12** is supported (3.14 uses stdlib `compression.zstd`; older versions install `zstandard`).

---

## Project layout

```text
.
├── .gitignore                # blocks all licensed data + derived artefacts
├── LICENSE                   # MIT (code only)
├── README.md
├── WORKFLOW.md               # AI-powered workflow case study
├── pyproject.toml
├── src/
│   ├── config.py             # STL_DATA_DIR resolver & constants
│   ├── ingest/stream_reader.py
│   ├── pipeline/{schemas.py, build_dataset.py}
│   ├── analytics/{op_metrics.py, brief_gen.py, team_brief.py, map_zones.py, setups.py, utility.py, vods.py}
│   └── demo/make_demo.py     # synthetic demo league (no GRID data), written to data/demo/
├── app/dashboard.py
├── .streamlit/config.toml    # dark console theme
├── config/                   # analyst annotations (created on first save): callouts.json, vods.json
└── tests/                    # synthetic data only: GRID envelopes (rollbacks, sessions, edge cases), demo league
```

---

## License

* **Code:** MIT. See [LICENSE](LICENSE).
* **Data:** the GRID feeds and Cloud9 supplements are **not** in this repository and are **not** MIT-licensed.
  They are © GRID eSports GmbH, Riot Games, Inc. and Cloud9 Esports, Inc., licensed only for the hackathon
  under the Sky's The Limit 2026 data license (see the `stl-hackathon-2026-grid-starter` repo).
  `.gitignore` blocks `*.zst`, `*.jsonl`, `*.parquet`, `*.sqlite`, `*.duckdb`, `meta/` and the starter-repo folder. Derived parquet lives in the ignored `data/`.
  Check before you push:

  ```bash
  git ls-files | grep -Ei '\.(zst|jsonl|parquet|sqlite|duckdb)$|stl-hackathon-2026-grid-starter|(^|/)meta/' # must print nothing
  ```

Match data provided by GRID. This project is not endorsed by Riot Games. VALORANT is a trademark of Riot Games, Inc.
