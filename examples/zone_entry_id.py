"""

    Identifies if a zone entry occured during the sprite frame

    Filtering should eventually remove goals scored beyond the
    blue line, retrievals + turnovers by the defending team,
    and other edge cases. Not implemented yet.

"""

import numpy as np

from nhl_analytics.play_identification import (
    zone_entry,
    get_home_team_side
)
from goal_viz_demo import (
    get_team_goals_from_db,
    fetch_goal_frames,
    goal_label
)

from nhl_analytics import NHLClient, db


# def run_team_games(team: str, season: int, n_games: int) -> None:
#     """Animate every goal from a team's first ``n_games`` games of a season (goals from the database)."""
#     print(f"Querying database for {team}'s first {n_games} game(s) of {season}...")
#     goals = [{**g, "label": goal_label(g)} for g in get_team_goals_from_db(team.upper(), season, n_games)]
#     goals = fetch_goal_frames(goals)
#     if goals:
#         animate_goals(goals)
#     else:
#         print("No goal data to visualize.")

def get_sample_goals(team: str, season: int, n_games: int) -> None:
    print(f"Querying database for {team}'s first {n_games} game(s) of {season}...")
    goals = [{**g, "label": goal_label(g)} for g in get_team_goals_from_db(team.upper(), season, n_games)]
    
    # the goal frames seem to still be fetched from the NHL API; might want
    # to store these locally and/or to a DB somewhere.
    goals = fetch_goal_frames(goals)

    return goals

def check_goals_for_zone_entries(goals):

    # for each goal, check if a zone entry occured
    
    # there's always a chance that multiple zone entries occured;
    # can filter this later.
    zone_entry_bool = np.zeros(len(goals), dtype=np.bool)
    for goal, i in enumerate(goals):
        zone_entry_bool[i] = zone_entry(goal)

    return zone_entry_bool


DEFAULT_GAME_ID = 2026020151

def get_goals_and_teampos(game_id: int) -> list[int]:
    """Return eventIds for every goal in the game via play-by-play."""
    with NHLClient() as client:
        pbp = client.endpoints.get_game_play_by_play(game_id)
    goals = [p for p in pbp.get("plays", []) if p.get("typeDescKey") == "goal"]
    
    # also get the home team orientation for the goals
    # breakpoint()
    # goals[i]['homeTeamDefendingSide'] contains the side.
    return [g["eventId"] for g in goals]
    

if __name__ == "__main__":

    # obtain all the goals from the database
    # goals = get_sample_goals("NYR", 20262027, n_games=1)

    # separately get the play-by-play to associate home team position
    # with the goal event (can batch-process this later, and the
    # play-by-play might already by in the DB.)

    goal_and_team_pos = get_goals_and_teampos(DEFAULT_GAME_ID)

    # directly call the get_home_team_side method to test
    # quickly here
    event_id=332
    game_id=2025020087
    test_side = get_home_team_side(game_id, event_id)

    # 12/8/26 the above code works but is a pd.df
    # breakpoint()

    # check if a zone entry occured for each goal
    # zone_entry_bool = check_goals_for_zone_entries(goals)
    
    # compare results to manually annotated data
