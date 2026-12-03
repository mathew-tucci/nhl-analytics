-- NHL analytics schema for Supabase (Postgres).
-- Idempotent: safe to re-run.
--
-- Row Level Security is enabled on every table with no policies, so the
-- tables are NOT reachable through Supabase's public Data API (anon key).
-- The direct Postgres connection used by nhl_analytics.db bypasses RLS.

create table if not exists teams (
    id           integer primary key,
    tri_code     text not null,
    full_name    text,
    franchise_id integer,
    updated_at   timestamptz not null default now()
);

create table if not exists standings (
    snapshot_date   date not null,
    team_abbrev     text not null,
    season_id       integer not null,
    team_name       text,
    conference      text,
    division        text,
    games_played    integer,
    wins            integer,
    losses          integer,
    ot_losses       integer,
    points          integer,
    point_pctg      double precision,
    goals_for       integer,
    goals_against   integer,
    league_sequence integer,
    raw             jsonb not null,
    primary key (snapshot_date, team_abbrev)
);

create table if not exists games (
    id               bigint primary key,
    season           integer not null,
    game_type        smallint not null,
    game_date        date not null,
    start_time_utc   timestamptz,
    venue            text,
    game_state       text,
    schedule_state   text,
    home_team_id     integer not null references teams (id),
    away_team_id     integer not null references teams (id),
    home_score       integer,
    away_score       integer,
    last_period_type text,
    updated_at       timestamptz not null default now()
);

create index if not exists games_game_date_idx on games (game_date);
create index if not exists games_season_idx on games (season, game_type);

create table if not exists plays (
    game_id             bigint not null references games (id) on delete cascade,
    event_id            integer not null,
    sort_order          integer not null,
    period              smallint,
    period_type         text,
    time_in_period      text,
    time_remaining      text,
    situation_code      text,
    home_defending_side text,
    type_code           integer,
    type_desc_key       text not null,
    event_owner_team_id integer,
    x_coord             integer,
    y_coord             integer,
    zone_code           text,
    shot_type           text,
    ppt_replay_url      text,
    details             jsonb,
    primary key (game_id, event_id)
);

-- Per-game lookups use the primary key; ordering a game's ~300 plays by
-- sort_order is cheap, so no (game_id, sort_order) index.
create index if not exists plays_type_idx on plays (type_desc_key);
drop index if exists plays_game_order_idx;

alter table teams enable row level security;
alter table standings enable row level security;
alter table games enable row level security;
alter table plays enable row level security;
