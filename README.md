# NHL Analytics

A Python package for making easy API requests to the public NHL API
([api-web.nhle.com](https://api-web.nhle.com/v1/)) for analytics work.

## Features

- **`NHLClient`** — session-based HTTP client with retries, backoff, and timeout handling
- **`client.endpoints`** — high-level helpers for standings, schedules, games, players, drafts, and awards
- **Raw access** — `client.get(path)` for any endpoint not wrapped
- Optional `NHL_API_KEY` env var support for authenticated endpoints

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Quick Start

```python
from nhl_analytics import NHLClient

with NHLClient() as client:
    # Today's scores
    scores = client.endpoints.get_score_today()

    # Standings
    teams = client.endpoints.get_teams()

    # Schedule for a date range
    schedule = client.endpoints.get_schedule("2025-10-01", "2025-10-31")

    # Game details
    game = client.endpoints.get_game_by_id(2025020001)

    # Raw endpoint access
    raw = client.get("/standings/now")
```

## Database (Supabase / Postgres)

NHL data can be stored in a Postgres database (we use a free
[Supabase](https://supabase.com) project) for SQL and pandas analysis.

### Tables

| Table | Key | Contents |
|---|---|---|
| `teams` | `id` | Every NHL franchise, incl. historical (tri-code, name) |
| `standings` | `snapshot_date`, `team_abbrev` | One standings snapshot per team per day you load it; full API row in `raw` |
| `games` | `id` | Every scheduled game: season, type, date, venue, state, home/away team, score |
| `plays` | `game_id`, `event_id` | Every play-by-play event: period, clock, type (`goal`, `shot-on-goal`, `hit`, ...), rink coordinates, zone, shot type, goal replay URL; other event fields (scorer, assists, goalie, penalty, score) in `details` jsonb |

`games.home_team_id` / `away_team_id` reference `teams`, and `plays.game_id`
references `games`. The schema is in `nhl_analytics/schema.sql`. Row Level
Security is enabled on every table with no policies, so the tables are not
exposed through Supabase's public Data API; access is via a direct Postgres
connection only.

Rough size: ~80 KB per game of play-by-play, so about 340 MB for
Jan 2024 – Dec 2026 (the Supabase free plan allows 500 MB).

### Setup

1. Create a Supabase project and save its database password.
2. In the dashboard click **Connect → Direct → Session pooler** (works on IPv4
   networks) and copy the URI.
3. Copy `.env.example` to `.env` and set `DATABASE_URL` to that URI with your
   password filled in (percent-encode special characters). `.env` is gitignored —
   never commit it.
4. Create the tables and load data. Every command is safe to re-run: rows are
   upserted, and play-by-play is only fetched for finished games not yet stored.

```powershell
python workflows/databases/load_nhl.py init
python workflows/databases/load_nhl.py teams
python workflows/databases/load_nhl.py standings
python workflows/databases/load_nhl.py games 2024-01-01 2026-12-03
python workflows/databases/load_nhl.py plays 2024-01-01 2026-12-03
```

Loading plays takes a while (one API request per game). To keep a log, redirect
output to a `.log` file (ignored by git), e.g. `... plays 2024-01-01 2026-12-03 > load.log`.

### Querying

```python
from nhl_analytics import db

with db.connect() as conn:
    goals = db.query_df(conn, """
        select g.game_date, p.period, p.time_in_period, p.x_coord, p.y_coord,
               p.details ->> 'scoringPlayerId' as scorer_id
        from plays p join games g on g.id = p.game_id
        where p.type_desc_key = 'goal' and g.season = %s
    """, (20262027,))
```

The goal visualizer can read goals straight from the database:

```powershell
python examples/goal_viz_demo.py --team NYR --season 20262027 --games 5
python examples/rangers_first5_demo.py
```

### Goal explorer (local UI)

A local web page for browsing the database by team and game and watching the
tracking replay of each goal (skaters, goalies and puck at 10 Hz, drawn on a rink).

```powershell
pip install -r requirements.txt     # or: pip install -e ".[ui]"
python -m nhl_analytics.explorer    # then open http://127.0.0.1:5000
```

- Filter by season, team, opponent, game type and date range. A game only has
  goals once `load_nhl.py plays` has been run for its date.
- Click a game to list its goals; click a goal to play its replay. Space
  pauses, the arrow keys step through goals, and the slider scrubs.
- Replays are downloaded from the NHL on first view and cached in
  `~/.cache/nhl_analytics/replays` (override with `NHL_REPLAY_CACHE`).
- Links like `http://127.0.0.1:5000/#game=2026020484&goal=501` open a specific goal.

### Sharing access

To let others query an existing database, create a separate read-only login
for them rather than sharing the `postgres` password. Alternatively they can
point `DATABASE_URL` at their own Supabase project and run the setup above.

### MCP server

`nhl_analytics/mcp_server.py` exposes the database to MCP clients (Devin,
Claude Desktop, Cursor, ...) over stdio:

| Tool | What it does |
|---|---|
| `describe_schema` | Tables, columns and types |
| `query` | One read-only SQL statement (30 s timeout), rows as CSV |
| `load_teams`, `load_standings` | Same as the `teams` / `standings` CLI commands |
| `load_games` | Upsert games between two dates |
| `load_plays` | Play-by-play for finished games without plays, `max_games` (default 25) per call |

Set `NHL_MCP_READ_ONLY=1` to expose only `describe_schema` and `query`.

Run it with `python -m nhl_analytics.mcp_server`, or `nhl-mcp` after
`pip install -e .`. The server reads `DATABASE_URL` from the environment (or
`.env` in the working directory). Example client config (Claude Desktop /
Cursor `mcpServers`):

```json
{
  "mcpServers": {
    "nhl-db": {
      "command": "/path/to/nhl-analytics/.venv/bin/python",
      "args": ["-m", "nhl_analytics.mcp_server"],
      "env": {"DATABASE_URL": "postgresql://...", "NHL_MCP_READ_ONLY": "1"}
    }
  }
}
```

In Devin, add it under **Settings → MCP servers → Add custom server** (STDIO)
with the same command and `DATABASE_URL` as a secret.

`query` runs in a read-only transaction, but for a server others use, connect
as a read-only login instead of `postgres`. Because Row Level Security is on
with no policies, that login also needs a `select` policy on each table:

```sql
create role mcp_reader login password '...';
grant usage on schema public to mcp_reader;
grant select on teams, standings, games, plays to mcp_reader;
create policy mcp_reader_select on teams for select to mcp_reader using (true);
create policy mcp_reader_select on standings for select to mcp_reader using (true);
create policy mcp_reader_select on games for select to mcp_reader using (true);
create policy mcp_reader_select on plays for select to mcp_reader using (true);
```

On the Supabase session pooler its username is `mcp_reader.<project-ref>`.
Use `NHL_MCP_READ_ONLY=1` with this login, since the loaders need write access.


## Video Segmentation Training Data

The `workflows/vision` utilities build a lightweight-model dataset from NHL
condensed-game video. They require `ffmpeg` on the system path. The downloader
resolves each game's public condensed-game video from NHL/Brightcove metadata,
preferring the 1080p HLS rendition when available. The exporter samples frames,
prompts SAM2
with object-detector boxes, and writes normalized polygons in YOLO segmentation
format.

```bash
# one-time vision setup
.venv/bin/pip install torch==2.8.0 torchvision==0.23.0 --index-url https://download.pytorch.org/whl/cpu
.venv/bin/pip install -r requirements-vision.txt
mkdir -p models
wget -O models/sam2.1_hiera_tiny.pt \
  https://dl.fbaipublicfiles.com/segment_anything_2/092824/sam2.1_hiera_tiny.pt
wget -O models/yolo11n.pt \
  https://github.com/ultralytics/assets/releases/download/v8.4.0/yolo11n.pt

# download games and build the dataset
.venv/bin/python workflows/vision/download_condensed_games.py \
  2026020568 2026020569 2026020570 2026020571 2026020572 \
  2026020573 2026020574 2026020575 2026020576 2026020577
.venv/bin/python workflows/vision/prepare_sam2_dataset.py --workers 4
```

The default mode segments detector-prompted `person` instances. SAM2 supplies
the masks and the detector supplies the class. Use `--prompt-classes` with any
classes present in the detector, or `--mode automatic` for class-agnostic SAM2
automatic masks exported as the single `object` class. The COCO `person` class
is broad, so visible referees, coaches and spectators can be pseudo-labeled
alongside players; audit `frames.jsonl` or add a filtering stage if a
player-only dataset is required.

Generated output is intentionally not committed:

```text
data/sam2_yolo_dataset/
  images/all/       # canonical sampled frames
  labels/all/       # canonical YOLO segmentation polygons
  metadata/all/     # per-frame resume and audit cache
  images/train/     # training-frame hard links
  images/val/       # validation-frame hard links, split by game
  labels/train/
  labels/val/
  dataset.yaml      # Ultralytics dataset config
  frames.jsonl      # frame and object metadata for auditing
  manifest.json     # export summary
```

Tune density with `--sample-interval` (seconds between frames), quality with
`--detector-conf`, and throughput with `--workers`. Frame metadata is written
incrementally, so rerunning the command after an interruption resumes frames
that already have compatible image, label and metadata files. Changing export
classes, detector settings, sizing or filtering invalidates affected cached
frames, as does replacing the source video. On CPU, four to six workers is a
reasonable default for the tiny SAM2 checkpoint.

## Project Structure

```
nhl_analytics/
  __init__.py      # package exports
  client.py        # NHLClient — HTTP session, retries, auth
  endpoints.py     # Endpoints — high-level API methods
  db.py            # Postgres/Supabase connection, loaders, query_df
  mcp_server.py    # MCP server: schema, read-only SQL, loaders
  schema.sql       # database tables
  replays.py       # goal tracking replay download + coordinates
  explorer/        # local goal explorer web UI (Flask + canvas)
examples/
  basic_usage.py
  game_analysis.py
  goal_viz_demo.py
  rangers_first5_demo.py
tests/
  test_client.py
  test_db.py
  test_explorer.py
  test_mcp_server.py
workflows/databases/
  load_nhl.py      # CLI to load teams, standings, games, plays
workflows/vision/
  download_condensed_games.py  # NHL condensed-video downloader
  prepare_sam2_dataset.py      # SAM2 to YOLO segmentation exporter
```

## Tests

```powershell
pip install responses
pytest
```

## Notes

- The public NHL API requires no API key for most endpoints.
- Rate limits apply — the client retries on 429/5xx with exponential backoff.
- For historical data beyond what the public API exposes, consider the
  [NHL API docs](https://github.com/Zmalski/NHL-API-Reference) or paid data feeds.
