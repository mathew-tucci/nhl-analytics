"""Postgres (Supabase) storage for NHL data.

Connects with the ``DATABASE_URL`` env var (read from ``.env`` if present).

Usage:
    from nhl_analytics import NHLClient, db

    with db.connect() as conn, NHLClient() as web:
        db.init_schema(conn)
        db.load_games(conn, web, "2026-11-01", "2026-11-07")
        df = db.query_df(conn, "select * from games order by game_date")
"""

from __future__ import annotations

import os
from datetime import date
from importlib import resources
from typing import Any, Iterable, Optional, Sequence

import pandas as pd
import psycopg
from dotenv import load_dotenv
from psycopg.types.json import Jsonb

from .client import NHLClient

# Game states for which the play-by-play is complete.
FINAL_STATES = ("OFF", "FINAL")

# Play ``details`` keys stored in their own columns, so omitted from the jsonb.
PLAY_COLUMN_KEYS = ("eventOwnerTeamId", "xCoord", "yCoord", "zoneCode", "shotType")


def connect(url: Optional[str] = None, **kwargs: Any) -> psycopg.Connection:
    """Open a connection. Commits on clean ``with`` exit, rolls back on error.

    Extra keyword arguments are passed to ``psycopg.connect``.
    """
    load_dotenv()
    url = url or os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError(
            "DATABASE_URL is not set. Copy .env.example to .env and paste your "
            "Supabase connection string (Project > Connect > Session pooler)."
        )
    return psycopg.connect(url, **kwargs)


def init_schema(conn: psycopg.Connection) -> None:
    """Create tables if they don't exist (idempotent)."""
    conn.execute(resources.files(__package__).joinpath("schema.sql").read_text("utf-8"))


def query_df(conn: psycopg.Connection, sql: str, params: Optional[Sequence] = None) -> pd.DataFrame:
    """Run a query and return the result as a DataFrame."""
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return pd.DataFrame(cur.fetchall(), columns=[c.name for c in cur.description])


def _upsert(
    conn: psycopg.Connection,
    table: str,
    rows: Iterable[dict],
    key: Sequence[str],
    update: bool = True,
) -> int:
    rows = list(rows)
    if not rows:
        return 0
    cols = list(rows[0])
    updates = [c for c in cols if c not in key]
    action = (
        "do update set " + ", ".join(f"{c} = excluded.{c}" for c in updates)
        if update and updates
        else "do nothing"
    )
    sql = (
        f"insert into {table} ({', '.join(cols)}) "
        f"values ({', '.join(f'%({c})s' for c in cols)}) "
        f"on conflict ({', '.join(key)}) {action}"
    )
    with conn.cursor() as cur:
        cur.executemany(sql, rows)
    return len(rows)


# ----------------------------------------------------------------------
# API payload -> row transforms
# ----------------------------------------------------------------------

def _default(value: Any) -> Any:
    """Unwrap the API's localized ``{"default": ...}`` objects."""
    return value.get("default") if isinstance(value, dict) else value


def team_row(team: dict) -> dict:
    """Row from a stats API ``/team`` entry."""
    return {
        "id": team["id"],
        "tri_code": team["triCode"],
        "full_name": team.get("fullName"),
        "franchise_id": team.get("franchiseId"),
    }


def game_team_row(team: dict) -> dict:
    """Minimal team row from a schedule game's ``homeTeam``/``awayTeam``."""
    name = " ".join(filter(None, (_default(team.get("placeName")), _default(team.get("commonName")))))
    return {"id": team["id"], "tri_code": team["abbrev"], "full_name": name or None, "franchise_id": None}


def standing_row(s: dict) -> dict:
    return {
        "snapshot_date": s["date"],
        "team_abbrev": _default(s["teamAbbrev"]),
        "season_id": s["seasonId"],
        "team_name": _default(s.get("teamName")),
        "conference": s.get("conferenceName"),
        "division": s.get("divisionName"),
        "games_played": s.get("gamesPlayed"),
        "wins": s.get("wins"),
        "losses": s.get("losses"),
        "ot_losses": s.get("otLosses"),
        "points": s.get("points"),
        "point_pctg": s.get("pointPctg"),
        "goals_for": s.get("goalFor"),
        "goals_against": s.get("goalAgainst"),
        "league_sequence": s.get("leagueSequence"),
        "raw": Jsonb(s),
    }


