"""Tests for the local goal explorer (database and NHL calls are stubbed)."""

import json

import pytest

from nhl_analytics import replays
from nhl_analytics.explorer import app as app_module

RAW = [
    {"timeStamp": 1, "onIce": {
        "1": {"id": 1, "playerId": 8480002, "teamId": 1, "sweaterNumber": 13, "x": 1200, "y": 510},
        "puck": {"id": 1, "playerId": "", "teamId": "", "sweaterNumber": "", "x": 2400, "y": 0},
    }},
]
GOAL_ROW = {"season": 20262027, "home_team_id": 3, "away_team_id": 1,
            "ppt_replay_url": "https://wsr.nhle.com/sprites/20262027/2026020484/ev501.json"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "_roster_or_empty", lambda game_id: {})
    return app_module.create_app(cache_dir=tmp_path).test_client()


def test_frames_in_feet_converts_sprite_coords():
    (frame,) = replays.frames_in_feet(RAW)
    player, puck = frame
    assert player == {"player_id": 8480002, "team_id": 1, "number": 13, "x": 0.0, "y": 0.0}
    assert puck == {"player_id": None, "team_id": None, "number": None, "x": 100.0, "y": 42.5}


def test_index_and_static_assets(client):
    assert b"NHL Goal Explorer" in client.get("/").data
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/nope.js").status_code == 404


def test_games_passes_filters_and_rejects_bad_input(client, monkeypatch):
    calls = []
    monkeypatch.setattr(app_module, "_fetch", lambda sql, params: calls.append(params) or [])
    assert client.get("/api/games?season=20262027&team=nyr&date_from=2026-10-01").get_json() == []
    params = calls[0]
    assert params["season"] == 20262027 and params["team"] == "NYR"
    assert str(params["date_from"]) == "2026-10-01"
    assert params["replays_only"] is False

    client.get("/api/games?replays_only=1")
    assert calls[1]["replays_only"] is True

    resp = client.get("/api/games?season=abc")
    assert resp.status_code == 400 and "season" in resp.get_json()["error"]


def test_replay_downloads_once_then_uses_cache(client, monkeypatch, tmp_path):
    monkeypatch.setattr(app_module, "_fetch", lambda sql, params: [GOAL_ROW])
    downloads = []

    def fake_fetch(session, game_id, season, event_id, url=None):
        downloads.append((game_id, season, event_id, url))
        return RAW

    monkeypatch.setattr(replays, "fetch_sprite_json", fake_fetch)
    for _ in range(2):
        body = client.get("/api/games/2026020484/goals/501/replay").get_json()
        assert body["fps"] == 10 and body["home_team_id"] == 3
        assert body["frames"] == replays.frames_in_feet(RAW)
    assert downloads == [(2026020484, 20262027, 501, GOAL_ROW["ppt_replay_url"])]
    assert json.loads((tmp_path / "2026020484_501.json").read_text()) == RAW


def test_replay_errors(client, monkeypatch):
    monkeypatch.setattr(app_module, "_fetch", lambda sql, params: [])
    assert client.get("/api/games/1/goals/2/replay").status_code == 404

    monkeypatch.setattr(app_module, "_fetch", lambda sql, params: [{**GOAL_ROW, "ppt_replay_url": None}])
    resp = client.get("/api/games/1/goals/2/replay")
    assert resp.status_code == 404 and "no tracking replay" in resp.get_json()["error"]

    def boom(*args, **kwargs):
        raise ConnectionError("down")

    monkeypatch.setattr(app_module, "_fetch", lambda sql, params: [GOAL_ROW])
    monkeypatch.setattr(replays, "fetch_sprite_json", boom)
    resp = client.get("/api/games/1/goals/2/replay")
    assert resp.status_code == 502 and "down" in resp.get_json()["error"]
