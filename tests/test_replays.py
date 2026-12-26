"""Tests for local SQLite goal replay storage and loading (no Postgres/network needed)."""

from __future__ import annotations

import pandas as pd

from nhl_analytics import db, replays

SAMPLE_FRAMES = [
    {
        "timeStamp": 17925520986,
        "onIce": {
            "54079": {
                "id": 54079,
                "playerId": 8479394,
                "x": 1200.0,
                "y": 510.0,
                "sweaterNumber": 79,
                "teamId": 54,
                "teamAbbrev": "VGK",
            },
            "1": {
                "id": 1,
                "playerId": "",
                "x": 942.3924,
                "y": 1012.1327,
                "sweaterNumber": "",
                "teamId": "",
                "teamAbbrev": "",
            },
        },
    }
]


def test_sqlite_save_and_load_roundtrip(tmp_path):
    db_path = tmp_path / "replays.db"
    conn = replays.connect_replay_db(db_path)
    try:
        assert not replays.has_replay(conn, 2025020087, 332)
        assert replays.get_saved_replay(conn, 2025020087, 332) is None

        replays.save_replay(
            conn,
            game_id=2025020087,
            season=20252026,
            event_id=332,
            frames=SAMPLE_FRAMES,
            replay_url="https://wsr.nhle.com/sprites/20252026/2025020087/ev332.json",
        )

        assert replays.has_replay(conn, 2025020087, 332)
        assert replays.saved_replay_keys(conn) == {(2025020087, 332)}
        assert replays.saved_replay_keys(conn, [2025020087]) == {(2025020087, 332)}
        assert replays.saved_replay_keys(conn, [9999999999]) == set()
        assert replays.get_saved_replay(conn, 2025020087, 332) == SAMPLE_FRAMES
    finally:
        conn.close()


def test_get_or_fetch_fetches_once_then_uses_sqlite(tmp_path, monkeypatch):
    conn = replays.connect_replay_db(tmp_path / "replays.db")
    calls = []

    def fake_fetch(session, game_id, season, event_id, url=None):
        calls.append((game_id, season, event_id, url))
        return SAMPLE_FRAMES

    monkeypatch.setattr(replays, "fetch_sprite_json", fake_fetch)
    try:
        url = "https://wsr.nhle.com/sprites/20252026/2025020087/ev332.json"
        first = replays.get_or_fetch_replay(conn, 2025020087, 20252026, 332, url=url)
        second = replays.get_or_fetch_replay(conn, 2025020087, 20252026, 332, url=url)
        assert first == SAMPLE_FRAMES
        assert second == SAMPLE_FRAMES
        assert len(calls) == 1

        # force=True bypasses SQLite cache and refreshes it
        replays.get_or_fetch_replay(conn, 2025020087, 20252026, 332, url=url, force=True)
        assert len(calls) == 2
    finally:
        conn.close()


def test_load_game_goal_replays_caches_in_sqlite(tmp_path, monkeypatch):
    goals_df = pd.DataFrame([
        {
            "game_id": 2025020087,
            "season": 20252026,
            "game_date": "2025-10-18",
            "home_team_id": 54,
            "away_team_id": 20,
            "home": "VGK",
            "away": "CGY",
            "event_id": 332,
            "sort_order": 100,
            "period": 1,
            "period_type": "REG",
            "time_in_period": "10:00",
            "home_defending_side": "left",
            "event_owner_team_id": 54,
            "team": "VGK",
            "x_coord": 75,
            "y_coord": 5,
            "zone_code": "O",
            "shot_type": "wrist",
            "ppt_replay_url": "https://wsr.nhle.com/sprites/20252026/2025020087/ev332.json",
            "away_score": 0,
            "home_score": 1,
        },
        {
            "game_id": 2025020087,
            "season": 20252026,
            "game_date": "2025-10-18",
            "home_team_id": 54,
            "away_team_id": 20,
            "home": "VGK",
            "away": "CGY",
            "event_id": 999,
            "sort_order": 200,
            "period": 2,
            "period_type": "REG",
            "time_in_period": "05:00",
            "home_defending_side": "right",
            "event_owner_team_id": 20,
            "team": "CGY",
            "x_coord": -70,
            "y_coord": -2,
            "zone_code": "O",
            "shot_type": "snap",
            "ppt_replay_url": None,
            "away_score": 1,
            "home_score": 1,
        },
    ])

    monkeypatch.setattr(db, "game_goals", lambda conn, game_ids: goals_df)
    fetches = []

    def fake_fetch(session, game_id, season, event_id, url=None):
        fetches.append((game_id, event_id))
        return SAMPLE_FRAMES

    monkeypatch.setattr(replays, "fetch_sprite_json", fake_fetch)

    db_path = tmp_path / "goal_replays.db"
    first = replays.load_game_goal_replays(2025020087, db_path=db_path, pg_conn=object())
    assert len(first) == 1
    assert first[0]["event_id"] == 332
    assert first[0]["home_defending_side"] == "left"
    assert first[0]["frames"] == SAMPLE_FRAMES
    assert fetches == [(2025020087, 332)]

    # Second run loads entirely from SQLite with no HTTP fetches.
    second = replays.load_game_goal_replays(2025020087, db_path=db_path, pg_conn=object())
    assert len(second) == 1
    assert second[0]["frames"] == SAMPLE_FRAMES
    assert fetches == [(2025020087, 332)]


