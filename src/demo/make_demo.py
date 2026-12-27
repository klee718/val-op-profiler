"""Synthetic demo dataset: run the dashboard without GRID data.

GRID's data is licensed to hackathon participants, so it cannot ship with the
repo. This module *simulates* a small fictional league (12 made-up teams, two
made-up maps) and writes the same five Parquet tables the real pipeline
writes (``games``, ``player_rounds``, ``kills``, ``casts``, ``plants``), with
the same columns. Every tab of the dashboard then works on it unchanged.

Nothing here is derived from GRID data: team and player names are generated,
the maps are hand-drawn corridors, and every number comes from a seeded random
simulation with built-in tendencies (each team's Op player has a favourite
setup spot, a timing profile and a buy pattern; utility players repeat a few
lineups) so the profiler has something real to find.

    uv run python -m src.demo.make_demo            # writes data/demo/
    VALOP_PROCESSED_DIR=data/demo uv run streamlit run app/dashboard.py
"""
from __future__ import annotations

import argparse
import math
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from src import config

DEMO_DIR = config.PROJECT_ROOT / "data" / "demo"
MARKER = "DEMO"  # empty file next to the tables: the dashboard shows a demo banner
SIZE_CM = 10_000.0  # every demo map spans 0..100 m on both axes
EVENT = "Demo League 2026 (synthetic)"

TEAMS = ["Northwind", "Ironvale", "Halcyon", "Redline", "Orbitals", "Tidebreak",
         "Summit Six", "Lumen", "Basalt", "Corvid", "Pale Horizon", "Kitefall"]

# Agent → abilities (VALORANT game data, as GRID names them), slot order.
AGENTS = {
    "jett": ["tailwind", "cloudburst", "updraft", "blade-storm"],
    "chamber": ["trademark", "rendezvous", "headhunter", "tour-de-force"],
    "omen": ["dark-cover", "paranoia", "shrouded-step", "from-the-shadows"],
    "viper": ["toxic-screen", "poison-cloud", "snake-bite", "viper's-pit"],
    "cypher": ["cyber-cage", "trapwire", "spycam", "neural-theft"],
    "killjoy": ["alarmbot", "turret", "nanoswarm", "lockdown"],
    "sova": ["recon-bolt", "shock-bolt", "owl-drone", "hunter's-fury"],
    "fade": ["haunt", "seize", "prowler", "nightfall"],
    "raze": ["boom-bot", "paint-shells", "blast-pack", "showstopper"],
    "breach": ["fault-line", "flashpoint", "aftershock", "rolling-thunder"],
}
SLOTS = ["ABILITY_1", "ABILITY_2", "GRENADE", "ULTIMATE"]
ROLES = [("jett", "chamber"), ("omen", "viper"), ("cypher", "killjoy"), ("sova", "fade"), ("raze", "breach")]

# ── Map geometry (normalised 0..1). One hand-drawn two-site layout; the second
# map is the same layout transposed, so it looks and plays differently. ──
SITES = {"A": (0.66, 0.79), "B": (0.66, 0.21)}
ATK_SPAWN, DEF_SPAWN = (0.09, 0.50), (0.92, 0.50)
ROUTES = {  # attacker waypoints after spawn
    "A": [(0.14, 0.70), (0.32, 0.77), (0.50, 0.77), SITES["A"]],
    "B": [(0.14, 0.30), (0.32, 0.23), (0.50, 0.23), SITES["B"]],
    "mid": [(0.30, 0.50), (0.55, 0.50), (0.48, 0.62)],
}
DEF_SPOTS = {  # defender hold spots
    "A deep": (0.74, 0.84), "A link": (0.83, 0.72), "Mid": (0.62, 0.50), "B link": (0.83, 0.28),
    "B deep": (0.74, 0.16), "A main peek": (0.56, 0.77), "B main peek": (0.56, 0.23), "Mid top": (0.48, 0.62),
}
CORRIDORS = [  # walkable rectangles (x0, x1, y0, y1): filler points keep the outline whole
    (0.04, 0.18, 0.38, 0.62), (0.82, 0.96, 0.38, 0.62), (0.10, 0.18, 0.62, 0.82), (0.18, 0.52, 0.72, 0.82),
    (0.52, 0.80, 0.66, 0.90), (0.78, 0.88, 0.58, 0.80), (0.10, 0.18, 0.18, 0.38), (0.18, 0.52, 0.18, 0.28),
    (0.52, 0.80, 0.10, 0.34), (0.78, 0.88, 0.20, 0.42), (0.18, 0.82, 0.45, 0.55), (0.44, 0.52, 0.55, 0.72),
    (0.44, 0.52, 0.28, 0.45),
]
MAPS = {"meridian": False, "saltmarsh": True}  # name → transposed?