def game_row(g: dict, game_date: str) -> dict:
    return {
        "id": g["id"],
        "season": g["season"],
        "game_type": g["gameType"],
        "game_date": game_date,
        "start_time_utc": g.get("startTimeUTC"),
        "venue": _default(g.get("venue")),
        "game_state": g.get("gameState"),
        "schedule_state": g.get("gameScheduleState"),
        "home_team_id": g["homeTeam"]["id"],
        "away_team_id": g["awayTeam"]["id"],
        "home_score": g["homeTeam"].get("score"),
        "away_score": g["awayTeam"].get("score"),
        "last_period_type": g.get("gameOutcome", {}).get("lastPeriodType"),
    }


def play_row(game_id: int, p: dict) -> dict:
    details = p.get("details") or {}
    period = p.get("periodDescriptor") or {}
    extra = {k: v for k, v in details.items() if k not in PLAY_COLUMN_KEYS}
    return {
        "game_id": game_id,
        "event_id": p["eventId"],
        "sort_order": p["sortOrder"],
        "period": period.get("number"),
        "period_type": period.get("periodType"),
        "time_in_period": p.get("timeInPeriod"),
        "time_remaining": p.get("timeRemaining"),
        "situation_code": p.get("situationCode"),
        "home_defending_side": p.get("homeTeamDefendingSide"),
        "type_code": p.get("typeCode"),
        "type_desc_key": p["typeDescKey"],
        "event_owner_team_id": details.get("eventOwnerTeamId"),
        "x_coord": details.get("xCoord"),
        "y_coord": details.get("yCoord"),
        "zone_code": details.get("zoneCode"),
        "shot_type": details.get("shotType"),
        "ppt_replay_url": p.get("pptReplayUrl"),
        "details": Jsonb(extra) if extra else None,
    }


# ----------------------------------------------------------------------
# Loaders (fetch from the NHL API and upsert)
# ----------------------------------------------------------------------

def load_teams(conn: psycopg.Connection, stats: NHLClient) -> int:
    """Upsert all teams (incl. historical). ``stats`` is ``NHLClient(api="edge")``."""
    teams = stats.endpoints.get_teams()["data"]
    return _upsert(conn, "teams", map(team_row, teams), key=["id"])


def load_standings(conn: psycopg.Connection, web: NHLClient) -> int:
    """Upsert today's standings snapshot (one row per team per day)."""
    rows = map(standing_row, web.endpoints.get_teams())
    return _upsert(conn, "standings", rows, key=["snapshot_date", "team_abbrev"])


def load_games(conn: psycopg.Connection, web: NHLClient, start_date: str, end_date: str) -> int:
    """Upsert every game scheduled between two dates (YYYY-MM-DD, inclusive)."""
    start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
    teams: dict[int, dict] = {}
    games: dict[int, dict] = {}
    cursor: Optional[date] = start
    while cursor and cursor <= end:
        week = web.get(f"/schedule/{cursor.isoformat()}")
        for day in week.get("gameWeek", []):
            if not start <= date.fromisoformat(day["date"]) <= end:
                continue
            for g in day["games"]:
                games[g["id"]] = game_row(g, day["date"])
                for side in ("homeTeam", "awayTeam"):
                    teams[g[side]["id"]] = game_team_row(g[side])
        nxt = week.get("nextStartDate")
        cursor = date.fromisoformat(nxt) if nxt else None
    # Teams missing from the stats API list (all-star, international) still need a row for the FK.
    _upsert(conn, "teams", teams.values(), key=["id"], update=False)
    return _upsert(conn, "games", games.values(), key=["id"])


