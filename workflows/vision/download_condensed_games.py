#!/usr/bin/env python3
"""Download public NHL condensed-game videos for a list of game IDs."""

import argparse

from nhl_analytics.videos import download_condensed_games


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("game_ids", nargs="+", type=int)
    parser.add_argument("--output-dir", default="data/condensed_games")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()
    paths = download_condensed_games(args.game_ids, args.output_dir, args.workers, overwrite=args.overwrite)
    for path in paths:
        print(path)


if __name__ == "__main__":
    main()
