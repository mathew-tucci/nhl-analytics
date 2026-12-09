"""Animate every goal from the NY Rangers' first 5 games of the 2026-27 season.

Goals (teams, period, time, score) come from the Supabase database; tracking
frames come from wsr.nhle.com. Use Prev/Next to step through goals.

Run:  python examples\\rangers_first5_demo.py
"""

from goal_viz_demo import run_team_games

if __name__ == "__main__":
    run_team_games("NYR", 20262027, n_games=5)
