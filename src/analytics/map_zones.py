"""Data-derived map zones: named regions without bundled map art.

GRID gives positions (cm) and map bounds, but no geometry or callouts. We
recover enough structure from the data itself:

* **Walkable area**: a 2D histogram of every recorded position on the map
  (ability casts, kills, freeze-end positions, plants). Cells nobody ever
  stood in are walls or out of bounds. Rendered as the minimap silhouette.
* **Sites**: k-means over bomb-plant positions (k = 3 on Haven/Lotus, else 2).
* **Spawns**: where each side stands in the round-start snapshot (one or two
  clusters per side, if a side clearly splits). The end-of-buy-phase positions are *not* used:
  players walk up to ~20 m inside their barrier area during the buy phase.
* **Approaches**: points along the *walkable* shortest path from each spawn to
  each site: "<site> Main" (attacker side) and "<site> Defender side". "Mid" is
  the midpoint of the attacker-to-defender spawn path.

Every walkable cell is then assigned to its nearest anchor by distance *along
walkable cells* (multi-source Dijkstra), so zone borders follow corridors
instead of cutting through walls.

GRID does not say which site is A or B. Sites start as "Site 1/2/3" (ordered
left to right) and an analyst names them once in the dashboard. Names are saved to
``config/callouts.json`` keyed by site centroid, together with optional
hand-drawn polygons that override derived zones.
"""

from __future__ import annotations

import heapq
import json
import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from src import config

RES = 96  # grid cells per axis over the normalised [0, 1]² map
MIN_PLANTS = 20  # below this a map gets no zone model (grid fallback)
SITE_COUNT = {"haven": 3, "lotus": 3}
CALLOUTS_PATH = config.PROJECT_ROOT / "config" / "callouts.json"
MATCH_RADIUS = 0.08  # saved site centroid ↔ cluster matching (normalised units)
MIN_ANCHOR_GAP = 0.06  # drop derived anchors closer than this to an earlier one

_NEIGHBOURS = [(-1, -1, math.sqrt(2)), (-1, 0, 1.0), (-1, 1, math.sqrt(2)), (0, -1, 1.0),
               (0, 1, 1.0), (1, -1, math.sqrt(2)), (1, 0, 1.0), (1, 1, math.sqrt(2))]


# ── Grid helpers ────────────────────────────────────────────────────────────
def to_cell(nx: float, ny: float, res: int = RES) -> tuple[int, int]:
    """Normalised (x, y) → (row, col); row 0 is y = 0."""
    return min(max(int(ny * res), 0), res - 1), min(max(int(nx * res), 0), res - 1)


def cell_centre(rc: tuple[int, int], res: int = RES) -> tuple[float, float]:
    r, c = rc
    return (c + 0.5) / res, (r + 0.5) / res


def density_grid(xs: np.ndarray, ys: np.ndarray, res: int = RES) -> np.ndarray:
    m = ~(np.isnan(xs) | np.isnan(ys))
    h, _, _ = np.histogram2d(ys[m], xs[m], bins=res, range=[[0, 1], [0, 1]])
    return h


def walkable_mask(density: np.ndarray, min_count: int = 2) -> np.ndarray:
    """Cells with enough observations, dilated once to close sampling gaps."""
    m = density >= min_count
    d = m.copy()
    for dr, dc, _ in _NEIGHBOURS:
        d |= np.roll(np.roll(m, dr, axis=0), dc, axis=1)
    return d | m


def dijkstra(walk: np.ndarray, sources: list[tuple[int, int]]) -> tuple[np.ndarray, np.ndarray]:
    """Multi-source shortest paths over walkable cells → (distance, source index)."""
    res_r, res_c = walk.shape
    dist = np.full(walk.shape, np.inf)
    owner = np.full(walk.shape, -1, dtype=int)
    heap: list[tuple[float, int, int, int]] = []
    for i, (r, c) in enumerate(sources):
        dist[r, c] = 0.0
        owner[r, c] = i
        heapq.heappush(heap, (0.0, r, c, i))
    while heap:
        d, r, c, i = heapq.heappop(heap)
        if d > dist[r, c]:
            continue
        for dr, dc, w in _NEIGHBOURS:
            rr, cc = r + dr, c + dc
            if 0 <= rr < res_r and 0 <= cc < res_c and walk[rr, cc] and d + w < dist[rr, cc]:
                dist[rr, cc] = d + w
                owner[rr, cc] = i
                heapq.heappush(heap, (d + w, rr, cc, i))
    return dist, owner


