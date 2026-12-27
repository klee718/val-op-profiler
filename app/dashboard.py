"""ValOP Profiler: Streamlit scouting dashboard.

    uv run streamlit run app/dashboard.py

Reads the derived tables in ``data/processed/`` (build them first with
``uv run python -m src.pipeline.build_dataset``).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402
import plotly.express as px  # noqa: E402
import plotly.graph_objects as go  # noqa: E402
import streamlit as st  # noqa: E402

from src import config  # noqa: E402
from src.analytics import brief_gen, map_zones as mz, op_metrics as om, setups as su, team_brief, utility as ut, vods  # noqa: E402

st.set_page_config(page_title="ValOP Profiler", page_icon=":material/my_location:", layout="wide")

ACCENT = "#4C9BEA"  # signal blue (matches .streamlit/config.toml)
DEATH = "#E07B39"  # orange: distinct from blue for colour-blind viewers
INK = "#D9DEE5"   # light marks on the dark plot
PLOT_CONFIG = {"displayModeBar": False}  # console look: no Plotly toolbar
PCT = "%.0f%%"  # share columns are scaled to 0–100 before display (printf formats do not scale)
ECON_ORDER = ["pistol", "eco", "semi-eco", "semi-buy", "full-buy", "unknown"]


@st.cache_resource(show_spinner="Loading processed dataset…")
def get_dataset(path: str) -> om.Dataset:
    # Demo data has made-up IDs: never look them up in GRID's meta files.
    return om.load_dataset(path, use_meta_names=not is_demo(path))


def is_demo(path: str | Path) -> bool:
    return (Path(path) / "DEMO").exists()


@st.cache_resource(show_spinner="Building the synthetic demo league (about 15 s, first visit only)…")
def ensure_demo(path: str) -> str:
    """Generate the demo tables once per server (the marker file is written last, so it means complete)."""
    from src.demo import make_demo

    if not (is_demo(path) and (Path(path) / "player_rounds.parquet").exists()):
        make_demo.write(Path(path))
    return path


def data_dir() -> str:
    """Real processed data when present; otherwise (or with VALOP_DEMO=1) the synthetic demo league.

    This is what makes a hosted copy work, e.g. on Streamlit Community Cloud: the licensed GRID data is
    never deployed, so the app finds no real data and builds the demo league on first visit.
    """
    from src.demo import make_demo

    real = Path(config.PROCESSED_DIR)
    if not os.environ.get("VALOP_DEMO") and (real / "player_rounds.parquet").exists():
        return str(real)
    target = real if real.resolve() == make_demo.DEMO_DIR.resolve() else make_demo.DEMO_DIR
    return ensure_demo(str(target))


@st.cache_resource(show_spinner="Deriving map zones…")
def get_zones(path: str, callouts_mtime: float, _ds: om.Dataset) -> dict:
    """Zone models per map. Keyed on the callouts file's mtime so saved site names apply at once."""
    return mz.build_zone_models(_ds.player_rounds, _ds.kills, _ds.casts, _ds.plants)


@st.cache_resource(show_spinner="Preparing ability casts…")
def get_casts(path: str, _ds: om.Dataset) -> pd.DataFrame:
    """All casts with team and round result attached (before any date filter)."""
    return ut.prepare_casts(_ds)


@st.cache_resource(show_spinner="Profiling utility…", max_entries=64)
def get_team_utility(path: str, since: str, team_id: str, map_name: str, side: str, zones_key: float,
                     _ds: om.Dataset, _casts: pd.DataFrame) -> dict:
    return ut.team_utility(_ds, team_id, map_name, side, _casts)


@st.cache_resource(show_spinner="Writing the team brief…", max_entries=64)
def get_team_brief(path: str, since: str, team_id: str, map_name: str, zones_key: float, vods_key: str,
                   _ds: om.Dataset, _casts: pd.DataFrame) -> dict:
    return team_brief.generate_team_brief(_ds, team_id, map_name=map_name, casts=_casts)


def callouts_mtime() -> float:
    return mz.CALLOUTS_PATH.stat().st_mtime if mz.CALLOUTS_PATH.exists() else 0.0


ZONE_PALETTE = ["#2B3A4D", "#34414F", "#2E4048", "#3A3B4E", "#2D3A3F", "#3B4250", "#2A3646",
                "#363F4A", "#30394B", "#3A4048", "#2C3B44", "#353A47"]  # muted slate tints


def pct(x):
    return "–" if x is None or pd.isna(x) else f"{x * 100:.0f}%"


def num(x, d=2):
    return "–" if x is None or pd.isna(x) else f"{x:.{d}f}"


def title(s: str) -> str:
    return s.replace("-", " ").title() if isinstance(s, str) else s



