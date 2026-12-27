"""Unit tests on synthetic GRID-shaped envelopes (no licensed data needed).

Covers: Op-holder detection and buy source, LIFO rollbacks of kills / rounds /
games, multi-session feeds, validity filtering, coordinate normalisation, econ
buckets, metric edge cases (empty samples, half boundaries) and brief output.
"""

from __future__ import annotations

import itertools
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from src import config
from src.analytics import brief_gen, team_brief
from src.analytics import op_metrics as om
from src.ingest import stream_reader as sr
from src.pipeline.build_dataset import EventLog, Rec, normalise, primary_weapon, process_envelopes

G1, G2 = "game-1", "game-2"
BOUNDS = {"min": {"x": 0.0, "y": 0.0}, "max": {"x": 1000.0, "y": 2000.0}}
T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
_ids = itertools.count(1)

# p1,p2 on T1 (attack); p3,p4 on T2 (defense)
ROSTER = {"p1": "T1", "p2": "T1", "p3": "T2", "p4": "T2"}
SIDES = {"T1": "attacker", "T2": "defender"}


# ── Synthetic envelope builders ─────────────────────────────────────────────
def ts(sec: float) -> str:
    return (T0 + timedelta(seconds=sec)).isoformat().replace("+00:00", "Z")


def env(sec: float, *events: dict) -> dict:
    return {"id": f"env-{next(_ids)}", "occurredAt": ts(sec), "seriesId": "S1", "sequenceNumber": next(_ids),
            "events": list(events)}


def game_state(gid: str, players: dict[str, dict], team_loadout: dict[str, int] | None = None) -> dict:
    teams = []
    for tid in ("T1", "T2"):
        plist = []
        for pid, team in ROSTER.items():
            if team != tid:
                continue
            spec = {"inv": [], "money": 0, "loadout": 0, "alive": True, "x": 500.0, "y": 1000.0, **players.get(pid, {})}
            plist.append({
                "id": pid, "name": pid.upper(), "character": {"id": "jett" if pid == "p1" else "sova"},
                "money": spec["money"], "loadoutValue": spec["loadout"], "alive": spec["alive"],
                "inventory": {"items": [{"id": i} for i in spec["inv"]]},
                "position": {"x": spec["x"], "y": spec["y"]},
            })
        teams.append({"id": tid, "name": {"T1": "Alpha", "T2": "Bravo"}[tid], "side": SIDES[tid],
                      "loadoutValue": (team_loadout or {}).get(tid, 25_000), "money": 0, "players": plist})
    return {"id": gid, "map": {"name": "ascent", "bounds": BOUNDS}, "teams": teams}


def feed_start() -> dict:
    return {"id": f"e{next(_ids)}", "type": "grid-started-feed", "actor": {"type": "grid", "id": "g"},
            "target": {"type": "feed", "id": "f"}}


def started_game(gid: str, rollback: bool = False) -> dict:
    return {"id": f"e{next(_ids)}", "type": f"series-{'!' if rollback else ''}started-game",
            "actor": {"type": "series", "id": "S1"}, "target": {"type": "game", "id": gid},
            "includesFullState": False}


def started_round(gid: str, n: int, players: dict, rollback: bool = False) -> dict:
    return {"id": f"e{next(_ids)}", "type": f"game-{'!' if rollback else ''}started-round",
            "actor": {"type": "game", "id": gid}, "target": {"type": "round", "id": f"round-{n}"},
            "includesFullState": True, "seriesState": {"games": [game_state(gid, players)]}}


def freeze_end(gid: str, n: int, players: dict, team_loadout=None, rollback: bool = False) -> dict:
    return {"id": f"e{next(_ids)}", "type": f"round-{'!' if rollback else ''}ended-freezetime",
            "actor": {"type": "round", "id": f"round-{n}"}, "target": {"type": "freezetime", "id": f"freezetime-{n}"},
            "includesFullState": True, "seriesState": {"games": [game_state(gid, players, team_loadout)]},
            "seriesStateDelta": {"games": [{"id": gid}]}}


def kill(gid: str, n: int, killer: str, victim: str, weapon: str = "operator", rollback: bool = False,
         kxy=(100.0, 200.0), vxy=(400.0, 600.0)) -> dict:
    sign = -1 if rollback else 1
    return {
        "id": f"e{next(_ids)}", "type": f"player-{'!' if rollback else ''}killed-player",
        "actor": {"type": "player", "id": killer,
                  "stateDelta": {"round": {"weaponKills": {weapon: sign}, "firstKill": True}},
                  "state": {"name": killer.upper(), "teamId": ROSTER[killer], "side": SIDES[ROSTER[killer]],
                            "game": {"position": {"x": kxy[0], "y": kxy[1]}}}},
        "target": {"type": "player", "id": victim,
                   "state": {"name": victim.upper(), "teamId": ROSTER[victim], "side": SIDES[ROSTER[victim]],
                             "game": {"position": {"x": vxy[0], "y": vxy[1]}}}},
        "includesFullState": False,
        "seriesStateDelta": {"games": [{"id": gid, "segments": [{"id": f"round-{n}", "type": "round"}]}]},
    }


def won_round(gid: str, n: int, team: str, rollback: bool = False) -> dict:
    return {"id": f"e{next(_ids)}", "type": f"team-{'!' if rollback else ''}won-round",
            "actor": {"type": "team", "id": team, "stateDelta": {"round": {"winType": "opponentEliminated"}}},
            "target": {"type": "round", "id": f"round-{n}"}, "includesFullState": False,
            "seriesStateDelta": {"games": [{"id": gid}]}}


def ended_round(gid: str, n: int, players: dict) -> dict:
    return {"id": f"e{next(_ids)}", "type": "game-ended-round", "actor": {"type": "game", "id": gid},
            "target": {"type": "round", "id": f"round-{n}"}, "includesFullState": True,
            "seriesState": {"games": [game_state(gid, players)]}}


