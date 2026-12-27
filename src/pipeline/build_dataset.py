"""Build the derived ValOP dataset from the GRID feeds.

    uv run python -m src.pipeline.build_dataset --team Cloud9 --limit 5
    uv run python -m src.pipeline.build_dataset              # default: all VCT Americas series
    uv run python -m src.pipeline.build_dataset --all --workers 4

Output: ``data/processed/{games,player_rounds,kills,casts}.parquet`` (gitignored,
licensed derived data) plus per-series parts in ``data/processed/parts/`` so
re-runs are incremental.

How a feed is replayed
----------------------
1. Envelopes are streamed from the ``.zst`` file in memory. Lines whose events
   are irrelevant are skipped *before* JSON decoding (see ``KEEP_TYPES``).
2. Each relevant event becomes a small ``Rec`` appended to a per-session
   ``EventLog``. A rollback (``X-!action-Y``) removes the most recent committed
   record with the same base type and undo key: GRID unwinds history LIFO with
   the same actor/target, so this reproduces the "as if it never happened"
   state (e.g. replayed rounds after a tech pause, undone kills).
3. A new ``grid-started-feed`` starts a new session (multi-session files).
4. At session end, the committed log is folded into games → rounds, and rows
   are emitted only for games that ``meta/games.csv`` marks ``session_valid``.
"""

from __future__ import annotations

import argparse
import math
import multiprocessing as mp
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

from src import config
from src.ingest import stream_reader as sr
from src.pipeline.schemas import AbilityCastRow, GameRow, KillRow, PlantRow, PlayerRoundRow

TABLES = ("games", "player_rounds", "kills", "casts", "plants")

KEEP_TYPES = frozenset(
    {
        "grid-started-feed",
        "grid-ended-feed",
        "series-started-game",
        "game-started-round",
        "round-ended-freezetime",
        "team-won-round",
        "game-ended-round",
        "player-killed-player",
        "player-damaged-player",
        "player-used-ability",
        "player-completed-plantBomb",
    }
)

# Primary-weapon priority (higher first) to label a player's main gun.
WEAPON_PRIORITY = [
    "operator", "outlaw", "marshal",
    "vandal", "phantom", "odin", "ares", "guardian", "bulldog",
    "spectre", "stinger", "judge", "bucky",
    "sheriff", "bandit", "ghost", "frenzy", "shorty", "classic",
]
_WEAPON_RANK = {w: i for i, w in enumerate(WEAPON_PRIORITY)}


def _line_predicate(types: set[str], line: bytes) -> bool:
    # Damage envelopes are needed for Operator damage *and* as position samples
    # for setup spots (their partial states carry live player positions).
    return True


def position_samples(e: dict, current_game: str | None) -> list[tuple[str | None, str, float, float]]:
    """(game_id, player_id, x, y) for every player position carried by an event."""
    out = []
    gid = _ssd_game(e).get("id") or current_game
    for part in (e.get("actor") or {}, e.get("target") or {}):
        if part.get("type") == "player":
            pos = (((part.get("state") or {}).get("game") or {}).get("position")) or {}
            if pos.get("x") is not None and pos.get("y") is not None:
                out.append((gid, str(part.get("id")), pos["x"], pos["y"]))
    for g in (e.get("seriesState") or {}).get("games") or []:
        for t in g.get("teams") or []:
            for p in t.get("players") or []:
                pos = p.get("position") or {}
                if pos.get("x") is not None and pos.get("y") is not None:
                    out.append((g.get("id") or gid, str(p.get("id")), pos["x"], pos["y"]))
    return out


def checkpoint_positions(samples: list[tuple[float, float, float]], death_t: float | None,
                         checkpoints=config.SETUP_CHECKPOINTS, max_age: float = config.SETUP_MAX_AGE_S,
                         hold_gap: float = 8.0, hold_dist: float = 300.0) -> dict:
    """Position at each checkpoint, if trustworthy and the player is alive.

    ``samples`` are (seconds after freeze end, x, y), sorted by time. Uses the
    latest sample at/before the checkpoint when it is at most ``max_age`` old.
    Otherwise, if the samples either side of the checkpoint are at most
    ``hold_gap`` s apart and within ``hold_dist`` cm, the player was holding
    still (typical for an Op on an angle) and the earlier sample is used.
    """
    out = {}
    for c in checkpoints:
        if death_t is not None and c > death_t:
            continue
        before = after = None
        for s in samples:
            if s[0] <= c:
                before = s
            else:
                after = s
                break
        if before is None:
            continue
        fresh = c - before[0] <= max_age
        held = (after is not None and after[0] - before[0] <= hold_gap
                and math.hypot(after[1] - before[1], after[2] - before[2]) <= hold_dist)
        if fresh or held:
            out[c] = (before[1], before[2], round(c - before[0], 3))
    return out


