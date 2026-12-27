"""Pre-Match Scouting Brief: a concise, one-page Op tendency report.

``generate_brief`` returns a structured dict (for UIs/APIs) whose ``markdown``
key holds the printable one-pager. Recommendations are rule-based on the
metrics in ``op_metrics`` and always carry their sample size, so a coach can
tell a real tendency from a two-round anecdote.
"""

from __future__ import annotations

from typing import Any

from src import config
from src.analytics import op_metrics as om
from src.analytics import setups as su


def _pct(x: float | None, digits: int = 0) -> str:
    return "–" if x is None else f"{x * 100:.{digits}f}%"


def _num(x: float | None, digits: int = 2) -> str:
    return "–" if x is None else f"{x:.{digits}f}"


def fmt_metric(value: float | None, kind: str) -> str:
    """Format a baseline metric by its kind (pct / num / sec)."""
    if value is None:
        return "–"
    return _pct(value) if kind == "pct" else f"{value:.0f}s" if kind == "sec" else _num(value)


def vs_league(base: dict[str, dict], metric: str) -> str:
    """' League median 41%; higher than 91% of 40 Op players.' (or '' if no baseline)."""
    b = base.get(metric)
    if not b:
        return ""
    kind = om.BASELINE_METRICS[metric][1]
    word = "later" if kind == "sec" else "higher"
    return f" League median {fmt_metric(b['median'], kind)}; {word} than {b['pct']}% of {b['peers']} Op players."


def _conf(n: int) -> str:
    if n >= 3 * config.MIN_SAMPLE:
        return "high"
    if n >= config.MIN_SAMPLE:
        return "medium"
    return "low"


def _title(s: str) -> str:
    return s.replace("-", " ").title() if s else s


