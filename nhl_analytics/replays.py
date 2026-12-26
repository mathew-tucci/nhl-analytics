"""Goal replay (player/puck tracking) frames from wsr.nhle.com and local SQLite storage.

Each NHL goal with tracking data has a sprite JSON at ``plays.ppt_replay_url``:
~10-14 s of frames at 10 Hz before the goal, each listing every skater and the
puck on the ice in sprite coordinates (inches from the top-left corner).

Raw sprite frames are stored compressed (zlib) in a local SQLite database
(default ``data/goal_replays.db`` inside the repository, overridable via
``NHL_REPLAY_DB``) so relational metadata stays in Postgres while heavy
10 Hz tracking payloads stay fast and local.
"""

from __future__ import annotations

import json
import os
import sqlite3
import zlib
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Optional, Sequence

import pandas as pd
import requests

from . import db
from .rink import sprite_to_feet

FPS = 10
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
DEFAULT_REPLAY_DB = Path(__file__).resolve().parent.parent / "data" / "goal_replays.db"

_REPLAY_DB_SCHEMA = """
CREATE TABLE IF NOT EXISTS goal_replays (
    game_id     INTEGER NOT NULL,
    event_id    INTEGER NOT NULL,
    season      INTEGER NOT NULL,
    replay_url  TEXT,
    frame_count INTEGER NOT NULL,
    frames_zlib BLOB NOT NULL,
    fetched_at  TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (game_id, event_id)
);
CREATE INDEX IF NOT EXISTS goal_replays_season_idx ON goal_replays (season);
"""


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


# ----------------------------------------------------------------------
# Local SQLite replay store
# ----------------------------------------------------------------------


def resolve_replay_db_path(db_path: Optional[Path | str] = None) -> Path:
    """Resolve the local SQLite database path for goal replay JSONs."""
    if db_path is not None:
        return Path(db_path)
    env_path = os.getenv("NHL_REPLAY_DB")
    return Path(env_path) if env_path else DEFAULT_REPLAY_DB


def connect_replay_db(db_path: Optional[Path | str] = None) -> sqlite3.Connection:
    """Open (and initialize) the local SQLite database storing goal sprite JSONs."""
    path = resolve_replay_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.executescript(_REPLAY_DB_SCHEMA)
    return conn


def has_replay(conn: sqlite3.Connection, game_id: int, event_id: int) -> bool:
    """Return True if the sprite JSON for ``(game_id, event_id)`` is saved locally."""
    row = conn.execute(
        "SELECT 1 FROM goal_replays WHERE game_id = ? AND event_id = ?",
        (int(game_id), int(event_id)),
    ).fetchone()
    return row is not None


def saved_replay_keys(
    conn: sqlite3.Connection,
    game_ids: Optional[Sequence[int]] = None,
) -> set[tuple[int, int]]:
    """Return ``{(game_id, event_id), ...}`` already stored in the local SQLite DB."""
    if game_ids is None:
        rows = conn.execute("SELECT game_id, event_id FROM goal_replays").fetchall()
    else:
        ids = [int(gid) for gid in game_ids]
        if not ids:
            return set()
        placeholders = ", ".join("?" for _ in ids)
        rows = conn.execute(
            f"SELECT game_id, event_id FROM goal_replays WHERE game_id IN ({placeholders})",
            ids,
        ).fetchall()
    return {(int(gid), int(eid)) for gid, eid in rows}


def get_saved_replay(
    conn: sqlite3.Connection,
    game_id: int,
    event_id: int,
) -> Optional[list]:
    """Load one goal's raw sprite frames from SQLite, or return ``None`` if absent."""
    row = conn.execute(
        "SELECT frames_zlib FROM goal_replays WHERE game_id = ? AND event_id = ?",
        (int(game_id), int(event_id)),
    ).fetchone()
    if row is None:
        return None
    return json.loads(zlib.decompress(row[0]).decode("utf-8"))


def load_saved_replays(
    conn: sqlite3.Connection,
    *,
    game_ids: Optional[Sequence[int]] = None,
    season: Optional[int] = None,
    limit: Optional[int] = None,
) -> list[dict[str, Any]]:
    """Load saved goal replays directly from the local SQLite database.

    Returns a list of ``{"game_id", "season", "event_id", "ppt_replay_url", "frames"}``
    dicts ordered by ``(game_id, event_id)``.
    """
    clauses: list[str] = []
    params: list[Any] = []
    if game_ids is not None:
        ids = [int(gid) for gid in game_ids]
        if not ids:
            return []
        placeholders = ", ".join("?" for _ in ids)
        clauses.append(f"game_id IN ({placeholders})")
        params.extend(ids)
    if season is not None:
        clauses.append("season = ?")
        params.append(int(season))

    sql = "SELECT game_id, season, event_id, replay_url, frames_zlib FROM goal_replays"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY game_id, event_id"
    if limit is not None:
        sql += " LIMIT ?"
        params.append(int(limit))

    rows = conn.execute(sql, params).fetchall()
    return [
        {
            "game_id": int(gid),
            "season": int(seas),
            "event_id": int(eid),
            "ppt_replay_url": url,
            "frames": json.loads(zlib.decompress(blob).decode("utf-8")),
        }
        for gid, seas, eid, url, blob in rows
    ]