# ── Small helpers ───────────────────────────────────────────────────────────
def _ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _round_num(round_id: str | None) -> int | None:
    if not round_id or not round_id.startswith("round-"):
        return None
    try:
        return int(round_id.split("-", 1)[1])
    except ValueError:
        return None


def _ssd_game(e: dict) -> dict:
    games = (e.get("seriesStateDelta") or {}).get("games") or []
    return games[0] if games else {}


def _ssd_round_id(e: dict) -> str | None:
    segs = _ssd_game(e).get("segments") or []
    for s in segs:
        if s.get("type") == "round" or str(s.get("id", "")).startswith("round-"):
            return s.get("id")
    return None


def _inv_ids(player: dict) -> list[str]:
    return [it.get("id") for it in ((player.get("inventory") or {}).get("items") or []) if it.get("id")]


def _pos(obj: dict | None) -> tuple[float | None, float | None]:
    p = (obj or {}).get("position") or {}
    return p.get("x"), p.get("y")


def _side(s: Any) -> str:
    return s if s in ("attacker", "defender") else "unknown"


def primary_weapon(items: Iterable[str]) -> str:
    guns = [i for i in items if i in _WEAPON_RANK]
    return min(guns, key=_WEAPON_RANK.__getitem__) if guns else ""


def normalise(x: float | None, y: float | None, bounds: dict | None) -> tuple[float | None, float | None]:
    """Map game-unit (cm) coordinates into [0,1]² using the game's ``map.bounds``."""
    if x is None or y is None or not bounds:
        return None, None
    try:
        mnx, mny = float(bounds["min"]["x"]), float(bounds["min"]["y"])
        mxx, mxy = float(bounds["max"]["x"]), float(bounds["max"]["y"])
    except (KeyError, TypeError, ValueError):
        return None, None
    if mxx == mnx or mxy == mny:
        return None, None
    nx = (x - mnx) / (mxx - mnx)
    ny = (y - mny) / (mxy - mny)
    return min(max(nx, 0.0), 1.0), min(max(ny, 0.0), 1.0)


# ── Event log with LIFO rollback ────────────────────────────────────────────
@dataclass
class Rec:
    kind: str  # base event type
    key: tuple
    game_id: str | None
    round_id: str | None
    ts: str
    data: dict = field(default_factory=dict)


class EventLog:
    """Append-only log where a rollback removes the latest matching record."""

    def __init__(self) -> None:
        self.recs: list[Rec] = []
        self.unmatched_rollbacks = 0

    def apply(self, rec: Rec, rollback: bool) -> bool:
        if not rollback:
            self.recs.append(rec)
            return True
        for i in range(len(self.recs) - 1, -1, -1):
            r = self.recs[i]
            if r.kind == rec.kind and r.key == rec.key:
                del self.recs[i]
                return True
        self.unmatched_rollbacks += 1  # original was pre-filtered or outside the feed
        return False

    def __len__(self) -> int:
        return len(self.recs)


# ── Snapshot extraction from full seriesState ───────────────────────────────
def _find_game(series_state: dict, game_id: str | None) -> dict | None:
    games = (series_state or {}).get("games") or []
    if game_id:
        for g in games:
            if g.get("id") == game_id:
                return g
    return games[-1] if games else None


def _snapshot(game: dict | None) -> dict:
    """Compact per-player/per-team view of a full game state."""
    if not game:
        return {}
    teams, players = {}, {}
    for t in game.get("teams") or []:
        tid = str(t.get("id"))
        teams[tid] = {
            "name": t.get("name", ""),
            "side": _side(t.get("side")),
            "loadout": t.get("loadoutValue"),
            "money": t.get("money"),
            "score": t.get("score"),
        }
        for p in t.get("players") or []:
            x, y = _pos(p)
            players[str(p.get("id"))] = {
                "name": p.get("name", ""),
                "team_id": tid,
                "side": _side(t.get("side")),
                "agent": ((p.get("character") or {}).get("id") or ""),
                "money": p.get("money"),
                "loadout": p.get("loadoutValue"),
                "inv": _inv_ids(p),
                "alive": bool(p.get("alive", True)),
                "x": x,
                "y": y,
            }
    m = game.get("map") or {}
    return {"teams": teams, "players": players, "map": m.get("name", ""), "bounds": m.get("bounds")}


