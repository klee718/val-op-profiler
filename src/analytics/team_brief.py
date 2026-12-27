"""Opponent team brief: who Ops, when and from where, per side."""

from __future__ import annotations

from typing import Any

from src.analytics import op_metrics as om
from src.analytics import setups as su
from src.analytics import utility as ut
from src.analytics.brief_gen import _conf, _pct, _title


def _side_section(ds: om.Dataset, team_id: str, map_name: str, side: str) -> list[str]:
    pr = om.filter_rounds(ds.player_rounds, team_id=team_id, map_name=map_name, side=side)
    lines = ["", f"## On {'attack' if side == 'attacker' else 'defense'}"]
    if pr.empty:
        return lines + ["No rounds in this filter."]

    # One row per team-round: did anyone start with an Op, and what was the buy?
    rounds = pr.groupby(["game_id", "round_num"]).agg(op=("has_op_start", "any"), econ=("econ", "first")).reset_index()
    n, n_op = len(rounds), int(rounds["op"].sum())
    lines.append(f"- Op on the team in **{_pct(om.rate(n_op, n))}** of rounds ({n_op}/{n}, {_conf(n)} confidence).")
    if not n_op:
        return lines

    buys = []
    for econ in ("pistol", "eco", "semi-eco", "semi-buy", "full-buy"):
        r = rounds[rounds["econ"] == econ]
        if r["op"].any():
            buys.append(f"{econ} {_pct(r['op'].mean())} ({int(r['op'].sum())}/{len(r)})")
    lines.append(f"- By team buy: {', '.join(buys) or 'unknown'}.")

    share = om.team_op_share(pr, team_id)
    who = share[share["op_rounds"] > 0].head(3)
    lines.append("- Who holds it: " + ", ".join(
        f"**{r.player_name}** {_pct(r.share_of_team_ops)} of their Op rounds ({int(r.op_rounds)})" for r in who.itertuples()) + ".")

    # Zones only mean something on a single map.
    if map_name and map_name != "all":
        kills = om.op_kill_events(ds.kills, team_id=team_id, map_name=map_name, side=side)
        zones = om.hotspots(kills, "killer_nx", "killer_ny", zones=ds.zones)
        if zones:
            lines.append("- Op kills come from: " + ", ".join(
                f"{z['zone']} ({z['count']}/{len(kills)})" for z in zones) + ".")

        spots = su.setup_spots(pr, "10s", ds.zones)
        if not spots.empty:
            n_loc = int(spots["rounds"].sum())
            lines.append(f"- Op setup 10 s in ({n_loc} located Op rounds): " + ", ".join(
                f"{r.zone} {_pct(r.share)}" for r in spots.head(3).itertuples()) + ".")

    refs = om.round_refs(pr[pr["has_op_start"]], ds.games, team_id, ds.vods)
    if refs:
        lines.append(f"- Review: {'; '.join(refs[:3])}")
    return lines


def _utility_section(ds: om.Dataset, team_id: str, map_name: str, side: str, casts) -> list[str]:
    util = ut.brief_lines(ds, team_id, map_name, side, casts=casts)
    head = f"### Utility on {'attack' if side == 'attacker' else 'defense'}"
    return ["", head, *(util or ["- No repeated utility setups at this sample size."])]


def generate_team_brief(ds: om.Dataset, team_id: str, map_name: str | None = None, casts=None) -> dict[str, Any]:
    """Build the opponent brief. Returns ``team``, ``rounds`` and printable ``markdown``."""
    map_name = map_name or "all"
    pr = om.filter_rounds(ds.player_rounds, team_id=team_id, map_name=map_name)
    name = pr["team_name"].mode().iloc[0] if len(pr) else str(team_id)
    n_rounds = len(pr[["game_id", "round_num"]].drop_duplicates())
    lines = [
        f"# Opponent Brief (Op & utility): {name}",
        f"**Scope:** {'All maps' if map_name == 'all' else _title(map_name)}  ·  "
        f"**Sample:** {pr['series_id'].nunique()} series, {pr['game_id'].nunique()} maps, {n_rounds} rounds",
    ]
    if casts is None and map_name != "all":
        casts = ut.prepare_casts(ds)
    for side in ("defender", "attacker"):
        lines += _side_section(ds, team_id, map_name, side)
        if map_name != "all" and not om.filter_rounds(pr, side=side).empty:
            lines += _utility_section(ds, team_id, map_name, side, casts)
    if map_name == "all":
        lines += ["", "_Pick a map to see where their Op kills come from and their repeated utility setups._"]
    else:
        lines += ["", "_Utility: \"toward\" is estimated from the caster's aim (GRID records no landing spots). "
                  "A setup = same player, same ability, cast within 2.5 m of the same spot in 3+ rounds._"]
    return {"team": name, "rounds": n_rounds, "markdown": "\n".join(lines)}