def simple_round(gid, n, t, *, start=None, freeze=None, end=None, kills=(), winner="T1", team_loadout=None):
    """A complete round: start → freeze end (t+30) → kills → win → end."""
    start = start or {}
    freeze = freeze or {}
    out = [env(t, started_round(gid, n, start)), env(t + 30, freeze_end(gid, n, freeze, team_loadout))]
    for i, (k, v, w) in enumerate(kills):
        out.append(env(t + 35 + i * 5, kill(gid, n, k, v, w)))
    out.append(env(t + 80, won_round(gid, n, winner)))
    out.append(env(t + 81, ended_round(gid, n, end or {})))
    return out


def run(envs, valid=None):
    rows, info, stats = process_envelopes(envs, "S1", valid)
    return pd.DataFrame(rows["player_rounds"]), pd.DataFrame(rows["kills"]), info, stats


OP_BUY = {"p1": {"inv": ["classic", "operator"], "money": 900, "loadout": 6000}}
OP_START = {"p1": {"inv": ["classic"], "money": 6000}}


# ── Pipeline: holder detection & sources ────────────────────────────────────
def test_op_holder_bought_and_kill_row():
    envs = [env(0, feed_start(), started_game(G1)),
            *simple_round(G1, 3, 10, start=OP_START, freeze=OP_BUY, kills=[("p1", "p3", "operator")])]
    pr, k, info, _ = run(envs)
    p1 = pr[pr.player_id == "p1"].iloc[0]
    assert p1.has_op_start and p1.op_source == "bought" and p1.spent == 5100
    assert p1.op_kills == 1 and p1.first_kill and p1.first_engagement == "kill"
    assert p1.round_won and p1.side == "attacker" and p1.econ == "full-buy"
    assert pr[pr.player_id == "p3"].iloc[0].first_death
    row = k.iloc[0]
    assert row.weapon == "operator" and row.killer_had_op and row.is_first_kill
    assert row.t_round == pytest.approx(5.0)
    assert (row.killer_nx, row.killer_ny) == pytest.approx((0.1, 0.1))
    assert (row.victim_nx, row.victim_ny) == pytest.approx((0.4, 0.3))
    assert row.distance == pytest.approx(500.0)
    assert info[0]["map"] == "ascent"


def test_op_source_dropped_carried_midround_and_saved():
    envs = [env(0, feed_start(), started_game(G1)),
            # R3: p1 receives a drop (spent < Op cost); T1 loses, p1 survives with the Op → saved
            *simple_round(G1, 3, 0, start={"p1": {"money": 2000}},
                          freeze={"p1": {"inv": ["operator"], "money": 1000}},
                          end={"p1": {"inv": ["operator"], "alive": True}}, winner="T2"),
            # R4: p1 starts with the Op already → carried; p2 picks an Op up mid-round and kills with it
            *simple_round(G1, 4, 100, start={"p1": {"inv": ["operator"], "money": 3000}},
                          freeze={"p1": {"inv": ["operator"], "money": 2000}},
                          kills=[("p2", "p4", "operator")])]
    pr, _, _, _ = run(envs)
    r3 = pr[(pr.round_num == 3) & (pr.player_id == "p1")].iloc[0]
    assert r3.op_source == "dropped" and r3.op_saved and not r3.round_won and r3.has_op_end
    r4 = pr[(pr.round_num == 4)].set_index("player_id")
    assert r4.loc["p1", "op_source"] == "carried"
    assert r4.loc["p2", "op_source"] == "midround" and not r4.loc["p2", "has_op_start"] and r4.loc["p2", "had_op_any"]


def test_dead_player_inventory_is_not_a_save():
    envs = [env(0, feed_start(), started_game(G1)),
            *simple_round(G1, 5, 0, start=OP_START, freeze=OP_BUY,
                          end={"p1": {"inv": ["operator"], "alive": False}},
                          kills=[("p3", "p1", "vandal")], winner="T2")]
    pr, _, _, _ = run(envs)
    p1 = pr[pr.player_id == "p1"].iloc[0]
    assert not p1.op_saved and not p1.has_op_end and p1.deaths == 1 and p1.first_engagement == "death"


# ── Pipeline: rollbacks & sessions ──────────────────────────────────────────
def test_rolled_back_kill_is_removed():
    envs = [env(0, feed_start(), started_game(G1)),
            env(1, started_round(G1, 3, OP_START)), env(30, freeze_end(G1, 3, OP_BUY)),
            env(35, kill(G1, 3, "p1", "p3")),
            env(36, kill(G1, 3, "p1", "p3", rollback=True)),
            env(40, kill(G1, 3, "p2", "p4", weapon="vandal")),
            env(80, won_round(G1, 3, "T1")), env(81, ended_round(G1, 3, {}))]
    pr, k, _, stats = run(envs)
    assert list(k.weapon) == ["vandal"]
    assert pr.set_index("player_id").loc["p1", "op_kills"] == 0
    assert pr.set_index("player_id").loc["p2", "first_kill"]
    assert stats["rollbacks"] == 1


def test_round_rollback_then_replay_keeps_only_replay():
    envs = [env(0, feed_start(), started_game(G1)),
            env(1, started_round(G1, 3, OP_START)), env(30, freeze_end(G1, 3, OP_BUY)),
            env(35, kill(G1, 3, "p1", "p3")),
            # tech pause: GRID unwinds the round in reverse order
            env(50, kill(G1, 3, "p1", "p3", rollback=True),
                freeze_end(G1, 3, OP_BUY, rollback=True), started_round(G1, 3, OP_START, rollback=True)),
            *simple_round(G1, 3, 100, start=OP_START, freeze=OP_BUY, kills=[("p3", "p1", "vandal")], winner="T2")]
    pr, k, _, _ = run(envs)
    assert pr.round_num.nunique() == 1 and len(k) == 1
    assert k.iloc[0].killer_id == "p3" and k.iloc[0].victim_had_op
    assert k.iloc[0].t_round == pytest.approx(5.0)  # timed from the *replayed* freeze end


