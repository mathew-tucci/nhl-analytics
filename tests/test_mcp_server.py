"""Tests for the MCP server.

Database tests run only when TEST_DATABASE_URL points at a scratch Postgres
database (its public schema gets the NHL tables).
"""

import asyncio
import os

import pytest
from mcp import Client

from nhl_analytics import db, mcp_server

READ_TOOLS = {"describe_schema", "query"}
WRITE_TOOLS = {"load_teams", "load_standings", "load_games", "load_plays"}


def tool_names(server):
    return {t.name for t in asyncio.run(server.list_tools())}


def test_read_only_server_exposes_only_read_tools():
    assert tool_names(mcp_server.create_server(read_only=True)) == READ_TOOLS


def test_full_server_exposes_loaders():
    assert tool_names(mcp_server.create_server(read_only=False)) == READ_TOOLS | WRITE_TOOLS


def test_read_only_defaults_to_env(monkeypatch):
    monkeypatch.setenv("NHL_MCP_READ_ONLY", "1")
    assert tool_names(mcp_server.create_server()) == READ_TOOLS


TEST_DB = os.getenv("TEST_DATABASE_URL")
needs_db = pytest.mark.skipif(not TEST_DB, reason="TEST_DATABASE_URL not set")


@pytest.fixture
def database(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", TEST_DB)
    with db.connect() as conn:
        db.init_schema(conn)
        conn.execute("truncate teams, standings, games, plays")
        conn.execute(
            "insert into teams (id, tri_code, full_name) values"
            " (12, 'CAR', 'Carolina Hurricanes'), (52, 'WPG', 'Winnipeg Jets')"
        )
    yield


@needs_db
def test_describe_schema(database):
    out = mcp_server.describe_schema()
    assert "plays:" in out
    assert "  *id integer" in out


@needs_db
def test_query_returns_csv(database):
    out = mcp_server.query("select tri_code from teams where full_name like '%Jets' order by id")
    assert out == "tri_code\nWPG\n"


@needs_db
def test_query_truncates(database):
    out = mcp_server.query("select id from teams order by id", max_rows=1)
    assert out == "id\n12\n(truncated to 1 rows)\n"


@needs_db
def test_query_keeps_sql_values(database):
    out = mcp_server.query(
        "select * from (values (5, '{\"a\": 1}'::jsonb), (null, null)) v(score, details)"
    )
    assert out == 'score,details\n5,"{""a"": 1}"\n,\n'


@needs_db
def test_query_date_array(database):
    out = mcp_server.query("select array[date '2026-11-01', date '2026-11-02'] as days")
    assert out == 'days\n"[""2026-11-01"", ""2026-11-02""]"\n'


@needs_db
def test_query_empty_result(database):
    assert mcp_server.query("select id from teams where false") == "(0 rows)\n"


@needs_db
@pytest.mark.parametrize("sql", [
    "delete from teams",
    "commit; delete from teams",
    "select 1; delete from teams",
])
def test_query_rejects_writes(database, sql):
    with pytest.raises(Exception):
        mcp_server.query(sql)
    with db.connect() as conn:
        assert conn.execute("select count(*) from teams").fetchone()[0] == 2


@needs_db
def test_query_over_mcp(database):
    async def call():
        async with Client(mcp_server.create_server(read_only=True)) as client:
            ok = await client.call_tool("query", {"sql": "select count(*) as n from teams"})
            bad = await client.call_tool("query", {"sql": "drop table plays"})
            return ok, bad

    ok, bad = asyncio.run(call())
    assert not ok.is_error and ok.content[0].text == "n\n2\n"
    assert bad.is_error and "read-only" in bad.content[0].text
