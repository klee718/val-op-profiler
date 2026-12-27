"""Utility placement: who throws what, from where, toward where, and when.

Built on the ability-cast table (GRID ``player-used-ability`` joined to the
Cloud9 spatial supplement: precise caster position and aim at the cast).

* **Cast zone**: the named map zone the caster stood in.
* **Aimed toward** (estimate): GRID records no landing spots. For abilities
  thrown along the aim, the 2D aim ray is marched over the map's walkable
  cells until it reaches a wall or ``AIM_RANGE_CM``. Abilities placed from a
  map view (Brimstone smokes, Astra stars, ...) and movement abilities get no
  estimate.
* **Lineup**: the same player casting the same ability from within
  ``LINEUP_RADIUS_CM`` of the same spot in at least ``MIN_LINEUP_ROUNDS``
  rounds on a map and side: a repeatable setup worth preparing for.
* **League baseline**: for the same map, side, agent and ability, the median
  over other players of the share of rounds they use it and when they first
  do.
"""

from __future__ import annotations

import math
import string

import numpy as np
import pandas as pd

from src import config
from src.analytics import op_metrics as om

#: Casts from the buy phase back to this many seconds before barriers drop count as setup.
BUY_PHASE_S = 45.0
#: Phases by time after barriers drop (upper bounds).
PHASES = (("buy phase", 0.0), ("opening", 15.0), ("mid-round", 45.0), ("late", float("inf")))
LINEUP_RADIUS_CM = 250.0
MIN_LINEUP_ROUNDS = 3
AIM_RANGE_CM = 2500.0
#: First-cast timing this far from the league median is called out in the brief.
TIMING_GAP_S = 6.0
#: Placed from a map view: no aim estimate (the caster's view says nothing about where it lands).
NO_AIM = {"sky-smoke", "orbital-strike", "stars", "nebula-dissipate", "gravity-well", "nova-pulse",
          "from-the-shadows", "guided-salvo", "armageddon"}
#: Movement, self-buffs and weapon ultimates: not placements, so neither lineups nor aim estimates.
MOVEMENT = {"high-gear", "tailwind", "updraft", "blast-pack", "shrouded-step", "dimensional-drift", "gatecrash",
            "light-speed", "refract", "headhunter", "tour-de-force", "devour", "pick-me-up", "not-dead-yet",
            "resurrection", "healing-orb", "double-tap", "kill-contract", "neural-theft", "blade-storm"}

def phase(t: float) -> str:
    for name, upper in PHASES:
        if t < upper:
            return name
    return PHASES[-1][0]


def nice(ability: str) -> str:
    return string.capwords(ability.replace("-", " ")) if isinstance(ability, str) else str(ability)


def prepare_casts(ds: om.Dataset) -> pd.DataFrame:
    """Casts with team, player name and round result attached, in the usable time window."""
    c = ds.casts
    if c.empty or ds.player_rounds.empty:
        return pd.DataFrame()
    c = c[(c["t_round"] >= -BUY_PHASE_S) & c["nx"].notna() & c["ny"].notna()]
    c = c[c["quality"] != "missing_both"]
    keys = ["game_id", "round_num", "player_id"]
    pr = ds.player_rounds[keys + ["team_id", "team_name", "player_name", "round_won"]]
    c = c.merge(pr, on=keys, how="inner")
    if not ds.games.empty and {"bounds_min_x", "bounds_max_x"} <= set(ds.games.columns):
        b = ds.games[["game_id", "bounds_min_x", "bounds_max_x", "bounds_min_y", "bounds_max_y"]].drop_duplicates("game_id")
        c = c.merge(b, on="game_id", how="left")
    c["phase"] = c["t_round"].map(phase)
    return c.reset_index(drop=True)