def test_rolled_back_game_is_dropped():
    envs = [env(0, feed_start(), started_game(G1)),
            env(1, started_round(G1, 1, {})), env(5, started_game(G1, rollback=True)),
            env(10, started_game(G2)),
            *simple_round(G2, 1, 20, kills=[("p1", "p3", "classic")])]
    pr, _, info, _ = run(envs)
    assert set(pr.game_id) == {G2} and [g["game_id"] for g in info] == [G2]
    assert pr.econ.eq("pistol").all()


def test_multi_session_and_validity_filter():
    envs = [env(0, feed_start(), started_game(G1)), *simple_round(G1, 3, 10),
            env(500, feed_start(), started_game(G2)), *simple_round(G2, 3, 510)]
    _, _, info, stats = run(envs, valid={G2: 2})  # G1 (session 1) is invalid
    assert stats["sessions"] == 2 and stats["games_skipped"] == 1
    assert [(g["game_id"], g["session"]) for g in info] == [(G2, 2)]
    # Same game id is rejected if the session does not match
    _, _, info, _ = run(envs, valid={G2: 1})
    assert info == []


def test_agentless_sixth_roster_member_is_dropped(monkeypatch):
    roster = {**ROSTER, "p5": "T1", "p6": "T1", "p7": "T1", "p8": "T1"}  # T1 lists 6 players
    monkeypatch.setattr(__import__(__name__), "ROSTER", roster)
    orig = game_state

    def gs(gid, players, team_loadout=None):
        g = orig(gid, players, team_loadout)
        for t in g["teams"]:
            for p in t["players"]:
                if p["id"] == "p8":
                    p["character"] = {}
        return g

    monkeypatch.setattr(__import__(__name__), "game_state", gs)
    envs = [env(0, feed_start(), started_game(G1)), *simple_round(G1, 3, 0)]
    pr, _, _, _ = run(envs)
    assert "p8" not in set(pr.player_id) and (pr.team_id == "T1").sum() == 5


def test_round_without_winner_is_dropped():
    envs = [env(0, feed_start(), started_game(G1)),
            env(1, started_round(G1, 7, {})), env(30, freeze_end(G1, 7, {})),
            *simple_round(G1, 8, 100)]
    pr, _, _, _ = run(envs)
    assert sorted(pr.round_num.unique()) == [8]


def test_event_log_lifo_and_unmatched():
    log = EventLog()
    a = Rec("player-killed-player", ("p1", "p3", "op"), G1, None, "t1", {"n": 1})
    b = Rec("player-killed-player", ("p1", "p3", "op"), G1, None, "t2", {"n": 2})
    log.apply(a, False)
    log.apply(b, False)
    assert log.apply(Rec("player-killed-player", ("p1", "p3", "op"), G1, None, "t3"), True)
    assert [r.data["n"] for r in log.recs] == [1]  # removed the *latest* match
    assert not log.apply(Rec("player-killed-player", ("x", "y", "z"), G1, None, "t4"), True)
    assert log.unmatched_rollbacks == 1


# ── Helpers ─────────────────────────────────────────────────────────────────
def test_normalise_and_primary_weapon():
    assert normalise(500, 1000, BOUNDS) == pytest.approx((0.5, 0.5))
    assert normalise(-50, 5000, BOUNDS) == (0.0, 1.0)  # clamped
    assert normalise(1, 1, {"min": {"x": 0, "y": 0}, "max": {"x": 0, "y": 10}}) == (None, None)
    assert normalise(None, 1, BOUNDS) == (None, None)
    assert primary_weapon(["classic", "vandal", "operator", "melee"]) == "operator"
    assert primary_weapon(["melee", "spike"]) == ""


def test_econ_buckets():
    assert config.econ_bucket(30_000, 1) == "pistol" and config.econ_bucket(0, 13) == "pistol"
    assert config.econ_bucket(4_999, 2) == "eco"
    assert config.econ_bucket(5_000, 2) == "semi-eco"
    assert config.econ_bucket(15_000, 2) == "semi-buy"
    assert config.econ_bucket(20_000, 25) == "full-buy"
    assert config.econ_bucket(None, 5) == "unknown"


def test_stream_reader_prefilter(tmp_path):
    try:  # Python 3.14+
        from compression import zstd
    except ImportError:  # older Pythons (e.g. a hosted 3.12): same API from the zstandard package
        import zstandard as zstd

    import orjson

    p = tmp_path / "events_S1_grid.jsonl.zst"
    envs = [env(0, feed_start()), env(1, {"id": "x", "type": "game-set-gameClock"}),
            env(2, kill(G1, 3, "p1", "p3", rollback=True))]
    with zstd.open(p, "wb") as fh:
        for e in envs:
            fh.write(orjson.dumps(e) + b"\n")
    kept = list(sr.iter_envelopes(p, keep_types={"grid-started-feed", "player-killed-player"}))
    assert [e["events"][0]["type"] for e in kept] == ["grid-started-feed", "player-!killed-player"]
    assert sr.base_type("player-!killed-player") == "player-killed-player"
    assert sr.is_rollback("series-!started-game") and not sr.is_rollback("series-started-game")