def build_insights(p: dict[str, Any]) -> tuple[list[dict], list[str]]:
    """Return (tendencies, counter-play recommendations)."""
    u, d, t, e, s = p["usage"], p["duels"], p["timing"], p["economy"], p["setup"]
    tend: list[dict] = []
    recs: list[str] = []
    n_op = u["op_rounds"]
    pctl = p.get("percentiles", {})
    base = p.get("baselines", {})
    rounds = p["rounds_df"]
    op = rounds[rounds["has_op_start"]]
    kills = p["op_kills_df"]

    def refs(rows):
        return om.round_refs(rows, p["games_df"], p["team_id"], p.get("vods"))

    def vs(metric):
        return vs_league(base, metric)

    # 1. Role / volume
    if u["rounds"]:
        role = "primary Op" if (u["op_rate"] or 0) >= 0.35 else "situational Op" if (u["op_rate"] or 0) >= 0.1 else "rarely Ops"
        tend.append({"text": f"{role.capitalize()}: holds the Op in {_pct(u['op_rate'])} of rounds ({n_op}/{u['rounds']}).{vs('op_rate')}",
                     "n": u["rounds"], "confidence": _conf(u["rounds"]), "evidence": refs(op)})
    if n_op == 0:
        return tend, ["No Operator sample in this filter. Scout this player's rifle tendencies instead."]

    # 1b. Output against the league
    if "op_kpr" in base:
        b = base["op_kpr"]
        tier = ("top-quartile" if b["value"] >= b["p75"] else "bottom-quartile" if b["value"] <= b["p25"]
                else "league-typical")
        wr = vs("op_round_win_rate")
        tend.append({"text": f"{tier.capitalize()} Op output: {_num(b['value'])} Op kills per Op round.{vs('op_kpr')}"
                             + (f" Round win % with the Op: {_pct(base['op_round_win_rate']['value'])}.{wr}" if wr else ""),
                     "n": n_op, "confidence": _conf(n_op)})
        if tier == "top-quartile" and n_op >= config.MIN_SAMPLE:
            recs.append("Top-quartile Op fragger: make them pay for the Op. Trade every Op kill, and force them to reposition instead of re-peeking.")

    # 2. Side split
    bs = u["by_side"].set_index("side") if len(u["by_side"]) else None
    if bs is not None and {"attacker", "defender"} <= set(bs.index):
        a, df_ = bs.loc["attacker", "op_rate"], bs.loc["defender", "op_rate"]
        if abs(a - df_) >= 0.1:
            heavier = "defense" if df_ > a else "attack"
            tend.append({"text": f"Op usage skews to {heavier} (DEF {_pct(df_)} vs ATK {_pct(a)}).",
                         "n": int(bs["rounds"].sum()), "confidence": _conf(int(bs["rounds"].sum()))})

    # 3. Economy
    be = u["by_econ"].set_index("econ") if len(u["by_econ"]) else None
    low = e["low_econ_op_rounds"]
    if low and (e["low_econ_op_share"] or 0) >= 0.2:
        tend.append({"text": f"Buys/keeps the Op on weak team economies: {low} of {n_op} Op rounds came on eco, semi-eco or semi-buy.",
                     "n": n_op, "confidence": _conf(n_op),
                     "evidence": refs(op[op["econ"].isin(["eco", "semi-eco", "semi-buy"])])})
        recs.append("Don't assume a light buy means no Op: on their low-econ rounds, clear long angles with utility first.")
    if be is not None and "full-buy" in be.index:
        tend.append({"text": f"Op rate on team full-buys: {_pct(be.loc['full-buy', 'op_rate'])} "
                             f"({int(be.loc['full-buy', 'op_rounds'])}/{int(be.loc['full-buy', 'rounds'])}).",
                     "n": int(be.loc["full-buy", "rounds"]), "confidence": _conf(int(be.loc["full-buy", "rounds"]))})

    # 4. Aggression / opening duels
    inv, owr = d["opening_involvement"], d["opening_win_rate"]
    if inv is not None:
        # Judge style against the league when there are enough peers, else by fixed cutoffs.
        rank = pctl.get("opening_involvement")
        aggressive = rank >= 75 if rank is not None else inv >= 0.3
        passive = rank <= 25 if rank is not None else inv < 0.15
        style = "aggressive opener" if aggressive else "passive anchor" if passive else "selective opener"
        tend.append({"text": f"{style.capitalize()}: in the opening duel in {_pct(inv)} of Op rounds, winning {_pct(owr)} "
                             f"({d['first_kills']}W-{d['first_deaths']}L).{vs('opening_involvement')}",
                     "n": d["first_kills"] + d["first_deaths"], "confidence": _conf(d["first_kills"] + d["first_deaths"]),
                     "evidence": refs(op[op["first_kill"] | op["first_death"]])})
        if aggressive and (owr or 0) >= 0.55:
            recs.append("Wins early Op duels: don't dry-peek the first contact. Flash or smoke the Op angle, or isolate it with a trade setup.")
        elif aggressive and owr is not None and owr < 0.45:
            recs.append("Takes opening Op duels and loses them often: bait the first peek with a double-swing and punish.")
        elif passive:
            recs.append("Passive Op: expect them to hold a fixed angle late. Default wide, deny info, and hit when time is low.")

    # 5. Timing
    if t["n"]:
        when = "early picks" if (t["early_share"] or 0) >= 0.4 else "late-round picks" if (t["late_share"] or 0) >= 0.4 else "mid-round picks"
        tend.append({"text": f"Op kills skew to {when}: median {t['median_s']:.0f}s after barriers drop; "
                             f"{_pct(t['early_share'])} within {config.EARLY_PICK_SECONDS:.0f}s.{vs('median_kill_t')}",
                     "n": t["n"], "confidence": _conf(t["n"]),
                     "evidence": refs(kills[kills["t_round"] < config.EARLY_PICK_SECONDS])})
        if (t["early_share"] or 0) >= 0.4:
            recs.append(f"{_pct(t['early_share'])} of Op kills come in the first {config.EARLY_PICK_SECONDS:.0f}s: delay contact and use slow defaults instead of rushing crossings.")

    # 6. Saves & rebuys
    if e["lost_op_rounds"]:
        tend.append({"text": f"Saves the Op in {_pct(e['save_rate'])} of lost Op rounds ({e['saved']}/{e['lost_op_rounds']}); "
                             f"loses the gun (dies) in {_pct(e['op_lost_rate'])} of Op rounds.{vs('save_rate')}",
                     "n": e["lost_op_rounds"], "confidence": _conf(e["lost_op_rounds"]),
                     "evidence": refs(op[op["op_saved"]])})
        if (e["save_rate"] or 0) >= 0.3:
            recs.append("Disciplined saver: in lost rounds, hunt the Op after the round is decided to strip it for next round.")
    if e["rebuy_opportunities"]:
        tend.append({"text": f"Rebuys the Op straight after losing it {_pct(e['rebuy_rate'])} of the time "
                             f"({e['rebuys']}/{e['rebuy_opportunities']}).",
                     "n": e["rebuy_opportunities"], "confidence": _conf(e["rebuy_opportunities"])})
        if (e["rebuy_rate"] or 0) >= 0.6:
            recs.append(f"Usually rebuys straight after losing the Op ({e['rebuys']}/{e['rebuy_opportunities']}): "
                        "plan for it again next round.")

    # 7. Utility setup (supplement join)
    if s["setup_rate"] is not None and s["with_setup"]:
        abil = ", ".join(_title(a["ability"]) for a in s["top_abilities"]) or "own utility"
        tend.append({"text": f"Uses own utility within {config.UTILITY_SETUP_WINDOW_S:.0f}s before {_pct(s['setup_rate'])} of Op kills ({abil}).",
                     "n": s["n"], "confidence": _conf(s["n"])})
        if (s["setup_rate"] or 0) >= 0.25:
            recs.append(f"Listen for {abil}: it often comes right before an Op peek.")

    # 8. Hotspots: named zones (per map) when a zone model exists; the grid only within one map.
    if p["kill_hotspots"] and (p["named_zones"] or p["filters"]["map"] != "all"):
        z = p["kill_hotspots"][0]
        located = kills.dropna(subset=["killer_nx", "killer_ny"])
        labels = om.label_zones(located, "killer_nx", "killer_ny", p["zones"])
        where = "map zone" if p["named_zones"] else "minimap grid zone"
        tend.append({"text": f"Top Op-kill {where}: {z['zone']} ({_pct(z['share'])} of Op kills).",
                     "n": t["n"], "confidence": _conf(t["n"]), "evidence": refs(located[labels == z["zone"]])})
        recs.append(f"Clear {z['zone']} with utility before contesting it. This Op gets most of its picks there.")
        if p["death_hotspots"]:
            dz = p["death_hotspots"][0]
            tend.append({"text": f"Dies holding the Op most often in {dz['zone']} ({_pct(dz['share'])} of Op deaths).",
                         "n": len(p["op_deaths_df"]), "confidence": _conf(len(p["op_deaths_df"]))})

    # 9. Setup spots: where the Op stands 10 s after barriers drop, per side.
    for side_key, s in (p.get("setups") or {}).items():
        if s["n"] < 3:
            continue
        side_word = "defense" if side_key == "defender" else "attack"
        rows = rounds[(rounds["side"] == side_key) & rounds["has_op_start"]].dropna(subset=["pos10_nx", "pos10_ny"])
        in_zone = rows[om.label_zones(rows, "pos10_nx", "pos10_ny", p["zones"]) == s["zone"]]
        nxt = f" Next most common: {s['second']}." if s["second"] else ""
        league = p.get("league_rounds_df")
        lg = ""
        if league is not None and not league.empty:
            others = league[(league["side"] == side_key) & (league["player_id"] != p["player_id"])]
            ls = su.setup_spots(others, "10s", p["zones"])
            if int(ls["rounds"].sum() if not ls.empty else 0) >= 3 * config.MIN_SAMPLE:
                hit = ls.loc[ls["zone"] == s["zone"], "share"]
                lg = f" Other Ops on this filter set up there {_pct(float(hit.iloc[0]) if len(hit) else 0.0)} of the time."
        tend.append({"text": f"Op setup on {side_word} (10 s in): {s['zone']} in {_pct(s['share'])} of located Op rounds "
                             f"({s['rounds']}/{s['n']}).{nxt}{lg}",
                     "n": s["n"], "confidence": _conf(s["n"]), "evidence": refs(in_zone)})
        if s["share"] >= 0.5 and s["n"] >= config.MIN_SAMPLE:
            recs.append(f"On {side_word}, expect the Op in {s['zone']} about 10 s into the round "
                        f"({s['rounds']} of {s['n']} located rounds). Clear it with utility before taking that fight.")

    if not recs:
        recs.append("No strong exploitable pattern at this sample size. Play standard anti-Op fundamentals (utility before peeks, trade spacing).")
    return tend, recs


