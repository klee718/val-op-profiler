# AI-Powered Workflow: Case Study

*How ValOP Profiler was built with an AI coding agent and JetBrains tooling, for the Sky's The Limit 2026 AI-workflow bonus prize.*

> Sections 1–4 record the autonomous build. Sections 5–8 cover the human-steered iterations that followed.
> Items marked ✏️ still need the author's own facts (screenshots, IDE usage, timings).

---

## 1. Goal and constraints

| | |
|---|---|
| **Problem** | Coaches scouting an opponent's Operator player have only VODs and box scores. Neither tells you *when*, *on what economy* or *from where* the Op gets its picks, or whether the player saves or rebuys it. |
| **Deliverable** | Streaming ingest → validated parquet → Op metrics → one-page scouting brief → Streamlit dashboard, with tests. |
| **Hard constraints** | Licensed data must never enter git. Stream `.zst` in memory only. Honour GRID rollbacks, partial state, multi-session files and invalid series. Join on IDs, not names. |
| **Mode** | The agent ran fully autonomously from one detailed spec prompt (no mid-run questions) and documented its assumptions in `README.md`. |

## 2. Workflow at a glance

```text
Spec prompt ──► Read the data contract (AGENTS.md, README.md, supplement README)
            ──► Cheap schema probes (first/last envelopes, event-type counts, one full state)
            ──► Corpus-wide scan for rollback patterns (parallel zstdcat | grep, no disk decompression)
            ──► Guardrails first: strict .gitignore before any code
            ──► Ingest → pipeline (event log with LIFO rollback) → schemas
            ──► Small run on 3 tricky series ──► validate against meta/games.csv ──► fix ──► full run
            ──► Analytics + brief + dashboard (built while the full pipeline ran in the background)
            ──► Synthetic-envelope unit tests ──► headless Streamlit AppTest of every widget path
            ──► Real server health check ──► git ls-files licence audit

Human-steered iterations (one short prompt each; the agent planned, built, tested and verified):
  "Is it good enough for professionals?" ──► honest gap list ──► map callout zones
            ──► Op setup spots ──► league baselines + VOD timestamps
            ──► pro-review prep ──► LAN access ──► "Can it win?" ──► judging criteria
            ──► utility placement module (the category's other half) ──► this write-up
```

## 3. Where AI made a difference

### 3.1 Turning the data contract into code decisions
The agent read `AGENTS.md` and the README before writing code, and turned each caveat into a concrete mechanism:

| Caveat | Mechanism |
|---|---|
| `seriesState` partial unless `includesFullState` | Round facts only from full snapshots; event facts from `actor`/`target`/`seriesStateDelta` |
| `!` rollbacks | `EventLog.apply()` pops the latest record with the same base type + undo key |
| Multi-session files | New log per `grid-started-feed`; `(game_id, session)` checked against `meta/games.csv` |
| Invalid series | `session_valid` filter plus an explicit skip of `2855902` |
| Positions in cm | Normalised with each game's `map.bounds` |

### 3.2 Evidence-driven schema discovery
Instead of guessing, the agent ran small probes and let the data drive the design:
* **No purchase events** in VALORANT feeds, so "bought an Op" had to be inferred from full-state inventories at `round-ended-freezetime`.
* **Weapons are lower-case keys** in `weaponKills` (`operator`, `outlaw`, `marshal`).
* **Dead players keep their inventory** in end-of-round snapshots, so "saved Op" must require `alive`.
* **No weapon pickup or drop events** (only the spike), so mid-round Op pickups are inferred from Op kills or end inventories.
* **Rollbacks carry no reference to the undone event.** A corpus scan found 102 of 857 files with `!` events. Inspection showed GRID unwinds history LIFO with the same actor and target, which led to the event-log design.

### 3.3 Validation loop that caught a real data quirk
The first full run matched `meta/games.csv` on 263 of 265 maps. The agent investigated the two mismatches instead of moving on:
GRID had abandoned a round *without* a rollback and restarted it under the next round number, leaving a round with no `team-won-round`.
Requiring a round winner made the result **265/265 round counts and 0 score mismatches**, and the rule is now a unit test.
Adding Game Changers NA surfaced a second quirk: a sixth, agent-less roster member (sub or coach) in 11 maps. A roster-size check made every round exactly 10 players again.

