"""MCP server for the NHL Postgres database.

Lets an MCP client (Devin, Claude, Cursor, ...) explore and query the tables
loaded by ``workflows/databases/load_nhl.py`` and run the same loaders.

    python -m nhl_analytics.mcp_server        # or: nhl-mcp

Requires ``DATABASE_URL`` (see .env.example). Set ``NHL_MCP_READ_ONLY=1`` to
expose only the read tools.
"""

from __future__ import annotations

import csv
import functools
import io
import itertools
import json
import os
from typing import Callable, Optional

import psycopg
import requests
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from . import db
from .client import NHLClient

QUERY_TIMEOUT_MS = 30_000
DEFAULT_MAX_ROWS = 200

INSTRUCTIONS = """\
NHL data in Postgres: teams, standings (daily snapshots), games and plays
(play-by-play). Call describe_schema first. plays.details is jsonb holding
event fields such as scoringPlayerId, assist1PlayerId, goalieInNetId.
games.season looks like 20262027; game_type 2 is regular season, 3 playoffs."""

# pg_catalog rather than information_schema, which hides constraints from
# logins that only have SELECT.
SCHEMA_SQL = """
select c.relname as table_name, a.attname as column_name,
       format_type(a.atttypid, a.atttypmod) as data_type,
       coalesce(a.attnum = any(i.indkey), false) as is_key
from pg_class c
join pg_namespace n on n.oid = c.relnamespace
join pg_attribute a on a.attrelid = c.oid and a.attnum > 0 and not a.attisdropped
left join pg_index i on i.indrelid = c.oid and i.indisprimary
where n.nspname = 'public' and c.relkind in ('r', 'p', 'v', 'm')
  and has_table_privilege(c.oid, 'select')
order by c.relname, a.attnum
"""

READ = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True)


def _env_read_only() -> bool:
    return os.getenv("NHL_MCP_READ_ONLY", "").strip().lower() in ("1", "true", "yes")


def _tool_errors(fn: Callable) -> Callable:
    """Report database, API and bad-argument errors to the client instead of a generic failure."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (psycopg.Error, requests.RequestException, ValueError) as exc:
            raise ToolError(str(exc).strip()) from exc

    return wrapper


def _read_connection():
    """Connection whose transactions are read-only and time out after QUERY_TIMEOUT_MS."""
    conn = db.connect(options=f"-c statement_timeout={QUERY_TIMEOUT_MS}")
    conn.read_only = True
    return conn


def describe_schema() -> str:
    """List every table with its columns and types (primary-key columns marked with *)."""
    with _read_connection() as conn:
        df = db.query_df(conn, SCHEMA_SQL)
    lines = []
    for table, cols in df.groupby("table_name", sort=False):
        lines.append(f"{table}:")
        lines.extend(
            f"  {'*' if r.is_key else ' '}{r.column_name} {r.data_type}" for r in cols.itertuples()
        )
    return "\n".join(lines) or "No tables found. Run load_nhl.py init first."


def _csv_row(row: tuple) -> list:
    """NULL as an empty field, jsonb as JSON, everything else as its str()."""
    return ["" if v is None else json.dumps(v, default=str) if isinstance(v, (dict, list)) else v for v in row]


def query(sql: str, max_rows: int = DEFAULT_MAX_ROWS) -> str:
    """Run one read-only SQL statement and return the rows as CSV.

    Only a single statement is allowed, writes are rejected, and the query
    times out after 30 s. At most ``max_rows`` rows are returned, so aggregate
    or add a LIMIT for large results.
    """
    max_rows = max(1, max_rows)
    with _read_connection() as conn, conn.cursor() as cur:
        # stream() fetches rows one at a time, so only max_rows + 1 are held in
        # memory. It uses the extended protocol, which rejects multiple
        # commands, so a "commit; ..." can't escape the read-only transaction.
        stream = cur.stream(sql)
        try:
            rows = list(itertools.islice(stream, max_rows + 1))
        finally:
            stream.close()
        if cur.description is None:  # stream() only sets it once a row arrives
            return "(0 rows)\n"
        columns = [c.name for c in cur.description]
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(columns)
    writer.writerows(map(_csv_row, rows[:max_rows]))
    out = buf.getvalue()
    if len(rows) > max_rows:
        out += f"(truncated to {max_rows} rows)\n"
    return out


def load_teams() -> str:
    """Fetch every team (incl. historical) from the NHL stats API and upsert it."""
    with db.connect() as conn, NHLClient(api="edge") as stats:
        return f"Upserted {db.load_teams(conn, stats)} teams."


def load_standings() -> str:
    """Fetch today's standings from the NHL API and upsert a snapshot."""
    with db.connect() as conn, NHLClient() as web:
        return f"Upserted {db.load_standings(conn, web)} standings rows."


def load_games(start_date: str, end_date: str) -> str:
    """Fetch and upsert every game scheduled between two dates (YYYY-MM-DD, inclusive)."""
    with db.connect() as conn, NHLClient() as web:
        return f"Upserted {db.load_games(conn, web, start_date, end_date)} games."


def load_plays(start_date: str, end_date: str, max_games: int = 25) -> str:
    """Load play-by-play for finished games in a date range that have none stored.

    Games must already be loaded with load_games. Makes one API request per
    game, so at most ``max_games`` games are loaded per call; call again to
    continue.
    """
    with db.connect() as conn, NHLClient() as web:
        game_ids = db.games_missing_plays(conn, start_date, end_date)
        batch = game_ids[: max(0, max_games)]
        plays = 0
        for game_id in batch:
            plays += db.load_plays(conn, web, game_id)
            conn.commit()
    remaining = len(game_ids) - len(batch)
    return f"Loaded {plays} plays for {len(batch)} games; {remaining} games still missing plays."


def create_server(read_only: Optional[bool] = None) -> MCPServer:
    """Build the server. ``read_only`` defaults to the NHL_MCP_READ_ONLY env var."""
    if read_only is None:
        read_only = _env_read_only()
    server = MCPServer("nhl-db", instructions=INSTRUCTIONS)
    for fn in (describe_schema, query):
        server.tool(annotations=READ)(_tool_errors(fn))
    if not read_only:
        for fn in (load_teams, load_standings, load_games, load_plays):
            server.tool(annotations=WRITE)(_tool_errors(fn))
    return server


def main() -> None:
    create_server().run()


if __name__ == "__main__":
    main()