def generate_brief(ds: om.Dataset, player_id: str, map_name: str | None = None, side: str | None = None) -> dict[str, Any]:
    """Build the structured brief and its one-page markdown rendering."""
    p = om.player_profile(ds, player_id, map_name=map_name, side=side)
    p["setups"] = su.setup_summary(p["rounds_df"], ds.zones, "10s")
    tend, recs = build_insights(p)
    brief = {
        "player": p["player_name"],
        "player_id": p["player_id"],
        "team": p["team_name"],
        "filters": p["filters"],
        "sample": {"series": p["series"], "maps": p["maps_played"], "rounds": p["usage"]["rounds"],
                   "op_rounds": p["usage"]["op_rounds"]},
        "agents": p["agents"],
        "kpis": {
            "op_rate": p["usage"]["op_rate"],
            "op_kpr": p["duels"]["op_kpr"],
            "op_kd": p["duels"]["op_kd"],
            "opening_win_rate": p["duels"]["opening_win_rate"],
            "op_round_win_rate": p["duels"]["op_round_win_rate"],
            "save_rate": p["economy"]["save_rate"],
            "rebuy_rate": p["economy"]["rebuy_rate"],
            "median_pick_time_s": p["timing"]["median_s"],
        },
        "tendencies": tend,
        "recommendations": recs,
        "profile": p,
    }
    brief["markdown"] = render_markdown(brief)
    return brief


