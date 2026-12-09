"""Goal replay (player/puck tracking) frames from wsr.nhle.com.

Each NHL goal with tracking data has a sprite JSON at ``plays.ppt_replay_url``:
~10-14 s of frames at 10 Hz before the goal, each listing every skater and the
puck on the ice in sprite coordinates (inches from the top-left corner).
"""

from __future__ import annotations

from typing import Optional

import requests

from .rink import sprite_to_feet

FPS = 10
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def sprite_url(game_id: int, season: int | str, event_id: int) -> str:
    return f"https://wsr.nhle.com/sprites/{season}/{game_id}/ev{event_id}.json"


def new_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"})
    return session


def fetch_sprite_json(
    session: requests.Session,
    game_id: int,
    season: int | str,
    event_id: int,
    url: Optional[str] = None,
) -> list:
    """Download one goal's raw tracking frames."""
    page_url = f"https://www.nhl.com/ppt-replay/goal/{game_id}/{event_id}/"
    # Hit the HTML page once per event for cookies/referer.
    session.get(page_url, headers={"Accept": "text/html,application/xhtml+xml"})
    resp = session.get(
        url or sprite_url(game_id, season, event_id),
        headers={
            "Accept": "application/json, text/plain, */*",
            "Origin": "https://www.nhl.com",
            "Referer": page_url,
        },
    )
    resp.raise_for_status()
    return resp.json()


def frames_in_feet(raw: list) -> list[list[dict]]:
    """Per frame, every tracked object with x/y in feet from center ice.

    Objects are ``{"player_id", "team_id", "number", "x", "y"}``; the puck has
    ``team_id`` None.
    """
    frames = []
    for frame in raw:
        objects = []
        for obj in (frame.get("onIce") or {}).values():
            x, y = sprite_to_feet(obj["x"], obj["y"])
            objects.append({
                "player_id": obj.get("playerId") or None,
                "team_id": obj.get("teamId") or None,
                "number": obj.get("sweaterNumber") or None,
                "x": round(x, 2),
                "y": round(y, 2),
            })
        frames.append(objects)
    return frames
