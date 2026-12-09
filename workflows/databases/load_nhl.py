"""Load NHL data into the Supabase Postgres database.

Requires DATABASE_URL (see .env.example). Every command is safe to re-run:
rows are upserted, and play-by-play is only fetched for games not yet stored.

    python workflows/databases/load_nhl.py init
    python workflows/databases/load_nhl.py teams
    python workflows/databases/load_nhl.py standings
    python workflows/databases/load_nhl.py games 2026-11-01 2026-11-07
    python workflows/databases/load_nhl.py plays 2026-11-01 2026-11-07
"""

import argparse

from nhl_analytics import NHLClient, db


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="create tables (idempotent)")
    sub.add_parser("teams", help="upsert all teams")
    sub.add_parser("standings", help="upsert today's standings snapshot")
    for name, text in (
        ("games", "upsert scheduled games in a date range"),
        ("plays", "load play-by-play for finished games in a date range that have none stored"),
    ):
        p = sub.add_parser(name, help=text)
        p.add_argument("start_date", help="YYYY-MM-DD")
        p.add_argument("end_date", help="YYYY-MM-DD")
    args = parser.parse_args()

    with db.connect() as conn:
        if args.command == "init":
            db.init_schema(conn)
            print("Schema ready.")
        elif args.command == "teams":
            with NHLClient(api="edge") as stats:
                print(f"Upserted {db.load_teams(conn, stats)} teams.")
        elif args.command == "standings":
            with NHLClient() as web:
                print(f"Upserted {db.load_standings(conn, web)} standings rows.")
        elif args.command == "games":
            with NHLClient() as web:
                print(f"Upserted {db.load_games(conn, web, args.start_date, args.end_date)} games.")
        elif args.command == "plays":
            game_ids = db.games_missing_plays(conn, args.start_date, args.end_date)
            print(f"{len(game_ids)} finished games without plays.")
            with NHLClient() as web:
                for game_id in game_ids:
                    n = db.load_plays(conn, web, game_id)
                    conn.commit()
                    print(f"  {game_id}: {n} plays")


if __name__ == "__main__":
    main()