def event_to_rec(e: dict, ts: str, current_game: str | None) -> Rec | None:
    """Turn one GRID event into a log record (or None if irrelevant)."""
    t = e.get("type", "")
    bt = sr.base_type(t)
    rollback = sr.is_rollback(t)
    actor, target = e.get("actor") or {}, e.get("target") or {}
    aid, tid = str(actor.get("id", "")), str(target.get("id", ""))
    ssd_gid = _ssd_game(e).get("id")
    full = bool(e.get("includesFullState")) and not rollback

    if bt == "series-started-game":
        return Rec(bt, (tid,), tid, None, ts)
    if bt == "game-started-round":
        data = {}
        if full:
            snap = _snapshot(_find_game(e.get("seriesState"), aid))
            data = {"players": {pid: {"money": p["money"], "inv": p["inv"], "x": p["x"], "y": p["y"]}
                                 for pid, p in snap.get("players", {}).items()}}
        return Rec(bt, (aid, tid), aid, tid, ts, data)
    if bt == "round-ended-freezetime":
        gid = ssd_gid or current_game
        data = _snapshot(_find_game(e.get("seriesState"), gid)) if full else {}
        return Rec(bt, (gid, aid), gid, aid, ts, data)
    if bt == "team-won-round":
        win_type = ((actor.get("stateDelta") or {}).get("round") or {}).get("winType", "")
        return Rec(bt, (aid, tid), ssd_gid or current_game, tid, ts, {"team_id": aid, "win_type": win_type or ""})
    if bt == "game-ended-round":
        data = _snapshot(_find_game(e.get("seriesState"), aid)) if full else {}
        return Rec(bt, (aid, tid), aid, tid, ts, data)
    if bt == "player-killed-player":
        rd = ((actor.get("stateDelta") or {}).get("round") or {})
        wk = rd.get("weaponKills") or ((actor.get("stateDelta") or {}).get("game") or {}).get("weaponKills") or {}
        weapon = next(iter(wk), "") or "unknown"
        ast, tst = actor.get("state") or {}, target.get("state") or {}
        kx, ky = _pos(ast.get("game"))
        vx, vy = _pos(tst.get("game"))
        data = {
            "event_id": e.get("id", ""),
            "killer_id": aid, "victim_id": tid, "weapon": weapon,
            "killer_name": ast.get("name", ""), "victim_name": tst.get("name", ""),
            "killer_team": str(ast.get("teamId", "")), "victim_team": str(tst.get("teamId", "")),
            "killer_side": _side(ast.get("side")), "victim_side": _side(tst.get("side")),
            "first_kill": bool(rd.get("firstKill", False)),
            "kx": kx, "ky": ky, "vx": vx, "vy": vy,
        }
        return Rec(bt, (aid, tid, weapon), ssd_gid or current_game, _ssd_round_id(e), ts, data)
    if bt == "player-damaged-player":
        rd = ((actor.get("stateDelta") or {}).get("round") or {}) or ((actor.get("stateDelta") or {}).get("game") or {})
        sources = {((s.get("source") or {}).get("name")) for s in rd.get("damageDealtSources") or []}
        if config.OPERATOR not in sources:
            return None
        return Rec(bt, (aid, tid, config.OPERATOR), ssd_gid or current_game, _ssd_round_id(e), ts, {"player_id": aid})
    if bt == "player-completed-plantBomb":
        x, y = _pos((actor.get("state") or {}).get("game"))
        return Rec(bt, (aid,), ssd_gid or current_game, _ssd_round_id(e), ts,
                   {"player_id": aid, "team_id": str((actor.get("state") or {}).get("teamId", "")), "x": x, "y": y})
    if bt == "player-used-ability":
        return Rec(bt, (aid, tid), ssd_gid or current_game, None, ts,
                   {"event_id": e.get("id", ""), "player_id": aid, "ability": tid})
    return None


# ── Folding committed records into games/rounds ─────────────────────────────
@dataclass
class RoundAcc:
    start: dict = field(default_factory=dict)
    freeze: dict = field(default_factory=dict)
    freeze_ts: str | None = None
    start_ts: str | None = None
    end: dict = field(default_factory=dict)
    winner: str | None = None
    win_type: str = ""
    kills: list[Rec] = field(default_factory=list)
    op_damage: list[Rec] = field(default_factory=list)
    casts: list[Rec] = field(default_factory=list)
    plants: list[Rec] = field(default_factory=list)


@dataclass
class GameAcc:
    game_id: str
    rounds: dict[int, RoundAcc] = field(default_factory=lambda: defaultdict(RoundAcc))
    cur_round: int = 0
    map_name: str = ""
    bounds: dict | None = None


