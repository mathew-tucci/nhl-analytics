"""Sync NHL goal replay sprite JSONs into a local SQLite database.

Queries Postgres (via ``nhl_analytics.db``) for goals with tracking replay URLs
and downloads the 10 Hz sprite JSON (10-14 s leading up to each goal) into a
local SQLite database (default ``data/goal_replays.db``).

By default, every goal is checked against the local SQLite database first and
skipped without sending an HTTP request if already stored. Pass ``--force`` to
re-download existing replays.

Examples:
    python workflows/databases/goal_replays.py --game-id 2025020087 2026020151
    python workflows/databases/goal_replays.py --season 20262027 --team NYR
    python workflows/databases/goal_replays.py --start-date 2026-10-01 --end-date 2026-10-31
"""

from __future__ import annotations

import argparse
from pathlib import Path

from nhl_analytics import db, replays


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--game-id", type=int, nargs="+", help="Specific NHL game ID(s)")
    parser.add_argument("--season", type=int, help="8-digit season, e.g. 20262027")
    parser.add_argument("--team", help="Team tri-code, e.g. NYR")
    parser.add_argument("--start-date", help="Start game date (YYYY-MM-DD, inclusive)")
    parser.add_argument("--end-date", help="End game date (YYYY-MM-DD, inclusive)")
    parser.add_argument("--limit", type=int, help="Maximum number of goals to process")
    parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help=f"Path to local SQLite replay DB (default: {replays.DEFAULT_REPLAY_DB})",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download sprite JSONs even if they already exist in the local DB",
    )
    args = parser.parse_args()

    with db.connect() as pg_conn:
        goals_df = db.goals_for_replays(
            pg_conn,
            game_ids=args.game_id,
            season=args.season,
            start_date=args.start_date,
            end_date=args.end_date,
            team=args.team,
            limit=args.limit,
        )

    if goals_df.empty:
        print("No matching goals with ppt_replay_url found in Postgres.")
        return

    replay_conn = replays.connect_replay_db(args.db)
    try:
        existing = set() if args.force else replays.saved_replay_keys(replay_conn)
        records = goals_df.to_dict("records")
        to_fetch = [
            g for g in records
            if (int(g["game_id"]), int(g["event_id"])) not in existing
        ]
        skipped = len(records) - len(to_fetch)
        print(
            f"Found {len(records)} goals with replay URLs "
            f"({skipped} already in {replays.resolve_replay_db_path(args.db)}, {len(to_fetch)} to fetch)."
        )
        if not to_fetch:
            return

        saved = 0
        failed = 0
        with replays.new_session() as session:
            for idx, goal in enumerate(to_fetch, 1):
                gid = int(goal["game_id"])
                eid = int(goal["event_id"])
                season = int(goal["season"])
                url = goal["ppt_replay_url"]
                try:
                    frames = replays.fetch_sprite_json(session, gid, season, eid, url=url)
                    replays.save_replay(replay_conn, gid, season, eid, frames, replay_url=url)
                    saved += 1
                    print(f"  [{idx}/{len(to_fetch)}] game {gid} event {eid}: saved {len(frames)} frames")
                except Exception as exc:
                    failed += 1
                    print(f"  [{idx}/{len(to_fetch)}] game {gid} event {eid}: FAILED ({exc})")

        print(f"Done: saved {saved}, skipped {skipped}, failed {failed}.")
    finally:
        replay_conn.close()


if __name__ == "__main__":
    main()
