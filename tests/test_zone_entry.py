"""Tests for zone entry detection logic in nhl_analytics.play_identification."""

from __future__ import annotations

import numpy as np
import pytest

from nhl_analytics.play_identification import (
    extract_puck_positions,
    get_ozone,
    has_ozone_entry,
    zone_entry,
)


def _sprite_frames_from_feet(xs_ft: list[float], y_ft: float = 0.0) -> dict:
    """Build a minimal goal_sprite dict from puck x positions in feet from center ice."""
    frames = []
    for i, x_ft in enumerate(xs_ft):
        # Inverse of sprite_to_feet: x_in = (x_ft + 100) * 12, y_in = (42.5 - y_ft) * 12
        frames.append({
            "timeStamp": i,
            "onIce": {
                "1": {
                    "id": 1,
                    "playerId": "",
                    "x": (x_ft + 100.0) * 12.0,
                    "y": (42.5 - y_ft) * 12.0,
                    "sweaterNumber": "",
                    "teamId": "",
                    "teamAbbrev": "",
                }
            },
        })
    return {"frames": frames}


def test_get_ozone_uses_period_specific_home_defending_side():
    # Home defending right -> Home attacks left, Away attacks right (regardless of period)
    assert get_ozone(1, "Home", "right") == "left"
    assert get_ozone(1, "Away", "right") == "right"
    assert get_ozone(2, "Home", "left") == "right"
    assert get_ozone(2, "Away", "left") == "left"
    assert get_ozone(3, "Home", "right") == "left"


def test_has_ozone_entry_cases():
    # Home defending right -> Home attacks left (x < -25)
    # 1. Enters from neutral zone into left ozone -> True
    puck_entry = np.array([[-10.0, 0.0], [-20.0, 0.0], [-30.0, 0.0], [-85.0, 0.0]])
    assert has_ozone_entry(puck_entry, 1, "Home", "right", "O") is True

    # 2. Stays inside left ozone entire clip -> False
    puck_inside = np.array([[-40.0, 0.0], [-60.0, 0.0], [-85.0, 0.0]])
    assert has_ozone_entry(puck_inside, 1, "Home", "right", "O") is False

    # 3. Stays inside left ozone, then cleared out at the end -> False
    puck_post_clear = np.array([[-40.0, 0.0], [-85.0, 0.0], [-10.0, 0.0], [10.0, 0.0]])
    assert has_ozone_entry(puck_post_clear, 1, "Home", "right", "O") is False

    # 4. Enters from neutral zone, scores, then cleared out at the end -> True
    puck_entry_then_clear = np.array([[0.0, 0.0], [-40.0, 0.0], [-85.0, 0.0], [0.0, 0.0]])
    assert has_ozone_entry(puck_entry_then_clear, 1, "Home", "right", "O") is True

    # 5. Goal scored from outside the blue line (zone_code='N') -> False
    puck_long_shot = np.array([[10.0, 0.0], [-10.0, 0.0], [-50.0, 0.0], [-89.0, 0.0]])
    assert has_ozone_entry(puck_long_shot, 1, "Home", "right", "N") is False


def test_zone_entry_converts_sprite_inches_to_feet_and_derives_team_type():
    # Home=54 defends 'right' in P1 -> Home attacks 'left' (x < -25 ft)
    sprite_entry = _sprite_frames_from_feet([-10.0, -30.0, -85.0])
    sprite_no_entry = _sprite_frames_from_feet([-40.0, -60.0, -85.0])

    game_info = {
        "period": 1,
        "home_team_id": 54,
        "away_team_id": 20,
        "event_owner_team_id": 54,
        "home_defending_side": "right",
        "zone_code": "O",
    }

    puck = extract_puck_positions(sprite_entry)
    assert np.allclose(puck[:, 0], [-10.0, -30.0, -85.0])
    assert zone_entry(sprite_entry, game_info) == 1
    assert zone_entry(sprite_no_entry, game_info) == 0

    # Away (20) attacks 'right' when Home defends 'right'
    away_info = {**game_info, "event_owner_team_id": 20}
    sprite_away_entry = _sprite_frames_from_feet([10.0, 40.0, 85.0])
    assert zone_entry(sprite_away_entry, away_info) == 1
