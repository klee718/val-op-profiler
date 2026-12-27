"""The synthetic demo league must look like pipeline output to every tab of the app."""
from __future__ import annotations

import pytest

from src.analytics import brief_gen, map_zones as mz, op_metrics as om, utility as ut
from src.demo import make_demo
from src.pipeline import schemas


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    out = tmp_path_factory.mktemp("demo")
    tables = make_demo.simulate(seed=3, series_per_team=3)
    for name, df in tables.items():
        df.to_parquet(out / f"{name}.parquet", index=False)
    return out, tables


@pytest.mark.parametrize("table,row", [("games", schemas.GameRow), ("player_rounds", schemas.PlayerRoundRow),
                                       ("kills", schemas.KillRow), ("casts", schemas.AbilityCastRow),
                                       ("plants", schemas.PlantRow)])
def test_demo_columns_match_pipeline_schema(demo, table, row):
    _, tables = demo
    assert list(tables[table].columns) == list(row.model_fields)


def test_demo_rounds_are_consistent(demo):
    _, t = demo
    pr = t["player_rounds"]
    assert (pr.groupby(["game_id", "round_num"]).size() == 10).all()
    wins = pr[pr["round_won"]].groupby(["game_id", "round_num"])["team_id"].nunique()
    assert (wins == 1).all()  # exactly one winning team per round
    g = t["games"].set_index("game_id")
    last = pr.groupby("game_id")["round_num"].max()
    assert (g.loc[last.index, "rounds_played"] == last).all()
    k = t["kills"]
    assert (k["killer_team_id"] != k["victim_team_id"]).all()


def test_demo_runs_through_the_analytics(demo):
    out, t = demo
    ds = om.load_dataset(out, use_meta_names=False)
    ds.zones = mz.build_zone_models(ds.player_rounds, ds.kills, ds.casts, ds.plants, callouts={"maps": {}})
    assert set(ds.zones) == set(make_demo.MAPS)
    pr = ds.player_rounds
    op_player = pr[pr["has_op_start"]].groupby("player_id").size().idxmax()
    brief = brief_gen.generate_brief(ds, op_player)
    assert brief["tendencies"] and brief["markdown"].startswith("#")
    team = pr.loc[pr["player_id"] == op_player, "team_id"].iloc[0]
    u = ut.team_utility(ds, team, "meridian", "defender", ut.prepare_casts(ds))
    assert not u["lineups"].empty  # the planted repeated setups are found