# ── Metrics ─────────────────────────────────────────────────────────────────
def _pr_rows(spec: list[dict]) -> pd.DataFrame:
    base = dict(series_id="S1", game_id=G1, map_name="ascent", player_id="p1", player_name="P1", team_id="T1",
                team_name="Alpha", side="defender", agent="jett", econ="full-buy", has_op_start=False,
                has_sniper_start=False, op_source="none", round_won=False, op_saved=False, kills=0, deaths=0,
                op_kills=0, first_kill=False, first_death=False, first_engagement="", first_engagement_t=None,
                money_after_buy=500)
    return pd.DataFrame([{**base, **s} for s in spec])


def test_metrics_empty_and_no_op_samples():
    empty = _pr_rows([{"round_num": 3}]).iloc[0:0]
    assert om.op_usage(empty)["op_rate"] is None
    d = om.op_duels(_pr_rows([{"round_num": 3}]))
    assert d["op_rounds"] == 0 and d["op_kpr"] is None and d["opening_win_rate"] is None
    e = om.op_economy(_pr_rows([{"round_num": 3}]))
    assert e["save_rate"] is None and e["rebuy_rate"] is None
    assert om.op_timing(pd.DataFrame(columns=["t_round"]))["median_s"] is None
    assert om.hotspots(pd.DataFrame(columns=["a", "b"]), "a", "b") == []
    assert om.wilson(0, 0) is None


def test_duels_economy_and_rebuys():
    pr = _pr_rows([
        {"round_num": 3, "has_op_start": True, "op_kills": 2, "kills": 2, "first_kill": True,
         "first_engagement": "kill", "first_engagement_t": 4.0, "round_won": True},
        {"round_num": 4, "has_op_start": True, "deaths": 1, "first_death": True, "first_engagement": "death",
         "first_engagement_t": 10.0},
        {"round_num": 5, "has_op_start": True, "op_saved": True},  # lost, saved
        {"round_num": 6, "has_op_start": False, "econ": "full-buy", "round_won": True},
        # Death on round 12 must not count as a rebuy opportunity (half boundary)
        {"round_num": 12, "has_op_start": True, "deaths": 1},
        {"round_num": 13, "has_op_start": False, "econ": "pistol"},
    ])
    d = om.op_duels(pr)
    assert d["op_rounds"] == 4 and d["op_kills"] == 2 and d["op_deaths"] == 2
    assert d["opening_win_rate"] == 0.5 and d["multikill_rounds"] == 1
    assert d["first_contact_median_t"] == pytest.approx(7.0)
    assert d["non_op_fullbuy_win_rate"] == 1.0
    e = om.op_economy(pr)
    assert e["lost_op_rounds"] == 3 and e["saved"] == 1 and e["save_rate"] == pytest.approx(1 / 3)
    assert e["rebuy_opportunities"] == 1 and e["rebuys"] == 1  # died R4 → Op again R5
    u = om.op_usage(pr)
    assert u["op_rounds"] == 4 and u["op_rate"] == pytest.approx(4 / 6)
    assert set(u["by_phase"]["phase"]) == {"gun", "pistol"}


def test_timing_hotspots_and_utility_setup():
    k = pd.DataFrame({
        "event_id": ["k1", "k2", "k3"], "game_id": [G1] * 3, "round_num": [3, 4, 5], "killer_id": ["p1"] * 3,
        "t_round": [5.0, 15.0, 70.0], "killer_nx": [0.1, 0.15, 0.9], "killer_ny": [0.9, 0.95, 0.1],
        "occurred_at": pd.to_datetime([T0, T0, T0], utc=True),
    })
    t = om.op_timing(k)
    assert t["n"] == 3 and t["early_share"] == pytest.approx(2 / 3) and t["late_share"] == pytest.approx(1 / 3)
    hs = om.hotspots(k, "killer_nx", "killer_ny")
    assert hs[0] == {"zone": "A1", "count": 2, "share": pytest.approx(2 / 3)}
    assert om.zone_label(0.99, 0.01) == "C3"
    casts = pd.DataFrame({"game_id": [G1, G1], "round_num": [3, 4], "player_id": ["p1", "p1"],
                          "occurred_at": pd.to_datetime([T0 - timedelta(seconds=2), T0 - timedelta(seconds=30)], utc=True),
                          "ability": ["tailwind", "updraft"]})
    s = om.utility_setup(k, casts)
    assert s["with_setup"] == 1 and s["top_abilities"][0]["ability"] == "tailwind"


def _synthetic_dataset() -> om.Dataset:
    """Run a small synthetic game through the real pipeline and wrap it as a Dataset."""
    envs = [env(0, feed_start(), started_game(G1))]
    for i, n in enumerate(range(3, 9)):
        has = n % 2 == 1
        envs += simple_round(G1, n, 100 * i, start=OP_START if has else {}, freeze=OP_BUY if has else {},
                             kills=[("p1", "p3", "operator" if has else "vandal")])
    rows, info, _ = process_envelopes(envs, "S1", None)
    games = pd.DataFrame([{"series_id": "S1", "game_id": G1, "map_name": "ascent", "low_rate_positions": False}])
    return om.Dataset(games, pd.DataFrame(rows["player_rounds"]), pd.DataFrame(rows["kills"]), pd.DataFrame())


def test_profile_leaderboard_and_brief():
    ds = _synthetic_dataset()
    prof = om.player_profile(ds, "p1")
    assert prof["usage"]["op_rounds"] == 3 and prof["duels"]["op_kills"] == 3
    assert prof["timing"]["median_s"] == pytest.approx(5.0)
    assert om.team_op_rounds_rate(ds.player_rounds, "T1") == pytest.approx(0.5)
    share = om.team_op_share(ds.player_rounds, "T1")
    assert share.iloc[0]["player_id"] == "p1" and share.iloc[0]["share_of_team_ops"] == 1.0
    lb = om.leaderboard(ds.player_rounds, min_op_rounds=1)
    assert list(lb["player_id"]) == ["p1"] and lb.iloc[0]["opening_win_rate"] == 1.0
    b = brief_gen.generate_brief(ds, "p1", map_name="ascent", side="attacker")
    md = b["markdown"]
    assert md.startswith("# Pre-Match Scouting Brief: P1 (Alpha)")
    assert "Op rate" in md and "How to play against it" in md and len(md.splitlines()) < 60
    assert b["kpis"]["opening_win_rate"] == 1.0 and b["recommendations"]
    # Player with no Op rounds still gets a sensible brief
    b3 = brief_gen.generate_brief(ds, "p3")
    assert b3["sample"]["op_rounds"] == 0 and "No Operator sample" in b3["recommendations"][0]
    # Filter that matches nothing must not crash
    assert brief_gen.generate_brief(ds, "p1", map_name="bind")["sample"]["rounds"] == 0