def aim_target(row, zone) -> tuple[float, float] | None:
    """End point (nx, ny) of the 2D aim ray over walkable cells (estimate)."""
    if zone is None or row["ability"] in NO_AIM or row["ability"] in MOVEMENT:
        return None
    vx, vy = row.get("view_x"), row.get("view_y")
    w = (row.get("bounds_max_x") or 0) - (row.get("bounds_min_x") or 0)
    h = (row.get("bounds_max_y") or 0) - (row.get("bounds_min_y") or 0)
    if vx is None or vy is None or pd.isna(vx) or pd.isna(vy) or not w or not h or pd.isna(w) or pd.isna(h):
        return None
    norm = math.hypot(vx, vy)
    if norm < 0.2:  # aiming nearly straight up or down: no useful direction
        return None
    dx, dy = vx / norm, vy / norm
    step = 50.0
    x, y = float(row["nx"]), float(row["ny"])
    last = (x, y)
    from src.analytics.map_zones import to_cell

    for i in range(1, int(AIM_RANGE_CM / step) + 1):
        px, py = row["nx"] + dx * step * i / w, row["ny"] + dy * step * i / h
        if not (0 <= px <= 1 and 0 <= py <= 1):
            break
        r, cc = to_cell(px, py, zone.res)
        if not zone.walk[r, cc]:
            break
        last = (px, py)
    return last if last != (x, y) else None


def label_casts(c: pd.DataFrame, zones: dict) -> pd.DataFrame:
    """Add ``zone`` (where cast from) and ``toward`` / ``tx``, ``ty`` (aim estimate)."""
    if c.empty:
        return c.assign(zone=pd.Series(dtype=object), toward=pd.Series(dtype=object), tx=np.nan, ty=np.nan)
    c = c.copy()
    c["zone"] = om.label_zones(c, "nx", "ny", zones)
    # In the buy phase everyone is behind their barrier (players walk up to ~50 m from spawn to it),
    # so a buy-phase cast outside the spawn zone is placed from the barrier at that zone's edge.
    buy = (c["t_round"] < 0) & c["zone"].notna() & ~c["zone"].fillna("").str.endswith("Spawn")
    c.loc[buy, "zone"] = c.loc[buy, "zone"] + " (behind barrier)"
    tx, ty, toward = [], [], []
    for row in c.to_dict("records"):
        z = zones.get(row["map_name"])
        t = aim_target(row, z)
        tx.append(t[0] if t else np.nan)
        ty.append(t[1] if t else np.nan)
        toward.append(z.label(*t) if t else None)
    c["tx"], c["ty"], c["toward"] = tx, ty, toward
    return c


def _rounds_played(pr: pd.DataFrame) -> pd.Series:
    """Rounds per (player, agent) on the filter."""
    return pr.groupby(["player_id", "agent"]).size()


def usage_table(casts: pd.DataFrame, pr: pd.DataFrame, league_casts: pd.DataFrame | None = None,
                league_pr: pd.DataFrame | None = None, min_rounds: int = 15, min_peers: int = 5) -> pd.DataFrame:
    """Per player × ability: how often, how early, from where; with the league median for that agent.

    ``casts`` must already be labelled (``label_casts``) and filtered to one
    team/map/side; ``pr`` to the same team/map/side. League frames are the
    same map/side for everyone (unlabelled is fine).
    """
    cols = ["player", "agent", "ability", "rounds", "use_rate", "casts_per_round", "first_cast_s",
            "buy_phase_share", "top_zone", "top_zone_share", "toward", "league_use_rate", "league_first_cast_s",
            "league_peers"]
    if casts.empty or pr.empty:
        return pd.DataFrame(columns=cols)
    played = _rounds_played(pr)
    first = casts.sort_values("t_round").drop_duplicates(["game_id", "round_num", "player_id", "ability"])
    league = None
    if league_casts is not None and league_pr is not None and not league_casts.empty:
        lp = _rounds_played(league_pr)
        lf = league_casts.sort_values("t_round").drop_duplicates(["game_id", "round_num", "player_id", "ability"])
        league = lf.groupby(["agent", "ability", "player_id"]).agg(r=("round_num", "size"), t=("t_round", "median"))
        league["played"] = [lp.get((pid, ag), 0) for ag, _, pid in league.index]
        league = league[league["played"] >= min_rounds]
        league["use"] = league["r"] / league["played"]
    rows = []
    for (pid, agent, ability), g in first.groupby(["player_id", "agent", "ability"]):
        n = int(played.get((pid, agent), 0))
        if not n:
            continue
        allc = casts[(casts["player_id"] == pid) & (casts["ability"] == ability)]
        zc = allc["zone"].value_counts()
        tw = allc["toward"].dropna().value_counts()
        row = {"player": g["player_name"].iloc[0], "agent": agent, "ability": ability, "rounds": n,
               "use_rate": g["round_num"].size / n, "casts_per_round": len(allc) / n,
               "first_cast_s": float(g["t_round"].median()), "buy_phase_share": float((allc["t_round"] < 0).mean()),
               "top_zone": zc.index[0] if len(zc) else None, "top_zone_share": float(zc.iloc[0] / zc.sum()) if len(zc) else None,
               "toward": tw.index[0] if len(tw) else None,
               "league_use_rate": None, "league_first_cast_s": None, "league_peers": 0}
        if league is not None and (agent, ability) in league.index.droplevel(2):
            peers = league.loc[(agent, ability)]
            peers = peers[peers.index != pid]
            if len(peers) >= min_peers:
                row.update(league_use_rate=float(peers["use"].median()), league_first_cast_s=float(peers["t"].median()),
                           league_peers=int(len(peers)))
        rows.append(row)
    out = pd.DataFrame(rows, columns=cols)
    return out.sort_values(["rounds", "use_rate"], ascending=False).reset_index(drop=True)


