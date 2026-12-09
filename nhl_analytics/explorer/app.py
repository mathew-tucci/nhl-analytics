"""Flask app: JSON API over the NHL database plus the single-page UI in ``static/``.

    python -m nhl_analytics.explorer      # http://127.0.0.1:5000

Needs DATABASE_URL (see .env.example). Goal replays are downloaded from
wsr.nhle.com on first view and cached under ~/.cache/nhl_analytics/replays.
"""

from __future__ import annotations

import json
import os
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from flask import Flask, abort, jsonify, request, send_from_directory
from psycopg.rows import dict_row

from .. import db, replays
from ..client import NHLClient

STATIC_DIR = Path(__file__).with_name("static")
DEFAULT_CACHE_DIR = Path.home() / ".cache" / "nhl_analytics" / "replays"
MAX_GAMES = 500

GAMES_SQL = """
select g.id, g.season, g.game_type, g.game_date, g.start_time_utc, g.venue,
       g.game_state, g.last_period_type, g.home_score, g.away_score,
       h.tri_code as home, h.full_name as home_name,
       a.tri_code as away, a.full_name as away_name,
       coalesce(pc.goals, 0) as goals, coalesce(pc.replays, 0) as replays,
       coalesce(pc.plays, 0) as plays
from games g
join teams h on h.id = g.home_team_id
join teams a on a.id = g.away_team_id
left join lateral (
    select count(*) as plays,
           count(*) filter (where p.type_desc_key = 'goal') as goals,
           count(p.ppt_replay_url) filter (where p.type_desc_key = 'goal') as replays
    from plays p where p.game_id = g.id
) pc on true
where (%(season)s::int is null or g.season = %(season)s)
  and (%(game_type)s::int is null or g.game_type = %(game_type)s)
  and (%(team)s::text is null or %(team)s in (h.tri_code, a.tri_code))
  and (%(opponent)s::text is null or %(opponent)s in (h.tri_code, a.tri_code))
  and (%(date_from)s::date is null or g.game_date >= %(date_from)s)
  and (%(date_to)s::date is null or g.game_date <= %(date_to)s)
  and (%(id)s::bigint is null or g.id = %(id)s)
  and (not %(replays_only)s or pc.replays > 0)
order by g.game_date desc, g.id desc
limit %(limit)s
"""

GOALS_SQL = """
select p.event_id, p.period, p.period_type, p.time_in_period, p.situation_code,
       p.event_owner_team_id as team_id, t.tri_code as team, p.shot_type,
       p.x_coord, p.y_coord, p.ppt_replay_url is not null as has_replay,
       (p.details ->> 'scoringPlayerId')::int as scorer_id,
       (p.details ->> 'assist1PlayerId')::int as assist1_id,
       (p.details ->> 'assist2PlayerId')::int as assist2_id,
       (p.details ->> 'goalieInNetId')::int as goalie_id,
       (p.details ->> 'awayScore')::int as away_score,
       (p.details ->> 'homeScore')::int as home_score,
       p.details ->> 'highlightClipSharingUrl' as highlight_url
from plays p
left join teams t on t.id = p.event_owner_team_id
where p.game_id = %s and p.type_desc_key = 'goal'
order by p.sort_order
"""


def _jsonable(row: dict) -> dict:
    return {k: v.isoformat() if isinstance(v, (date, datetime)) else v for k, v in row.items()}


def _fetch(sql: str, params: Any) -> list[dict]:
    with db.connect() as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql, params)
        return [_jsonable(r) for r in cur.fetchall()]


def _arg(name: str, cast=str) -> Optional[Any]:
    value = request.args.get(name, "").strip()
    if not value:
        return None
    try:
        return cast(value)
    except ValueError:
        abort(400, f"Invalid {name}: {value!r}")


@lru_cache(maxsize=128)
def _roster(game_id: int) -> dict[int, dict]:
    """playerId -> {name, number, team_id} from the game's play-by-play."""
    with NHLClient() as web:
        spots = web.endpoints.get_game_play_by_play(game_id).get("rosterSpots", [])
    return {
        s["playerId"]: {
            "name": f"{s['firstName']['default']} {s['lastName']['default']}",
            "number": s.get("sweaterNumber"),
            "team_id": s.get("teamId"),
            "position": s.get("positionCode"),
        }
        for s in spots
    }


