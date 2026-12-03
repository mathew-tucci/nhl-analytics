"""Visualize all goals from a specific NHL game using Edge tracking sprites.

For each goal event in the game's play-by-play, this script downloads the
player-tracking sprite JSON from wsr.nhle.com and animates it with matplotlib.

Run:  python examples\\help_goal_demo.py

Or pull the goals from the database (a team's first N regular-season games):
      python examples\\goal_viz_demo.py --team NYR --season 20262027 --games 5
"""

import argparse

import matplotlib.pyplot as plt
import matplotlib.animation as animation
import requests
from matplotlib.lines import Line2D
from matplotlib.widgets import Button

from nhl_analytics import NHLClient, db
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
        goals = db.query_df(
            conn,
            """
            select g.id as game_id, g.season, g.game_date, a.tri_code as away, h.tri_code as home,
                   p.event_id, p.period, p.period_type, p.time_in_period, o.tri_code as team,
                   (p.details ->> 'awayScore')::int as away_score,
                   (p.details ->> 'homeScore')::int as home_score
            from plays p
            join games g on g.id = p.game_id
            join teams h on h.id = g.home_team_id
            join teams a on a.id = g.away_team_id
            left join teams o on o.id = p.event_owner_team_id
            where p.game_id = any(%s) and p.type_desc_key = 'goal'
            order by g.start_time_utc, p.sort_order
            """,
            (games["game_id"].tolist(),),
        )
    print("Games:\n" + games.to_string(index=False))
    print("Goals:\n" + (goals.to_string(index=False) if not goals.empty else "none"))
    return goals.to_dict("records")


def goal_label(g: dict) -> str:
    """e.g. 'NYR @ BOS  2026-09-29  |  BOS goal, P3 16:14  |  NYR 0 - 1 BOS'."""
    period = "SO" if g["period_type"] == "SO" else (
        "OT" if g["period_type"] == "OT" else f"P{g['period']}")
    return (
        f"{g['away']} @ {g['home']}  {g['game_date']}  |  {g['team']} goal, {period} {g['time_in_period']}"
        f"  |  {g['away']} {g['away_score']} - {g['home_score']} {g['home']}"
    )


def fetch_sprite_json(session: requests.Session, game_id: int, season: str, event_id: int) -> list:
    """Download one goal's tracking frames from wsr.nhle.com."""
    page_url = f"https://www.nhl.com/ppt-replay/goal/{game_id}/{event_id}/"
    json_url = f"https://wsr.nhle.com/sprites/{season}/{game_id}/ev{event_id}.json"

    # Hit the HTML page once per event for cookies/referer
    session.get(page_url, headers={"Accept": "text/html,application/xhtml+xml"})
    resp = session.get(
        json_url,
        headers={
            "Accept": "application/json, text/plain, */*",
            "Origin": "https://www.nhl.com",
            "Referer": page_url,
        },
    )
    resp.raise_for_status()
    return resp.json()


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


def fetch_goal_frames(goals: list[dict]) -> list[dict]:
    """Attach tracking frames to each goal dict (needs game_id, season, event_id); drops failures."""
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept-Language": "en-US,en;q=0.9",
    })

    loaded = []
    for i, g in enumerate(goals, 1):
        print(f"[{i}/{len(goals)}] Game {g['game_id']} goal event {g['event_id']}...", end=" ")
        try:
            frames = fetch_sprite_json(session, g["game_id"], str(g["season"]), g["event_id"])
        except Exception as exc:
            print(f"Failed: {exc}")
            continue
        print(f"{len(frames)} frames")
        loaded.append({**g, "frames": frames})
    return loaded


def run_team_games(team: str, season: int, n_games: int) -> None:
    """Animate every goal from a team's first ``n_games`` games of a season (goals from the database)."""
    print(f"Querying database for {team}'s first {n_games} game(s) of {season}...")
    goals = [{**g, "label": goal_label(g)} for g in get_team_goals_from_db(team.upper(), season, n_games)]
    goals = fetch_goal_frames(goals)
    if goals:
        animate_goals(goals)
    else:
        print("No goal data to visualize.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--team", help="team tri-code, e.g. NYR (reads goals from the database)")
    parser.add_argument("--season", type=int, help="8-digit season, e.g. 20262027 (with --team)")
    parser.add_argument("--games", type=int, default=1, help="number of the team's first games (with --team)")
    args = parser.parse_args()

    if args.team:
        if not args.season:
            parser.error("--season is required with --team")
        run_team_games(args.team, args.season, args.games)
        return

    game_id = int(input(f"Game ID [{DEFAULT_GAME_ID}]: ").strip() or DEFAULT_GAME_ID)
    season = input("Season (8-digit, e.g. 20262027): ").strip()
    if not season:
        # derive: game IDs start with the season's start year
        season = f"{str(game_id)[:4]}{int(str(game_id)[:4]) + 1}"

    print(f"Fetching goals for game {game_id} (season {season})...")
    event_ids = get_goal_event_ids(game_id)
    print(f"Found {len(event_ids)} goals: {event_ids}")

    goals = fetch_goal_frames([{"game_id": game_id, "season": season, "event_id": e} for e in event_ids])
    if goals:
        animate_goals(goals)
    else:
        print("No goal data to visualize.")


if __name__ == "__main__":
    main()