def save_replay(
    conn: sqlite3.Connection,
    game_id: int,
    season: int | str,
    event_id: int,
    frames: list,
    replay_url: Optional[str] = None,
    *,
    commit: bool = True,
) -> None:
    """Save (upsert) one goal's raw sprite frames compressed in SQLite."""
    payload = zlib.compress(json.dumps(frames, separators=(",", ":")).encode("utf-8"))
    conn.execute(
        """
        INSERT INTO goal_replays (game_id, event_id, season, replay_url, frame_count, frames_zlib, fetched_at)
        VALUES (?, ?, ?, ?, ?, ?, datetime('now'))
        ON CONFLICT (game_id, event_id) DO UPDATE SET
            season      = excluded.season,
            replay_url  = excluded.replay_url,
            frame_count = excluded.frame_count,
            frames_zlib = excluded.frames_zlib,
            fetched_at  = excluded.fetched_at
        """,
        (int(game_id), int(event_id), int(season), replay_url, len(frames), payload),
    )
    if commit:
        conn.commit()


def get_or_fetch_replay(
    conn: sqlite3.Connection,
    game_id: int,
    season: int | str,
    event_id: int,
    *,
    url: Optional[str] = None,
    session: Optional[requests.Session] = None,
    force: bool = False,
) -> list:
    """Return a goal's raw sprite frames from SQLite, fetching and saving if missing."""
    if not force:
        cached = get_saved_replay(conn, game_id, event_id)
        if cached is not None:
            return cached

    own_session = session is None
    sess = new_session() if own_session else session
    try:
        resolved_url = url or sprite_url(game_id, season, event_id)
        frames = fetch_sprite_json(sess, game_id, season, event_id, url=resolved_url)
    finally:
        if own_session:
            sess.close()

    save_replay(conn, game_id, season, event_id, frames, replay_url=resolved_url)
    return frames


def _clean_record(row: dict[str, Any]) -> dict[str, Any]:
    """Convert pandas NaN/NA values in a goal record dict to plain None."""
    return {k: (None if pd.isna(v) else v) for k, v in row.items()}


def load_game_goal_replays(
    game_ids: int | Sequence[int],
    *,
    db_path: Optional[Path | str] = None,
    force: bool = False,
    skip_missing: bool = True,
    pg_conn: Optional[Any] = None,
    replay_conn: Optional[sqlite3.Connection] = None,
    session: Optional[requests.Session] = None,
    verbose: bool = False,
) -> list[dict[str, Any]]:
    """Load goal metadata from Postgres and attach sprite JSON frames via local SQLite.

    For each goal in ``game_ids``:
    - Metadata (including ``home_defending_side``, teams, period, clock, and
      ``ppt_replay_url``) comes from the existing Postgres database via
      :func:`nhl_analytics.db.game_goals`.
    - Tracking sprite frames are read from the local SQLite database if already
      saved; otherwise they are fetched from ``wsr.nhle.com`` and persisted to
      SQLite so subsequent runs require no NHL API requests.
    """
    with ExitStack() as stack:
        pg = pg_conn if pg_conn is not None else stack.enter_context(db.connect())
        goals_df = db.game_goals(pg, game_ids)
        if goals_df.empty:
            return []

        if replay_conn is not None:
            rconn = replay_conn
        else:
            rconn = connect_replay_db(db_path)
            stack.callback(rconn.close)

        sess = session
        created_session = False

        loaded: list[dict[str, Any]] = []
        records = [_clean_record(r) for r in goals_df.to_dict("records")]
        total = len(records)

        try:
            for idx, goal in enumerate(records, 1):
                gid = int(goal["game_id"])
                eid = int(goal["event_id"])
                season = int(goal["season"])
                url = goal.get("ppt_replay_url")

                frames = None if force else get_saved_replay(rconn, gid, eid)
                if frames is not None:
                    if verbose:
                        print(f"[{idx}/{total}] game {gid} event {eid}: loaded {len(frames)} frames (local sqlite)")
                else:
                    if not url:
                        if verbose:
                            print(f"[{idx}/{total}] game {gid} event {eid}: no ppt_replay_url, skipping")
                        if skip_missing:
                            continue
                    if sess is None:
                        sess = new_session()
                        created_session = True
                    try:
                        frames = get_or_fetch_replay(
                            rconn, gid, season, eid, url=url, session=sess, force=force
                        )
                    except Exception as exc:
                        if verbose:
                            print(f"[{idx}/{total}] game {gid} event {eid}: fetch failed ({exc})")
                        if skip_missing:
                            continue
                        raise
                    if verbose:
                        print(f"[{idx}/{total}] game {gid} event {eid}: fetched & saved {len(frames)} frames")

                loaded.append({**goal, "frames": frames})
        finally:
            if created_session and sess is not None:
                sess.close()

    return loaded
