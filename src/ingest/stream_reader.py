"""Stream ``.jsonl.zst`` files in memory (never decompressed to disk) + meta CSVs.

Python 3.14+ uses the stdlib ``compression.zstd``; older Pythons fall back to
the ``zstandard`` package.
"""

from __future__ import annotations

import io
import re
from collections.abc import Iterable, Iterator
from functools import lru_cache
from pathlib import Path
from typing import Any

import pandas as pd

from src import config

try:  # Python 3.14+
    from compression import zstd as _zstd

    def _open_zst(path: Path):
        return _zstd.open(path, "rb")
except ImportError:  # pragma: no cover - exercised only on <3.14
    import zstandard as _zstandard

    def _open_zst(path: Path):
        # zstandard's reader can't be iterated line by line; a BufferedReader on top can.
        raw = _zstandard.ZstdDecompressor().stream_reader(open(path, "rb"), closefd=True)
        return io.BufferedReader(raw)

try:
    import orjson

    _loads = orjson.loads
except ImportError:  # pragma: no cover
    import json

    _loads = json.loads

# Top-level event types look like "actor-action-target" (action may start with "!").
_EVENT_TYPE_RE = re.compile(rb'"type":"([A-Za-z]+-!?[A-Za-z]+-[A-Za-z]+)"')


def iter_lines(path: str | Path) -> Iterator[bytes]:
    """Yield raw JSON lines from a zstd-compressed JSONL file, streaming."""
    with _open_zst(Path(path)) as fh:
        yield from fh


def iter_jsonl_zst(path: str | Path) -> Iterator[dict[str, Any]]:
    """Yield parsed JSON objects line by line."""
    for line in iter_lines(path):
        if line.strip():
            yield _loads(line)


def event_types_in_line(line: bytes) -> set[str]:
    """Cheaply extract the event ``type`` strings present in a raw envelope line."""
    return {m.decode() for m in _EVENT_TYPE_RE.findall(line)}


def base_type(event_type: str) -> str:
    """``player-!killed-player`` → ``player-killed-player``."""
    return event_type.replace("-!", "-", 1)


def is_rollback(event_type: str) -> bool:
    return "-!" in event_type


def iter_envelopes(
    path: str | Path,
    keep_types: Iterable[str] | None = None,
    line_predicate=None,
) -> Iterator[dict[str, Any]]:
    """Stream GRID envelopes, optionally skipping lines with no interesting events.

    ``keep_types`` are *base* types; their ``!`` rollbacks are kept automatically.
    Pre-filtering on raw bytes avoids JSON-decoding big full-state envelopes we
    don't need (freeze-time starts, bomb plants, clock ticks...), which is the
    dominant cost of a pass over a 1 GB (uncompressed) series.
    ``line_predicate(types, line) -> bool`` can veto further lines.
    """
    keep = set(keep_types) if keep_types else None
    for line in iter_lines(path):
        if keep is not None:
            types = {base_type(t) for t in event_types_in_line(line)}
            if not types & keep:
                continue
            if line_predicate is not None and not line_predicate(types, line):
                continue
        if line.strip():
            yield _loads(line)


def iter_supplement(series_id: str | int) -> Iterator[dict[str, Any]]:
    """Stream ability-cast supplement rows for one series (empty if absent)."""
    path = config.supplement_path(series_id)
    if not path.exists():
        return iter(())
    return iter_jsonl_zst(path)


# ── meta/ CSV tables (read-only, never copied) ───────────────────────────────
_STR_COLS = {
    "series_id", "game_id", "team_id", "player_id", "character_id", "winner_team_id",
    "team1_id", "team2_id", "latest_team_id", "tournament_id", "event_tournament_id",
}


@lru_cache(maxsize=None)
def load_meta(name: str, title: str = "val") -> pd.DataFrame:
    """Load a ``meta/{name}.csv`` table filtered to one title. IDs stay strings."""
    df = pd.read_csv(config.meta_path(name), dtype=str, keep_default_na=False)
    if "title" in df.columns:
        df = df[df["title"] == title].reset_index(drop=True)
    return df


@lru_cache(maxsize=None)
def load_series_index() -> pd.DataFrame:
    df = pd.read_csv(config.series_index_path(), dtype=str, keep_default_na=False)
    df["scheduled_start"] = pd.to_datetime(df["scheduled_start"], utc=True)
    return df


def valid_games() -> pd.DataFrame:
    """Games from ``meta/games.csv`` with ``session_valid == True``, minus invalid series."""
    g = load_meta("games").copy()
    g = g[(g["session_valid"].str.lower() == "true") & (~g["series_id"].isin(config.INVALID_SERIES))]
    g["session"] = g["session"].astype(int)
    g["game_number"] = g["game_number"].astype(int)
    return g.reset_index(drop=True)


def valid_game_ids(series_id: str) -> dict[str, int]:
    """``{game_id: session}`` for every valid game of a series."""
    g = valid_games()
    g = g[g["series_id"] == str(series_id)]
    return dict(zip(g["game_id"], g["session"]))