def fold_session(log: EventLog) -> dict[str, GameAcc]:
    started = {r.game_id for r in log.recs if r.kind == "series-started-game"}
    games: dict[str, GameAcc] = {}
    for r in log.recs:
        gid = r.game_id
        if not gid:
            continue
        # A game whose start was rolled back (and not restarted) is dropped.
        if started and gid not in started:
            continue
        g = games.setdefault(gid, GameAcc(gid))
        n = _round_num(r.round_id)
        if r.kind == "game-started-round":
            if n:
                g.cur_round = n
                g.rounds[n].start = r.data
                g.rounds[n].start_ts = r.ts
            continue
        if r.kind == "round-ended-freezetime":
            n = n or g.cur_round
            if n:
                g.rounds[n].freeze = r.data
                g.rounds[n].freeze_ts = r.ts
                if r.data.get("map"):
                    g.map_name, g.bounds = r.data["map"], r.data.get("bounds")
            continue
        n = n or g.cur_round
        if not n:
            continue
        rd = g.rounds[n]
        if r.kind == "team-won-round":
            rd.winner, rd.win_type = r.data["team_id"], r.data["win_type"]
        elif r.kind == "game-ended-round":
            rd.end = r.data
            if not g.map_name and r.data.get("map"):
                g.map_name, g.bounds = r.data["map"], r.data.get("bounds")
        elif r.kind == "player-killed-player":
            rd.kills.append(r)
        elif r.kind == "player-damaged-player":
            rd.op_damage.append(r)
        elif r.kind == "player-used-ability":
            rd.casts.append(r)
        elif r.kind == "player-completed-plantBomb":
            rd.plants.append(r)
    return games


def _secs(a: str | None, b: str | None) -> float | None:
    if not a or not b:
        return None
    return round((_ts(a) - _ts(b)).total_seconds(), 3)