def render_markdown(b: dict[str, Any]) -> str:
    p, k = b["profile"], b["kpis"]
    f = b["filters"]
    scope = f"{_title(f['map']) if f['map'] != 'all' else 'All maps'} · {_title(f['side']) if f['side'] != 'all' else 'Both sides'}"
    agents = ", ".join(f"{_title(a)} ({n})" for a, n in b["agents"].items()) or "–"
    lines = [
        f"# Pre-Match Scouting Brief: {b['player']} ({b['team']})",
        f"**Scope:** {scope}  ·  **Sample:** {b['sample']['series']} series, {b['sample']['maps']} maps, "
        f"{b['sample']['rounds']} rounds, **{b['sample']['op_rounds']} Op rounds**  ·  **Agents:** {agents}",
        "",
        "| Op rate | Op KPR | Op K/D | Opening duel W% | Op-round win % | Save % | Rebuy % | Median pick |",
        "|---|---|---|---|---|---|---|---|",
        f"| {_pct(k['op_rate'])} | {_num(k['op_kpr'])} | {_num(k['op_kd'])} | {_pct(k['opening_win_rate'])} | "
        f"{_pct(k['op_round_win_rate'])} | {_pct(k['save_rate'])} | {_pct(k['rebuy_rate'])} | "
        f"{'–' if k['median_pick_time_s'] is None else f'{k['median_pick_time_s']:.0f}s'} |",
        "",
        "## Tendencies",
    ]
    for t in b["tendencies"]:
        lines.append(f"- {t['text']} _(n={t['n']}, {t['confidence']} confidence)_")
        if t.get("evidence"):
            lines.append(f"  - Review: {'; '.join(t['evidence'][:2])}")
    base = p.get("baselines") or {}
    if base:
        peers = max(v["peers"] for v in base.values())
        lines += ["", f"## Against the league ({peers} Op players, same map and side filter)",
                  "| Metric | Player | League median | Middle 50% | Percentile |", "|---|---|---|---|---|"]
        for key, (label, kind) in om.BASELINE_METRICS.items():
            if key in base:
                v = base[key]
                lines.append(f"| {label} | {fmt_metric(v['value'], kind)} | {fmt_metric(v['median'], kind)} | "
                             f"{fmt_metric(v['p25'], kind)}–{fmt_metric(v['p75'], kind)} | {v['pct']} |")
    lines += ["", "## How to play against it"]
    lines += [f"{i}. {r}" for i, r in enumerate(b["recommendations"], 1)]

    be = p["usage"]["by_econ"]
    if len(be):
        lines += ["", "## Op rate by team economy", "| Econ | Rounds | Op rounds | Op rate |", "|---|---|---|---|"]
        order = ["pistol", "eco", "semi-eco", "semi-buy", "full-buy", "unknown"]
        be = be.assign(_o=be["econ"].map({v: i for i, v in enumerate(order)})).sort_values("_o")
        for _, r in be.iterrows():
            lines.append(f"| {r['econ']} | {int(r['rounds'])} | {int(r['op_rounds'])} | {_pct(r['op_rate'])} |")
    bm = p["usage"]["by_map"]
    if len(bm) > 1:
        lines += ["", "## Op rate by map", "| Map | Rounds | Op rate |", "|---|---|---|"]
        for _, r in bm.head(7).iterrows():
            lines.append(f"| {_title(r['map_name'])} | {int(r['rounds'])} | {_pct(r['op_rate'])} |")
    zone_note = ("Zones are derived from the data (plants, spawns, walkable paths); site names are set by the analyst."
                 if p.get("named_zones") else
                 "Positions use a 3×3 grid (A–C left→right, 1–3 top→bottom) over each map's GRID bounds.")
    lines += ["", f"_{zone_note} Data: GRID esports feeds (VALORANT). Op round = Operator in inventory when freeze time ends. 'map m:ss' = time since round 1's barriers dropped._"]
    return "\n".join(lines)