def test_game_goals_empty_ids():
    df = db.game_goals(None, [])  # type: ignore[arg-type]
    assert df.empty
    assert "home_defending_side" in df.columns
    assert "ppt_replay_url" in df.columns


def test_load_saved_replays_filters(tmp_path):
    conn = replays.connect_replay_db(tmp_path / "replays.db")
    try:
        replays.save_replay(conn, 2025020087, 20252026, 60, SAMPLE_FRAMES)
        replays.save_replay(conn, 2025020087, 20252026, 151, SAMPLE_FRAMES)
        replays.save_replay(conn, 2026020151, 20262027, 116, SAMPLE_FRAMES)

        all_rows = replays.load_saved_replays(conn)
        assert [(r["game_id"], r["event_id"]) for r in all_rows] == [
            (2025020087, 60),
            (2025020087, 151),
            (2026020151, 116),
        ]
        assert all_rows[0]["frames"] == SAMPLE_FRAMES

        by_game = replays.load_saved_replays(conn, game_ids=[2026020151])
        assert [(r["game_id"], r["event_id"]) for r in by_game] == [(2026020151, 116)]

        by_season = replays.load_saved_replays(conn, season=20252026, limit=1)
        assert [(r["game_id"], r["event_id"]) for r in by_season] == [(2025020087, 60)]

        assert replays.load_saved_replays(conn, game_ids=[]) == []
    finally:
        conn.close()


def test_goal_viz_demo_optional_sqlite(tmp_path, monkeypatch):
    import sys
    from pathlib import Path

    examples_dir = str(Path(__file__).resolve().parent.parent / "examples")
    if examples_dir not in sys.path:
        sys.path.insert(0, examples_dir)
    import goal_viz_demo

    db_path = tmp_path / "goal_replays.db"
    fetches = []

    def fake_fetch(session, game_id, season, event_id, url=None):
        fetches.append((game_id, event_id))
        return SAMPLE_FRAMES

    monkeypatch.setattr(replays, "fetch_sprite_json", fake_fetch)

    goal = {"game_id": 2025020087, "season": 20252026, "event_id": 60}

    # With use_sqlite=True: first call downloads & saves, second loads from SQLite with no fetch.
    loaded_first = goal_viz_demo.fetch_goal_frames([goal], use_sqlite=True, db_path=db_path)
    loaded_second = goal_viz_demo.fetch_goal_frames([goal], use_sqlite=True, db_path=db_path)
    assert len(loaded_first) == 1 and loaded_first[0]["frames"] == SAMPLE_FRAMES
    assert len(loaded_second) == 1 and loaded_second[0]["frames"] == SAMPLE_FRAMES
    assert fetches == [(2025020087, 60)]

    # load_game_goals with use_sqlite=True finds saved goals directly without calling NHLClient.
    def fail_pbp(game_id):
        raise AssertionError("Should not query NHL play-by-play when game is in SQLite")

    monkeypatch.setattr(goal_viz_demo, "get_goal_event_ids", fail_pbp)
    from_local = goal_viz_demo.load_game_goals(2025020087, use_sqlite=True, db_path=db_path)
    assert len(from_local) == 1 and from_local[0]["event_id"] == 60
    assert from_local[0]["frames"] == SAMPLE_FRAMES

    # Direct SQLite lookup works standalone.
    direct = goal_viz_demo.get_goals_from_sqlite(db_path=db_path)
    assert len(direct) == 1 and direct[0]["game_id"] == 2025020087