def build_rows(series_id: str, game: GameAcc, casts_by_event: dict[str, dict] | None = None,
               samples: list[tuple[datetime, str, float, float]] | None = None) -> dict[str, list[dict]]:
    """Emit validated player-round, kill and cast rows for one game."""
    out: dict[str, list[dict]] = {"player_rounds": [], "kills": [], "casts": [], "plants": []}
    prev_end_alive_op: set[str] = set()
    for n in sorted(game.rounds):
        rd = game.rounds[n]
        roster = rd.freeze.get("players") or {}
        if not roster or not rd.winner:
            # Incomplete round: no buy snapshot, or never won. GRID occasionally
            # abandons a round without a rollback and restarts it under the next
            # round number; those orphans have no team-won-round and are dropped
            # so round counts match meta/games.csv scores.
            continue
        teams = rd.freeze.get("teams") or {}
        # Some GC feeds list a 6th roster member (sub/coach) with no agent and no
        # loadout. Drop agent-less players, but only when the team has > 5 listed.
        team_sizes = defaultdict(int)
        for p in roster.values():
            team_sizes[p["team_id"]] += 1
        roster = {pid: p for pid, p in roster.items() if p["agent"] or team_sizes[p["team_id"]] <= 5}
        start_players = (rd.start or {}).get("players") or {}
        end_players = (rd.end or {}).get("players") or {}
        winner = rd.winner
        kills = sorted(rd.kills, key=lambda r: r.ts)
        first = kills[0].data if kills else None

        team_loadout: dict[str, int] = {}
        for tid, t in teams.items():
            lv = t.get("loadout")
            if lv is None:
                lv = sum((p.get("loadout") or 0) for p in roster.values() if p["team_id"] == tid)
            team_loadout[tid] = int(lv or 0)

        op_start = {pid for pid, p in roster.items() if config.OPERATOR in p["inv"]}
        op_killers = {k.data["killer_id"] for k in kills if k.data["weapon"] == config.OPERATOR}
        dmg_by = defaultdict(int)
        for d in rd.op_damage:
            dmg_by[d.data["player_id"]] += 1
        end_alive_op = {
            pid for pid, p in end_players.items() if p.get("alive") and config.OPERATOR in p.get("inv", [])
        }

        # Setup-spot samples for this round: committed freeze end → +window.
        round_samples: dict[str, list[tuple[float, float, float]]] = defaultdict(list)
        if samples and rd.freeze_ts:
            f0 = _ts(rd.freeze_ts)
            for when, spid, sx, sy in samples:
                dt = (when - f0).total_seconds()
                if 0 <= dt <= config.SETUP_WINDOW_S:
                    round_samples[spid].append((dt, sx, sy))
            for v in round_samples.values():
                v.sort()
        death_at = {}
        for kk in kills:
            if kk.data["victim_id"] not in death_at:
                death_at[kk.data["victim_id"]] = _secs(kk.ts, rd.freeze_ts)

        for pid, p in roster.items():
            tid = p["team_id"]
            opp = next((t for t in teams if t != tid), "")
            sp = start_players.get(pid) or {}
            ep = end_players.get(pid)
            money_start, money_after = sp.get("money"), p.get("money")
            spent = (money_start - money_after) if money_start is not None and money_after is not None else None
            has_op = pid in op_start
            if has_op:
                if config.OPERATOR in (sp.get("inv") or []) or pid in prev_end_alive_op:
                    src = "carried"
                elif spent is not None and spent >= config.OPERATOR_COST:
                    src = "bought"
                else:
                    src = "dropped"
            elif pid in op_killers or pid in end_alive_op:
                src = "midround"
            else:
                src = "none"
            my_kills = [k for k in kills if k.data["killer_id"] == pid]
            my_deaths = [k for k in kills if k.data["victim_id"] == pid]
            involved = [k for k in kills if pid in (k.data["killer_id"], k.data["victim_id"])]
            fe, fe_t = "", None
            if involved:
                k0 = involved[0]
                fe = "kill" if k0.data["killer_id"] == pid else "death"
                fe_t = _secs(k0.ts, rd.freeze_ts)
            alive_end = bool(ep.get("alive")) if ep is not None else not my_deaths
            snipers = [w for w in p["inv"] if w in config.SNIPER_WEAPONS]
            fnx, fny = normalise(p.get("x"), p.get("y"), game.bounds)
            snx, sny = normalise(sp.get("x"), sp.get("y"), game.bounds)
            cps = checkpoint_positions(round_samples.get(pid, []), death_at.get(pid))
            setup = {}
            for c in config.SETUP_CHECKPOINTS:
                if c in cps:
                    cx, cy, age = cps[c]
                    cnx, cny = normalise(cx, cy, game.bounds)
                    setup.update({f"pos{c}_x": cx, f"pos{c}_y": cy, f"pos{c}_nx": cnx, f"pos{c}_ny": cny,
                                  f"pos{c}_age": age})
            won = bool(winner) and winner == tid
            row = PlayerRoundRow(
                series_id=series_id, game_id=game.game_id, map_name=game.map_name, round_num=n,
                player_id=pid, player_name=p["name"], team_id=tid,
                team_name=(teams.get(tid) or {}).get("name", ""), opponent_team_id=opp,
                side=p["side"], agent=p["agent"],
                round_start_at=_ts(rd.freeze_ts) if rd.freeze_ts else None,
                money_start=money_start, money_after_buy=money_after, spent=spent,
                loadout_value=p.get("loadout"),
                team_loadout_value=team_loadout.get(tid), enemy_loadout_value=team_loadout.get(opp),
                econ=config.econ_bucket(team_loadout.get(tid), n),
                enemy_econ=config.econ_bucket(team_loadout.get(opp), n),
                primary_weapon=primary_weapon(p["inv"]),
                has_op_start=has_op, op_source=src,
                has_sniper_start=bool(snipers), sniper_weapon=primary_weapon(snipers),
                had_op_any=has_op or src == "midround",
                round_won=won, win_type=rd.win_type if won else "",
                alive_end=alive_end, has_op_end=pid in end_alive_op,
                op_saved=has_op and not won and pid in end_alive_op,
                kills=len(my_kills), deaths=len(my_deaths),
                op_kills=sum(k.data["weapon"] == config.OPERATOR for k in my_kills),
                sniper_kills=sum(k.data["weapon"] in config.SNIPER_WEAPONS for k in my_kills),
                op_damage_events=dmg_by.get(pid, 0),
                first_kill=bool(first and first["killer_id"] == pid),
                first_death=bool(first and first["victim_id"] == pid),
                first_engagement=fe, first_engagement_t=fe_t,
                start_x=sp.get("x"), start_y=sp.get("y"), start_nx=snx, start_ny=sny,
                freeze_x=p.get("x"), freeze_y=p.get("y"),
                freeze_nx=fnx, freeze_ny=fny,
                **setup,
            )
            out["player_rounds"].append(row.model_dump())

        for i, k in enumerate(kills):
            d = k.data
            knx, kny = normalise(d["kx"], d["ky"], game.bounds)
            vnx, vny = normalise(d["vx"], d["vy"], game.bounds)
            dist = None
            if None not in (d["kx"], d["ky"], d["vx"], d["vy"]):
                dist = round(((d["kx"] - d["vx"]) ** 2 + (d["ky"] - d["vy"]) ** 2) ** 0.5, 1)
            kp, vp = roster.get(d["killer_id"], {}), roster.get(d["victim_id"], {})
            out["kills"].append(
                KillRow(
                    series_id=series_id, game_id=game.game_id, map_name=game.map_name, round_num=n,
                    event_id=d["event_id"], occurred_at=_ts(k.ts), t_round=_secs(k.ts, rd.freeze_ts),
                    killer_id=d["killer_id"], killer_name=d["killer_name"] or kp.get("name", ""),
                    killer_team_id=d["killer_team"] or kp.get("team_id", ""),
                    killer_side=d["killer_side"] if d["killer_side"] != "unknown" else kp.get("side", "unknown"),
                    victim_id=d["victim_id"], victim_name=d["victim_name"] or vp.get("name", ""),
                    victim_team_id=d["victim_team"] or vp.get("team_id", ""),
                    victim_side=d["victim_side"] if d["victim_side"] != "unknown" else vp.get("side", "unknown"),
                    weapon=d["weapon"], is_first_kill=(i == 0),
                    killer_had_op=d["weapon"] == config.OPERATOR or d["killer_id"] in op_start,
                    victim_had_op=d["victim_id"] in op_start,
                    killer_x=d["kx"], killer_y=d["ky"], victim_x=d["vx"], victim_y=d["vy"],
                    killer_nx=knx, killer_ny=kny, victim_nx=vnx, victim_ny=vny, distance=dist,
                ).model_dump()
            )

        for pl in rd.plants:
            nx, ny = normalise(pl.data["x"], pl.data["y"], game.bounds)
            out["plants"].append(PlantRow(
                series_id=series_id, game_id=game.game_id, map_name=game.map_name, round_num=n,
                occurred_at=_ts(pl.ts), t_round=_secs(pl.ts, rd.freeze_ts), player_id=pl.data["player_id"],
                team_id=pl.data["team_id"], x=pl.data["x"], y=pl.data["y"], nx=nx, ny=ny,
            ).model_dump())

        if casts_by_event is not None:
            for c in rd.casts:
                sup = casts_by_event.get(c.data["event_id"])
                if sup is None:
                    continue
                pos, view = _cast_position(sup)
                x, y, z = (pos or {}).get("x"), (pos or {}).get("y"), (pos or {}).get("z")
                nx, ny = normalise(x, y, game.bounds)
                p = roster.get(c.data["player_id"], {})
                out["casts"].append(
                    AbilityCastRow(
                        series_id=series_id, game_id=game.game_id, map_name=game.map_name, round_num=n,
                        grid_event_id=c.data["event_id"], occurred_at=_ts(c.ts),
                        t_round=_secs(c.ts, rd.freeze_ts), player_id=c.data["player_id"],
                        side=p.get("side", "unknown"), agent=p.get("agent", ""),
                        ability=sup.get("ability") or c.data["ability"], slot=sup.get("slot") or "",
                        has_op_start=c.data["player_id"] in op_start, quality=sup.get("quality") or "",
                        x=x, y=y, z=z, nx=nx, ny=ny,
                        view_x=(view or {}).get("x"), view_y=(view or {}).get("y"), view_z=(view or {}).get("z"),
                    ).model_dump()
                )
        prev_end_alive_op = end_alive_op
    return out


