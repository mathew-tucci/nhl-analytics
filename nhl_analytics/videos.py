"""Download public NHL condensed-game videos from the league's Brightcove metadata."""

from __future__ import annotations

import concurrent.futures
import subprocess
from dataclasses import dataclass
from pathlib import Path

import requests

BRIGHTCOVE_ACCOUNT_ID = "6415718365001"
# Public playback key embedded by nhl.com's Brightcove player.
BRIGHTCOVE_POLICY_KEY = (
    "BCpkADawqM3l37Vq8trLJ95vVwxubXYZXYglAopEZXQTHTWX3YdalyF9xmkuknxjBgiMYwt8VZ_OZ1jAjYxz_yzuNh_cjC3uOaMspVTD-hZfNUHtNnBnhVD0Gmsih8TBF8QlQFXiCQM3W_u4ydJ1qK2Rx8ZutCUg3PHb7Q"
)
GAMECENTER = "https://api-web.nhle.com/v1/gamecenter"
BRIGHTCOVE_PLAYBACK = f"https://edge.api.brightcove.com/playback/v1/accounts/{BRIGHTCOVE_ACCOUNT_ID}"


@dataclass
class CondensedGameVideo:
    game_id: int
    title: str
    filename: str
    url: str
    duration_ms: int
    brightcove_id: int
    source_type: str


def condensed_game_video(game_id: int, session: requests.Session | None = None) -> CondensedGameVideo:
    """Resolve the best public source for a game's condensed-game video."""
    session = session or requests.Session()
    landing = session.get(f"{GAMECENTER}/{game_id}/landing", timeout=30)
    landing.raise_for_status()
    landing_json = landing.json()
    right_rail = session.get(f"{GAMECENTER}/{game_id}/right-rail", timeout=30)
    right_rail.raise_for_status()
    brightcove_id = int(right_rail.json()["gameVideo"]["condensedGame"])

    metadata_response = session.get(
        f"{BRIGHTCOVE_PLAYBACK}/videos/{brightcove_id}",
        headers={"Accept": f"application/json;pk={BRIGHTCOVE_POLICY_KEY}"},
        timeout=30,
    )
    metadata_response.raise_for_status()
    metadata = metadata_response.json()
    sources = metadata.get("sources", [])
    hls = next(
        (source for source in sources if source.get("type") == "application/x-mpegURL" and source.get("src", "").startswith("https:")),
        None,
    )
    if hls:
        source = hls
        source_type = "hls"
    else:
        mp4s = [
            source for source in sources
            if source.get("container") == "MP4" and source.get("src", "").startswith("https:")
        ]
        if not mp4s:
            raise ValueError(f"No HTTPS video rendition found for game {game_id}")
        source = max(mp4s, key=lambda item: item.get("width") or 0)
        source_type = "mp4"
    away = landing_json["awayTeam"]["abbrev"]
    home = landing_json["homeTeam"]["abbrev"]
    return CondensedGameVideo(
        game_id=game_id,
        title=metadata.get("name") or f"{away} at {home}",
        filename=f"{game_id}_{away}-at-{home}.mp4",
        url=source["src"],
        duration_ms=int(metadata.get("duration") or 0),
        brightcove_id=brightcove_id,
        source_type=source_type,
    )


def download_condensed_game(game_id: int, output_dir: str | Path, session: requests.Session | None = None, overwrite: bool = False) -> Path:
    """Download one condensed game, skipping an existing complete-looking file."""
    session = session or requests.Session()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    video = condensed_game_video(game_id, session)
    target = output_dir / video.filename
    if target.exists() and not overwrite and target.stat().st_size > 100_000_000:
        return target
    temporary = target.with_suffix(".part.mp4")
    if video.source_type == "hls":
        subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", video.url, "-c", "copy", str(temporary)],
            check=True,
        )
    else:
        with session.get(video.url, stream=True, timeout=60) as response:
            response.raise_for_status()
            with temporary.open("wb") as handle:
                for chunk in response.iter_content(1024 * 1024):
                    if chunk:
                        handle.write(chunk)
    temporary.replace(target)
    return target


def download_condensed_games(game_ids: list[int], output_dir: str | Path, workers: int = 4, overwrite: bool = False) -> list[Path]:
    """Download condensed games in parallel and return paths in game-id order."""
    if workers == 1:
        return [download_condensed_game(game_id, output_dir, overwrite=overwrite) for game_id in game_ids]
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        return list(executor.map(lambda game_id: download_condensed_game(game_id, output_dir, overwrite=overwrite), game_ids))