def _syllable_names(rng: np.random.Generator, n: int) -> list[str]:
    """Made-up handles (consonant-vowel syllables), unique, in a reproducible order for a given seed."""
    cons, vow = "bdfgklmnprstvzx", "aeiou"
    out: list[str] = []
    while len(out) < n:
        k = rng.integers(2, 4)
        s = "".join(rng.choice(list(cons)) + rng.choice(list(vow)) for _ in range(k))
        if rng.random() < 0.4:
            s += rng.choice(list("nrxs"))
        s = s.capitalize() if rng.random() < 0.5 else s
        if s.lower() not in {o.lower() for o in out}:
            out.append(s)
    return out


@dataclass
class Player:
    pid: str
    name: str
    agent: str
    role: int
    def_spot: str  # usual hold on defense
    setups: dict = field(default_factory=dict)  # (map, side) → list of lineup dicts


@dataclass
class Team:
    tid: str
    name: str
    strength: float
    players: list[Player]
    op: int  # index of the main Op player
    op_def: float  # P(Op on a defensive full-buy)
    op_atk: float
    op_skill: float  # Op kill weight
    patience: float  # seconds: when the Op player likes to take fights
    op_spot: dict  # map → favourite defensive spot name
    op_spot_p: float  # how often he goes there
    a_bias: float  # P(attack A)


def _jit(rng, p, s=0.012):
    return (float(np.clip(p[0] + rng.normal(0, s), 0.01, 0.99)), float(np.clip(p[1] + rng.normal(0, s), 0.01, 0.99)))


def _along(path: list[tuple[float, float]], f: float) -> tuple[float, float]:
    """Point a fraction f (0..1) of the way along a polyline."""
    segs = [math.dist(a, b) for a, b in zip(path, path[1:])]
    total = sum(segs) or 1.0
    d = max(0.0, min(1.0, f)) * total
    for (a, b), s in zip(zip(path, path[1:]), segs):
        if d <= s or s == 0:
            t = d / s if s else 0
            return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
        d -= s
    return path[-1]


def _make_teams(rng: np.random.Generator) -> list[Team]:
    names = _syllable_names(rng, len(TEAMS) * 5)
    teams = []
    spots = list(DEF_SPOTS)
    for i, tname in enumerate(TEAMS):
        players = []
        def_order = ["A deep", "A link", "Mid", "B link", "B deep"]
        rng.shuffle(def_order)
        for r, opts in enumerate(ROLES):
            agent = opts[0] if rng.random() < 0.6 else opts[1]
            players.append(Player(f"demo-p{i + 1:02d}{r + 1}", names[i * 5 + r], agent, r, def_order[r]))
        t = Team(
            tid=f"demo-t{i + 1:02d}", name=tname, strength=float(rng.normal(0, 0.6)), players=players, op=0,
            op_def=float(rng.uniform(0.45, 0.95)), op_atk=float(rng.uniform(0.05, 0.6)),
            op_skill=float(rng.uniform(1.2, 3.4)), patience=float(rng.uniform(18, 62)),
            op_spot={m: str(rng.choice(spots)) for m in MAPS}, op_spot_p=float(rng.uniform(0.35, 0.8)),
            a_bias=float(rng.uniform(0.3, 0.7)),
        )
        for p in players:  # repeated utility setups, per map and side
            for m in MAPS:
                for side in ("attacker", "defender"):
                    lst = []
                    for _ in range(int(rng.integers(1, 3))):
                        ab = int(rng.integers(0, 3))
                        if side == "defender":
                            base = DEF_SPOTS[p.def_spot]
                            when = float(rng.choice([rng.uniform(-30, -6), rng.uniform(2, 12)]))
                            aim_to = SITES["A" if base[1] > 0.5 else "B"] if rng.random() < 0.5 else ROUTES["mid"][0]
                        else:
                            site = "A" if rng.random() < 0.5 else "B"
                            k = int(rng.integers(0, 3))
                            base = ROUTES[site][k]
                            when = float(rng.uniform(4, 30)) if k else float(rng.uniform(-25, -5))
                            aim_to = SITES[site]
                        lst.append({"ability": AGENTS[p.agent][ab], "slot": SLOTS[ab], "pos": _jit(rng, base, 0.02),
                                    "aim": aim_to, "t": when, "p": float(rng.uniform(0.45, 0.9)),
                                    "site": site if side == "attacker" else None})
                    p.setups[(m, side)] = lst
        teams.append(t)
    return teams


