# Examples

Example scripts for loading and saving data to supabase and local sqlite databases, obtaining additional information regarding events, and defining custom functions / filters / algorithms that detect secondary events that may be pertinent to understanding xG and other important statistics.

## `goal_viz_demo.py` usage

A recent edition to `goal_viz_demo.py` allows a local database to be used to visualize goal sprites.

```python
# Visualize all goals already saved in data/goal_replays.db (offline, no Postgres/NHL API)
.venv/bin/python examples/goal_viz_demo.py --local

# Visualize saved goals for specific game(s) from SQLite (falls back to NHL API & caches if missing)
.venv/bin/python examples/goal_viz_demo.py --local --game-id 2025020087

# Filter saved goals by season / limit
.venv/bin/python examples/goal_viz_demo.py --local --season 20252026 --limit 5

# Postgres team lookup + SQLite frame caching
.venv/bin/python examples/goal_viz_demo.py --team NYR --season 20262027 --games 5 --local
```