def lineups(casts: pd.DataFrame, pr: pd.DataFrame, min_rounds: int = MIN_LINEUP_ROUNDS,
            radius: float = LINEUP_RADIUS_CM) -> pd.DataFrame:
    """Repeated cast spots per player × ability (greedy clustering in game units).

    ``casts`` labelled and filtered to one team/map/side; ``pr`` the same filter.
    Returns one row per lineup with its evidence rows in ``rows`` (game_id,
    round_num, occurred_at), most repeated first.
    """
    cols = ["player", "agent", "ability", "zone", "toward", "rounds", "of_rounds", "share", "median_t", "phase",
            "round_win_rate", "nx", "ny", "tx", "ty", "rows"]
    if casts.empty or pr.empty:
        return pd.DataFrame(columns=cols)
    played = _rounds_played(pr)
    c = casts[~casts["ability"].isin(MOVEMENT)]
    out = []
    for (pid, agent, ability), g in c.groupby(["player_id", "agent", "ability"]):
        g = g.sort_values("t_round")
        pts = g[["x", "y"]].to_numpy()
        unassigned = np.ones(len(g), bool)
        while unassigned.any():
            # Seed at the point with the most unassigned neighbours.
            idx = np.nonzero(unassigned)[0]
            d = np.hypot(pts[idx, None, 0] - pts[None, idx, 0], pts[idx, None, 1] - pts[None, idx, 1])
            seed = idx[int(np.argmax((d <= radius).sum(1)))]
            members = idx[np.hypot(pts[idx, 0] - pts[seed, 0], pts[idx, 1] - pts[seed, 1]) <= radius]
            unassigned[members] = False
            m = g.iloc[members]
            rounds = m.drop_duplicates(["game_id", "round_num"])
            if len(rounds) < min_rounds:
                continue
            n = int(played.get((pid, agent), 0)) or len(rounds)
            tw = m["toward"].dropna().value_counts()
            out.append({
                "player": m["player_name"].iloc[0], "agent": agent, "ability": ability,
                "zone": m["zone"].mode().iloc[0] if m["zone"].notna().any() else None,
                "toward": tw.index[0] if len(tw) and tw.iloc[0] / len(m) >= 0.5 else None,
                "rounds": len(rounds), "of_rounds": n, "share": len(rounds) / n,
                "median_t": float(m["t_round"].median()), "phase": phase(float(m["t_round"].median())),
                "round_win_rate": float(rounds["round_won"].mean()),
                "nx": float(m["nx"].median()), "ny": float(m["ny"].median()),
                "tx": float(m["tx"].median()) if m["tx"].notna().any() else np.nan,
                "ty": float(m["ty"].median()) if m["ty"].notna().any() else np.nan,
                "rows": rounds[["game_id", "round_num", "occurred_at"]].reset_index(drop=True),
            })
    res = pd.DataFrame(out, columns=cols)
    return res.sort_values(["rounds", "share"], ascending=False).reset_index(drop=True)


