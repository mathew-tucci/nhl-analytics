"""

    Methods and filters used to try to automatically identify
    certain play types (zone entries) from NHL sprite / tracking
    data.

    Annotating a series of clips might help with this.

    For certain play types, rink orientation needs to be known.
    To handle this, info can be routed as follows:

    event_id -> postgre lookup for home team side -> calculation

    The additional DB query is required because the goal jsons
    do not store the home team defending side. It might make
    sense to modify the jsons with this information to prevent
    repeated queries to the subapase DB.

"""

import numpy as np

# imports from rink will help us with these IDs
from nhl_analytics.rink import BLUE_LINE_X
# from nhl_analytics.db import (
#     query_df,
#     connect
# )
from nhl_analytics import db

# might be best to move this function to db, but
# keeping it here for now:
def get_home_team_side(game_id, event_id):
    # def get_team_goals_from_db(team: str, season: int, n_games: int = 1) -> list[dict]:

    # assume the default databse
    with db.connect() as conn:
            # SELECT home_defending_side FROM plays WHERE (event_id=332 AND game_id=2025020087)
            # ^ this returns the home defending side.
            #
            # we'll also need to figure out whether home or away scored...
            # so there will be another level to this.

            sql_query_str = f"SELECT home_defending_side FROM plays WHERE (event_id={event_id} AND game_id={game_id});"
            home_team_side = db.query_df(
                            conn,
                            sql_query_str
                        )
                        
            # home_team_side = db.query_df(
            #     conn,
            #     """
            #     select g.id as game_id, g.game_date, a.tri_code as away, h.tri_code as home,
            #         g.away_score, g.home_score
            #     """
            # )
            # if games.empty:
            #     raise SystemExit(f"No {team} regular-season games for {season} in the database.")
            
            return home_team_side


# method for checking what zone the puck is in
#
# NOTE: I'm not sure if this is automatically populated
#       from the puck-tracking feed; I think we need to
#       access the play-by-play tracking via the API
#       to figure out what 
def getZone(puck):

    # homeTeamDefendingSide - this flag / field
    # can determine the orientation of the rink.

    return 0

def isInOzone(puck0, goal_sprite):
    return 'aaaa'

# no clue how to best implement this
def zone_entry(goal_sprite):
    """
    
        Identifies zone entries from player tracking data.

        Various methods and filters will need to be tested!
    
    """

    # 0. figure out who scored (this is likely already stored in the DB)
    # (need to orient which way the puck is traveling / which line to check)
    #
    # I'm gonna guess for now and say that the away team is always on the
    # left of the plots, and sides change after each period.
    #
    # this is definitely not true after checking the first 3 ranger games;
    # I'm not sure if there's a rule for this.

    # NOTE: there could be an easier way. the goal itself
    #       will likely contain other information (player 
    #       positions when the goal is scored) that can be
    #       used to figure this out; puck location
    #       could also be used.
    #
    #       it could be worth implementing and testing these
    #       on the *entire* databse to verify that they
    #       work as intended!

    # 0. approah A: home team defending side query

    # TODO: add a sign or other means of orienting this

    # 1. get the initial puck position
    puck0 = np.zeros(2)
    puck0[0] = goal_sprite['frames'][0]['onIce']['1']['x']
    puck0[1] = goal_sprite['frames'][0]['onIce']['1']['y']

    # 2. unless the goal was scored from outside the blue line,
    #    the initial puck position alone can determine if a zone
    #    entry occured.
    #
    #   TODO: if cheap, it's likely worth adding this filter

    zone_entry = 0

    if not isInOzone(puck0, goal_sprite):
        zone_entry = 1

    return zone_entry