def test_date_filter_round_refs_and_team_brief():
    ds = _synthetic_dataset()
    assert om.filter_since(ds, None) is ds
    ds.games = ds.games.assign(scheduled_start=T0)
    assert om.filter_since(ds, "2100-01-01").player_rounds.empty
    assert len(om.filter_since(ds, "2000-01-01").player_rounds) == len(ds.player_rounds)

    brief = brief_gen.generate_brief(ds, "p1")
    assert any(t.get("evidence") for t in brief["tendencies"])
    assert "Review:" in brief["markdown"]

    team = team_brief.generate_team_brief(ds, "T1", map_name="ascent")
    assert "## On attack" in team["markdown"] and team["rounds"] > 0
    assert "No rounds in this filter." in team["markdown"]  # T1 never defends here


def test_league_percentiles_need_enough_peers():
    rows = []
    for i in range(12):  # player i starts i of 30 rounds... offset so all qualify
        rows += [{"player_id": f"x{i}", "has_op_start": r < 20 + i // 2, "round_won": True,
                  "first_kill": r < i, "first_death": False, "op_saved": False} for r in range(40)]
    pr = pd.DataFrame(rows)
    top = om.league_percentiles(pr, "x11")
    assert top["opening_involvement"] == 100 and "save_rate" not in top  # no lost rounds
    assert om.league_percentiles(pr, "x11", min_peers=50) == {}


# ── Map zones (synthetic two-corridor map) ──────────────────────────────────
def _corridor_map():
    """Two vertical corridors joined at the top, separated by a wall.

    Left corridor x∈[.10,.20], right x∈[.30,.40], connector y∈[.80,.90].
    Sites at the bottom of each corridor, attackers spawn in the connector,
    defenders stand mid-way down the right corridor.
    """
    import numpy as np

    rng = np.random.default_rng(0)

    def box(x0, x1, y0, y1, n):
        return pd.DataFrame({"nx": rng.uniform(x0, x1, n), "ny": rng.uniform(y0, y1, n)})

    pos = pd.concat([box(.10, .20, .10, .90, 3000), box(.30, .40, .10, .90, 3000), box(.10, .40, .80, .90, 1500)])
    plants = pd.concat([box(.12, .18, .12, .18, 30), box(.32, .38, .12, .18, 30)]).assign(map_name="corr")
    freeze = pd.concat([box(.22, .28, .82, .88, 50).assign(side="attacker"),
                        box(.32, .38, .47, .53, 50).assign(side="defender")])
    return pos, plants, freeze


def test_zone_model_follows_walkable_paths():
    from src.analytics import map_zones as mz

    pos, plants, freeze = _corridor_map()
    m = mz.build_zone_model("corr", pos, plants, freeze)
    assert m is not None and [s["name"] for s in m.sites] == ["Site 1", "Site 2"]
    assert m.sites[0]["nx"] < 0.25 < m.sites[1]["nx"]
    assert m.label(0.15, 0.15) == "Site 1" and m.label(0.35, 0.15) == "Site 2"
    assert m.label(0.25, 0.85) == "Attacker Spawn" and m.label(0.35, 0.5) == "Defender Spawn"
    # Left corridor, level with the defender spawn: straight-line nearest is the defender
    # spawn through the wall; walking distance says it belongs to the left side.
    assert m.label(0.19, 0.5) != "Defender Spawn"
    assert m.label(0.19, 0.5).startswith("Site 1")
    assert m.label(float("nan"), 0.5) is None
    assert {z["name"] for z in m.zone_centres()} == set(m.names)
    assert not m.walk[mz.to_cell(0.25, 0.4)]  # the wall is not walkable


def test_zone_site_names_and_polygon_override(tmp_path):
    from src.analytics import map_zones as mz

    pos, plants, freeze = _corridor_map()
    m = mz.build_zone_model("corr", pos, plants, freeze)
    path = tmp_path / "callouts.json"
    mz.save_site_names("corr", m.sites, ["A", ""], path)  # blank keeps the default name
    callouts = mz.load_callouts(path)
    callouts["maps"]["corr"]["polygons"] = [{"name": "Heaven", "points": [[.3, .6], [.4, .6], [.4, .7], [.3, .7]]}]
    m2 = mz.build_zone_model("corr", pos, plants, freeze, callouts)
    assert m2.label(0.15, 0.15) == "A Site" and m2.label(0.35, 0.15) == "Site 2"
    assert "A Main" in m2.names or "A Defender side" in m2.names
    assert m2.label(0.35, 0.65) == "Heaven"
    # Too few plants → no model (callers fall back to the grid)
    assert mz.build_zone_model("corr", pos, plants.head(5), freeze) is None
    assert mz.load_callouts(tmp_path / "missing.json") == {"maps": {}}


