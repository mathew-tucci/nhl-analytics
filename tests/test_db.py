"""Tests for the API payload -> database row transforms (no database needed)."""

from nhl_analytics import db

GAME = {
    "id": 2026020227,
    "season": 20262027,
    "gameType": 2,
    "venue": {"default": "Lenovo Center"},
    "startTimeUTC": "2026-11-01T18:00:00Z",
    "gameState": "OFF",
    "gameScheduleState": "OK",
    "awayTeam": {"id": 52, "abbrev": "WPG", "placeName": {"default": "Winnipeg"},
                 "commonName": {"default": "Jets"}, "score": 0},
    "homeTeam": {"id": 12, "abbrev": "CAR", "placeName": {"default": "Carolina"},
                 "commonName": {"default": "Hurricanes"}, "score": 7},
    "gameOutcome": {"lastPeriodType": "REG"},
}

GOAL = {
    "eventId": 119,
    "periodDescriptor": {"number": 1, "periodType": "REG", "maxRegulationPeriods": 3},
    "timeInPeriod": "05:16",
    "timeRemaining": "14:44",
    "situationCode": "1541",
    "homeTeamDefendingSide": "right",
    "typeCode": 505,
    "typeDescKey": "goal",
    "sortOrder": 74,
    "details": {"xCoord": -53, "yCoord": 11, "zoneCode": "O", "shotType": "snap",
                "scoringPlayerId": 8480336, "eventOwnerTeamId": 12},
    "pptReplayUrl": "https://wsr.nhle.com/sprites/20262027/2026020227/ev119.json",
}


def test_game_row():
    row = db.game_row(GAME, "2026-11-01")
    assert row["id"] == 2026020227
    assert row["game_date"] == "2026-11-01"
    assert row["venue"] == "Lenovo Center"
    assert (row["home_team_id"], row["away_team_id"]) == (12, 52)
    assert (row["home_score"], row["away_score"]) == (7, 0)
    assert row["last_period_type"] == "REG"


def test_game_row_unplayed_game_has_no_scores():
    game = {**GAME, "gameState": "FUT"}
    game["homeTeam"] = {k: v for k, v in GAME["homeTeam"].items() if k != "score"}
    del game["gameOutcome"]
    row = db.game_row(game, "2026-11-01")
    assert row["home_score"] is None
    assert row["last_period_type"] is None


def test_game_team_row():
    assert db.game_team_row(GAME["homeTeam"]) == {
        "id": 12, "tri_code": "CAR", "full_name": "Carolina Hurricanes", "franchise_id": None,
    }


def test_play_row_goal():
    row = db.play_row(2026020227, GOAL)
    assert (row["game_id"], row["event_id"], row["sort_order"]) == (2026020227, 119, 74)
    assert (row["period"], row["period_type"]) == (1, "REG")
    assert (row["x_coord"], row["y_coord"], row["shot_type"]) == (-53, 11, "snap")
    assert row["event_owner_team_id"] == 12
    assert row["details"].obj == {"scoringPlayerId": 8480336}
    assert row["ppt_replay_url"].endswith("ev119.json")


def test_play_row_without_details():
    play = {k: v for k, v in GOAL.items() if k not in ("details", "pptReplayUrl")}
    row = db.play_row(1, {**play, "typeDescKey": "period-start"})
    assert row["details"] is None
    assert row["x_coord"] is None
    assert row["ppt_replay_url"] is None


def test_standing_row():
    s = {"date": "2026-12-03", "seasonId": 20262027, "teamAbbrev": {"default": "CAR"},
         "teamName": {"default": "Carolina Hurricanes"}, "conferenceName": "Eastern",
         "divisionName": "Metropolitan", "gamesPlayed": 27, "wins": 21, "losses": 3,
         "otLosses": 3, "points": 45, "pointPctg": 0.833333, "goalFor": 111,
         "goalAgainst": 58, "leagueSequence": 1}
    row = db.standing_row(s)
    assert (row["snapshot_date"], row["team_abbrev"]) == ("2026-12-03", "CAR")
    assert (row["goals_for"], row["goals_against"]) == (111, 58)
    assert row["raw"].obj == s


def test_rows_of_a_kind_share_columns():
    # _upsert builds one statement from the first row's keys.
    bare = {"eventId": 1, "sortOrder": 1, "typeDescKey": "period-start"}
    assert list(db.play_row(1, GOAL)) == list(db.play_row(1, bare))
