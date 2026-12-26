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
from nhl_analytics.rink import BLUE_LINE_X, sprite_to_feet
# from nhl_analytics.db import (
#     query_df,
#     connect
# )
from nhl_analytics import db

# might be best to move this function to db, but
# keeping it here for now:
def get_home_team_side(game_id, event_id):
    # assume the default database
    with db.connect() as conn:
        home_team_side = db.query_df(
            conn,
            "SELECT home_defending_side FROM plays WHERE event_id = %s AND game_id = %s",
            (event_id, game_id),
        )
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

# consider defining a special function that is a 'not'-like funciton
# to help with determining zone.
def get_oppo_zone(zone):
    if zone == 'left':
        oppo_zone = 'right'
    else:
        oppo_zone = 'left'

    return oppo_zone

def get_ozone(period, scoring_team_type, home_team_side):
    """Determine the scoring team's offensive zone side ('left' or 'right').

    ``home_team_side`` (from ``plays.home_defending_side`` / NHL API
    ``homeTeamDefendingSide``) already changes each period and gives the side
    the home team is defending *during that play's period* — not just at the
    start of the game. No period-parity flip is needed.
    """
    if home_team_side not in ("left", "right"):
        raise ValueError(f"home_team_side must be 'left' or 'right', got {home_team_side!r}")

    home_team_dzone = home_team_side

    team_type = str(scoring_team_type).lower()
    if team_type == "home":
        scoring_team_ozone = get_oppo_zone(home_team_dzone)
    elif team_type == "away":
        scoring_team_ozone = home_team_dzone
    else:
        raise ValueError(f"scoring_team_type must be 'Home' or 'Away', got {scoring_team_type!r}")

    return scoring_team_ozone

# intentionally expose inputs to the 'model' / filter / equation to make this
# easier to understand.
#
# might need to add functions to define 'event_has...' vs. 'goal_has...' as a
# goal comes from the nhl api and has a zone code that can tell us if the
# goal was scored from outside the blue. I guess for non-goals / generic events
# it might be easier, but distinguishing btw a dump and a controlled entry could
# be nice - need to think about how to do this.
def has_ozone_entry(puck, period, scoring_team_type, home_team_side, zone_code):
    """
        puck: (N, 2) array of (x, y) puck coordinates in feet from center ice across goal frames.
        period: period when the goal was scored
        scoring_team_type: which team scored ('Home' or 'Away')
        home_team_side: side of the rink the home team defends in this period ('right' or 'left')
        zone_code: NHL play zone code for the goal ('O', 'N', 'D', or None)
    """
    if len(puck) == 0:
        return False

    # 1. determine where the ozone is (for the scoring team)
    ozone = get_ozone(period, scoring_team_type, home_team_side)

    # 2. check for the puck being out of the ozone in one frame and in the ozone in
    #    a following frame.
    if ozone == 'left':
        # find all time points when the puck is out of the ozone
        not_in_ozone_list = puck[:, 0] > (BLUE_LINE_X * -1)
    elif ozone == 'right':
        # find all time points when the puck is out of the ozone
        not_in_ozone_list = puck[:, 0] < BLUE_LINE_X
    else:
        raise ValueError("ozone must be 'left' or 'right'")

    not_in_ozone = np.where(not_in_ozone_list)[0]
    if len(not_in_ozone) == 0:
        return False

    ozone_entry_bool = True

    # assuming that the puck doesn't return to the ozone after
    # an angry defenseman shoots the puck down the ice, if the last
    # frame has the puck out of the ozone and the puck only exited
    # once (contiguous run with no re-entry gap), flag as not an entry.
    ozone_frame_tracker = np.diff(not_in_ozone)
    no_reentry_gap = (len(ozone_frame_tracker) == 0) or (np.max(ozone_frame_tracker) == 1)

    if not_in_ozone_list[-1] and no_reentry_gap:
        ozone_entry_bool = False

    # also filter goals scored from outside the offensive zone when there was
    # only a single contiguous stretch outside the ozone (e.g. shot from NZ/DZ).
    if (zone_code != 'O') and no_reentry_gap:
        ozone_entry_bool = False

    return ozone_entry_bool


def extract_puck_positions(goal_sprite):
    """Extract (N, 2) puck (x, y) coordinates in feet from center ice across frames."""
    coords = []
    for frame in goal_sprite.get("frames", []):
        on_ice = frame.get("onIce") or {}
        puck_obj = on_ice.get("1")
        if puck_obj is None:
            puck_obj = next((obj for obj in on_ice.values() if not obj.get("teamId")), None)
        if puck_obj is not None:
            coords.append(sprite_to_feet(puck_obj["x"], puck_obj["y"]))
    if not coords:
        return np.empty((0, 2), dtype=float)
    return np.asarray(coords, dtype=float)


def zone_entry(goal_sprite, game_info):
    """Identify whether a zone entry occurred in a goal's tracking frames.

    Parameters
    ----------
    goal_sprite : dict
        Dict containing ``"frames"`` (raw NHL sprite JSON frames).
    game_info : dict
        Play/game metadata from Postgres (e.g. from ``db.game_goals``):
        ``period``, ``home_defending_side`` (or ``home_team_side``),
        ``zone_code``, and either ``scoring_team_type`` ('Home'/'Away') or
        ``event_owner_team_id`` + ``home_team_id``.
    """
    # 1. get puck positions in feet from center ice across all goal frames
    puck = extract_puck_positions(goal_sprite)

    # 2. get pertinent information regarding team orientations
    period = game_info["period"]
    scoring_team_type = game_info.get("scoring_team_type")
    if scoring_team_type is None:
        scoring_team_type = (
            "Home" if game_info["event_owner_team_id"] == game_info["home_team_id"] else "Away"
        )
    home_team_side = game_info.get("home_defending_side") or game_info.get("home_team_side")
    zone_code = game_info.get("zone_code")

    # 3. detect whether the puck entered the scoring team's offensive zone
    return int(has_ozone_entry(puck, period, scoring_team_type, home_team_side, zone_code))