def test_hotspots_use_zone_models_and_prefix_maps():
    from src.analytics import map_zones as mz

    pos, plants, freeze = _corridor_map()
    zones = {"corr": mz.build_zone_model("corr", pos, plants, freeze)}
    k = pd.DataFrame({"map_name": ["corr"] * 3, "killer_nx": [.15, .16, .35], "killer_ny": [.15, .14, .15]})
    hs = om.hotspots(k, "killer_nx", "killer_ny", zones=zones)
    assert hs[0] == {"zone": "Site 1", "count": 2, "share": pytest.approx(2 / 3)}
    both = pd.concat([k, k.assign(map_name="other")])
    labels = om.label_zones(both, "killer_nx", "killer_ny", zones)
    assert labels.iloc[0] == "Corr · Site 1" and labels.iloc[3].startswith("Other · ")  # grid fallback
    assert om.hotspots(k, "killer_nx", "killer_ny")[0]["zone"] == "A3"  # no models → grid


# ── Setup-spot checkpoints ──────────────────────────────────────────────────
def test_checkpoint_positions_fresh_held_moving_and_dead():
    from src.pipeline.build_dataset import checkpoint_positions

    s = [(1.0, 0.0, 0.0), (4.5, 100.0, 0.0), (9.0, 100.0, 0.0)]
    cp = checkpoint_positions(s, None)
    assert cp[5] == (100.0, 0.0, 0.5) and cp[10] == (100.0, 0.0, 1.0) and 20 not in cp  # 11 s stale, nothing after
    held = checkpoint_positions([(1.0, 0.0, 0.0), (8.0, 50.0, 0.0)], None)
    assert held[5] == (0.0, 0.0, 4.0)  # stale, but stood still until the next sample
    assert 5 not in checkpoint_positions([(1.0, 0.0, 0.0), (8.0, 900.0, 0.0)], None)  # moved 9 m: unknown
    dead = checkpoint_positions(s, death_t=7.0)
    assert 5 in dead and 10 not in dead and 20 not in dead


def pos_event(gid: str, positions: dict[str, tuple[float, float]]) -> dict:
    """A non-full event whose partial state carries player positions (like an ability cast)."""
    teams = [{"id": tid, "players": [{"id": pid, "position": {"x": x, "y": y}}
                                     for pid, (x, y) in positions.items() if ROSTER[pid] == tid]} for tid in ("T1", "T2")]
    return {"id": f"e{next(_ids)}", "type": "player-used-ability", "includesFullState": False,
            "actor": {"type": "player", "id": "p2"}, "target": {"type": "ability", "id": "updraft"},
            "seriesState": {"games": [{"id": gid, "teams": teams}]}, "seriesStateDelta": {"games": [{"id": gid}]}}


def test_setup_checkpoints_in_pipeline_ignore_rolled_back_attempt():
    envs = [env(0, feed_start(), started_game(G1)),
            env(1, started_round(G1, 3, OP_START)), env(30, freeze_end(G1, 3, OP_BUY)),
            env(34, pos_event(G1, {"p1": (900.0, 1900.0)})),  # from the attempt that gets rolled back
            env(50, freeze_end(G1, 3, OP_BUY, rollback=True), started_round(G1, 3, OP_START, rollback=True)),
            env(100, started_round(G1, 3, OP_START)), env(130, freeze_end(G1, 3, OP_BUY)),
            env(135, kill(G1, 3, "p1", "p3", kxy=(100.0, 200.0), vxy=(400.0, 600.0))),
            env(139, pos_event(G1, {"p1": (300.0, 300.0), "p4": (500.0, 500.0)})),
            env(180, won_round(G1, 3, "T1")), env(181, ended_round(G1, 3, {}))]
    pr, _, _, _ = run(envs)
    p = pr.set_index("player_id")
    assert (p.loc["p1", "pos5_x"], p.loc["p1", "pos5_y"]) == (100.0, 200.0)  # replay, not the rolled-back sample
    assert (p.loc["p1", "pos10_x"], p.loc["p1", "pos10_age"]) == (300.0, 1.0)
    assert p.loc["p1", "pos5_nx"] == pytest.approx(0.1) and p.loc["p1", "pos5_ny"] == pytest.approx(0.1)
    assert p.loc["p3", "pos5_x"] == 400.0 and pd.isna(p.loc["p3", "pos10_x"])  # died at 5 s
    assert pd.isna(p.loc["p1", "pos20_x"])  # nothing fresh near 20 s


def test_setup_spots_tables():
    from src.analytics import map_zones as mz, setups

    pos, plants, freeze = _corridor_map()
    zones = {"corr": mz.build_zone_model("corr", pos, plants, freeze)}
    pr = pd.DataFrame({
        "map_name": "corr", "side": ["defender"] * 4 + ["attacker"],
        "has_op_start": [True, True, True, False, True], "round_won": [True, False, True, True, False],
        "op_kills": [1, 0, 2, 0, 0],
        "pos10_nx": [.15, .16, .35, .15, .25], "pos10_ny": [.15, .14, .15, .15, .85],
    })
    t = setups.setup_spots(pr[pr.side == "defender"], "10s", zones)
    assert t.iloc[0].to_dict() == {"zone": "Site 1", "rounds": 2, "share": pytest.approx(2 / 3),
                                   "win_rate": 0.5, "op_kills": 1}
    summ = setups.setup_summary(pr, zones)
    assert summ["defender"]["zone"] == "Site 1" and summ["defender"]["n"] == 3
    assert summ["attacker"]["zone"] == "Attacker Spawn" and summ["attacker"]["second"] is None
    assert setups.setup_spots(pr.iloc[0:0], "10s", zones).empty