def _cast_position(sup: dict) -> tuple[dict | None, dict | None]:
    """Best position for a supplement cast, following its quality flags."""
    q = sup.get("quality")
    interp = sup.get("interpolated") or {}
    if q in ("ok", "missing_before", "missing_after") and interp.get("position"):
        return interp.get("position"), interp.get("view")
    frames = [f for f in (sup.get("frame_before"), sup.get("frame_after")) if f]
    if not frames:
        return None, None
    f = min(frames, key=lambda fr: abs(fr.get("offset_ms") or 0))
    return f.get("position"), f.get("view")


# ── Series driver ───────────────────────────────────────────────────────────
def process_envelopes(
    envelopes: Iterable[dict],
    series_id: str,
    valid_games: dict[str, int] | None = None,
    casts_by_event: dict[str, dict] | None = None,
) -> tuple[dict[str, list[dict]], list[dict], dict]:
    """Replay envelopes → (rows by table, per-game info, stats). Pure; used by tests."""
    rows: dict[str, list[dict]] = {"player_rounds": [], "kills": [], "casts": [], "plants": []}
    game_info: list[dict] = []
    stats = {"sessions": 0, "rollbacks": 0, "unmatched_rollbacks": 0, "games_skipped": 0}
    log = EventLog()
    session = 0
    current_game: str | None = None
    samples: dict[str | None, list] = defaultdict(list)  # game_id → [(datetime, pid, x, y)]
    live_freeze: datetime | None = None  # end of the current (possibly later rolled-back) buy phase

    def flush(sess: int) -> None:
        if not len(log):
            return
        stats["unmatched_rollbacks"] += log.unmatched_rollbacks
        for gid, g in fold_session(log).items():
            if valid_games is not None and (gid not in valid_games or valid_games[gid] != max(sess, 1)):
                stats["games_skipped"] += 1
                continue
            r = build_rows(series_id, g, casts_by_event, samples.get(gid))
            for k in rows:
                rows[k].extend(r[k])
            game_info.append({"game_id": gid, "session": max(sess, 1), "map": g.map_name,
                              "bounds": g.bounds, "rounds": len({x["round_num"] for x in r["player_rounds"]})})

    for env in envelopes:
        ts = env.get("occurredAt", "")
        env_dt: datetime | None = None
        for e in env.get("events") or []:
            t = e.get("type", "")
            bt = sr.base_type(t)
            # Position samples for setup spots: first SETUP_WINDOW_S after each buy phase.
            if live_freeze is not None and not e.get("includesFullState"):
                env_dt = env_dt or _ts(ts)
                if 0 <= (env_dt - live_freeze).total_seconds() <= config.SETUP_WINDOW_S:
                    for sgid, spid, sx, sy in position_samples(e, current_game):
                        samples[sgid].append((env_dt, spid, sx, sy))
            if bt == "round-ended-freezetime" and not sr.is_rollback(t):
                live_freeze = _ts(ts)
            elif bt in ("game-ended-round", "game-started-round"):
                live_freeze = None
            if bt == "grid-started-feed" and not sr.is_rollback(t):
                flush(session)
                samples = defaultdict(list)
                log = EventLog()
                session += 1
                stats["sessions"] = session
                current_game = None
                continue
            if bt not in KEEP_TYPES:
                continue
            rb = sr.is_rollback(t)
            rec = event_to_rec(e, ts, current_game)
            if rec is None:
                continue
            stats["rollbacks"] += rb
            log.apply(rec, rb)
            if not rb and bt in ("series-started-game", "game-started-round"):
                current_game = rec.game_id
    flush(session)
    stats["sessions"] = max(session, 1)
    return rows, game_info, stats