ECON_VALUE = {"pistol": 800, "eco": 1100, "semi-eco": 2300, "semi-buy": 3300, "full-buy": 4700}
GUNS = {"pistol": ["ghost", "classic", "sheriff"], "eco": ["classic", "sheriff", "ghost"],
        "semi-eco": ["stinger", "spectre", "sheriff"], "semi-buy": ["spectre", "bulldog", "guardian"],
        "full-buy": ["vandal", "phantom"]}


def _econ(rng, rnd: int, last_won: bool | None) -> str:
    if rnd in (1, 13):
        return "pistol"
    if rnd > 24:
        return "full-buy"
    if rnd in (2, 14):
        return "semi-buy" if last_won else "eco"
    if last_won:
        return "full-buy" if rng.random() < 0.9 else "semi-buy"
    return str(rng.choice(["full-buy", "semi-buy", "semi-eco", "eco"], p=[0.55, 0.2, 0.12, 0.13]))


def _sides(rnd: int) -> bool:
    """True when team 1 attacks this round."""
    if rnd <= 12:
        return True
    if rnd <= 24:
        return False
    return (rnd % 2) == 1


def simulate(seed: int = 7, series_per_team: int = 7) -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(seed)
    teams = _make_teams(rng)
    games, prs, kills, casts, plants = [], [], [], [], []
    pairs = [(a, b) for a in range(len(teams)) for b in range(a + 1, len(teams))]
    rng.shuffle(pairs)
    count = {i: 0 for i in range(len(teams))}
    chosen = []
    for a, b in pairs:
        if count[a] < series_per_team and count[b] < series_per_team:
            chosen.append((a, b))
            count[a] += 1
            count[b] += 1
    day0 = datetime(2026, 2, 6, 18, 0, tzinfo=timezone.utc)
    carried: dict[str, bool] = {}
    for si, (a, b) in enumerate(chosen):
        series_id = f"demo-{si + 1:04d}"
        start = day0 + timedelta(days=int(si // 3), hours=3 * (si % 3))
        wins = {a: 0, b: 0}
        order = list(MAPS)
        rng.shuffle(order)
        order.append(order[0])
        gnum = 0
        while max(wins.values()) < 2:
            m = order[gnum]
            gnum += 1
            t1, t2 = (teams[a], teams[b]) if rng.random() < 0.5 else (teams[b], teams[a])
            game_id = str(uuid.UUID(int=int(rng.integers(0, 2**63)) << 64 | gnum))
            g_start = start + timedelta(hours=gnum - 1, minutes=12)
            rows = _play_map(rng, m, MAPS[m], t1, t2, series_id, game_id, g_start, carried, kills, casts, plants)
            prs.extend(rows)
            score = {t1.tid: 0, t2.tid: 0}
            for r in rows:
                if r["round_won"] and r["player_id"] == r["team_first_pid"]:
                    score[r["team_id"]] += 1
            winner = max(score, key=score.get)
            wins[a if teams[a].tid == winner else b] += 1
            games.append({
                "series_id": series_id, "session": 1, "game_id": game_id, "game_number": gnum, "event": EVENT,
                "stage": "Group stage", "scheduled_start": start + timedelta(hours=gnum - 1), "map_name": m,
                "bounds_min_x": 0.0, "bounds_min_y": 0.0, "bounds_max_x": SIZE_CM, "bounds_max_y": SIZE_CM,
                "team1_id": t1.tid, "team1_name": t1.name, "team2_id": t2.tid, "team2_name": t2.name,
                "winner_team_id": winner, "rounds_played": max(r["round_num"] for r in rows),
                "low_rate_positions": False,
            })
    pr = pd.DataFrame(prs).drop(columns=["team_first_pid"])
    out = {"games": pd.DataFrame(games), "player_rounds": pr, "kills": pd.DataFrame(kills),
           "casts": pd.DataFrame(casts), "plants": pd.DataFrame(plants)}
    for name, df in out.items():
        for c in df.columns:
            if c in ("scheduled_start", "round_start_at", "occurred_at"):
                df[c] = pd.to_datetime(df[c], utc=True)
    return out


def _xy(p, transposed):
    nx, ny = (p[1], p[0]) if transposed else p
    return nx * SIZE_CM, ny * SIZE_CM, nx, ny


def _play_map(rng, m, tr, t1: Team, t2: Team, series_id, game_id, g_start, carried, kills, casts, plants) -> list[dict]:
    rows: list[dict] = []
    score = {t1.tid: 0, t2.tid: 0}
    last_won = {t1.tid: None, t2.tid: None}
    barrier = g_start
    rnd = 0
    while True:
        rnd += 1
        if max(score.values()) >= 13 and (rnd <= 25 or abs(score[t1.tid] - score[t2.tid]) >= 2):
            break
        if rnd > 40:
            break
        atk, dfn = (t1, t2) if _sides(rnd) else (t2, t1)
        econ = {t.tid: _econ(rng, rnd, last_won[t.tid]) for t in (atk, dfn)}
        target = "A" if rng.random() < atk.a_bias else "B"
        # Loadouts and the Op.
        has_op: dict[str, bool] = {}
        gun: dict[str, str] = {}
        for t in (atk, dfn):
            side = "attacker" if t is atk else "defender"
            for i, p in enumerate(t.players):
                op = False
                if econ[t.tid] == "full-buy":
                    if i == t.op:
                        op = rng.random() < (t.op_atk if side == "attacker" else t.op_def)
                    else:
                        op = rng.random() < 0.012
                elif econ[t.tid] == "semi-buy" and i == t.op:
                    op = rng.random() < 0.12
                if carried.get(p.pid) and econ[t.tid] != "pistol" and rnd not in (13,):
                    op = op or rng.random() < 0.85
                has_op[p.pid] = op
                gun[p.pid] = "operator" if op else str(rng.choice(GUNS[econ[t.tid]]))
        # Positions: each player follows a path; pos(t) along it.
        paths: dict[str, list] = {}
        arrive: dict[str, float] = {}
        for i, p in enumerate(atk.players):
            if i == atk.op and has_op[p.pid]:
                key = "mid" if rng.random() < 0.5 else target
                path = [ATK_SPAWN] + ROUTES[key][:2]
            elif p.role == 1 and rng.random() < 0.6:
                path = [ATK_SPAWN] + ROUTES["mid"]
            else:
                path = [ATK_SPAWN] + ROUTES[target]
            paths[p.pid], arrive[p.pid] = [_jit(rng, q, 0.01) for q in path], float(rng.uniform(35, 60))
        for i, p in enumerate(dfn.players):
            spot = p.def_spot
            if i == dfn.op and has_op[p.pid]:
                spot = dfn.op_spot[m] if rng.random() < dfn.op_spot_p else str(rng.choice(list(DEF_SPOTS)))
            paths[p.pid], arrive[p.pid] = [_jit(rng, DEF_SPAWN, 0.01), _jit(rng, DEF_SPOTS[spot], 0.012)], float(rng.uniform(7, 14))

        def pos(pid, t):
            return _jit(rng, _along(paths[pid], t / arrive[pid]), 0.01)

        # Round result.
        lv = {t.tid: ECON_VALUE[econ[t.tid]] for t in (atk, dfn)}
        p_atk = 0.47 + 0.07 * (atk.strength - dfn.strength) + 0.5 * (lv[atk.tid] - lv[dfn.tid]) / 4700
        p_atk += 0.04 * (sum(has_op[p.pid] for p in atk.players) - sum(has_op[p.pid] for p in dfn.players))
        atk_won = rng.random() < min(0.9, max(0.1, p_atk))
        win, lose = (atk, dfn) if atk_won else (dfn, atk)
        if atk_won:
            wt = "opponentEliminated" if rng.random() < 0.62 else "bombExploded"
        else:
            wt = str(rng.choice(["opponentEliminated", "bombDefused", "timeExpired"], p=[0.7, 0.2, 0.1]))
        lose_deaths = 5 if wt == "opponentEliminated" else int(rng.integers(2, 5))
        win_deaths = int(min(4, rng.binomial(4, 0.42)))
        events = ["L"] * lose_deaths + ["W"] * win_deaths
        rng.shuffle(events)
        if events and events[-1] == "W" and wt == "opponentEliminated":
            events.remove("W")
            events.insert(0, "W")
        t = float(rng.gamma(5, 5.5)) + 3
        alive = {p.pid: True for p in atk.players + dfn.players}
        op_now = dict(has_op)
        stats = {p.pid: {"kills": 0, "deaths": 0, "op_kills": 0, "first": None, "first_t": float("nan"),
                         "fk": False, "fd": False} for p in atk.players + dfn.players}
        team_of = {p.pid: tm for tm in (atk, dfn) for p in tm.players}
        plant = None
        if wt in ("bombExploded", "bombDefused") or (not atk_won and rng.random() < 0.3):
            plant = float(rng.uniform(38, 72))
        round_events = []
        for ei, who in enumerate(events):
            dying = lose if who == "L" else win
            other = win if dying is lose else lose
            vict = [p for p in dying.players if alive[p.pid]]
            shoot = [p for p in other.players if alive[p.pid]]
            if not vict or not shoot:
                continue
            wk = []
            for p in shoot:
                w = 1.0
                if op_now[p.pid]:
                    tm = team_of[p.pid]
                    w = tm.op_skill * (1.5 if abs(t - tm.patience) < 18 else 0.55)
                wk.append(w)
            killer = shoot[int(rng.choice(len(shoot), p=np.array(wk) / sum(wk)))]
            wv = [0.6 if (op_now[p.pid] and t < team_of[p.pid].patience - 15) else 1.0 for p in vict]
            victim = vict[int(rng.choice(len(vict), p=np.array(wv) / sum(wv)))]
            round_events.append((t, killer, victim, ei == 0))
            alive[victim.pid] = False
            t += float(rng.exponential(7.5)) + 0.8
            t = min(t, 99.0)
        for t_k, killer, victim, first in round_events:
            sk, sv = stats[killer.pid], stats[victim.pid]
            sk["kills"] += 1
            sv["deaths"] += 1
            if op_now[killer.pid]:
                sk["op_kills"] += 1
            if sk["first"] is None:
                sk["first"], sk["first_t"] = "kill", t_k
            if sv["first"] is None:
                sv["first"], sv["first_t"] = "death", t_k
            sk["fk"] |= first
            sv["fd"] |= first
            kx, ky, knx, kny = _xy(pos(killer.pid, t_k), tr)
            vx, vy, vnx, vny = _xy(pos(victim.pid, t_k), tr)
            kills.append({
                "series_id": series_id, "game_id": game_id, "map_name": m, "round_num": rnd,
                "event_id": f"{game_id[:8]}-{rnd}-{len(kills)}", "occurred_at": barrier + timedelta(seconds=t_k),
                "t_round": round(t_k, 3), "killer_id": killer.pid, "killer_name": killer.name,
                "killer_team_id": team_of[killer.pid].tid, "killer_side": "attacker" if team_of[killer.pid] is atk else "defender",
                "victim_id": victim.pid, "victim_name": victim.name, "victim_team_id": team_of[victim.pid].tid,
                "victim_side": "attacker" if team_of[victim.pid] is atk else "defender", "weapon": gun[killer.pid],
                "is_first_kill": first, "killer_had_op": op_now[killer.pid], "victim_had_op": op_now[victim.pid],
                "killer_x": kx, "killer_y": ky, "victim_x": vx, "victim_y": vy, "killer_nx": knx, "killer_ny": kny,
                "victim_nx": vnx, "victim_ny": vny, "distance": math.hypot(kx - vx, ky - vy),
            })
            if op_now[killer.pid] and rng.random() < 0.3:  # own utility just before an Op kill
                ab = int(rng.integers(0, 2))
                _cast(rng, casts, series_id, game_id, m, rnd, barrier, max(0.5, t_k - rng.uniform(1, 3.5)), killer,
                      "attacker" if team_of[killer.pid] is atk else "defender", ab, pos(killer.pid, t_k),
                      (vnx, vny) if not tr else (vny, vnx), True, tr)
        if plant is not None:
            planter = next((p for p in atk.players if alive[p.pid]), atk.players[1])
            px_, py_, pnx, pny = _xy(_jit(rng, SITES[target], 0.025), tr)
            plants.append({"series_id": series_id, "game_id": game_id, "map_name": m, "round_num": rnd,
                           "occurred_at": barrier + timedelta(seconds=plant), "t_round": round(plant, 3),
                           "player_id": planter.pid, "team_id": atk.tid, "x": px_, "y": py_, "nx": pnx, "ny": pny})
        # Utility: repeated setups plus a few loose casts.
        for tm in (atk, dfn):
            side = "attacker" if tm is atk else "defender"
            for p in tm.players:
                for s in p.setups[(m, side)]:
                    if s["site"] not in (None, target) or rng.random() > s["p"]:
                        continue
                    when = s["t"] + rng.normal(0, 1.5)
                    _cast(rng, casts, series_id, game_id, m, rnd, barrier, when, p, side, AGENTS[p.agent].index(s["ability"]),
                          _jit(rng, s["pos"], 0.008), _jit(rng, s["aim"], 0.02), has_op[p.pid], tr)
                for _ in range(int(rng.integers(1, 4))):
                    tc = float(rng.uniform(-20, 70))
                    here = pos(p.pid, max(tc, 0))
                    ahead = pos(p.pid, max(tc, 0) + 12)
                    aim = (ahead[0] + rng.normal(0, 0.05), ahead[1] + rng.normal(0, 0.05))
                    _cast(rng, casts, series_id, game_id, m, rnd, barrier, tc, p, side, int(rng.integers(0, 4) if rng.random() < 0.1 else rng.integers(0, 3)),
                          here, aim, has_op[p.pid], tr)
        # Player-round rows.
        team_lv = {tm.tid: sum(ECON_VALUE[econ[tm.tid]] + (1000 if has_op[p.pid] else 0) for p in tm.players) for tm in (atk, dfn)}
        for tm in (atk, dfn):
            side = "attacker" if tm is atk else "defender"
            opp = dfn if tm is atk else atk
            won = tm is win
            for p in tm.players:
                s = stats[p.pid]
                lvp = ECON_VALUE[econ[tm.tid]] + (1000 if has_op[p.pid] else 0)
                money = 800 if econ[tm.tid] == "pistol" else int(rng.integers(20, 90)) * 100
                spent = min(money, int(lvp * rng.uniform(0.5, 1.0) // 50 * 50))
                st_x, st_y, st_nx, st_ny = _xy(_jit(rng, ATK_SPAWN if side == "attacker" else DEF_SPAWN, 0.02), tr)
                fz = _jit(rng, _along(paths[p.pid], 0.04), 0.01)
                fx, fy, fnx, fny = _xy(fz, tr)
                row = {
                    "series_id": series_id, "game_id": game_id, "map_name": m, "round_num": rnd, "player_id": p.pid,
                    "player_name": p.name, "team_id": tm.tid, "team_name": tm.name, "opponent_team_id": opp.tid,
                    "side": side, "round_start_at": barrier, "agent": p.agent, "money_start": money,
                    "money_after_buy": money - spent, "spent": spent, "loadout_value": lvp,
                    "team_loadout_value": team_lv[tm.tid], "enemy_loadout_value": team_lv[opp.tid],
                    "econ": econ[tm.tid], "enemy_econ": econ[opp.tid], "primary_weapon": gun[p.pid],
                    "has_op_start": has_op[p.pid],
                    "op_source": ("carried" if carried.get(p.pid) else "bought") if has_op[p.pid] else "none",
                    "has_sniper_start": has_op[p.pid], "sniper_weapon": "operator" if has_op[p.pid] else "",
                    "had_op_any": has_op[p.pid], "round_won": won, "win_type": wt if won else "",
                    "alive_end": alive[p.pid], "has_op_end": has_op[p.pid] and alive[p.pid],
                    "op_saved": has_op[p.pid] and alive[p.pid] and not won,
                    "kills": s["kills"], "deaths": s["deaths"], "op_kills": s["op_kills"], "sniper_kills": s["op_kills"],
                    "op_damage_events": s["op_kills"] + int(rng.integers(0, 2)) if has_op[p.pid] else 0,
                    "first_kill": s["fk"], "first_death": s["fd"], "first_engagement": s["first"] or "",
                    "first_engagement_t": s["first_t"],
                    "start_x": st_x, "start_y": st_y, "start_nx": st_nx, "start_ny": st_ny,
                    "freeze_x": fx, "freeze_y": fy, "freeze_nx": fnx, "freeze_ny": fny,
                    "team_first_pid": tm.players[0].pid,
                }
                for c in config.SETUP_CHECKPOINTS:
                    seen = rng.random() < {5: 0.82, 10: 0.72, 20: 0.64}.get(c, 0.6)
                    dead = s["deaths"] and not np.isnan(s["first_t"]) and s["first"] == "death" and s["first_t"] < c
                    if seen and not dead:
                        x, y, nx, ny = _xy(pos(p.pid, c), tr)
                        row.update({f"pos{c}_x": x, f"pos{c}_y": y, f"pos{c}_nx": nx, f"pos{c}_ny": ny,
                                    f"pos{c}_age": round(float(rng.uniform(0, 2.5)), 3)})
                    else:
                        row.update({f"pos{c}_{k}": float("nan") for k in ("x", "y", "nx", "ny", "age")})
                rows.append(row)
                carried[p.pid] = has_op[p.pid] and alive[p.pid]
        score[win.tid] += 1
        last_won[win.tid], last_won[lose.tid] = True, False
        end_t = max([e[0] for e in round_events] + [plant or 0, 30]) + 6
        barrier = barrier + timedelta(seconds=end_t + 37)
        # Filler observations so the walkable outline covers every corridor (casts at round start from
        # spectators would be odd; instead add them as early loose casts by alive players).
    _fill_corridors(rng, casts, series_id, game_id, m, tr, t1, g_start)
    return rows


def _cast(rng, casts, series_id, game_id, m, rnd, barrier, t, p: Player, side, ab, here, aim, has_op, tr):
    x, y, nx, ny = _xy(here, tr)
    ax, ay = (aim[1], aim[0]) if tr else aim
    vx, vy = ax - nx, ay - ny
    n = math.hypot(vx, vy) or 1.0
    casts.append({
        "series_id": series_id, "game_id": game_id, "map_name": m, "round_num": rnd,
        "grid_event_id": f"{game_id[:8]}-c{len(casts)}", "occurred_at": barrier + timedelta(seconds=float(t)),
        "t_round": round(float(t), 3), "player_id": p.pid, "side": side, "agent": p.agent,
        "ability": AGENTS[p.agent][ab], "slot": SLOTS[ab], "has_op_start": has_op, "quality": "ok",
        "x": x, "y": y, "z": 0.0, "nx": nx, "ny": ny, "view_x": round(vx / n, 5), "view_y": round(vy / n, 5), "view_z": 0.0,
    })


def _fill_corridors(rng, casts, series_id, game_id, m, tr, team: Team, g_start):
    """A few low-weight observations spread over each corridor (keeps the outline whole)."""
    p = team.players[4]
    for x0, x1, y0, y1 in CORRIDORS:
        for _ in range(3):
            q = (float(rng.uniform(x0, x1)), float(rng.uniform(y0, y1)))
            _cast(rng, casts, series_id, game_id, m, 1, g_start, float(rng.uniform(40, 80)), p, "attacker", 0, q,
                  (q[0] + 0.05, q[1]), False, tr)


def write(out: Path = DEMO_DIR, seed: int = 7) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    tables = simulate(seed)
    for name, df in tables.items():
        df.to_parquet(out / f"{name}.parquet", index=False)
    (out / MARKER).write_text("Synthetic demo data generated by src/demo/make_demo.py. Not GRID data.\n")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, default=DEMO_DIR)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--force", action="store_true", help="regenerate even if demo data already exists")
    a = ap.parse_args()
    if (a.out / "player_rounds.parquet").exists() and not a.force:
        print(f"Demo data already in {a.out} (use --force to regenerate).")
        return
    out = write(a.out, a.seed)
    g = pd.read_parquet(out / "games.parquet")
    pr = pd.read_parquet(out / "player_rounds.parquet")
    print(f"Demo data written to {out}: {len(g)} maps, {pr[['game_id', 'round_num']].drop_duplicates().shape[0]} rounds, "
          f"{len(pr)} player rounds")


if __name__ == "__main__":
    main()
