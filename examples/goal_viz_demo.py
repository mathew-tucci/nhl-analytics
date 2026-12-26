"""Visualize all goals from a specific NHL game using Edge tracking sprites.

For each goal event in the game's play-by-play, this script loads the
player-tracking sprite JSON from wsr.nhle.com (or optionally from the local
SQLite replay database ``data/goal_replays.db``) and animates it with matplotlib.

Examples:
    python examples/goal_viz_demo.py
    python examples/goal_viz_demo.py --team NYR --season 20262027 --games 5
    python examples/goal_viz_demo.py --team NYR --season 20262027 --games 5 --local
    python examples/goal_viz_demo.py --local
    python examples/goal_viz_demo.py --local --game-id 2025020087
"""

import argparse
from pathlib import Path
from typing import Optional, Sequence

import matplotlib.pyplot as plt
import matplotlib.animation as animation
from matplotlib.lines import Line2D
from matplotlib.widgets import Button

from nhl_analytics import NHLClient, db, replays
from nhl_analytics.rink import draw_rink_markings, sprite_to_feet

DEFAULT_GAME_ID = 2026020151


def get_goal_event_ids(game_id: int) -> list[int]:
    """Return eventIds for every goal in the game via play-by-play."""
    with NHLClient() as client:
        pbp = client.endpoints.get_game_play_by_play(game_id)
    goals = [p for p in pbp.get("plays", []) if p.get("typeDescKey") == "goal"]
    return [g["eventId"] for g in goals]


def get_team_goals_from_db(team: str, season: int, n_games: int = 1) -> list[dict]:
    """Return every goal from a team's first ``n_games`` regular-season games, from the database.

    Each goal is a dict with game_id, season, event_id, home/away tri-codes,
    the scoring team, period/time, and the score right after the goal.
    """
    with db.connect() as conn:
        games = db.query_df(
            conn,
            """
            select g.id as game_id, g.game_date, a.tri_code as away, h.tri_code as home,
                   g.away_score, g.home_score
            from games g
            join teams h on h.id = g.home_team_id
            join teams a on a.id = g.away_team_id
            where g.season = %s and g.game_type = 2 and %s in (h.tri_code, a.tri_code)
            order by g.start_time_utc, g.id
            limit %s
            """,
            (season, team, n_games),
        )
        if games.empty:
            raise SystemExit(f"No {team} regular-season games for {season} in the database.")
        goals = db.game_goals(conn, games["game_id"].tolist())
    print("Games:\n" + games.to_string(index=False))
    print("Goals:\n" + (goals.to_string(index=False) if not goals.empty else "none"))
    return goals.to_dict("records")


def get_goals_from_sqlite(
    *,
    game_ids: Optional[Sequence[int]] = None,
    season: Optional[int] = None,
    db_path: Optional[Path | str] = None,
    limit: Optional[int] = None,
) -> list[dict]:
    """Load saved goal replays directly from the local SQLite database."""
    conn = replays.connect_replay_db(db_path)
    try:
        return replays.load_saved_replays(
            conn,
            game_ids=game_ids,
            season=season,
            limit=limit,
        )
    finally:
        conn.close()


def goal_label(g: dict) -> str:
    """e.g. 'NYR @ BOS  2026-09-29  |  BOS goal, P3 16:14  |  NYR 0 - 1 BOS'."""
    period = "SO" if g["period_type"] == "SO" else (
        "OT" if g["period_type"] == "OT" else f"P{g['period']}")
    return (
        f"{g['away']} @ {g['home']}  {g['game_date']}  |  {g['team']} goal, {period} {g['time_in_period']}"
        f"  |  {g['away']} {g['away_score']} - {g['home_score']} {g['home']}"
    )


def fetch_sprite_json(session, game_id: int, season: str, event_id: int, url: Optional[str] = None) -> list:
    """Download one goal's tracking frames from wsr.nhle.com."""
    return replays.fetch_sprite_json(session, game_id, season, event_id, url=url)


