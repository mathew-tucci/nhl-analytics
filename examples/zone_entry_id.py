"""Identify if a zone entry occurred during a goal's tracking sprite frames.

Goal metadata (event IDs, scoring team, ``home_defending_side``, and replay
URLs) is loaded from the Postgres database via ``nhl_analytics.db``. Raw
10 Hz sprite JSON frames are stored locally in SQLite (``data/goal_replays.db``
by default) via ``nhl_analytics.replays``, downloading from ``wsr.nhle.com``
only when a goal is not yet saved locally.

Filtering should eventually remove goals scored beyond the blue line,
retrievals + turnovers by the defending team, and other edge cases.

Examples:
    python examples/zone_entry_id.py
    python examples/zone_entry_id.py 2025020087 2026020151
    python examples/zone_entry_id.py --force 2025020087
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Optional, Sequence

import numpy as np

from nhl_analytics import db, replays
from nhl_analytics.play_identification import zone_entry

DEFAULT_GAME_IDS = [2025020087]


def load_goals_with_sprites(
    game_ids: int | Sequence[int],
    *,
    db_path: Optional[Path | str] = None,
    force: bool = False,
    verbose: bool = True,
) -> list[dict]:
    """Load goals (including ``home_defending_side``) from Postgres and sprite JSONs from local SQLite.

    Connects to Postgres via ``db.connect()`` and the local SQLite database at
    ``db_path`` (default ``data/goal_replays.db``) via ``replays.connect_replay_db()``.
    Any goal replay not yet present in the local SQLite database is fetched from
    ``wsr.nhle.com`` and saved automatically so future runs avoid network calls.
    """
    replay_conn = replays.connect_replay_db(db_path)
    try:
        with db.connect() as pg_conn:
            return replays.load_game_goal_replays(
                game_ids,
                force=force,
                pg_conn=pg_conn,
                replay_conn=replay_conn,
                verbose=verbose,
            )
    finally:
        replay_conn.close()


def build_game_info(goal: dict) -> dict:
    """Select the Postgres metadata fields expected by ``play_identification.zone_entry``."""
    scoring_team_type = (
        "Home" if goal["event_owner_team_id"] == goal["home_team_id"] else "Away"
    )
    return {
        "game_id": goal["game_id"],
        "event_id": goal["event_id"],
        "period": goal["period"],
        "scoring_team_type": scoring_team_type,
        "home_team_id": goal["home_team_id"],
        "away_team_id": goal["away_team_id"],
        "event_owner_team_id": goal["event_owner_team_id"],
        "home_defending_side": goal["home_defending_side"],
        "zone_code": goal["zone_code"],
    }


def check_goals_for_zone_entries(goals: Sequence[dict]) -> np.ndarray:
    """Check each goal (sprite frames + Postgres metadata) for a zone entry."""
    zone_entry_bool = np.zeros(len(goals), dtype=bool)
    for i, goal in enumerate(goals):
        goal_sprite = {
            "game_id": goal["game_id"],
            "event_id": goal["event_id"],
            "frames": goal["frames"],
        }
        game_info = build_game_info(goal)
        zone_entry_bool[i] = bool(zone_entry(goal_sprite, game_info))
    return zone_entry_bool


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Load goal sprite JSONs for game ID(s) and check for zone entries."
    )
    parser.add_argument(
        "game_ids",
        nargs="*",
        type=int,
        default=DEFAULT_GAME_IDS,
        help=f"One or more NHL game IDs (default: {DEFAULT_GAME_IDS})",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help=f"Path to local SQLite replay DB (default: {replays.DEFAULT_REPLAY_DB})",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download sprite JSONs from NHL.com even if already saved locally.",
    )
    args = parser.parse_args()

    goals = load_goals_with_sprites(args.game_ids, db_path=args.db, force=args.force, verbose=True)
    if not goals:
        print(f"No goals with tracking replays found in database for game_ids={args.game_ids}.")
        return

    zone_entry_bool = check_goals_for_zone_entries(goals)

    print("\nSummary:")
    for goal, is_entry in zip(goals, zone_entry_bool):
        side_label = "Home" if goal["event_owner_team_id"] == goal["home_team_id"] else "Away"
        print(
            f"  game={goal['game_id']} event={goal['event_id']:>4} "
            f"P{goal['period']} {goal['time_in_period']} "
            f"{goal['away']}@{goal['home']} scorer={goal['team']}({side_label}) "
            f"home_defending={goal['home_defending_side']} zone={goal['zone_code']} "
            f"frames={len(goal['frames'])} zone_entry={bool(is_entry)}"
        )


if __name__ == "__main__":
    main()