def vod_panel(prof: dict) -> None:
    """Link a broadcast VOD to a map so evidence rounds become timestamped links."""
    rounds = prof["rounds_df"]
    games = prof["games_df"].drop_duplicates("game_id").set_index("game_id")
    if rounds.empty or "round_start_at" not in rounds:
        return
    with st.expander("Link a VOD to a map", icon=":material/smart_display:"):
        st.caption("GRID has no VOD links. Paste a YouTube or Twitch VOD and the video time when one round's barriers "
                   "drop; every evidence round on that map (or series) then links straight to its moment.")
        gids = [g for g in rounds.sort_values("round_start_at", ascending=False)["game_id"].unique() if g in games.index]

        def label(g: str) -> str:
            r = games.loc[g]
            when = pd.to_datetime(r.get("scheduled_start"), utc=True)
            return (f"{'undated' if pd.isna(when) else f'{when:%Y-%m-%d}'} · {r.get('team1_name')} vs "
                    f"{r.get('team2_name')} · map {r.get('game_number') or '?'} {title(str(r.get('map_name')))}")

        gid = st.selectbox("Map", gids, format_func=label, key="vod_game")
        starts = (rounds[rounds["game_id"] == gid].drop_duplicates("round_num")
                  .set_index("round_num")["round_start_at"].sort_index())
        c = st.columns([1, 1, 2], vertical_alignment="bottom")
        rnd = c[0].selectbox("Round", list(starts.index), key="vod_round")
        at = c[1].text_input("Video time", placeholder="1:02:03", key="vod_time",
                             help="Where in the video that round's barriers drop (h:mm:ss, m:ss or seconds)")
        whole = c[2].checkbox("This video covers the whole series", key="vod_whole")
        url = st.text_input("VOD URL", placeholder="https://www.youtube.com/watch?v=…", key="vod_url")
        if st.button("Save VOD link", key="vod_save", icon=":material/link:"):
            secs = vods.parse_hms(at)
            if not url.startswith(("http://", "https://")):
                st.error("Enter the full VOD URL, starting with https://.")
            elif secs is None:
                st.error("Enter the video time as h:mm:ss, m:ss or seconds.")
            else:
                sid = str(games.loc[gid, "series_id"])
                vods.save_anchor(sid, gid, int(rnd), starts.loc[rnd], secs, url, whole_series=whole)
                st.rerun()
        mine = {k: a for k, a in vods.load_vods().items() if a["series_id"] in set(rounds["series_id"].astype(str))}
        for k, a in mine.items():
            row = st.container(horizontal=True, vertical_alignment="center")
            scope = "whole series" if k.startswith("series:") else label(a["game_id"]) if a["game_id"] in games.index else a["game_id"]
            row.markdown(f"[{scope}]({a['url']}) · R{a['round']} at {om._clock(a['video_s'])}")
            if row.button("Remove", key=f"vod_rm_{k}", icon=":material/delete:"):
                vods.remove_anchor(k)
                st.rerun()