def shortest_path(walk: np.ndarray, start: tuple[int, int], goal: tuple[int, int],
                  dist: np.ndarray | None = None) -> list[tuple[int, int]]:
    """Walkable path start → goal by descending the distance-to-goal field (pass ``dist`` to reuse it)."""
    if dist is None:
        dist, _ = dijkstra(walk, [goal])
    if not np.isfinite(dist[start]):
        return []
    path, cur = [start], start
    while cur != goal and len(path) < walk.size:
        r, c = cur
        best = min(((r + dr, c + dc) for dr, dc, _ in _NEIGHBOURS
                    if 0 <= r + dr < walk.shape[0] and 0 <= c + dc < walk.shape[1]),
                   key=lambda rc: dist[rc])
        if dist[best] >= dist[cur]:
            break
        path.append(best)
        cur = best
    return path


def snap(walk: np.ndarray, nx: float, ny: float) -> tuple[int, int]:
    """Nearest walkable cell to a normalised point."""
    r, c = to_cell(nx, ny, walk.shape[0])
    if walk[r, c]:
        return r, c
    rows, cols = np.nonzero(walk)
    if not len(rows):
        return r, c
    i = int(np.argmin((rows - r) ** 2 + (cols - c) ** 2))
    return int(rows[i]), int(cols[i])


def kmeans(points: np.ndarray, k: int, iters: int = 50) -> tuple[np.ndarray, np.ndarray]:
    """Deterministic k-means (farthest-point init) → (centres, labels)."""
    pts = points[~np.isnan(points).any(axis=1)]
    k = max(1, min(k, len(pts)))
    centres = [pts[np.argmin(((pts - np.median(pts, axis=0)) ** 2).sum(1))]]
    while len(centres) < k:
        d = np.min([((pts - c) ** 2).sum(1) for c in centres], axis=0)
        centres.append(pts[int(np.argmax(d))])
    centres = np.array(centres, dtype=float)
    labels = np.zeros(len(pts), dtype=int)
    for _ in range(iters):
        labels = np.argmin(((pts[:, None, :] - centres[None]) ** 2).sum(-1), axis=1)
        new = np.array([np.median(pts[labels == j], axis=0) if (labels == j).any() else centres[j] for j in range(k)])
        if np.allclose(new, centres):
            break
        centres = new
    return centres, labels


def spawn_anchors(points: np.ndarray) -> list[np.ndarray]:
    """One spawn cluster, or two when the side clearly splits (e.g. Fracture)."""
    pts = points[~np.isnan(points).any(axis=1)]
    if len(pts) == 0:
        return []
    centres, labels = kmeans(pts, 2)
    if len(centres) == 2:
        share = np.bincount(labels, minlength=2) / len(labels)
        if np.linalg.norm(centres[0] - centres[1]) > 0.2 and share.min() > 0.2:
            return list(centres)
    return [np.median(pts, axis=0)]


def point_in_polygon(x: float, y: float, poly: list[list[float]]) -> bool:
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / ((y2 - y1) or 1e-12) + x1:
            inside = not inside
    return inside


# ── Callout config (site names + optional polygons) ─────────────────────────
def load_callouts(path: Path | None = None) -> dict:
    p = Path(path or CALLOUTS_PATH)
    if not p.exists():
        return {"maps": {}}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"maps": {}}
    data.setdefault("maps", {})
    return data


def save_site_names(map_name: str, sites: list[dict], names: list[str], path: Path | None = None) -> Path:
    """Persist analyst-given site names, keyed by the cluster centroid."""
    p = Path(path or CALLOUTS_PATH)
    data = load_callouts(p)
    entry = data["maps"].setdefault(map_name, {})
    entry["sites"] = [{"centroid": [round(s["nx"], 4), round(s["ny"], 4)], "name": n.strip() or s["default_name"]}
                      for s, n in zip(sites, names)]
    entry.setdefault("polygons", [])
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return p


def _site_zone_names(name: str) -> tuple[str, str, str]:
    """('A Site', 'A Main', 'A Defender side') or ('Site 1', 'Site 1 Main', …)."""
    site = name if name.lower().startswith("site") else f"{name} Site"
    return site, f"{name} Main", f"{name} Defender side"