# ── League baselines and VOD timestamps ─────────────────────────────────────
def test_league_baselines_median_spread_and_kill_timing():
    rows, kills = [], []
    for i in range(12):  # x0..x11: x_i opens i of 30 Op rounds, wins half, gets i Op kills at 2*i s
        rows += [{"player_id": f"x{i}", "has_op_start": r < 30, "round_won": r % 2 == 0, "first_kill": r < i,
                  "first_death": False, "op_saved": r == 1, "op_kills": int(r < i)} for r in range(40)]
        kills += [{"killer_id": f"x{i}", "t_round": 2.0 * i} for _ in range(i)]
    pr, k = pd.DataFrame(rows), pd.DataFrame(kills)
    b = om.league_baselines(pr, "x11", k)
    inv = b["opening_involvement"]
    assert inv["value"] == pytest.approx(11 / 30) and inv["pct"] == 100 and inv["peers"] == 11
    assert inv["median"] == pytest.approx(5 / 30) and inv["p25"] < inv["median"] < inv["p75"]
    assert b["op_rate"]["value"] == pytest.approx(0.75) and b["op_rate"]["pct"] == 0  # everyone ties
    assert b["op_kpr"]["value"] == pytest.approx(11 / 30)
    # Timing needs MIN_SAMPLE kills per peer: only x8..x10 qualify → too few peers
    assert "median_kill_t" not in b
    timing = om.league_baselines(pr, "x11", k, min_peers=3)["median_kill_t"]
    assert timing["value"] == 22.0 and timing["median"] == 18.0 and timing["pct"] == 100
    assert om.league_percentiles(pr, "x11")["opening_involvement"] == 100
    assert om.league_baselines(pr.assign(has_op_start=False), "x11") == {}
    assert "League median 17%; higher than 100% of 11 Op players." in brief_gen.vs_league(b, "opening_involvement")


def test_vod_time_parsing_links_and_resolution(tmp_path):
    from src.analytics import vods

    assert vods.parse_hms("1:02:03") == 3723 and vods.parse_hms("62:03") == 3723
    assert vods.parse_hms("3723") == 3723 and vods.parse_hms("1h2m3s") == 3723 and vods.parse_hms("2m") == 120
    assert vods.parse_hms("") is None and vods.parse_hms("soon") is None and vods.parse_hms("1:xx") is None
    assert vods.video_link("https://www.youtube.com/watch?v=abc&t=9", 75.9) == "https://www.youtube.com/watch?v=abc&t=75s"
    assert vods.video_link("https://youtu.be/abc", 5) == "https://youtu.be/abc?t=5s"
    assert vods.video_link("https://www.twitch.tv/videos/123", 3723) == "https://www.twitch.tv/videos/123?t=1h2m3s"
    assert vods.video_link("https://example.com/v.mp4", 10) == "https://example.com/v.mp4"

    path = tmp_path / "vods.json"
    vods.save_anchor("S1", "g1", 1, pd.Timestamp(T0), 600, "https://youtu.be/series", whole_series=True, path=path)
    a = vods.load_vods(path)
    later = pd.Timestamp(T0) + pd.Timedelta(seconds=90)
    assert vods.resolve(a, "S1", "g2", later) == ("https://youtu.be/series?t=690s", 690.0)  # series anchor covers g2
    vods.save_anchor("S1", "g2", 4, pd.Timestamp(T0), 30, "https://youtu.be/map2", path=path)
    a = vods.load_vods(path)
    assert vods.resolve(a, "S1", "g2", later)[1] == 120.0  # the map's own anchor wins
    assert vods.resolve(a, "S1", "g2", pd.Timestamp(T0) - pd.Timedelta(minutes=5)) is None  # before the video starts
    assert vods.resolve(a, "S2", "g9", later) is None
    vods.remove_anchor("game:g2", path=path)
    assert set(vods.load_vods(path)) == {"series:S1"}
    assert vods.load_vods(tmp_path / "missing.json") == {}


def test_round_refs_map_clock_and_vod_links():
    from src.analytics import vods

    ds = _synthetic_dataset()
    pr = ds.player_rounds
    map_start = pr["round_start_at"].min()
    ds.games = ds.games.assign(map_start_at=map_start, scheduled_start=T0, team1_id="T1", team1_name="Alpha",
                               team2_id="T2", team2_name="Bravo")
    r5 = pr[(pr["round_num"] == 5) & (pr["player_id"] == "p1")]
    expect = (r5["round_start_at"].iloc[0] - map_start).total_seconds() - vods.LEAD_S
    refs = om.round_refs(r5, ds.games, "T1")
    assert refs == [f"2026-01-01 vs Bravo · Ascent R5 · map {om._clock(expect)} (series S1)"]
    # Kill rows point at the kill, not the barriers
    k5 = ds.kills[ds.kills["round_num"] == 5]
    kill_off = (k5["occurred_at"].iloc[0] - map_start).total_seconds() - vods.LEAD_S
    assert f"map {om._clock(kill_off)}" in om.round_refs(k5, ds.games, "T1")[0]
    anchors = {"game:" + G1: {"series_id": "S1", "game_id": G1, "round": 1, "utc": map_start.isoformat(),
                              "video_s": 100.0, "url": "https://youtu.be/x"}}
    linked = om.round_refs(r5, ds.games, "T1", anchors)[0]
    assert linked.endswith(f"· [VOD {om._clock(100 + expect)}](https://youtu.be/x?t={int(100 + expect)}s)")
    # Without timing columns the ref still works
    assert om.round_refs(r5[["game_id", "round_num"]], ds.games, "T1") == ["2026-01-01 vs Bravo · Ascent R5 (series S1)"]
    ds.vods = anchors
    b = brief_gen.generate_brief(ds, "p1")
    assert any("[VOD " in e for t in b["tendencies"] for e in t.get("evidence", []))