def utility_tab(ds: om.Dataset, casts: pd.DataFrame, team_id: str, team_name: str, map_name: str, side: str,
                proc: str, since_key: str, zones_key: float) -> None:
    """Where a team's utility comes from, when, and which setups repeat."""
    team_pr = ds.player_rounds[ds.player_rounds["team_id"] == team_id]
    if team_pr.empty:
        st.info("No rounds for this team.")
        return
    c = st.columns([2, 2, 3], vertical_alignment="bottom")
    if map_name == "all":
        options = team_pr["map_name"].value_counts().index.tolist()
        umap = c[0].selectbox("Map", options, key="util_map", format_func=title)
    else:
        umap = map_name
        c[0].markdown(f"**Map:** {title(umap)}")
    if side == "all":
        uside = c[1].segmented_control("Side", ["defender", "attacker"], default="defender", key="util_side",
                                       format_func=lambda s: "Defense" if s == "defender" else "Attack") or "defender"
    else:
        uside = side
        c[1].markdown(f"**Side:** {'Defense' if side == 'defender' else 'Attack'}")
    phase_names = [p for p, _ in ut.PHASES]
    phases = c[2].pills("Round phase", phase_names, selection_mode="multi", default=phase_names, key="util_phase")
    u = get_team_utility(proc, since_key, team_id, umap, uside, zones_key, ds, casts)
    tc, lu, us = u["casts"], u["lineups"], u["usage"]
    side_word = "defense" if uside == "defender" else "attack"
    if tc.empty:
        st.info(f"No ability casts for {team_name} on {title(umap)} {side_word}.")
        return
    tc = tc[tc["phase"].isin(phases or [])]
    lu = lu[lu["phase"].isin(phases or [])].reset_index(drop=True)
    pick = st.multiselect("Abilities", sorted(tc["ability"].unique()), key="util_abilities",
                          format_func=ut.nice, placeholder="All abilities")
    if pick:
        tc, lu = tc[tc["ability"].isin(pick)], lu[lu["ability"].isin(pick)].reset_index(drop=True)

    zone = ds.zones.get(umap)
    fig = minimap(ds.kills.iloc[0:0], ds.kills.iloc[0:0], "Scatter", False, zone)
    palette = px.colors.qualitative.Safe + px.colors.qualitative.Pastel
    for i, (ab, d) in enumerate(tc.groupby("ability")):
        fig.add_trace(go.Scatter(
            x=d["nx"], y=d["ny"], mode="markers", name=ut.nice(ab), legendgroup=ab,
            marker=dict(size=6, opacity=0.45, color=palette[i % len(palette)]),
            text=[f"{r.player_name} · {ut.nice(r.ability)} · {ut.when(r.t_round)} · R{r.round_num}"
                  + (f" · toward {r.toward}" if r.toward else "") for r in d.itertuples()],
            hovertemplate="%{text}<extra></extra>"))
    top = lu.head(8)
    for r in top.itertuples():
        if pd.notna(r.tx):
            fig.add_annotation(x=r.tx, y=r.ty, ax=r.nx, ay=r.ny, xref="x", yref="y", axref="x", ayref="y",
                               showarrow=True, arrowhead=3, arrowwidth=2, arrowcolor=INK, opacity=0.85, text="")
    if len(top):
        fig.add_trace(go.Scatter(
            x=top["nx"], y=top["ny"], mode="markers+text", name="Repeated setups",
            text=[str(i) for i in range(1, len(top) + 1)], textfont=dict(color=INK, size=11, family="JetBrains Mono, monospace"),
            marker=dict(size=20, color="#0B0E13", symbol="circle", line=dict(color=INK, width=1.5)),
            hovertext=[ut.lineup_text(r) for r in top.itertuples()], hovertemplate="%{hovertext}<extra></extra>"))
    fig.update_layout(height=820, legend=dict(orientation="v", x=1.01, xanchor="left", y=1, yanchor="top",
                                              font=dict(size=11), tracegroupgap=0))
    alt = (f"{team_name} utility on {title(umap)} {side_word}: {len(tc)} casts in {u['rounds']} rounds"
           + (f"; most repeated setup: {ut.lineup_text(next(top.itertuples()))}" if len(top) else ""))
    st.plotly_chart(fig, width="stretch", config=PLOT_CONFIG, alt=alt)
    st.caption("Dots: where each ability was cast from. Numbered circles: repeated setups (same player and ability, "
               "within 2.5 m, 3+ rounds), with arrows to where they're aimed. GRID records no landing spots, so "
               "\"toward\" is estimated from the caster's aim. Map-placed abilities (e.g. Brimstone smokes) have no arrow.")

    st.markdown("#### Repeated setups")
    if lu.empty:
        st.caption("No setup repeats in 3+ rounds with these filters.")
    else:
        view = pd.DataFrame({
            "#": range(1, len(lu) + 1), "Player": lu["player"], "Agent": lu["agent"].str.title(),
            "Ability": lu["ability"].map(ut.nice), "From": lu["zone"], "Toward": lu["toward"],
            "When": lu["median_t"].map(ut.when), "Rounds": lu["rounds"].astype(str) + "/" + lu["of_rounds"].astype(str),
            "Share": lu["share"] * 100, "Round win %": lu["round_win_rate"] * 100})
        st.dataframe(view, hide_index=True, width="stretch",
                     alt=f"Repeated utility setups for {team_name} on {title(umap)} {side_word}, most repeated first",
                     column_config={"Share": st.column_config.NumberColumn(format=PCT),
                                    "Round win %": st.column_config.NumberColumn(format=PCT)})
        for i, r in enumerate(lu.head(8).itertuples(), 1):
            refs = om.round_refs(r.rows, ds.games, team_id, ds.vods)
            with st.expander(f"{i}. {ut.lineup_text(r)}: rounds to review"):
                st.markdown("\n".join(f"- {e}" for e in refs[:15]))

    st.markdown("#### Who uses what, against the league")
    us = us[us["ability"].isin(tc["ability"].unique())]
    if not us.empty:
        view = pd.DataFrame({
            "Player": us["player"], "Agent": us["agent"].str.title(), "Ability": us["ability"].map(ut.nice),
            "Rounds": us["rounds"], "Used in": us["use_rate"] * 100, "League": us["league_use_rate"] * 100,
            "First cast": us["first_cast_s"].map(ut.when),
            "League first cast": us["league_first_cast_s"].map(lambda v: ut.when(v) if pd.notna(v) else "–"),
            "Mostly from": us["top_zone"], "Toward": us["toward"]})
        st.dataframe(view, hide_index=True, width="stretch",
                     alt=f"{team_name} ability usage on {title(umap)} {side_word} next to the league median for the same agent",
                     column_config={
                         "Used in": st.column_config.NumberColumn(format=PCT,
                                                                  help="Share of rounds on that agent with at least one cast"),
                         "League": st.column_config.NumberColumn(
                             format=PCT,
                             help="Median over other players on the same agent, map and side (15+ rounds, 5+ players)")})

