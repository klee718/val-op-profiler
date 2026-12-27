"""Central configuration: data-path resolution and domain constants.

The licensed GRID data is NEVER copied into this project. It is read in place
from a local clone of the starter repo, located via ``STL_DATA_DIR``.
"""

from __future__ import annotations

import os
from pathlib import Path

# ── Paths ────────────────────────────────────────────────────────────────────
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = "/home/klee/Documents/GitHub/stl-hackathon-2026-grid-starter"

# Derived artefacts go here. ``data/`` is gitignored (derived data is licensed too).
PROCESSED_DIR = Path(os.environ.get("VALOP_PROCESSED_DIR", PROJECT_ROOT / "data" / "processed"))


def data_dir() -> Path:
    """Resolve the read-only starter-repo clone (``STL_DATA_DIR`` env var wins)."""
    return Path(os.environ.get("STL_DATA_DIR", DEFAULT_DATA_DIR)).expanduser().resolve()


def feed_path(series_id: str | int) -> Path:
    return data_dir() / "val" / f"events_{series_id}_grid.jsonl.zst"


def supplement_path(series_id: str | int) -> Path:
    return data_dir() / "val-ability-supplements" / f"{series_id}.jsonl.zst"


def meta_path(name: str) -> Path:
    return data_dir() / "meta" / f"{name}.csv"


def series_index_path() -> Path:
    return data_dir() / "val" / "series.csv"


# ── Data caveats (from the starter repo README / AGENTS.md) ─────────────────
#: GRID-invalidated series: only a rolled-back game start, no match data.
INVALID_SERIES: frozenset[str] = frozenset({"2855902"})
#: Files containing two ``grid-started-feed`` → ``grid-ended-feed`` sessions.
MULTI_SESSION_SERIES: frozenset[str] = frozenset({"2855006", "2890336"})
#: VCT Americas 2025 movement is sampled at 1 Hz instead of ~5 Hz.
LOW_RATE_EVENT_PREFIX = "VCT Americas"

# ── Domain constants ────────────────────────────────────────────────────────
OPERATOR = "operator"
#: "Sniper class" for the broader profiler view. Outlaw/Marshal are cheaper snipers.
SNIPER_WEAPONS: frozenset[str] = frozenset({"operator", "outlaw", "marshal"})
OPERATOR_COST = 4700

#: Team-level econ buckets on summed team loadout value at the end of the buy
#: phase (VLR.gg-style thresholds). Upper bounds are exclusive.
ECON_BUCKETS: list[tuple[str, int]] = [
    ("eco", 5_000),
    ("semi-eco", 10_000),
    ("semi-buy", 20_000),
    ("full-buy", 10**9),
]
PISTOL_ROUNDS = (1, 13)  # MR12 halves; overtime rounds (25+) are not pistols.
REGULATION_ROUNDS = 24

#: Seconds after the end of freeze time that count as an "early" (aggressive) pick.
EARLY_PICK_SECONDS = 20.0
#: Window (s) before an Op kill in which a caster's own ability counts as "setup".
UTILITY_SETUP_WINDOW_S = 4.0
#: Setup-spot checkpoints (s after freeze time ends) and the max age of the position used.
SETUP_CHECKPOINTS = (5, 10, 20)
SETUP_MAX_AGE_S = 3.0
SETUP_WINDOW_S = 22.0
#: Minimum sample before a tendency is stated confidently in the brief.
MIN_SAMPLE = 8


def econ_bucket(team_loadout_value: float | int | None, round_num: int | None = None) -> str:
    """Classify a team's buy. Pistol rounds are labelled ``pistol`` regardless of spend."""
    if round_num in PISTOL_ROUNDS:
        return "pistol"
    if team_loadout_value is None:
        return "unknown"
    for name, upper in ECON_BUCKETS:
        if team_loadout_value < upper:
            return name
    return "full-buy"