def animate_goals(goals: list[dict]):
    """Animate all goals in one window with Prev/Next buttons.

    goals: list of {"game_id": int, "event_id": int, "frames": list, "label": str (optional)}
    """
    fig, ax = plt.subplots(figsize=(12, 6))
    fig.subplots_adjust(bottom=0.15)  # room for buttons
    fig.patch.set_facecolor("#eaf2f8")

    # Color per team
    team_colors = {}
    palette = ["#ff5252", "#40c4ff", "#ffd740", "#69f0ae"]

    def get_color(abbrev: str) -> str:
        if abbrev not in team_colors:
            team_colors[abbrev] = palette[len(team_colors) % len(palette)]
        return team_colors[abbrev]

    # Precompute positions per goal (converted to feet from center ice)
    for g in goals:
        g["positions"] = [
            [
                {**p, "x": sprite_to_feet(p["x"], p["y"])[0],
                 "y": sprite_to_feet(p["x"], p["y"])[1]}
                for p in f.get("onIce", {}).values()
            ]
            for f in g["frames"]
        ]

    state = {"goal_idx": 0, "frame_idx": 0}

    def draw_rink_and_title():
        draw_rink_markings(ax)
        g = goals[state["goal_idx"]]
        ax.set_title(
            f"Goal {state['goal_idx'] + 1}/{len(goals)} (game {g['game_id']}, event {g['event_id']})\n"
            + g.get("label", ""),
            color="black", fontsize=12,
        )

    def update(_):
        ax.clear()
        draw_rink_and_title()

        goal = goals[state["goal_idx"]]
        positions = goal["positions"]
        i = state["frame_idx"] % len(positions)

        # Trails: every position up to the current frame per player
        trail_map = {}
        for f in positions[: i + 1]:
            for p in f:
                trail_map.setdefault(p["id"], {"team": p["teamAbbrev"], "pts": []})
                trail_map[p["id"]]["pts"].append((p["x"], p["y"]))
        for d in trail_map.values():
            pts = d["pts"]
            ax.plot([q[0] for q in pts], [q[1] for q in pts],
                    color=get_color(d["team"]), alpha=0.3, lw=1)

        for p in positions[i]:
            ax.scatter(p["x"], p["y"], c=get_color(p["teamAbbrev"]), s=140,
                       edgecolors="white", linewidths=0.6, zorder=3)

        # Legend: which color is which team (the puck has no team)
        teams = sorted({d["team"] for d in trail_map.values() if d["team"]})
        if teams:
            ax.legend(
                handles=[Line2D([], [], marker="o", ls="", color=get_color(t), markersize=9, label=t)
                         for t in teams],
                loc="upper right", fontsize=9, framealpha=0.8,
            )

        state["frame_idx"] += 1
        return []

    def next_goal(_):
        state["goal_idx"] = (state["goal_idx"] + 1) % len(goals)
        state["frame_idx"] = 0

    def prev_goal(_):
        state["goal_idx"] = (state["goal_idx"] - 1) % len(goals)
        state["frame_idx"] = 0

    # Buttons
    ax_prev = fig.add_axes([0.25, 0.04, 0.15, 0.06])
    ax_next = fig.add_axes([0.60, 0.04, 0.15, 0.06])
    btn_prev = Button(ax_prev, "< Prev Goal")
    btn_next = Button(ax_next, "Next Goal >")
    btn_prev.on_clicked(prev_goal)
    btn_next.on_clicked(next_goal)

    anim = animation.FuncAnimation(fig, update, interval=50, blit=False, cache_frame_data=False)
    plt.show()
    plt.close(fig)


def fetch_goal_frames(
    goals: list[dict],
    *,
    use_sqlite: bool = False,
    db_path: Optional[Path | str] = None,
    force: bool = False,
) -> list[dict]:
    """Attach tracking frames to each goal dict (needs game_id, season, event_id); drops failures.

    When ``use_sqlite=True``, frames are loaded from the local SQLite replay DB
    if already present (unless ``force=True``), and any newly downloaded frames
    are saved back to SQLite for future runs.
    """
    replay_conn = replays.connect_replay_db(db_path) if use_sqlite else None
    session = None

    loaded = []
    try:
        for i, g in enumerate(goals, 1):
            gid = int(g["game_id"])
            eid = int(g["event_id"])
            season = str(g["season"])
            url = g.get("ppt_replay_url")
            if url != url:  # pandas NaN
                url = None

            print(f"[{i}/{len(goals)}] Game {gid} goal event {eid}...", end=" ")
            if replay_conn is not None and not force:
                frames = replays.get_saved_replay(replay_conn, gid, eid)
                if frames is not None:
                    print(f"{len(frames)} frames (local sqlite)")
                    loaded.append({**g, "frames": frames})
                    continue

            if session is None:
                session = replays.new_session()
            try:
                frames = fetch_sprite_json(session, gid, season, eid, url=url)
            except Exception as exc:
                print(f"Failed: {exc}")
                continue
            if replay_conn is not None:
                replays.save_replay(replay_conn, gid, season, eid, frames, replay_url=url)
                print(f"{len(frames)} frames (saved to sqlite)")
            else:
                print(f"{len(frames)} frames")
            loaded.append({**g, "frames": frames})
    finally:
        if session is not None:
            session.close()
        if replay_conn is not None:
            replay_conn.close()
    return loaded