def minimap(kills: pd.DataFrame, deaths: pd.DataFrame, mode: str, show_lines: bool,
            zone: mz.ZoneModel | None = None, setup_pts: pd.DataFrame | None = None) -> go.Figure:
    """Op kills/deaths over the data-derived map: walkable silhouette tinted by named zone."""
    fig = go.Figure()
    if zone is not None:
        res = zone.res
        centres = [(i + 0.5) / res for i in range(res)]
        z = zone.zone_grid.astype(float)
        z[~zone.walk] = float("nan")
        n = max(len(zone.names), 1)
        scale = []
        for i in range(n):
            col = ZONE_PALETTE[i % len(ZONE_PALETTE)]
            scale += [[i / n, col], [(i + 1) / n, col]]
        hover = [[zone.names[v] if zone.walk[r, c] else "" for c, v in enumerate(row)]
                 for r, row in enumerate(zone.zone_grid)]
        fig.add_trace(go.Heatmap(x=centres, y=centres, z=z, zmin=-0.5, zmax=n - 0.5, colorscale=scale,
                                 opacity=0.9, showscale=False, text=hover, hovertemplate="%{text}<extra></extra>",
                                 name="Zones"))
        for zc in zone.zone_centres():
            fig.add_annotation(x=zc["nx"], y=zc["ny"], text=f"<b>{zc['name']}</b>", showarrow=False,
                               font=dict(size=11, color="#AEB8C4", family="JetBrains Mono, monospace"), bgcolor="rgba(11,14,19,0.55)")
    if mode == "Setup spots":
        pts = setup_pts if setup_pts is not None else pd.DataFrame(columns=["nx", "ny", "round_won"])
        for won, name, sym, col in ((True, "Op round won", "circle", ACCENT), (False, "Op round lost", "diamond", DEATH)):
            d = pts[pts["round_won"] == won]
            if len(d):
                fig.add_trace(go.Scatter(
                    x=d["nx"], y=d["ny"], mode="markers", name=name,
                    marker=dict(color=col, size=10, symbol=sym, line=dict(color="#0B0E13", width=1)),
                    text=[f"{r.zone or ''} · R{r.round_num} · {r.econ}" for r in d.itertuples()],
                    hovertemplate="%{text}<extra></extra>"))
        kills, deaths, show_lines = kills.iloc[0:0], deaths.iloc[0:0], False
    if mode == "Heatmap":
        pts = kills[["killer_nx", "killer_ny"]].set_axis(["x", "y"], axis=1).dropna()
        if len(pts):
            fig.add_trace(go.Histogram2dContour(
                x=pts["x"], y=pts["y"], colorscale="Blues", ncontours=12, showscale=False,
                contours=dict(coloring="lines"), line=dict(width=2), xbins=dict(start=0, end=1, size=0.04),
                ybins=dict(start=0, end=1, size=0.04), name="Op kill density", hoverinfo="skip",
            ))
    if show_lines and len(kills):
        for _, r in kills.dropna(subset=["killer_nx", "victim_nx"]).iterrows():
            fig.add_trace(go.Scatter(x=[r.killer_nx, r.victim_nx], y=[r.killer_ny, r.victim_ny], mode="lines",
                                     line=dict(color="rgba(76,155,234,0.35)", width=1), hoverinfo="skip",
                                     showlegend=False))
    if len(kills):
        fig.add_trace(go.Scatter(
            x=kills["killer_nx"], y=kills["killer_ny"], mode="markers", name="Op kill (shooter position)",
            marker=dict(color=ACCENT, size=9, line=dict(color="#0B0E13", width=1)),
            text=[f"{r.zone or ''} · R{r.round_num} · {r.t_round:.0f}s · killed {r.victim_name}"
                  for r in kills.assign(zone=kills.get("zone")).itertuples()],
            hovertemplate="%{text}<extra></extra>",
        ))
    if len(deaths):
        fig.add_trace(go.Scatter(
            x=deaths["victim_nx"], y=deaths["victim_ny"], mode="markers", name="Died holding Op",
            marker=dict(color=DEATH, size=10, symbol="x", line=dict(width=1)),
            text=[f"{r.zone or ''} · R{r.round_num} · {r.t_round:.0f}s · by {r.killer_name} ({r.weapon})"
                  for r in deaths.assign(zone=deaths.get("zone")).itertuples()],
            hovertemplate="%{text}<extra></extra>",
        ))
    if zone is None:  # grid fallback used by the brief when a map has no zone model
        for v in (1 / 3, 2 / 3):
            fig.add_shape(type="line", x0=v, x1=v, y0=0, y1=1, line=dict(color="rgba(128,128,128,0.4)", dash="dot"))
            fig.add_shape(type="line", x0=0, x1=1, y0=v, y1=v, line=dict(color="rgba(128,128,128,0.4)", dash="dot"))
        for ci, c in enumerate(om.ZONE_COLS):
            for r in range(om.GRID_N):
                fig.add_annotation(x=(ci + 0.5) / 3, y=1 - (r + 0.5) / 3, text=f"{c}{r + 1}", showarrow=False,
                                   font=dict(color="rgba(128,128,128,0.55)", size=14))
    fig.update_layout(
        height=640, margin=dict(l=10, r=10, t=30, b=10), legend=dict(orientation="h", y=1.05),
        xaxis=dict(range=[0, 1], showgrid=False, zeroline=False, showticklabels=False),
        yaxis=dict(range=[0, 1], showgrid=False, zeroline=False, showticklabels=False, scaleanchor="x"),
        plot_bgcolor="#0B0E13", paper_bgcolor="rgba(0,0,0,0)",
    )
    return fig


