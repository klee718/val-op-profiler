"""Pydantic v2 row models for the processed (derived, gitignored) tables.

Every row written to ``data/processed/*.parquet`` is validated against one of
these models, so analytics code can rely on column names and types.
All IDs are strings (GRID convention); timestamps are UTC.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Side = Literal["attacker", "defender", "unknown"]
OpSource = Literal["none", "bought", "carried", "dropped", "midround"]


class _Row(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class GameRow(_Row):
    """One VALORANT map (GRID *game*) that passed validity filtering."""

    series_id: str
    session: int = 1
    game_id: str
    game_number: int | None = None
    event: str = ""
    stage: str = ""
    scheduled_start: datetime | None = None
    map_name: str
    bounds_min_x: float | None = None
    bounds_min_y: float | None = None
    bounds_max_x: float | None = None
    bounds_max_y: float | None = None
    team1_id: str = ""
    team1_name: str = ""
    team2_id: str = ""
    team2_name: str = ""
    winner_team_id: str = ""
    rounds_played: int = 0
    low_rate_positions: bool = False


class PlayerRoundRow(_Row):
    """One player in one round: buy, Op status, outcome. The core fact table."""

    series_id: str
    game_id: str
    map_name: str
    round_num: int = Field(ge=1)
    player_id: str
    player_name: str
    team_id: str
    team_name: str
    opponent_team_id: str = ""
    side: Side
    round_start_at: datetime | None = None  # UTC moment barriers dropped (VOD sync)
    agent: str = ""
    # Economy (end of buy phase unless stated)
    money_start: int | None = None  # credits at round start (pre-buy)
    money_after_buy: int | None = None
    spent: int | None = None
    loadout_value: int | None = None
    team_loadout_value: int | None = None
    enemy_loadout_value: int | None = None
    econ: str = "unknown"
    enemy_econ: str = "unknown"
    # Weapon status
    primary_weapon: str = ""
    has_op_start: bool = False  # holds an Operator when freeze time ends
    op_source: OpSource = "none"
    has_sniper_start: bool = False
    sniper_weapon: str = ""
    had_op_any: bool = False  # start OR acquired mid-round OR killed with it
    # Outcome
    round_won: bool = False
    win_type: str = ""
    alive_end: bool = True
    has_op_end: bool = False  # alive with an Operator in inventory at round end
    op_saved: bool = False  # lost round, survived with the Op
    kills: int = 0
    deaths: int = 0
    op_kills: int = 0
    sniper_kills: int = 0
    op_damage_events: int = 0
    first_kill: bool = False
    first_death: bool = False
    first_engagement: Literal["", "kill", "death"] = ""
    first_engagement_t: float | None = None
    # Position at round start (true spawn point), cm and normalised to map.bounds
    start_x: float | None = None
    start_y: float | None = None
    start_nx: float | None = None
    start_ny: float | None = None
    # Position when freeze time ends (end of buy phase: barrier setup), cm and normalised
    freeze_x: float | None = None
    freeze_y: float | None = None
    freeze_nx: float | None = None
    freeze_ny: float | None = None
    # Latest observed position 5/10/20 s after freeze time (setup spots); age = seconds since observed
    pos5_x: float | None = None
    pos5_y: float | None = None
    pos5_nx: float | None = None
    pos5_ny: float | None = None
    pos5_age: float | None = None
    pos10_x: float | None = None
    pos10_y: float | None = None
    pos10_nx: float | None = None
    pos10_ny: float | None = None
    pos10_age: float | None = None
    pos20_x: float | None = None
    pos20_y: float | None = None
    pos20_nx: float | None = None
    pos20_ny: float | None = None
    pos20_age: float | None = None


class KillRow(_Row):
    """One committed (not rolled-back) ``player-killed-player`` event: an engagement."""

    series_id: str
    game_id: str
    map_name: str
    round_num: int
    event_id: str
    occurred_at: datetime
    t_round: float | None = None  # seconds since freeze time ended
    killer_id: str
    killer_name: str = ""
    killer_team_id: str = ""
    killer_side: Side = "unknown"
    victim_id: str
    victim_name: str = ""
    victim_team_id: str = ""
    victim_side: Side = "unknown"
    weapon: str = ""
    is_first_kill: bool = False
    killer_had_op: bool = False  # killer held an Op this round (start or acquired)
    victim_had_op: bool = False  # victim started the round with an Op
    killer_x: float | None = None
    killer_y: float | None = None
    victim_x: float | None = None
    victim_y: float | None = None
    killer_nx: float | None = None  # normalised to [0,1] by map.bounds
    killer_ny: float | None = None
    victim_nx: float | None = None
    victim_ny: float | None = None
    distance: float | None = None  # killer→victim, cm (2D)


class AbilityCastRow(_Row):
    """A GRID ``player-used-ability`` event joined to its supplement cast."""

    series_id: str
    game_id: str
    map_name: str
    round_num: int
    grid_event_id: str
    occurred_at: datetime
    t_round: float | None = None
    player_id: str
    side: Side = "unknown"
    agent: str = ""
    ability: str = ""
    slot: str = ""
    has_op_start: bool = False
    quality: str = ""
    x: float | None = None
    y: float | None = None
    z: float | None = None
    nx: float | None = None
    ny: float | None = None
    view_x: float | None = None
    view_y: float | None = None
    view_z: float | None = None


class PlantRow(_Row):
    """A committed ``player-completed-plantBomb``: where the spike went down."""

    series_id: str
    game_id: str
    map_name: str
    round_num: int
    occurred_at: datetime
    t_round: float | None = None
    player_id: str
    team_id: str = ""
    x: float | None = None
    y: float | None = None
    nx: float | None = None
    ny: float | None = None
