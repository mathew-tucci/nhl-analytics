"""

    Methods and filters used to try to automatically identify
    certain play types (zone entries) from NHL sprite / tracking
    data.

    Annotating a series of clips might help with this.

"""

import numpy as np

# imports from rink will help us with these IDs
from nhl_analytics.rink import BLUE_LINE_X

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