def when(t: float) -> str:
    return f"{-t:.0f}s before barriers drop" if t < 0 else f"{t:.0f}s in"


def lineup_text(r) -> str:
    base = (r.zone or "").removesuffix(" (behind barrier)")
    toward = f" toward {r.toward}" if r.toward and r.toward != base else ""
    return (f"{r.player} ({r.agent.title()}) {nice(r.ability)} from {r.zone}{toward}, {when(r.median_t)}: "
            f"{r.rounds} of {r.of_rounds} rounds ({r.share * 100:.0f}%)")


def team_utility(ds: om.Dataset, team_id: str, map_name: str, side: str, casts: pd.DataFrame | None = None) -> dict:
    """Everything the team brief and dashboard need for one team, map and side."""
    c = prepare_casts(ds) if casts is None else casts
    pr = om.filter_rounds(ds.player_rounds, team_id=team_id, map_name=map_name, side=side)
    empty = {"casts": pd.DataFrame(), "usage": usage_table(pd.DataFrame(), pr), "lineups": lineups(pd.DataFrame(), pr),
             "rounds": int(pr[["game_id", "round_num"]].drop_duplicates().shape[0]) if len(pr) else 0}
    if c.empty or pr.empty:
        return empty
    sel = (c["map_name"] == map_name) & (c["side"] == side)
    league_c, league_pr = c[sel], om.filter_rounds(ds.player_rounds, map_name=map_name, side=side)
    mine = label_casts(c[sel & (c["team_id"] == str(team_id))], ds.zones)
    return {"casts": mine, "usage": usage_table(mine, pr, league_c, league_pr), "lineups": lineups(mine, pr),
            "rounds": empty["rounds"]}


def brief_lines(ds: om.Dataset, team_id: str, map_name: str, side: str, top: int = 5,
                casts: pd.DataFrame | None = None) -> list[str]:
    """Markdown bullets for the team brief: repeat lineups plus standout usage vs league."""
    u = team_utility(ds, team_id, map_name, side, casts)
    lines = []
    for r in u["lineups"].head(top).itertuples():
        refs = om.round_refs(r.rows, ds.games, team_id, ds.vods)
        lines.append(f"- {lineup_text(r)}." + (f" Review: {refs[0]}" if refs else ""))
    us = u["usage"]
    if not us.empty:
        cmp = us.dropna(subset=["league_use_rate"])
        cmp = cmp[(cmp["rounds"] >= config.MIN_SAMPLE)]
        cmp = cmp.assign(gap=(cmp["use_rate"] - cmp["league_use_rate"]).abs()).sort_values("gap", ascending=False)
        shown = cmp[cmp["gap"] >= 0.2].head(2)
        for r in shown.itertuples():
            more = "more" if r.use_rate > r.league_use_rate else "less"
            lines.append(f"- {r.player} uses {nice(r.ability)} in {r.use_rate * 100:.0f}% of rounds, {more} than other "
                         f"{r.agent.title()} players here ({r.league_use_rate * 100:.0f}% median of {r.league_peers}); "
                         f"first one {when(r.first_cast_s)} (league {when(r.league_first_cast_s)}).")
        # Timing standouts: same ability, clearly earlier or later than other players on that agent.
        tm = cmp.drop(shown.index).dropna(subset=["league_first_cast_s"])
        tm = tm[tm["use_rate"] >= 0.5].assign(dt=lambda d: d["first_cast_s"] - d["league_first_cast_s"])
        tm = tm[tm["dt"].abs() >= TIMING_GAP_S].sort_values("dt", key=abs, ascending=False)
        for r in tm.head(2).itertuples():
            lines.append(f"- {r.player}'s first {nice(r.ability)} comes {abs(r.dt):.0f}s {'later' if r.dt > 0 else 'earlier'} "
                         f"than other {r.agent.title()} players here: {when(r.first_cast_s)} vs {when(r.league_first_cast_s)} "
                         f"(median of {r.league_peers}; used in {r.use_rate * 100:.0f}% of rounds).")
    return lines