def main() -> None:
    st.title("ValOP Profiler", icon=":material/my_location:")
    st.caption("Operator and utility scouting from GRID esports data · Cloud9 × JetBrains Sky’s The Limit 2026")

    proc = data_dir()
    if is_demo(proc):
        st.info("Every team, player, map and number here is made up by a seeded simulation "
                "(src/demo/make_demo.py), so the app can be tried without GRID data, which is licensed and "
                "never published. The tendencies it finds were planted on purpose.",
                title="Demo mode: synthetic data", icon=":material/science:")
    ds = get_dataset(proc)
    ds.zones = get_zones(proc, callouts_mtime(), ds)
    ds.vods = vods.load_vods()
    all_casts = get_casts(proc, ds)
    since_key = "all"
    pr = ds.player_rounds
    if pr.empty:
        st.warning("Processed dataset is empty. Re-run the pipeline on more series.")
        st.stop()

    # ── Sidebar filters ──
    with st.sidebar:
        st.header("Scouting target", icon=":material/tune:")
        starts = pd.to_datetime(ds.games["scheduled_start"], utc=True).dropna()
        if len(starts):
            first, last = starts.min().date(), starts.max().date()
            since = st.date_input("Matches since", value=first, min_value=first, max_value=last, key="since")
            if since > first:
                since_key = str(since)
                ds = om.filter_since(ds, since)
                pr = ds.player_rounds
                if pr.empty:
                    st.info("No matches since that date.")
                    st.stop()
        teams = (pr.groupby(["team_id", "team_name"])["has_op_start"].sum().reset_index()
                 .sort_values(["team_name"]))
        team_labels = {r.team_id: f"{r.team_name}" for r in teams.itertuples()}
        default_team = next((t for t, n in team_labels.items() if n.lower() == "cloud9"), next(iter(team_labels)))
        team_id = st.selectbox("Team", list(team_labels), index=list(team_labels).index(default_team),
                               format_func=team_labels.get, key="team")
        share = om.team_op_share(pr, team_id)
        if share.empty:
            st.info("No rounds for this team.")
            st.stop()
        player_id = st.selectbox(
            "Player", share["player_id"].tolist(), key="player",
            format_func=lambda pid: (lambda r: f"{r.player_name} · {int(r.op_rounds)} Op rds")(
                share.set_index("player_id").loc[pid]),
        )
        maps = ["all"] + sorted(pr.loc[pr["player_id"] == player_id, "map_name"].unique().tolist())
        map_name = st.selectbox("Map", maps, key="map", format_func=lambda m: "All maps" if m == "all" else title(m))
        side = st.segmented_control("Side", ["all", "attacker", "defender"], default="all", key="side",
                                    format_func=lambda s: {"all": "Both", "attacker": "Attack", "defender": "Defense"}[s],
                                    width="stretch") or "all"
        st.divider()
        g = ds.games
        st.caption(f"Dataset: {g['series_id'].nunique()} series · {len(g)} maps · "
                   f"{pr[['game_id', 'round_num']].drop_duplicates().shape[0]:,} rounds · {len(ds.kills):,} kills")
        if g["low_rate_positions"].any():
            st.caption(":material/info: VCT Americas 2025 movement is sampled at 1 Hz, so cast positions are approximate.")

    brief = brief_gen.generate_brief(ds, player_id, map_name=map_name, side=side)
    prof = brief["profile"]
    k = brief["kpis"]

    casts = all_casts if since_key == "all" else all_casts[all_casts["game_id"].isin(set(ds.games["game_id"]))]
    zones_key, vods_key = callouts_mtime(), json.dumps(ds.vods, sort_keys=True)

    tab_brief, tab_opp, tab_map, tab_util, tab_team, tab_league = st.tabs(
        [":material/description: Scouting brief", ":material/groups: Team brief", ":material/map: Minimap",
         ":material/scatter_plot: Utility", ":material/monitoring: Team Op overview", ":material/leaderboard: League"])

    with tab_brief:
        st.subheader(f"{brief['player']} · {brief['team']}")
        s = brief["sample"]
        st.caption(f"{s['series']} series · {s['maps']} maps · {s['rounds']} rounds · {s['op_rounds']} Op rounds · "
                   f"agents: {', '.join(f'{title(a)} ({n})' for a, n in brief['agents'].items())}")
        c = st.columns(6)
        c[0].metric("Op rate", pct(k["op_rate"]), border=True)
        c[1].metric("Op kills / Op round", num(k["op_kpr"]), border=True)
        c[2].metric("Op K/D", num(k["op_kd"]), border=True)
        c[3].metric("Opening duel W%", pct(k["opening_win_rate"]), border=True)
        c[4].metric("Save rate", pct(k["save_rate"]), border=True)
        c[5].metric("Median pick", "–" if k["median_pick_time_s"] is None else f"{k['median_pick_time_s']:.0f}s", border=True)

        left, right = st.columns([3, 2])
        with left:
            st.markdown("#### Tendencies")
            for t in brief["tendencies"]:
                badge = {"high": ":green-badge[HIGH]", "medium": ":orange-badge[MED]", "low": ":gray-badge[LOW]"}[t["confidence"]]
                st.markdown(f"{badge} {t['text']} :gray[n={t['n']}]")
                if t.get("evidence"):
                    with st.expander(f"Rounds to review ({len(t['evidence'])})", icon=":material/play_circle:"):
                        st.markdown("\n".join(f"- {e}" for e in t["evidence"][:15]))
            st.markdown("#### How to play against it")
            for i, r in enumerate(brief["recommendations"], 1):
                st.markdown(f"{i}. {r}")
            st.download_button("Download one-page brief (.md)", brief["markdown"], icon=":material/download:",
                               file_name=f"scouting_{brief['player']}_{map_name}_{side}.md", mime="text/markdown")
            vod_panel(prof)
        with right:
            base = prof["baselines"]
            st.markdown("#### Against the league")
            if base:
                peers = max(v["peers"] for v in base.values())
                st.caption(f"Compared with {peers} other Op players (at least 20 Op rounds) on the same map and side filter.")
                rows = [{"Metric": label, "Player": brief_gen.fmt_metric(base[key]["value"], kind),
                         "League median": brief_gen.fmt_metric(base[key]["median"], kind),
                         "Middle 50%": f"{brief_gen.fmt_metric(base[key]['p25'], kind)}–"
                                       f"{brief_gen.fmt_metric(base[key]['p75'], kind)}",
                         "Percentile": base[key]["pct"]}
                        for key, (label, kind) in om.BASELINE_METRICS.items() if key in base]
                top = max(rows, key=lambda r: abs(r["Percentile"] - 50))
                st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch",
                             alt=f"{brief['player']} against the league: furthest from typical on {top['Metric']} "
                                 f"({top['Player']}, league median {top['League median']}, percentile {top['Percentile']})",
                             column_config={"Percentile": st.column_config.ProgressColumn(
                                 "Percentile", min_value=0, max_value=100, format="%d",
                                 help="Share of other Op players below this player")})
            else:
                st.caption(f"Not enough sample for a league comparison here (needs {config.MIN_SAMPLE}+ Op rounds "
                           "for this player and 10+ peers with 20+ Op rounds).")
            be = prof["usage"]["by_econ"].copy()
            if len(be):
                be["econ"] = pd.Categorical(be["econ"], ECON_ORDER, ordered=True)
                be = be.sort_values("econ")
                fig = px.bar(be, x="econ", y="op_rate", text=be["op_rate"].map(pct),
                             hover_data={"rounds": True, "op_rounds": True}, title="Op rate by team economy")
                fig.update_traces(marker_color=ACCENT)
                fig.update_layout(height=260, yaxis_tickformat=".0%", margin=dict(t=40, b=10), xaxis_title=None,
                                  yaxis_title=None)
                st.plotly_chart(fig, width="stretch", config=PLOT_CONFIG,
                            alt=f"Op rate by team economy for {brief['player']}: " + ", ".join(f"{r.econ} {pct(r.op_rate)}" for r in be.itertuples()))
            hist = pd.DataFrame(prof["timing"]["hist"])
            if len(hist):
                fig = px.bar(hist, x="bucket", y="kills", title="When the Op gets its kills (s after barriers)")
                fig.update_traces(marker_color=ACCENT)
                fig.update_layout(height=240, margin=dict(t=40, b=10), xaxis_title=None, yaxis_title=None)
                st.plotly_chart(fig, width="stretch", config=PLOT_CONFIG,
                            alt=f"Op kill timing for {brief['player']}: median {prof['timing']['median_s'] or 0:.0f}s after barriers drop, " + ", ".join(f"{r.bucket}s {r.kills}" for r in hist.itertuples()))
        with st.expander("Raw one-page brief (markdown)"):
            st.markdown(brief["markdown"])

    with tab_opp:
        opp = get_team_brief(proc, since_key, team_id, map_name, zones_key, vods_key, ds, casts)
        st.caption("Whole team, both sides. Follows the Team, Map and date filters.")
        st.download_button("Download team brief (.md)", opp["markdown"], icon=":material/download:",
                           file_name=f"team_{team_labels[team_id]}_{map_name}.md", mime="text/markdown")
        st.markdown(opp["markdown"])

    with tab_map:
        ok_all, od_all = prof["op_kills_df"], prof["op_deaths_df"]
        if map_name == "all":
            counts = pd.concat([ok_all["map_name"], od_all["map_name"]]).value_counts()
            options = counts.index.tolist() or maps[1:]
            view_map = st.selectbox("Map to show", options, key="minimap_map", format_func=title,
                                    help="Positions only make sense on one map. Ordered by Op kills and deaths.")
        else:
            view_map = map_name
        ok = ok_all[ok_all["map_name"] == view_map].copy()
        od = od_all[od_all["map_name"] == view_map].copy()
        zone = ds.zones.get(view_map)
        if zone is not None:
            ok["zone"] = zone.label_many(ok["killer_nx"], ok["killer_ny"])
            od["zone"] = zone.label_many(od["victim_nx"], od["victim_ny"])
            st.caption("Coloured areas are zones derived from the data. The outline is every position players "
                       "were recorded at, sites come from plant locations, spawns from positions when the buy phase ends, and "
                       "the Main / Defender side zones from walkable paths. Name the sites once below.")
        else:
            st.caption("Not enough plants on this map to derive zones; showing the 3×3 grid.")
        cc = st.columns([1, 1, 2], vertical_alignment="bottom")
        mode = cc[0].segmented_control("View", ["Scatter", "Heatmap", "Setup spots"], default="Scatter",
                                       key="view") or "Scatter"
        setup_pts = None
        if mode == "Setup spots":
            cp = cc[1].segmented_control("Time after barriers drop", list(su.CHECKPOINTS), default="10s",
                                         key="checkpoint") or "10s"
            lines = False
            rounds_map = prof["rounds_df"][prof["rounds_df"]["map_name"] == view_map]
            rows = su.setup_rows(rounds_map, cp)
            x, y = su.checkpoint_cols(cp)
            setup_pts = rows.assign(nx=rows[x], ny=rows[y],
                                    zone=zone.label_many(rows[x], rows[y]) if zone is not None else None)
        else:
            lines = cc[1].checkbox("Show kill lines", value=False, key="lines")
        n_k, n_d = len(ok), len(od)
        if mode == "Setup spots":
            n_s, n_op = len(setup_pts), int(rounds_map["has_op_start"].sum())
            top = setup_pts["zone"].mode().iloc[0] if zone is not None and n_s else None
            when = "at buy end" if cp == "Buy end" else f"{cp} after barriers drop"
            alt = (f"{title(view_map)} setup spots for {brief['player']} {when}: {n_s} of {n_op} "
                   f"Op rounds located" + (f", most often in {top}" if top else ""))
        else:
            alt = (f"{title(view_map)} minimap for {brief['player']}: {n_k} Op kills and {n_d} deaths holding the Op"
                   + (f", most kills from {ok['zone'].mode().iloc[0]}" if zone is not None and n_k else ""))
        st.plotly_chart(minimap(ok, od, mode, lines, zone, setup_pts), width="stretch", config=PLOT_CONFIG, alt=alt)
        if mode == "Setup spots":
            st.caption(f"Op holder's position {when}, located in {n_s} of {n_op} Op rounds. "
                       "GRID has no movement feed: positions come from nearby events, and a round is left out "
                       "when the player wasn't seen within 3 s (unless they were holding still).")
            spots = su.setup_spots(rounds_map, cp, ds.zones)
            if not spots.empty:
                st.dataframe(spots.assign(share=spots["share"] * 100, win_rate=spots["win_rate"] * 100).rename(columns={"zone": "Zone", "rounds": "Rounds", "share": "Share",
                                                   "win_rate": "Round win %", "op_kills": "Op kills"}),
                             hide_index=True, width="stretch",
                             column_config={"Share": st.column_config.NumberColumn(format=PCT),
                                            "Round win %": st.column_config.NumberColumn(format=PCT)})
        elif zone is not None and (n_k or n_d):
            table = (pd.DataFrame({"Op kills": ok["zone"].value_counts(), "Deaths holding Op": od["zone"].value_counts()})
                     .fillna(0).astype(int).sort_values(["Op kills", "Deaths holding Op"], ascending=False))
            st.dataframe(table.rename_axis("Zone").reset_index(), hide_index=True, width="stretch")
        elif not (n_k or n_d):
            st.info("No Op kills or Op deaths on this map in the current filter.")

        if zone is not None:
            with st.expander(f"Name the sites on {title(view_map)}"):
                st.caption("GRID doesn't say which site is A or B. Clusters are numbered left to right on the minimap. "
                           f"Names are saved to `config/callouts.json` (you can also add hand-drawn polygons there).")
                with st.form(f"sites_{view_map}"):
                    names = []
                    for s in zone.sites:
                        names.append(st.text_input(
                            f"{s['default_name']} ({s['n_plants']} plants, x={s['nx']:.2f}, y={s['ny']:.2f})",
                            value="" if s["name"] == s["default_name"] else s["name"],
                            placeholder="e.g. A", key=f"site_{view_map}_{s['default_name']}"))
                    if st.form_submit_button("Save site names", key=f"save_sites_{view_map}"):
                        mz.save_site_names(view_map, zone.sites, names)
                        get_zones.clear()
                        st.rerun()

    with tab_util:
        utility_tab(ds, casts, team_id, team_labels[team_id], map_name, side, proc, since_key, zones_key)

    with tab_team:
        tr = om.filter_rounds(pr, team_id=team_id, map_name=map_name, side=side)
        rate_any = om.team_op_rounds_rate(tr, team_id)
        st.metric(f"{team_labels[team_id]}: rounds with ≥1 Op on the team", pct(rate_any))
        sh = om.team_op_share(tr, team_id)
        st.dataframe(
            sh.assign(op_rate=sh["op_rate"].map(pct), share_of_team_ops=sh["share_of_team_ops"].map(pct))
              .rename(columns={"player_name": "Player", "rounds": "Rounds", "op_rounds": "Op rounds",
                               "op_kills": "Op kills", "agents": "Agents", "op_rate": "Op rate",
                               "share_of_team_ops": "Share of team Ops"})
              .drop(columns=["player_id"]),
            width="stretch", hide_index=True,
            alt=f"Who holds the Op for {team_labels[team_id]}: players by Op rounds and share of the team's Op rounds",
        )
        if len(tr):
            bym = tr.groupby(["map_name", "side"]).apply(
                lambda d: d.groupby(["game_id", "round_num"])["has_op_start"].any().mean(), include_groups=False
            ).reset_index(name="rounds_with_op")
            bym = bym.assign(Map=bym["map_name"].map(title), Side=bym["side"].map({"attacker": "Attack", "defender": "Defense"}))
            fig = px.bar(bym, x="Map", y="rounds_with_op", color="Side", barmode="group",
                         title="Share of rounds with an Op, by map and side",
                         color_discrete_map={"Attack": DEATH, "Defense": ACCENT})
            fig.update_layout(yaxis_tickformat=".0%", xaxis_title=None, yaxis_title=None, height=360, legend_title_text=None)
            st.plotly_chart(fig, width="stretch", config=PLOT_CONFIG,
                            alt=f"Share of {team_labels[team_id]} rounds with an Op by map and side, highest on {title(bym.loc[bym['rounds_with_op'].idxmax(), 'map_name'])} {bym.loc[bym['rounds_with_op'].idxmax(), 'side']}")

    with tab_league:
        min_r = st.slider("Minimum Op rounds", 5, 100, 20, step=5, key="min_rounds")
        lb = om.leaderboard(om.filter_rounds(pr, map_name=map_name, side=side), min_op_rounds=min_r)
        if lb.empty:
            st.info("No players meet the threshold.")
        else:
            view = lb[["player_name", "team_name", "op_rounds", "op_rate", "op_kpr", "op_kd",
                       "opening_win_rate", "op_round_win_rate", "saved"]].copy()
            names = {"player_name": "Player", "team_name": "Team", "op_rounds": "Op rounds", "op_rate": "Op rate",
                     "op_kpr": "Op kills / Op round", "op_kd": "Op K/D", "opening_win_rate": "Opening duel W%",
                     "op_round_win_rate": "Round W% with Op", "saved": "Saves"}
            st.dataframe(
                view.rename(columns=names).style.format(
                    {names[k]: f for k, f in {"op_rate": "{:.0%}", "op_kpr": "{:.2f}", "op_kd": "{:.2f}",
                                              "opening_win_rate": "{:.0%}", "op_round_win_rate": "{:.0%}",
                                              "op_rounds": "{:.0f}", "saved": "{:.0f}"}.items()}, na_rep="–"),
                width="stretch", hide_index=True,
                alt=f"League Op leaderboard: {len(lb)} players with at least {min_r} Op rounds, most Op rounds first",
            )
            fig = px.scatter(lb, x="opening_win_rate", y="op_kpr", size="op_rounds", hover_name="player_name",
                             color="team_name", title="Opening-duel win rate vs Op kills per Op round",
                             labels={k: v for k, v in names.items()})
            fig.update_layout(xaxis_tickformat=".0%", height=460, showlegend=False)
            st.plotly_chart(fig, width="stretch", config=PLOT_CONFIG,
                            alt=f"Op players with at least {min_r} Op rounds: opening-duel win rate against Op kills per Op round, {len(lb)} players")


main()
