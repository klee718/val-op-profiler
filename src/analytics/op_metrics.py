"""Operator tendency, economy, duel, timing and save metrics.

All functions are pure pandas over the processed tables, so they work equally
on the real dataset and on the synthetic frames used in the unit tests.

Definitions (also documented in README.md):

* **Op round**: the player holds an Operator when freeze time ends
  (``has_op_start``). Mid-round pickups are counted separately.
* **Op death**: an Op round in which the player died.
* **Opening duel**: the first kill of the round; an Op holder "takes" it if
  they are the killer or the victim.
* **Op saved**: Op round lost by the team, holder alive with the Op at round end.
* **Op lost**: Op round in which the holder died (the gun is on the floor).
* **Rebuy after loss**: given an Op round where the holder died, does the player
  hold an Op again next round (same game, same half side not required)?
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from src import config

GRID_N = 3  # zones per axis for hotspot descriptions
ZONE_COLS = "ABC"


# ── Loading ─────────────────────────────────────────────────────────────────
@dataclass
class Dataset:
    games: pd.DataFrame
    player_rounds: pd.DataFrame
    kills: pd.DataFrame
    casts: pd.DataFrame = field(default_factory=pd.DataFrame)
    plants: pd.DataFrame = field(default_factory=pd.DataFrame)
    #: map_name → map_zones.ZoneModel (data-derived named zones); empty = grid fallback
    zones: dict = field(default_factory=dict)
    #: VOD anchors (see src/analytics/vods.py); empty = map-clock times only
    vods: dict = field(default_factory=dict)

    @property
    def empty(self) -> bool:
        return self.player_rounds.empty


def _latest_names() -> tuple[dict[str, str], dict[str, str]]:
    """Latest player/team display names from meta (joined on ID, never names)."""
    try:
        from src.ingest.stream_reader import load_meta

        p = load_meta("players")
        t = load_meta("teams")
        return dict(zip(p["player_id"], p["name"])), dict(zip(t["team_id"], t["name"]))
    except Exception:  # meta unavailable (e.g. tests) → keep broadcast names
        return {}, {}


def load_dataset(processed_dir: str | Path | None = None, use_meta_names: bool = True) -> Dataset:
    d = Path(processed_dir or config.PROCESSED_DIR)
    read = lambda n: pd.read_parquet(d / f"{n}.parquet") if (d / f"{n}.parquet").exists() else pd.DataFrame()  # noqa: E731
    ds = Dataset(read("games"), read("player_rounds"), read("kills"), read("casts"), read("plants"))
    if use_meta_names and not ds.player_rounds.empty:
        pnames, tnames = _latest_names()
        if pnames:
            pr = ds.player_rounds
            pr["player_name"] = pr["player_id"].map(pnames).fillna(pr["player_name"])
            pr["team_name"] = pr["team_id"].map(tnames).fillna(pr["team_name"])
            k = ds.kills
            if not k.empty:
                k["killer_name"] = k["killer_id"].map(pnames).fillna(k["killer_name"])
                k["victim_name"] = k["victim_id"].map(pnames).fillna(k["victim_name"])
    if "round_start_at" in ds.player_rounds and not ds.games.empty:
        # Map clock origin: the moment round 1's barriers dropped.
        start = ds.player_rounds.groupby("game_id")["round_start_at"].min()
        ds.games["map_start_at"] = ds.games["game_id"].map(start)
    return ds


def filter_since(ds: Dataset, since) -> Dataset:
    """Only the maps scheduled on or after ``since`` (a date, read as UTC)."""
    if since is None or "scheduled_start" not in ds.games:
        return ds
    start = pd.to_datetime(ds.games["scheduled_start"], utc=True)
    games = ds.games[start >= pd.Timestamp(since, tz="UTC")]
    ids = set(games["game_id"])
    keep = lambda df: df[df["game_id"].isin(ids)] if "game_id" in df else df  # noqa: E731
    # Zones are map geometry, built from all data: keep them regardless of the date filter.
    return Dataset(games, keep(ds.player_rounds), keep(ds.kills), keep(ds.casts), keep(ds.plants), ds.zones, ds.vods)


def _clock(seconds: float) -> str:
    s = max(0, int(round(seconds)))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def round_refs(rows: pd.DataFrame, games: pd.DataFrame, team_id: str, vods: dict | None = None) -> list[str]:
    """Readable pointers to the rounds behind a claim, newest first, for VOD review.

    Each pointer gives the map clock (time since round 1's barriers dropped)
    of the moment to watch: the kill for kill rows (``occurred_at``), barriers
    dropping for round rows (``round_start_at``), minus a short lead-in. If a
    VOD is linked for that map or series, it becomes a Markdown deep link.
    """
    from src.analytics import vods as vd

    if rows.empty or games.empty:
        return []
    info = games.drop_duplicates("game_id").set_index("game_id")
    when_col = "occurred_at" if "occurred_at" in rows else "round_start_at" if "round_start_at" in rows else None
    cols = ["game_id", "round_num"] + ([when_col] if when_col else [])
    picked = rows[cols].sort_values(cols).drop_duplicates(["game_id", "round_num"])
    out = []
    for r in picked.itertuples(index=False):
        game_id, round_num = r[0], int(r[1])
        if game_id not in info.index:
            continue
        g = info.loc[game_id]
        start = pd.to_datetime(g.get("scheduled_start"), utc=True)
        date = "undated" if pd.isna(start) else f"{start:%Y-%m-%d}"
        opp = g.get("team2_name") if str(g.get("team1_id")) == str(team_id) else g.get("team1_name")
        text = f"{date} vs {opp or 'unknown'} · {str(g.get('map_name')).title()} R{round_num}"
        moment = pd.to_datetime(r[2], utc=True) - pd.Timedelta(seconds=vd.LEAD_S) if when_col else pd.NaT
        map_start = pd.to_datetime(g.get("map_start_at"), utc=True) if "map_start_at" in info else pd.NaT
        if pd.notna(moment) and pd.notna(map_start):
            text += f" · map {_clock((moment - map_start).total_seconds())}"
        text += f" (series {g.get('series_id')})"
        link = vd.resolve(vods or {}, str(g.get("series_id")), str(game_id), moment) if pd.notna(moment) else None
        if link:
            text += f" · [VOD {_clock(link[1])}]({link[0]})"
        out.append((date, str(game_id), round_num, text))
    return [r[3] for r in sorted(out, key=lambda r: (r[0], r[1], -r[2]), reverse=True)]


# ── Generic helpers ─────────────────────────────────────────────────────────
def rate(num: float, den: float) -> float | None:
    return None if not den else float(num) / float(den)


def wilson(num: int, den: int, z: float = 1.96) -> tuple[float, float] | None:
    """95% Wilson score interval: honest error bars for small esports samples."""
    if den <= 0:
        return None
    p = num / den
    centre = (p + z * z / (2 * den)) / (1 + z * z / den)
    half = z * math.sqrt(p * (1 - p) / den + z * z / (4 * den * den)) / (1 + z * z / den)
    return max(0.0, centre - half), min(1.0, centre + half)


def filter_rounds(
    pr: pd.DataFrame,
    player_id: str | None = None,
    team_id: str | None = None,
    map_name: str | None = None,
    side: str | None = None,
) -> pd.DataFrame:
    m = pd.Series(True, index=pr.index)
    if player_id:
        m &= pr["player_id"] == str(player_id)
    if team_id:
        m &= pr["team_id"] == str(team_id)
    if map_name and map_name != "all":
        m &= pr["map_name"] == map_name
    if side and side != "all":
        m &= pr["side"] == side
    return pr[m]


def round_phase(round_num: int) -> str:
    """pistol / bonus (round after a pistol) / overtime / gun."""
    if round_num in config.PISTOL_ROUNDS:
        return "pistol"
    if round_num in (2, 14):
        return "bonus"
    if round_num > config.REGULATION_ROUNDS:
        return "overtime"
    return "gun"


def _round_keys(df: pd.DataFrame) -> pd.Series:
    return df["game_id"].astype(str) + "#" + df["round_num"].astype(str)


# ── Core player metrics ─────────────────────────────────────────────────────
def op_usage(pr: pd.DataFrame) -> dict:
    """How often the player starts rounds with an Op, overall and by slice."""
    n = len(pr)
    op = pr[pr["has_op_start"]]
    out = {
        "rounds": n,
        "op_rounds": len(op),
        "op_rate": rate(len(op), n),
        "op_rate_ci": wilson(len(op), n),
        "sniper_rounds": int(pr["has_sniper_start"].sum()) if n else 0,
        "midround_op_rounds": int((pr["op_source"] == "midround").sum()) if n else 0,
        "op_source": op["op_source"].value_counts().to_dict(),
    }
    out["by_side"] = _rate_table(pr, "side")
    out["by_map"] = _rate_table(pr, "map_name")
    out["by_econ"] = _rate_table(pr, "econ")
    out["by_phase"] = _rate_table(pr.assign(phase=pr["round_num"].map(round_phase)) if n else pr, "phase")
    return out


def _rate_table(pr: pd.DataFrame, col: str) -> pd.DataFrame:
    if pr.empty or col not in pr:
        return pd.DataFrame(columns=[col, "rounds", "op_rounds", "op_rate"])
    g = pr.groupby(col).agg(rounds=("has_op_start", "size"), op_rounds=("has_op_start", "sum")).reset_index()
    g["op_rate"] = g["op_rounds"] / g["rounds"]
    return g.sort_values("rounds", ascending=False).reset_index(drop=True)


def op_duels(pr: pd.DataFrame, kills: pd.DataFrame | None = None) -> dict:
    """Kills/deaths with the Op, opening-duel behaviour and multi-kills."""
    op = pr[pr["has_op_start"]]
    n = len(op)
    first_kills = int(op["first_kill"].sum()) if n else 0
    first_deaths = int(op["first_death"].sum()) if n else 0
    opening = first_kills + first_deaths
    op_kills = int(op["op_kills"].sum()) if n else 0
    op_deaths = int(op["deaths"].sum()) if n else 0
    fe = op[op["first_engagement"] != ""] if n else op
    out = {
        "op_rounds": n,
        "op_kills": op_kills,
        "op_deaths": op_deaths,
        "op_kd": rate(op_kills, op_deaths) if op_deaths else (float(op_kills) if op_kills else None),
        "op_kpr": rate(op_kills, n),
        "multikill_rounds": int((op["op_kills"] >= 2).sum()) if n else 0,
        "zero_kill_rounds": int((op["kills"] == 0).sum()) if n else 0,
        "opening_involvement": rate(opening, n),
        "opening_win_rate": rate(first_kills, opening),
        "opening_win_ci": wilson(first_kills, opening),
        "first_kills": first_kills,
        "first_deaths": first_deaths,
        "first_contact_win_rate": rate(int((fe["first_engagement"] == "kill").sum()), len(fe)) if len(fe) else None,
        "first_contact_median_t": float(fe["first_engagement_t"].median()) if len(fe) and fe["first_engagement_t"].notna().any() else None,
        "op_round_win_rate": rate(int(op["round_won"].sum()), n),
    }
    # Same player's win rate in non-Op full-buy rounds, as a baseline.
    base = pr[(~pr["has_op_start"]) & (pr["econ"] == "full-buy")]
    out["non_op_fullbuy_win_rate"] = rate(int(base["round_won"].sum()), len(base))
    if kills is not None and not kills.empty:
        ok = kills[kills["weapon"] == config.OPERATOR]
        out["median_kill_distance_m"] = float(ok["distance"].median() / 100) if ok["distance"].notna().any() else None
    return out


def op_kill_events(kills: pd.DataFrame, player_id: str | None = None, team_id: str | None = None,
                   map_name: str | None = None, side: str | None = None) -> pd.DataFrame:
    """Kills made with the Operator, filtered like ``filter_rounds``."""
    if kills.empty:
        return kills
    k = kills[kills["weapon"] == config.OPERATOR]
    if player_id:
        k = k[k["killer_id"] == str(player_id)]
    if team_id:
        k = k[k["killer_team_id"] == str(team_id)]
    if map_name and map_name != "all":
        k = k[k["map_name"] == map_name]
    if side and side != "all":
        k = k[k["killer_side"] == side]
    return k


def op_death_events(kills: pd.DataFrame, player_id: str | None = None, team_id: str | None = None,
                    map_name: str | None = None, side: str | None = None) -> pd.DataFrame:
    """Deaths of a player while they started the round holding the Op."""
    if kills.empty:
        return kills
    k = kills[kills["victim_had_op"]]
    if player_id:
        k = k[k["victim_id"] == str(player_id)]
    if team_id:
        k = k[k["victim_team_id"] == str(team_id)]
    if map_name and map_name != "all":
        k = k[k["map_name"] == map_name]
    if side and side != "all":
        k = k[k["victim_side"] == side]
    return k


def op_timing(op_kills: pd.DataFrame) -> dict:
    """When in the round does the Op get its picks? (seconds after freeze time)."""
    t = op_kills["t_round"].dropna() if not op_kills.empty else pd.Series(dtype=float)
    n = len(t)
    if not n:
        return {"n": 0, "median_s": None, "early_share": None, "late_share": None, "hist": []}
    bins = [0, 10, 20, 30, 45, 60, 90, 1000]
    labels = ["0-10", "10-20", "20-30", "30-45", "45-60", "60-90", "90+"]
    hist = pd.cut(t, bins=bins, labels=labels, right=False).value_counts().reindex(labels, fill_value=0)
    return {
        "n": n,
        "median_s": float(t.median()),
        "early_share": float((t < config.EARLY_PICK_SECONDS).mean()),
        "late_share": float((t >= 60).mean()),
        "hist": [{"bucket": b, "kills": int(c)} for b, c in hist.items()],
    }


def op_economy(pr: pd.DataFrame) -> dict:
    """Save discipline, rebuys and how the Op is funded."""
    op = pr[pr["has_op_start"]]
    lost = op[~op["round_won"]]
    died = op[op["deaths"] > 0]
    saved = int(lost["op_saved"].sum()) if len(lost) else 0
    # Rebuy after losing the gun: next round in the same game.
    nxt = pr[["game_id", "player_id", "round_num", "has_op_start", "econ"]].copy()
    nxt["round_num"] = nxt["round_num"] - 1
    j = died.merge(nxt, on=["game_id", "player_id", "round_num"], how="left", suffixes=("", "_next"))
    j = j[j["has_op_start_next"].notna()]
    # Exclude half/overtime boundaries where loadouts reset.
    j = j[~j["round_num"].isin([12, 24])]
    rebuys = int(j["has_op_start_next"].astype(bool).sum())
    low_econ = op[op["econ"].isin(["eco", "semi-eco", "semi-buy"])]
    return {
        "op_rounds": len(op),
        "lost_op_rounds": len(lost),
        "saved": saved,
        "save_rate": rate(saved, len(lost)),
        "save_ci": wilson(saved, len(lost)),
        "op_lost": len(died),
        "op_lost_rate": rate(len(died), len(op)),
        "rebuy_opportunities": len(j),
        "rebuys": rebuys,
        "rebuy_rate": rate(rebuys, len(j)),
        "low_econ_op_rounds": len(low_econ),
        "low_econ_op_share": rate(len(low_econ), len(op)),
        "source": op["op_source"].value_counts().to_dict(),
        "avg_money_after_buy": float(op["money_after_buy"].dropna().mean()) if op["money_after_buy"].notna().any() else None,
    }


def utility_setup(op_kills: pd.DataFrame, casts: pd.DataFrame, window_s: float = config.UTILITY_SETUP_WINDOW_S) -> dict:
    """Does the Op player use their own utility right before an Op pick? (supplement join)."""
    if op_kills.empty or casts is None or casts.empty:
        return {"n": len(op_kills), "with_setup": 0, "setup_rate": None, "top_abilities": []}
    c = casts[["game_id", "round_num", "player_id", "occurred_at", "ability"]]
    j = op_kills[["event_id", "game_id", "round_num", "killer_id", "occurred_at"]].merge(
        c, left_on=["game_id", "round_num", "killer_id"], right_on=["game_id", "round_num", "player_id"],
        suffixes=("", "_cast"),
    )
    dt = (j["occurred_at"] - j["occurred_at_cast"]).dt.total_seconds()
    j = j[(dt >= 0) & (dt <= window_s)]
    with_setup = j["event_id"].nunique()
    top = j.groupby("ability")["event_id"].nunique().sort_values(ascending=False).head(3)
    return {
        "n": len(op_kills),
        "with_setup": int(with_setup),
        "setup_rate": rate(with_setup, len(op_kills)),
        "top_abilities": [{"ability": a, "kills": int(v)} for a, v in top.items()],
    }


def label_zones(df: pd.DataFrame, xcol: str, ycol: str, zones: dict | None = None) -> pd.Series:
    """Zone name per row (NaN where position is missing).

    Uses the row's map zone model (``map_zones``) when available, else the 3×3
    grid. When the rows span several maps, names are prefixed with the map
    ("Haven · A Main") so that zones from different maps never merge.
    """
    if df.empty:
        return pd.Series(dtype=object, index=df.index)
    zones = zones or {}
    maps = df["map_name"] if "map_name" in df else pd.Series("", index=df.index)
    multi = maps.nunique() > 1
    out = []
    for m, x, y in zip(maps, df[xcol], df[ycol]):
        if pd.isna(x) or pd.isna(y):
            out.append(None)
            continue
        model = zones.get(m)
        name = model.label(x, y) if model is not None else zone_label(x, y)
        out.append(f"{str(m).title()} · {name}" if multi else name)
    return pd.Series(out, index=df.index, dtype=object)


def hotspots(df: pd.DataFrame, xcol: str, ycol: str, top: int = 3, zones: dict | None = None) -> list[dict]:
    """Top zones where events happen: named map zones when available, else a 3×3 grid."""
    if df.empty:
        return []
    labels = label_zones(df, xcol, ycol, zones).dropna()
    if labels.empty:
        return []
    vc = labels.value_counts()
    return [{"zone": z, "count": int(c), "share": float(c / len(labels))} for z, c in vc.head(top).items()]


def zone_label(nx: float, ny: float) -> str:
    c = min(int(nx * GRID_N), GRID_N - 1)
    r = min(int((1 - ny) * GRID_N), GRID_N - 1)
    return f"{ZONE_COLS[c]}{r + 1}"


# ── Team / league views ─────────────────────────────────────────────────────
def team_op_share(pr: pd.DataFrame, team_id: str) -> pd.DataFrame:
    """Who holds the Op for a team, and how often (per team-round)."""
    t = pr[pr["team_id"] == str(team_id)]
    if t.empty:
        return pd.DataFrame(columns=["player_id", "player_name", "rounds", "op_rounds", "op_rate", "share_of_team_ops"])
    g = t.groupby(["player_id", "player_name"]).agg(
        rounds=("has_op_start", "size"), op_rounds=("has_op_start", "sum"), op_kills=("op_kills", "sum"),
        agents=("agent", lambda s: ", ".join(s.value_counts().index[:2])),
    ).reset_index()
    g["op_rate"] = g["op_rounds"] / g["rounds"]
    total = g["op_rounds"].sum()
    g["share_of_team_ops"] = g["op_rounds"] / total if total else 0.0
    return g.sort_values("op_rounds", ascending=False).reset_index(drop=True)


def team_op_rounds_rate(pr: pd.DataFrame, team_id: str) -> float | None:
    """Share of the team's rounds in which at least one player started with an Op."""
    t = pr[pr["team_id"] == str(team_id)]
    if t.empty:
        return None
    per_round = t.groupby(["game_id", "round_num"])["has_op_start"].any()
    return float(per_round.mean())


def leaderboard(pr: pd.DataFrame, min_op_rounds: int = 10) -> pd.DataFrame:
    """League-wide Op leaderboard (players with enough Op rounds)."""
    if pr.empty:
        return pd.DataFrame()
    g = pr.groupby(["player_id", "player_name", "team_name"]).agg(
        rounds=("has_op_start", "size"),
        op_rounds=("has_op_start", "sum"),
    ).reset_index()
    op = pr[pr["has_op_start"]].groupby("player_id").agg(
        op_kills=("op_kills", "sum"), op_deaths=("deaths", "sum"),
        fk=("first_kill", "sum"), fd=("first_death", "sum"), won=("round_won", "sum"),
        saved=("op_saved", "sum"),
    )
    g = g.merge(op, left_on="player_id", right_index=True, how="left").fillna(0)
    g = g[g["op_rounds"] >= min_op_rounds].copy()
    g["op_rate"] = g["op_rounds"] / g["rounds"]
    g["op_kpr"] = g["op_kills"] / g["op_rounds"]
    g["op_kd"] = g["op_kills"] / g["op_deaths"].replace(0, np.nan)
    g["opening_win_rate"] = g["fk"] / (g["fk"] + g["fd"]).replace(0, np.nan)
    g["op_round_win_rate"] = g["won"] / g["op_rounds"]
    return g.sort_values("op_rounds", ascending=False).reset_index(drop=True)


#: Metrics compared with the league: key → (label, kind) where kind formats the value.
BASELINE_METRICS = {
    "op_rate": ("Op rate (share of rounds)", "pct"),
    "op_kpr": ("Op kills per Op round", "num"),
    "op_round_win_rate": ("Round win % with the Op", "pct"),
    "opening_involvement": ("In the opening duel", "pct"),
    "opening_win_rate": ("Opening duel win %", "pct"),
    "save_rate": ("Save rate (lost Op rounds)", "pct"),
    "median_kill_t": ("Median Op kill time", "sec"),
    "early_kill_share": (f"Op kills in first {config.EARLY_PICK_SECONDS:.0f}s", "pct"),
}


def peer_table(pr: pd.DataFrame, kills: pd.DataFrame | None = None) -> pd.DataFrame:
    """Per-player Op metrics over ``pr`` (and Op kills for timing): the league table."""
    op = pr[pr["has_op_start"]] if not pr.empty else pr
    if op.empty:
        return pd.DataFrame()
    agg = dict(op_rounds=("has_op_start", "size"), fk=("first_kill", "sum"), fd=("first_death", "sum"),
               lost=("lost", "sum"), saved=("op_saved", "sum"), won=("round_won", "sum"))
    if "op_kills" in op:
        agg["op_kills"] = ("op_kills", "sum")
    g = op.assign(lost=~op["round_won"].astype(bool)).groupby("player_id").agg(**agg)
    m = pd.DataFrame(index=g.index)
    m["op_rounds"] = g["op_rounds"]
    m["op_rate"] = g["op_rounds"] / pr.groupby("player_id").size().reindex(g.index)
    if "op_kills" in g:
        m["op_kpr"] = g["op_kills"] / g["op_rounds"]
    m["op_round_win_rate"] = g["won"] / g["op_rounds"]
    m["opening_involvement"] = (g["fk"] + g["fd"]) / g["op_rounds"]
    m["opening_win_rate"] = g["fk"] / (g["fk"] + g["fd"]).replace(0, np.nan)
    m["save_rate"] = g["saved"] / g["lost"].replace(0, np.nan)
    if kills is not None and not kills.empty:
        kg = kills.groupby("killer_id")["t_round"]
        enough = kg.size() >= config.MIN_SAMPLE  # timing needs its own sample of kills
        m["median_kill_t"] = kg.median().where(enough).reindex(m.index)
        m["early_kill_share"] = kg.apply(lambda s: (s < config.EARLY_PICK_SECONDS).mean()).where(enough).reindex(m.index)
    return m


def league_baselines(pr: pd.DataFrame, player_id: str, kills: pd.DataFrame | None = None,
                     min_op_rounds: int = 20, min_peers: int = 10) -> dict[str, dict]:
    """Each metric for this player next to the league: median, middle 50%, percentile.

    ``pr``/``kills`` should already be filtered (map, side, dates) so like is
    compared with like. Peers are the *other* players with ``min_op_rounds``.
    A metric is left out when the player (< MIN_SAMPLE Op rounds) or the peer
    group (< ``min_peers``) is too small. ``pct`` = share (0-100) of peers below.
    """
    m = peer_table(pr, kills)
    pid = str(player_id)
    if m.empty or pid not in m.index or m.loc[pid, "op_rounds"] < config.MIN_SAMPLE:
        return {}
    peers = m[(m["op_rounds"] >= min_op_rounds) & (m.index != pid)]
    out = {}
    for name in BASELINE_METRICS:
        if name not in m:
            continue
        mine, others = m.loc[pid, name], peers[name].dropna()
        if pd.notna(mine) and len(others) >= min_peers:
            out[name] = {"value": float(mine), "median": float(others.median()),
                         "p25": float(others.quantile(0.25)), "p75": float(others.quantile(0.75)),
                         "pct": int(round(float((others < mine).mean()) * 100)), "peers": int(len(others))}
    return out


def league_percentiles(pr: pd.DataFrame, player_id: str, min_op_rounds: int = 20,
                       min_peers: int = 10, kills: pd.DataFrame | None = None) -> dict[str, int]:
    """Share (0-100) of other Op players whose value is below this player's."""
    return {k: v["pct"] for k, v in league_baselines(pr, player_id, kills, min_op_rounds, min_peers).items()}


def player_index(pr: pd.DataFrame) -> pd.DataFrame:
    """Players with their main team and Op volume, for selectors."""
    if pr.empty:
        return pd.DataFrame(columns=["player_id", "player_name", "team_id", "team_name", "rounds", "op_rounds"])
    g = pr.groupby(["player_id"]).agg(
        player_name=("player_name", "last"), team_id=("team_id", lambda s: s.value_counts().index[0]),
        rounds=("has_op_start", "size"), op_rounds=("has_op_start", "sum"),
    ).reset_index()
    tn = pr.drop_duplicates("team_id").set_index("team_id")["team_name"]
    g["team_name"] = g["team_id"].map(tn)
    return g.sort_values(["op_rounds", "rounds"], ascending=False).reset_index(drop=True)


def player_profile(ds: Dataset, player_id: str, map_name: str | None = None, side: str | None = None) -> dict:
    """Everything the brief and dashboard need for one player (+ optional filters)."""
    pr = filter_rounds(ds.player_rounds, player_id=player_id, map_name=map_name, side=side)
    league_pr = filter_rounds(ds.player_rounds, map_name=map_name, side=side)
    kills_f = ds.kills
    ok = op_kill_events(kills_f, player_id=player_id, map_name=map_name, side=side)
    od = op_death_events(kills_f, player_id=player_id, map_name=map_name, side=side)
    name = pr["player_name"].iloc[-1] if len(pr) else str(player_id)
    team = pr["team_name"].mode().iloc[0] if len(pr) else ""
    team_id = pr["team_id"].mode().iloc[0] if len(pr) else ""
    return {
        "player_id": str(player_id),
        "player_name": name,
        "team_name": team,
        "team_id": team_id,
        "filters": {"map": map_name or "all", "side": side or "all"},
        "series": int(pr["series_id"].nunique()) if len(pr) else 0,
        "maps_played": int(pr["game_id"].nunique()) if len(pr) else 0,
        "agents": pr["agent"].value_counts().head(3).to_dict() if len(pr) else {},
        "usage": op_usage(pr),
        "duels": op_duels(pr, ok),
        "timing": op_timing(ok),
        "economy": op_economy(pr),
        "setup": utility_setup(ok, ds.casts),
        "kill_hotspots": hotspots(ok, "killer_nx", "killer_ny", zones=ds.zones),
        "death_hotspots": hotspots(od, "victim_nx", "victim_ny", zones=ds.zones),
        "named_zones": bool(map_name and map_name != "all" and map_name in ds.zones) or (
            not (map_name and map_name != "all") and bool(ds.zones)),
        "zones": ds.zones,
        "rounds_df": pr,
        "games_df": ds.games,
        "baselines": (base := league_baselines(
            league_pr, player_id, op_kill_events(kills_f, map_name=map_name, side=side))),
        "percentiles": {k: v["pct"] for k, v in base.items()},
        "league_rounds_df": league_pr,
        "vods": ds.vods,
        "op_kills_df": ok,
        "op_deaths_df": od,
    }