### 3.4 Performance engineering
A 1 GB (uncompressed) series took about 10 s to decode. The agent added a **byte-level event-type pre-filter** (regex on the raw line before `orjson`),
skipping freeze-start and clock envelopes, plus **multiprocessing** and **incremental per-series parts**.
106 VCT Americas series build in about 2¼ minutes on 4 cores (about 3½ minutes once damage events were also read as position samples for setup spots).

### 3.5 Rebuilding the map from the data

GRID provides coordinates but no map geometry or callouts. A heatmap on a blank 3×3 grid doesn't tell a coach anything. So the walkable outline is rebuilt from about 500k recorded positions, sites from spike-plant clusters, and spawns from round-start snapshots. Zones are a walking-distance Voronoi, so borders follow corridors.
Rendering the zones as images caught a real bug: spawns built from *buy-end* positions drifted ~20 m. Raw feed inspection showed round-start positions sit tightly at spawn.

**Setup spots** needed a position at fixed times, but GRID has no movement feed. Measured first: partial states carry live positions (median 1.8 s between changes), so a "latest sample within 3 s, or held still" rule locates the Op in about 70% of Op rounds at 10 s. Samples from rolled-back round attempts are excluded by anchoring to the committed buy-phase end. Each claim states its located sample size.

### 3.6 League context and VOD review

A raw number like "53% save rate" means little to a coach without context. Each brief metric is placed against the peer distribution under the *same* map, side and date filter (median, middle 50%, percentile), and metrics with too small a sample are left out. Every tendency lists the rounds behind it with a map clock. GRID's UTC times plus one analyst-entered video anchor turn those into VOD deep links, so a claim can be checked in seconds.

### 3.7 Utility placement, the other half of the category

The category is *Utility Placement & Operator Profiler*. The ability supplement gives caster position and aim but no landing spot, so the agent reused the Op machinery (zones, evidence rounds, league medians, VOD links). It added repeated-setup detection (same player, ability and spot in 3+ rounds) and an aim-ray estimate of where utility is sent, stopped by walls.
Rendering the result exposed a wrong assumption: buy-phase casts were relabelled as "from spawn", but the picture showed them 50 m out. Measuring caster distance from spawn by cast time showed players walk to their barrier during the buy phase. The label became "*(behind barrier)*" and kept the zone, so a coach can see *which* barrier the Viper wall comes from.

### 3.8 Testing without licensed data
Unit tests build **synthetic GRID-shaped envelopes**. They cover Op buy/drop/carry/mid-round sources, rolled-back kills, a round rollback and replay
(timed from the replayed freeze end), rolled-back games, multi-session validity, winnerless rounds, the dead-inventory trap, half-boundary rebuys and empty samples,
so CI never needs the data. The dashboard was exercised headlessly with `streamlit.testing.v1.AppTest` across every widget (team, player, map, side, heatmap, kill lines, slider).
Later features were checked in the **real Streamlit runtime** through its agent API (`--server.enableAgentApi=true`). A script changed widgets, pressed buttons and read back the rendered tree, chart alt text and exceptions after every step.
That covered the zone minimap, setup-spot checkpoints, site naming, the league table, VOD save/remove and the input-error path. Anything those runs wrote to `config/` was deleted afterwards.

## 4. Guardrails (licence safety)
* `.gitignore` was written **before any code** and blocks `*.zst`, `*.jsonl`, `*.parquet`, `*.sqlite`, `*.duckdb`, `meta/`, the starter repo and `data/`.
* The data repo was only ever **read**; nothing was decompressed to disk.
* Audit after every feature: `git ls-files` checked against licensed extensions, `meta/`, `data/`, the starter repo and the meta CSV names. Result each time: clean.
* Network exposure is **LAN only** (`HOST=0.0.0.0 ./start.sh`), with no port forwarding, so the data never leaves the home network.
* Analyst annotations (`config/callouts.json`, `config/vods.json`) hold only site centroids, names, URLs and times, with no match data.

## 5. Human-in-the-loop checkpoints

The build itself was autonomous. Direction came from short, deliberate human prompts at the points where judgement mattered:

| # | Human prompt | What it changed |
|---|---|---|
| 1 | Detailed spec (layout, data rules, licence guardrails) | Scope and the non-negotiables, fixed before any code |
| 2 | *"What does this app do? Who would benefit most? Make the improvements."* (a parallel agent session) | Date filter, team brief tab, *Rounds to review* evidence, first league percentiles, `start.sh` / `stop.sh` |
| 3 | *"Is this unique enough to be used by professionals?"* | The agent answered **"not yet"** and ranked the gaps. This became the roadmap. |
| 4 | *"Start with the map callout zones"* → *"then the Op setup spots"* → *"then league baselines and VOD timestamps"* | The human picked the order; the agent did each one end to end: pipeline, analytics, UI, tests, verification |
| 5 | *"A pro player is going to look at this. Suggestions?"* | Pre-demo checklist: restart on fresh data, name the sites, link VODs, keep the data local |
| 6 | *"Make it reachable from another laptop"* | LAN binding through the existing `HOST` option, firewall check, licence caveat |

Asking the agent for an honest assessment, instead of "add features", gave the most useful steering. The answer set the next three iterations.

Remaining human checks before submission:
- [ ] Name the sites (A/B/C) on each map in the dashboard's *Name the sites* panel.
- [ ] Sanity-check 2–3 briefs against VODs of known Op players, and link those VODs so the evidence becomes clickable.
- [ ] Get a pro player's or coach's verdict on the setup spots and recommendations. ✏️ *Add their quote here.*
- [ ] Add screenshots (Brief with the league table, Minimap with zones and setup spots, Team brief). ✏️

## 6. JetBrains integration ✏️

> ✏️ **Describe only what you actually did.** Delete the bullets that don't apply. Each can be done for real in a few minutes before submission.

- **Agent in the terminal, IDE for review.** The AI coding agent ran in a terminal while the project stayed open in ✏️ *PyCharm*. The agent's changes appeared live in the editor, and the *Local Changes* diff view was used to review each feature before staging.
- **Shared run configurations** (committed in `.run/`, so they appear as soon as the repo is opened in PyCharm): *App* → Dashboard, Dashboard (home network), Dashboard (demo data); *Data* → Build dataset (VCT Americas / Game Changers NA), Build demo data, Debug rollbacks (series 2748744: 94 rollbacks, runs in-process so breakpoints hit); *Tests* → pytest (37 tests). ✏️ *Confirm you've run them, and add a screenshot of the Run widget.*
- **Debugger.** ✏️ Run *Debug rollbacks (series 2748744)* with a breakpoint in `EventLog.apply` (`src/pipeline/build_dataset.py`) and watch a `!` event pop the matching kill off the log.
- **JetBrains AI Assistant / Junie.** ✏️ e.g. explaining an unfamiliar function, or a second-opinion review of the agent's diff.
- **Data inspection.** ✏️ Opening `data/processed/*.parquet` in the IDE's data viewer to spot-check rows. These files are gitignored and stay local.

## 7. Metrics of the workflow
| Metric | Value |
|---|---|
| Wall-clock from spec to working MVP | ✏️ |
| Wall-clock for the four "pro" iterations (zones → setup spots → baselines → VOD timestamps) | ≈ 2 hours, including two full data rebuilds |
| Lines of code (src + app + tests) | ≈ 3,800 |
| Unit tests | 37 passing (synthetic data only) |
| Data validated | 289 series (VCT Americas + GC NA) · 709 maps · 14,699 rounds · 0 round/score mismatches vs meta · every round exactly 10 players |
| Real-runtime checks | Every new feature driven through the Streamlit agent API with zero exceptions |
| Licence audits | Clean after every feature (no licensed or derived data tracked) |
| Human code edits | ✏️ (e.g. "none: all code written by agents; the human chose direction and reviewed") |

## 8. Lessons learned
1. **Read the data contract first, then probe.** Each caveat became one mechanism and one test.
2. **Validate against an independent source** (`meta/games.csv`). Matching on 99% of maps is not done; the last 1% found a real feed quirk.
3. **Push guardrails to the start** (`.gitignore` before code) so licence safety never depends on remembering.
4. **Use background time.** The full pipeline ran while the analytics and UI were written.
5. **Ask for criticism, not features.** "Is this good enough for professionals?" produced a ranked gap list that beat any feature request.
6. **Measure feasibility before building.** Setup spots were only built after the agent measured how often GRID actually reports positions (median 1.8 s). The resulting coverage (about 70% at 10 s) is shown in the UI, not hidden.
7. **Look at the output, not just the tests.** Rendering zone maps as images caught a spawn bug that every test passed.
8. **Every claim needs a receipt.** Sample size, a league comparison and the exact rounds, with VOD links, make the brief something a coach can verify instead of trust.
9. ✏️ *Your own reflection: what surprised you, what you would do differently, and how you would split work between agent and human next time.*