def process_series(series_id: str, with_casts: bool = True) -> dict[str, Any]:
    """Stream one series file and return table rows (run inside a worker)."""
    series_id = str(series_id)
    t0 = time.time()
    if series_id in config.INVALID_SERIES:
        return {"series_id": series_id, "skipped": "invalid series", **{k: [] for k in TABLES}}
    path = config.feed_path(series_id)
    if not path.exists():
        return {"series_id": series_id, "skipped": "missing feed", **{k: [] for k in TABLES}}
    valid = sr.valid_game_ids(series_id)
    if not valid:
        return {"series_id": series_id, "skipped": "no valid games", **{k: [] for k in TABLES}}

    casts_by_event = None
    if with_casts:
        casts_by_event = {
            c["grid_event_id"]: c for c in sr.iter_supplement(series_id) if c.get("in_grid") and c.get("grid_event_id")
        }
    envs = sr.iter_envelopes(path, keep_types=KEEP_TYPES, line_predicate=_line_predicate)
    rows, game_info, stats = process_envelopes(envs, series_id, valid, casts_by_event)

    idx = sr.load_series_index()
    srow = idx[idx["series_id"] == series_id]
    event = srow["event"].iloc[0] if len(srow) else ""
    stage = srow["stage"].iloc[0] if len(srow) else ""
    sched = srow["scheduled_start"].iloc[0].to_pydatetime() if len(srow) else None
    meta_games = sr.valid_games()
    meta_games = meta_games[meta_games["series_id"] == series_id].set_index("game_id")
    games = []
    for gi in game_info:
        m = meta_games.loc[gi["game_id"]] if gi["game_id"] in meta_games.index else None
        b = gi["bounds"] or {}
        games.append(
            GameRow(
                series_id=series_id, session=gi["session"], game_id=gi["game_id"],
                game_number=int(m["game_number"]) if m is not None else None,
                event=event, stage=stage, scheduled_start=sched,
                map_name=gi["map"] or (m["map"] if m is not None else ""),
                bounds_min_x=(b.get("min") or {}).get("x"), bounds_min_y=(b.get("min") or {}).get("y"),
                bounds_max_x=(b.get("max") or {}).get("x"), bounds_max_y=(b.get("max") or {}).get("y"),
                team1_id=m["team1_id"] if m is not None else "", team1_name=m["team1_name"] if m is not None else "",
                team2_id=m["team2_id"] if m is not None else "", team2_name=m["team2_name"] if m is not None else "",
                winner_team_id=m["winner_team_id"] if m is not None else "",
                rounds_played=gi["rounds"],
                low_rate_positions=event.startswith(config.LOW_RATE_EVENT_PREFIX),
            ).model_dump()
        )
    return {"series_id": series_id, "games": games, **rows, "stats": stats, "seconds": round(time.time() - t0, 1)}


