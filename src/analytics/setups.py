"""Op setup spots: where an Operator player stands as the round opens.

For every player-round the pipeline records the player's position at the end
of the buy phase (``freeze_*``) and their latest observed position 5, 10 and
20 seconds later (``pos5_*``, ``pos10_*``, ``pos20_*``). GRID has no movement
events: positions come from the partial states of nearby events (abilities,
damage, kills), which carry live positions for most players. A checkpoint is left
empty when the player was not observed within ``config.SETUP_MAX_AGE_S`` of it
or was already dead.

Positions are labelled with the data-derived map zones (``map_zones``). This
module answers: *"Where will their Op be at 10 s on B-side defense, and how
predictable is that?"*
"""

from __future__ import annotations

import pandas as pd

from src.analytics import op_metrics as om

#: label → column prefix in player_rounds
CHECKPOINTS: dict[str, str] = {"Buy end": "freeze", "5s": "pos5", "10s": "pos10", "20s": "pos20"}


def checkpoint_cols(label: str) -> tuple[str, str]:
    prefix = CHECKPOINTS[label]
    return f"{prefix}_nx", f"{prefix}_ny"


def setup_rows(pr: pd.DataFrame, checkpoint: str, op_only: bool = True) -> pd.DataFrame:
    """Rounds with a position at ``checkpoint`` (Op rounds only by default)."""
    x, y = checkpoint_cols(checkpoint)
    if pr.empty or x not in pr:
        return pr.iloc[0:0]
    rows = pr[pr["has_op_start"]] if op_only else pr
    return rows.dropna(subset=[x, y])


def setup_spots(pr: pd.DataFrame, checkpoint: str, zones: dict | None, op_only: bool = True) -> pd.DataFrame:
    """Zone table for one checkpoint: rounds, share, round win % and Op kills from rounds set up there."""
    rows = setup_rows(pr, checkpoint, op_only)
    cols = ["zone", "rounds", "share", "win_rate", "op_kills"]
    if rows.empty:
        return pd.DataFrame(columns=cols)
    x, y = checkpoint_cols(checkpoint)
    rows = rows.assign(zone=om.label_zones(rows, x, y, zones)).dropna(subset=["zone"])
    if rows.empty:
        return pd.DataFrame(columns=cols)
    g = rows.groupby("zone").agg(rounds=("zone", "size"), won=("round_won", "sum"), op_kills=("op_kills", "sum"))
    g["share"] = g["rounds"] / g["rounds"].sum()
    g["win_rate"] = g["won"] / g["rounds"]
    return g.reset_index().sort_values(["rounds", "op_kills"], ascending=False)[cols].reset_index(drop=True)


def setup_summary(pr: pd.DataFrame, zones: dict | None, checkpoint: str = "10s") -> dict[str, dict]:
    """Per side: the top setup zone at ``checkpoint``, its share and the sample size."""
    out = {}
    for side in ("attacker", "defender"):
        rows = pr[pr["side"] == side] if not pr.empty else pr
        table = setup_spots(rows, checkpoint, zones)
        if table.empty:
            continue
        top = table.iloc[0]
        out[side] = {"zone": top["zone"], "share": float(top["share"]), "rounds": int(top["rounds"]),
                     "n": int(table["rounds"].sum()), "second": table.iloc[1]["zone"] if len(table) > 1 else None,
                     "table": table}
    return out