def load_game_goals(
    game_id: int,
    season: Optional[str] = None,
    *,
    use_sqlite: bool = False,
    db_path: Optional[Path | str] = None,
    force: bool = False,
) -> list[dict]:
    """Load goals + frames for one game, checking local SQLite first when ``use_sqlite=True``."""
    if use_sqlite and not force:
        saved = get_goals_from_sqlite(game_ids=[game_id], db_path=db_path)
        if saved:
            print(
                f"Loaded {len(saved)} goal(s) for game {game_id} from local SQLite "
                f"({replays.resolve_replay_db_path(db_path)})."
            )
            return saved

    if not season:
        # derive: game IDs start with the season's start year
        season = f"{str(game_id)[:4]}{int(str(game_id)[:4]) + 1}"

    print(f"Fetching goals for game {game_id} (season {season})...")
    event_ids = get_goal_event_ids(game_id)
    print(f"Found {len(event_ids)} goals: {event_ids}")
    return fetch_goal_frames(
        [{"game_id": game_id, "season": season, "event_id": e} for e in event_ids],
        use_sqlite=use_sqlite,
        db_path=db_path,
        force=force,
    )


def run_team_games(
    team: str,
    season: int,
    n_games: int,
    *,
    use_sqlite: bool = False,
    db_path: Optional[Path | str] = None,
    force: bool = False,
) -> None:
    """Animate every goal from a team's first ``n_games`` games of a season (goals from the database)."""
    print(f"Querying database for {team}'s first {n_games} game(s) of {season}...")
    goals = [{**g, "label": goal_label(g)} for g in get_team_goals_from_db(team.upper(), season, n_games)]
    goals = fetch_goal_frames(goals, use_sqlite=use_sqlite, db_path=db_path, force=force)
    if goals:
        animate_goals(goals)
    else:
        print("No goal data to visualize.")


def run_local_goals(
    *,
    game_ids: Optional[Sequence[int]] = None,
    season: Optional[int] = None,
    db_path: Optional[Path | str] = None,
    limit: Optional[int] = None,
) -> None:
    """Animate goals stored in the local SQLite replay database."""
    resolved = replays.resolve_replay_db_path(db_path)
    goals = get_goals_from_sqlite(game_ids=game_ids, season=season, db_path=db_path, limit=limit)
    print(f"Loaded {len(goals)} goal(s) from local SQLite ({resolved}).")
    if goals:
        animate_goals(goals)
    else:
        print("No matching goals found in the local SQLite database.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--team", help="team tri-code, e.g. NYR (reads goals from the Postgres database)")
    parser.add_argument("--season", type=int, help="8-digit season, e.g. 20262027 (with --team or --local)")
    parser.add_argument("--games", type=int, default=1, help="number of the team's first games (with --team)")
    parser.add_argument("--game-id", type=int, nargs="+", help="one or more NHL game IDs to visualize")
    parser.add_argument(
        "--local",
        action="store_true",
        help="use goals/frames stored in the local SQLite replay DB (data/goal_replays.db)",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help=f"path to local SQLite replay DB (implies --local; default: {replays.DEFAULT_REPLAY_DB})",
    )
    parser.add_argument("--limit", type=int, help="max number of goals to load when using --local alone")
    parser.add_argument(
        "--force",
        action="store_true",
        help="re-download frames from NHL.com even if already saved in SQLite",
    )
    args = parser.parse_args()
    use_sqlite = args.local or args.db is not None

    if args.team:
        if not args.season:
            parser.error("--season is required with --team")
        run_team_games(
            args.team,
            args.season,
            args.games,
            use_sqlite=use_sqlite,
            db_path=args.db,
            force=args.force,
        )
        return

    if args.game_id:
        season_str = str(args.season) if args.season else None
        goals = []
        for gid in args.game_id:
            goals.extend(
                load_game_goals(
                    gid,
                    season=season_str,
                    use_sqlite=use_sqlite,
                    db_path=args.db,
                    force=args.force,
                )
            )
        if goals:
            animate_goals(goals)
        else:
            print("No goal data to visualize.")
        return

    if use_sqlite:
        run_local_goals(season=args.season, db_path=args.db, limit=args.limit)
        return

    game_id = int(input(f"Game ID [{DEFAULT_GAME_ID}]: ").strip() or DEFAULT_GAME_ID)
    season = input("Season (8-digit, e.g. 20262027): ").strip() or None
    goals = load_game_goals(game_id, season=season, use_sqlite=False)
    if goals:
        animate_goals(goals)
    else:
        print("No goal data to visualize.")


if __name__ == "__main__":
    main()