# ── Utility placement ───────────────────────────────────────────────────────
def _utility_dataset():
    """Corridor map (10000 cm square), team T1 on defense for 4 rounds, plus a league of T2 Cyphers."""
    from src.analytics import map_zones as mz

    pos, plants, freeze = _corridor_map()
    zones = {"corr": mz.build_zone_model("corr", pos, plants, freeze)}
    pr, casts = [], []

    def cast(pid, rnd, ability, nx, ny, t, view=(0.0, -1.0), agent="cypher"):
        casts.append({"series_id": "S1", "game_id": "g1", "map_name": "corr", "round_num": rnd, "player_id": pid,
                      "grid_event_id": f"c{len(casts)}", "occurred_at": pd.Timestamp(T0) + pd.Timedelta(minutes=rnd, seconds=t),
                      "t_round": t, "side": "defender", "agent": agent, "ability": ability, "slot": "ABILITY_1",
                      "has_op_start": False, "quality": "ok", "x": nx * 10000, "y": ny * 10000, "z": 0.0,
                      "nx": nx, "ny": ny, "view_x": view[0], "view_y": view[1], "view_z": 0.0})

    for rnd in range(1, 5):
        for pid, team, agent in (("p1", "T1", "cypher"), ("q1", "T2", "cypher"), ("q2", "T2", "cypher")):
            pr.append({"series_id": "S1", "game_id": "g1", "map_name": "corr", "round_num": rnd, "player_id": pid,
                       "player_name": pid.upper(), "team_id": team, "team_name": team, "side": "defender",
                       "agent": agent, "round_won": rnd % 2 == 1, "has_op_start": False, "econ": "full-buy"})
        if rnd <= 3:  # the same trapwire spot three times (within a metre), aimed down the corridor
            cast("p1", rnd, "trapwire", 0.35 + 0.0001 * rnd, 0.50, 5.0 + rnd)
            cast("p1", rnd, "high-gear", 0.15, 0.50, 2.0)  # movement: never a setup
        else:
            cast("p1", rnd, "trapwire", 0.15, 0.30, 9.0)  # somewhere else entirely
        cast("p1", rnd, "spycam", 0.15, 0.50, -10.0, view=(1.0, 0.0))  # buy phase, aimed at the wall
        cast("q1", rnd, "trapwire", 0.36, 0.60, 30.0)
        if rnd <= 2:
            cast("q2", rnd, "trapwire", 0.36, 0.60, 40.0)
    games = pd.DataFrame([{"series_id": "S1", "game_id": "g1", "map_name": "corr", "scheduled_start": T0,
                           "team1_id": "T1", "team1_name": "T1", "team2_id": "T2", "team2_name": "T2",
                           "bounds_min_x": 0.0, "bounds_max_x": 10000.0, "bounds_min_y": 0.0, "bounds_max_y": 10000.0}])
    return om.Dataset(games, pd.DataFrame(pr), pd.DataFrame(columns=["game_id", "weapon"]), pd.DataFrame(casts),
                      zones=zones)


def test_utility_aim_estimate_stops_at_walls_and_buy_phase_is_spawn():
    from src.analytics import utility as ut

    ds = _utility_dataset()
    c = ut.label_casts(ut.prepare_casts(ds), ds.zones)
    down = c[(c["ability"] == "trapwire") & (c["round_num"] == 1)].iloc[0]
    assert down["tx"] == pytest.approx(0.35, abs=0.01) and down["ty"] == pytest.approx(0.25, abs=0.01)  # 25 m range
    assert down["toward"] == ds.zones["corr"].label(down["tx"], down["ty"])
    cam = c[c["ability"] == "spycam"].iloc[0]
    assert cam["zone"] == f"{ds.zones['corr'].label(0.15, 0.5)} (behind barrier)" and cam["phase"] == "buy phase"
    assert 0.15 < cam["tx"] < 0.24  # aimed right, stopped by the wall (x 0.20–0.30) before crossing it
    assert c.loc[c["ability"] == "high-gear", "toward"].isna().all()  # movement: no aim estimate
    assert ut.aim_target({**down.to_dict(), "ability": "sky-smoke"}, ds.zones["corr"]) is None  # placed from the map


def test_utility_lineups_usage_and_league():
    from src.analytics import utility as ut

    ds = _utility_dataset()
    u = ut.team_utility(ds, "T1", "corr", "defender")
    lu = u["lineups"]
    assert list(lu["ability"]) == ["spycam", "trapwire"]  # high-gear excluded; the round-4 trapwire is alone
    trap = lu[lu["ability"] == "trapwire"].iloc[0]
    assert (trap["rounds"], trap["of_rounds"], trap["median_t"]) == (3, 4, 7.0)
    assert trap["round_win_rate"] == pytest.approx(2 / 3) and len(trap["rows"]) == 3
    assert ut.lineup_text(trap).startswith("P1 (Cypher) Trapwire from ") and "7s in: 3 of 4 rounds (75%)" in ut.lineup_text(trap)

    c = ut.label_casts(ut.prepare_casts(ds), ds.zones)
    pr = om.filter_rounds(ds.player_rounds, team_id="T1")
    us = ut.usage_table(c[c["player_id"] == "p1"], pr, c, ds.player_rounds, min_rounds=1, min_peers=2)
    row = us[us["ability"] == "trapwire"].iloc[0]
    assert row["use_rate"] == 1.0 and row["first_cast_s"] == pytest.approx(7.5)
    assert row["league_use_rate"] == pytest.approx(0.75) and row["league_first_cast_s"] == pytest.approx(35.0)
    assert row["league_peers"] == 2
    assert pd.isna(us[us["ability"] == "spycam"].iloc[0]["league_use_rate"])  # no peer uses spycam

    lines = ut.brief_lines(ds, "T1", "corr", "defender")
    assert any("Trapwire" in line and "Review: " in line for line in lines)
    assert ut.team_utility(ds, "T9", "corr", "defender")["lineups"].empty
    md = team_brief.generate_team_brief(ds, "T1", map_name="corr")["markdown"]
    assert "### Utility on defense" in md and "Spycam from " in md and "(behind barrier)" in md