# ── Zone model ──────────────────────────────────────────────────────────────
@dataclass
class ZoneModel:
    map_name: str
    density: np.ndarray  # observation counts per cell (row = y)
    walk: np.ndarray  # walkable mask
    zone_grid: np.ndarray  # index into ``names`` per cell (all cells assigned)
    names: list[str]
    anchors: list[dict] = field(default_factory=list)  # {name, kind, nx, ny}
    sites: list[dict] = field(default_factory=list)  # {nx, ny, n_plants, name, default_name}
    res: int = RES

    def label(self, nx: float, ny: float) -> str | None:
        if nx is None or ny is None or pd.isna(nx) or pd.isna(ny):
            return None
        r, c = to_cell(float(nx), float(ny), self.res)
        return self.names[self.zone_grid[r, c]]

    def label_many(self, nx, ny) -> list[str | None]:
        return [self.label(x, y) for x, y in zip(nx, ny)]

    def zone_centres(self) -> list[dict]:
        """Label position per zone: the walkable cell closest to the zone's centroid."""
        out = []
        for i, name in enumerate(self.names):
            rows, cols = np.nonzero((self.zone_grid == i) & self.walk)
            if not len(rows):
                continue
            mr, mc = rows.mean(), cols.mean()
            j = int(np.argmin((rows - mr) ** 2 + (cols - mc) ** 2))
            x, y = cell_centre((int(rows[j]), int(cols[j])), self.res)
            out.append({"name": name, "nx": x, "ny": y, "cells": int(len(rows))})
        return out


def build_zone_model(map_name: str, positions: pd.DataFrame, plants: pd.DataFrame, freeze: pd.DataFrame,
                     callouts: dict | None = None) -> ZoneModel | None:
    """Build one map's zones.

    ``positions``: columns nx, ny (all observations). ``plants``: nx, ny.
    ``freeze``: nx, ny, side (attacker/defender) at round start (spawn points).
    """
    plants = plants.dropna(subset=["nx", "ny"])
    if len(plants) < MIN_PLANTS:
        return None
    density = density_grid(positions["nx"].to_numpy(float), positions["ny"].to_numpy(float))
    walk = walkable_mask(density)
    if walk.sum() < 50:
        return None
    callouts = callouts or {"maps": {}}
    saved = callouts.get("maps", {}).get(map_name, {})

    # Sites, ordered left → right for stable default names.
    centres, labels = kmeans(plants[["nx", "ny"]].to_numpy(float), SITE_COUNT.get(map_name, 2))
    order = np.argsort(centres[:, 0])
    sites = []
    for rank, j in enumerate(order, 1):
        cx, cy = map(float, centres[j])
        default = f"Site {rank}"
        name = default
        for s in saved.get("sites", []):
            sx, sy = s.get("centroid", [9, 9])
            if math.hypot(sx - cx, sy - cy) <= MATCH_RADIUS and s.get("name"):
                name = s["name"]
        sites.append({"nx": cx, "ny": cy, "n_plants": int((labels == j).sum()), "name": name, "default_name": default})

    atk = spawn_anchors(freeze.loc[freeze["side"] == "attacker", ["nx", "ny"]].to_numpy(float))
    dfn = spawn_anchors(freeze.loc[freeze["side"] == "defender", ["nx", "ny"]].to_numpy(float))

    anchors: list[dict] = []

    def add(name: str, kind: str, rc: tuple[int, int], force: bool = False) -> None:
        x, y = cell_centre(rc)
        if not force and any(math.hypot(a["nx"] - x, a["ny"] - y) < MIN_ANCHOR_GAP for a in anchors):
            return
        anchors.append({"name": name, "kind": kind, "nx": x, "ny": y, "rc": rc})

    site_cells = [snap(walk, s["nx"], s["ny"]) for s in sites]
    atk_cells = [snap(walk, *a) for a in atk]
    dfn_cells = [snap(walk, *a) for a in dfn]
    for s, rc in zip(sites, site_cells):
        add(_site_zone_names(s["name"])[0], "site", rc, force=True)
    for rc in atk_cells:
        add("Attacker Spawn", "spawn", rc, force=True)
    for rc in dfn_cells:
        add("Defender Spawn", "spawn", rc, force=True)

    fields: dict[tuple[int, int], np.ndarray] = {}

    def along(starts: list[tuple[int, int]], goal: tuple[int, int], frac: float) -> tuple[int, int] | None:
        if goal not in fields:
            fields[goal] = dijkstra(walk, [goal])[0]
        paths = [p for p in (shortest_path(walk, s, goal, fields[goal]) for s in starts) if p]
        if not paths:
            return None
        p = min(paths, key=len)
        return p[min(int(len(p) * frac), len(p) - 1)]

    for s, rc in zip(sites, site_cells):
        _, main, dside = _site_zone_names(s["name"])
        if (m := along(atk_cells, rc, 0.6)) is not None:
            add(main, "approach", m)
        if (d := along(dfn_cells, rc, 0.55)) is not None:
            add(dside, "approach", d)
    if atk_cells and dfn_cells and (mid := along(atk_cells, dfn_cells[0], 0.5)) is not None:
        add("Mid", "mid", mid)

    # Geodesic Voronoi over walkable cells, then fill walls/unreached by nearest labelled cell.
    _, owner = dijkstra(walk, [a["rc"] for a in anchors])
    names = sorted({a["name"] for a in anchors}, key=lambda n: [a["name"] for a in anchors].index(n))
    name_idx = {n: i for i, n in enumerate(names)}
    zone = np.full(walk.shape, -1, dtype=int)
    has = owner >= 0
    zone[has] = [name_idx[anchors[o]["name"]] for o in owner[has]]
    if (~has).any() and has.any():
        lr, lc = np.nonzero(has)
        ur, uc = np.nonzero(~has)
        for start in range(0, len(ur), 2048):
            sr, sc = ur[start:start + 2048], uc[start:start + 2048]
            d = (sr[:, None] - lr[None]) ** 2 + (sc[:, None] - lc[None]) ** 2
            nearest = np.argmin(d, axis=1)
            zone[sr, sc] = zone[lr[nearest], lc[nearest]]

    # Hand-drawn polygons (normalised coords) override derived zones.
    for poly in saved.get("polygons", []):
        pts, pname = poly.get("points") or [], poly.get("name")
        if len(pts) < 3 or not pname:
            continue
        if pname not in name_idx:
            name_idx[pname] = len(names)
            names.append(pname)
        for r in range(RES):
            for c in range(RES):
                x, y = cell_centre((r, c))
                if point_in_polygon(x, y, pts):
                    zone[r, c] = name_idx[pname]

    for a in anchors:
        a.pop("rc", None)
    return ZoneModel(map_name, density, walk, zone, names, anchors, sites)