# ── CLI ─────────────────────────────────────────────────────────────────────
def select_series(args: argparse.Namespace) -> list[str]:
    idx = sr.load_series_index()
    if args.series:
        ids = [str(s) for s in args.series]
    else:
        sel = idx
        if not args.all:
            if args.team:
                sel = sel[sel["teams"].str.contains(args.team, case=False, regex=False)]
            if args.event:
                sel = sel[sel["event"].str.contains(args.event, case=False, regex=False)]
            if not args.team and not args.event:
                sel = sel[sel["event"].str.startswith("VCT Americas")]
        sel = sel.sort_values("scheduled_start", ascending=False)
        ids = sel["series_id"].tolist()
    ids = [i for i in ids if i not in config.INVALID_SERIES]
    return ids[: args.limit] if args.limit else ids


def _worker(args: tuple[str, bool]) -> dict[str, Any]:
    sid, with_casts = args
    try:
        return process_series(sid, with_casts)
    except Exception as exc:  # keep the batch going; report at the end
        return {"series_id": sid, "error": f"{type(exc).__name__}: {exc}", **{k: [] for k in TABLES}}


def write_part(out_dir: Path, res: dict[str, Any]) -> None:
    for table in TABLES:
        part_dir = out_dir / "parts" / table
        part_dir.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(res.get(table) or []).to_parquet(part_dir / f"{res['series_id']}.parquet", index=False)


def combine_parts(out_dir: Path) -> dict[str, int]:
    counts = {}
    for table in TABLES:
        files = sorted((out_dir / "parts" / table).glob("*.parquet"))
        frames = [f for f in (pd.read_parquet(p) for p in files) if len(f)]
        df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
        df.to_parquet(out_dir / f"{table}.parquet", index=False)
        counts[table] = len(df)
    return counts


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build the ValOP derived dataset from GRID feeds.")
    ap.add_argument("--series", nargs="*", help="explicit series IDs")
    ap.add_argument("--team", help="substring of series.csv 'teams' (e.g. Cloud9)")
    ap.add_argument("--event", help="substring of the event name (e.g. 'VCT Americas')")
    ap.add_argument("--all", action="store_true", help="every VALORANT series")
    ap.add_argument("--limit", type=int, default=0, help="process at most N series (most recent first)")
    ap.add_argument("--workers", type=int, default=max(1, min(4, (mp.cpu_count() or 2))))
    ap.add_argument("--out", type=Path, default=config.PROCESSED_DIR)
    ap.add_argument("--no-casts", action="store_true", help="skip the ability supplement join")
    ap.add_argument("--force", action="store_true", help="re-process series that already have parts")
    args = ap.parse_args(argv)

    print(f"STL_DATA_DIR = {config.data_dir()}")
    if not config.series_index_path().exists():
        print("ERROR: data repo not found; set STL_DATA_DIR", file=sys.stderr)
        return 2
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    ids = select_series(args)
    done = {p.stem for p in (out / "parts" / "player_rounds").glob("*.parquet")} if not args.force else set()
    todo = [s for s in ids if s not in done]
    print(f"{len(ids)} series selected, {len(ids) - len(todo)} cached, {len(todo)} to process "
          f"with {args.workers} worker(s)")

    t0, errors = time.time(), []
    jobs = [(s, not args.no_casts) for s in todo]
    if args.workers > 1 and len(jobs) > 1:
        with mp.get_context("spawn").Pool(args.workers) as pool:
            results = pool.imap_unordered(_worker, jobs)
            for i, res in enumerate(results, 1):
                _report(i, len(jobs), res, errors)
                if "error" not in res:
                    write_part(out, res)
    else:
        for i, job in enumerate(jobs, 1):
            res = _worker(job)
            _report(i, len(jobs), res, errors)
            if "error" not in res:
                write_part(out, res)
    counts = combine_parts(out)
    print(f"done in {time.time() - t0:.0f}s → {out}  {counts}")
    if errors:
        print(f"{len(errors)} series failed:", *errors, sep="\n  ", file=sys.stderr)
    return 1 if errors and len(errors) == len(jobs) else 0


def _report(i: int, n: int, res: dict, errors: list) -> None:
    sid = res["series_id"]
    if "error" in res:
        errors.append(f"{sid}: {res['error']}")
        print(f"[{i}/{n}] {sid} ERROR {res['error']}", flush=True)
    elif res.get("skipped"):
        print(f"[{i}/{n}] {sid} skipped ({res['skipped']})", flush=True)
    else:
        st = res["stats"]
        print(f"[{i}/{n}] {sid} games={len(res['games'])} player_rounds={len(res['player_rounds'])} "
              f"kills={len(res['kills'])} casts={len(res['casts'])} rollbacks={st['rollbacks']} "
              f"sessions={st['sessions']} {res['seconds']}s", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