def _roster_or_empty(game_id: int) -> dict[int, dict]:
    try:
        return _roster(game_id)
    except Exception:  # names are a nicety; the API being down shouldn't break the page
        return {}


def create_app(cache_dir: Optional[Path] = None) -> Flask:
    app = Flask(__name__, static_folder=None)
    cache = Path(cache_dir or os.getenv("NHL_REPLAY_CACHE") or DEFAULT_CACHE_DIR)

    @app.errorhandler(400)
    @app.errorhandler(404)
    @app.errorhandler(502)
    def http_error(err):
        return jsonify(error=err.description), err.code

    @app.errorhandler(RuntimeError)
    def runtime_error(err):  # e.g. DATABASE_URL not set
        return jsonify(error=str(err)), 500

    @app.get("/")
    def index():
        return send_from_directory(STATIC_DIR, "index.html")

    @app.get("/static/<path:name>")
    def static_file(name):
        return send_from_directory(STATIC_DIR, name)

    @app.get("/api/seasons")
    def seasons():
        rows = _fetch("select distinct season from games order by season desc", None)
        return jsonify([r["season"] for r in rows])

    @app.get("/api/teams")
    def teams():
        return jsonify(_fetch(
            """
            select distinct t.id, t.tri_code, t.full_name from teams t
            join games g on t.id in (g.home_team_id, g.away_team_id)
            where %(season)s::int is null or g.season = %(season)s
            order by t.tri_code
            """,
            {"season": _arg("season", int)},
        ))

    @app.get("/api/games")
    def games():
        params = {
            "season": _arg("season", int),
            "game_type": _arg("game_type", int),
            "team": (_arg("team") or "").upper() or None,
            "opponent": (_arg("opponent") or "").upper() or None,
            "date_from": _arg("date_from", date.fromisoformat),
            "date_to": _arg("date_to", date.fromisoformat),
            "id": None,
            "replays_only": _arg("replays_only") in ("1", "true"),
            "limit": MAX_GAMES,
        }
        return jsonify(_fetch(GAMES_SQL, params))

    @app.get("/api/games/<int:game_id>")
    def game(game_id: int):
        rows = _fetch(GAMES_SQL, {
            "season": None, "game_type": None, "team": None, "opponent": None,
            "date_from": None, "date_to": None, "id": game_id, "replays_only": False, "limit": 1,
        })
        if not rows:
            abort(404, f"Game {game_id} is not in the database.")
        goals = _fetch(GOALS_SQL, (game_id,))
        roster = _roster_or_empty(game_id) if goals else {}

        def name(pid):
            return roster.get(pid, {}).get("name") if pid else None

        for g in goals:
            g["scorer"] = name(g["scorer_id"])
            g["assists"] = [n for n in (name(g["assist1_id"]), name(g["assist2_id"])) if n]
            g["goalie"] = name(g["goalie_id"])
        return jsonify({**rows[0], "goals": goals})

    @app.get("/api/games/<int:game_id>/goals/<int:event_id>/replay")
    def replay(game_id: int, event_id: int):
        rows = _fetch(
            """
            select g.season, g.home_team_id, g.away_team_id, p.ppt_replay_url
            from plays p join games g on g.id = p.game_id
            where p.game_id = %s and p.event_id = %s and p.type_desc_key = 'goal'
            """,
            (game_id, event_id),
        )
        if not rows:
            abort(404, f"No goal {event_id} in game {game_id}.")
        info = rows[0]
        if not info["ppt_replay_url"]:
            abort(404, "The NHL has no tracking replay for this goal.")

        path = cache / f"{game_id}_{event_id}.json"
        if path.exists():
            raw = json.loads(path.read_text("utf-8"))
        else:
            try:
                raw = replays.fetch_sprite_json(
                    replays.new_session(), game_id, info["season"], event_id, url=info["ppt_replay_url"]
                )
            except Exception as exc:
                abort(502, f"Could not download the replay: {exc}")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(raw), "utf-8")

        roster = _roster_or_empty(game_id)
        return jsonify({
            "fps": replays.FPS,
            "home_team_id": info["home_team_id"],
            "away_team_id": info["away_team_id"],
            "players": {str(k): v for k, v in roster.items()},
            "frames": replays.frames_in_feet(raw),
        })

    return app