def load_plays(conn: psycopg.Connection, web: NHLClient, game_id: int) -> int:
    """Upsert the play-by-play for one game (the game must already be in ``games``)."""
    pbp = web.endpoints.get_game_play_by_play(game_id)
    rows = (play_row(game_id, p) for p in pbp.get("plays", []))
    return _upsert(conn, "plays", rows, key=["game_id", "event_id"])


def games_missing_plays(conn: psycopg.Connection, start_date: str, end_date: str) -> list[int]:
    """IDs of finished games in a date range that have no plays stored yet."""
    rows = conn.execute(
        """
        select g.id from games g
        where g.game_date between %s and %s
          and g.game_state = any(%s)
          and not exists (select 1 from plays p where p.game_id = g.id)
        order by g.game_date, g.id
        """,
        (start_date, end_date, list(FINAL_STATES)),
    ).fetchall()
    return [r[0] for r in rows]


_GOAL_QUERY_COLUMNS = [
    "game_id", "season", "game_date", "home_team_id", "away_team_id",
    "home", "away", "event_id", "sort_order", "period", "period_type",
    "time_in_period", "home_defending_side", "event_owner_team_id",
    "team", "x_coord", "y_coord", "zone_code", "shot_type",
    "ppt_replay_url", "away_score", "home_score",
]

_GOAL_SELECT_SQL = """
select g.id as game_id, g.season, g.game_date,
       g.home_team_id, g.away_team_id,
       h.tri_code as home, a.tri_code as away,
       p.event_id, p.sort_order, p.period, p.period_type,
       p.time_in_period, p.home_defending_side,
       p.event_owner_team_id, o.tri_code as team,
       p.x_coord, p.y_coord, p.zone_code, p.shot_type,
       p.ppt_replay_url,
       (p.details ->> 'awayScore')::int as away_score,
       (p.details ->> 'homeScore')::int as home_score
from plays p
join games g on g.id = p.game_id
join teams h on h.id = g.home_team_id
join teams a on a.id = g.away_team_id
left join teams o on o.id = p.event_owner_team_id
"""


def game_goals(
    conn: psycopg.Connection,
    game_ids: int | Sequence[int],
) -> pd.DataFrame:
    """Return goal plays (with teams, defending side, and replay URL) for one or more games."""
    ids = [int(game_ids)] if isinstance(game_ids, int) else [int(gid) for gid in game_ids]
    if not ids:
        return pd.DataFrame(columns=_GOAL_QUERY_COLUMNS)
    return query_df(
        conn,
        _GOAL_SELECT_SQL
        + """
        where p.game_id = any(%s) and p.type_desc_key = 'goal'
        order by g.start_time_utc, g.id, p.sort_order
        """,
        (ids,),
    )


def goals_for_replays(
    conn: psycopg.Connection,
    *,
    game_ids: Optional[Sequence[int]] = None,
    season: Optional[int] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    team: Optional[str] = None,
    limit: Optional[int] = None,
) -> pd.DataFrame:
    """Return goals that have a ``ppt_replay_url`` matching the given filters."""
    clauses = ["p.type_desc_key = 'goal'", "p.ppt_replay_url is not null"]
    params: list[Any] = []
    if game_ids is not None:
        ids = [int(gid) for gid in game_ids]
        if not ids:
            return pd.DataFrame(columns=_GOAL_QUERY_COLUMNS)
        clauses.append("p.game_id = any(%s)")
        params.append(ids)
    if season is not None:
        clauses.append("g.season = %s")
        params.append(int(season))
    if start_date is not None:
        clauses.append("g.game_date >= %s")
        params.append(start_date)
    if end_date is not None:
        clauses.append("g.game_date <= %s")
        params.append(end_date)
    if team is not None:
        clauses.append("%s in (h.tri_code, a.tri_code)")
        params.append(team.upper())

    sql = (
        _GOAL_SELECT_SQL
        + "where " + " and ".join(clauses)
        + "\norder by g.start_time_utc, g.id, p.sort_order"
    )
    if limit is not None:
        sql += "\nlimit %s"
        params.append(int(limit))
    return query_df(conn, sql, params)
