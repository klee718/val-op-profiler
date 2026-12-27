"""VOD timestamps: turn GRID's UTC event times into deep links into a video.

GRID records a UTC time for every event, but not the broadcast VOD. An analyst
anchors a video once: "in this video, round N's barriers drop at h:mm:ss".
A broadcast VOD runs in real time (tactical pauses included), so any other
moment of that map, or of the whole series if one video covers it, is the
anchor's video time plus the UTC difference.

Anchors live in ``config/vods.json``: no match data, just URLs and times.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import pandas as pd

from src.config import PROJECT_ROOT

VODS_PATH = PROJECT_ROOT / "config" / "vods.json"
#: Start links a few seconds before the moment, so the viewer sees the set-up.
LEAD_S = 5.0


def parse_hms(text: str) -> float | None:
    """'1:02:03', '62:03', '3723' or '1h2m3s' → seconds (None if unreadable)."""
    text = (text or "").strip().lower()
    if not text:
        return None
    if m := re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+(?:\.\d+)?)s?)?", text):
        if any(m.groups()):
            h, mi, s = (float(g) if g else 0.0 for g in m.groups())
            return h * 3600 + mi * 60 + s
    parts = text.split(":")
    if 1 <= len(parts) <= 3 and all(re.fullmatch(r"\d+(?:\.\d+)?", x) for x in parts):
        total = 0.0
        for x in parts:
            total = total * 60 + float(x)
        return total
    return None


def video_link(url: str, seconds: float) -> str:
    """The URL opened at ``seconds`` (YouTube ``t=123s``, Twitch ``t=1h2m3s``)."""
    s = max(0, int(seconds))
    parts = urlsplit(url)
    host = parts.netloc.lower()
    if "twitch.tv" in host:
        stamp = f"{s // 3600}h{s % 3600 // 60}m{s % 60}s"
    elif "youtube.com" in host or "youtu.be" in host:
        stamp = f"{s}s"
    else:
        return url  # unknown player: the text still gives the video time
    q = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in ("t", "start")]
    q.append(("t", stamp))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(q, safe=""), parts.fragment))


def load_vods(path: Path | str = VODS_PATH) -> dict:
    p = Path(path)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text()).get("anchors", {})
    except (OSError, ValueError):
        return {}


def anchor_key(series_id: str, game_id: str, whole_series: bool) -> str:
    return f"series:{series_id}" if whole_series else f"game:{game_id}"


def save_anchor(series_id: str, game_id: str, round_num: int, round_start_at, video_s: float, url: str,
                whole_series: bool = False, path: Path | str = VODS_PATH) -> dict:
    """Store: in ``url``, round ``round_num`` of ``game_id`` starts (barriers drop) at ``video_s``."""
    p = Path(path)
    data = json.loads(p.read_text()) if p.exists() else {}
    anchors = data.setdefault("anchors", {})
    anchors[anchor_key(series_id, game_id, whole_series)] = {
        "series_id": str(series_id), "game_id": str(game_id), "round": int(round_num),
        "utc": pd.Timestamp(round_start_at).tz_convert("UTC").isoformat(), "video_s": float(video_s), "url": url.strip(),
    }
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=2) + "\n")
    return anchors


def remove_anchor(key: str, path: Path | str = VODS_PATH) -> None:
    p = Path(path)
    if p.exists():
        data = json.loads(p.read_text())
        data.get("anchors", {}).pop(key, None)
        p.write_text(json.dumps(data, indent=2) + "\n")


def resolve(anchors: dict, series_id: str, game_id: str, moment) -> tuple[str, float] | None:
    """(deep link, video seconds) for a UTC moment, or None if no VOD covers it.

    A map's own anchor wins over a whole-series anchor.
    """
    a = anchors.get(f"game:{game_id}") or anchors.get(f"series:{series_id}")
    if not a or moment is None or pd.isna(moment):
        return None
    video_s = a["video_s"] + (pd.Timestamp(moment) - pd.Timestamp(a["utc"])).total_seconds()
    if video_s < 0:
        return None
    return video_link(a["url"], video_s), video_s