def build_zone_models(player_rounds: pd.DataFrame, kills: pd.DataFrame, casts: pd.DataFrame,
                      plants: pd.DataFrame, callouts: dict | None = None) -> dict[str, ZoneModel]:
    """Zone models for every map with enough plants."""
    if plants is None or plants.empty:
        return {}
    callouts = callouts if callouts is not None else load_callouts()
    frames = []
    if casts is not None and not casts.empty:
        frames.append(casts[["map_name", "nx", "ny"]])
    if kills is not None and not kills.empty:
        frames.append(kills[["map_name", "killer_nx", "killer_ny"]].set_axis(["map_name", "nx", "ny"], axis=1))
        frames.append(kills[["map_name", "victim_nx", "victim_ny"]].set_axis(["map_name", "nx", "ny"], axis=1))
    freeze = pd.DataFrame(columns=["map_name", "nx", "ny", "side"])
    if player_rounds is not None:
        cols = [c for c in ("start", "freeze") if f"{c}_nx" in player_rounds]
        for c in cols:  # every observed position helps the walkable outline
            frames.append(player_rounds[["map_name", f"{c}_nx", f"{c}_ny"]].set_axis(["map_name", "nx", "ny"], axis=1))
        if cols:  # spawn anchors from round-start positions (fallback: freeze end)
            freeze = player_rounds[["map_name", f"{cols[0]}_nx", f"{cols[0]}_ny", "side"]].set_axis(
                ["map_name", "nx", "ny", "side"], axis=1).dropna(subset=["nx", "ny"])
    frames.append(plants[["map_name", "nx", "ny"]])
    positions = pd.concat(frames, ignore_index=True).dropna()
    models = {}
    for m, pl in plants.groupby("map_name"):
        model = build_zone_model(str(m), positions[positions["map_name"] == m], pl,
                                 freeze[freeze["map_name"] == m], callouts)
        if model is not None:
            models[str(m)] = model
    return models
