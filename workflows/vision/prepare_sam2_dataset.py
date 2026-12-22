#!/usr/bin/env python3
"""CLI for exporting condensed-game frames as a SAM2/YOLO segmentation dataset."""

import argparse
from pathlib import Path

from nhl_analytics.vision.sam2_dataset import export_sam2_dataset, video_files


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", default="data/condensed_games")
    parser.add_argument("--output-dir", default="data/sam2_yolo_dataset")
    parser.add_argument("--checkpoint", default="models/sam2.1_hiera_tiny.pt")
    parser.add_argument("--model-cfg", default="configs/sam2.1/sam2.1_hiera_t.yaml")
    parser.add_argument("--sample-interval", type=float, default=10.0)
    parser.add_argument("--resize-width", type=int, default=960)
    parser.add_argument("--points-per-side", type=int, default=16)
    parser.add_argument("--min-area", type=int, default=200)
    parser.add_argument("--val-count", type=int, default=2)
    parser.add_argument("--device", default=None)
    parser.add_argument("--mode", choices=["prompted", "automatic"], default="prompted")
    parser.add_argument("--detector-weights", default="models/yolo11n.pt")
    parser.add_argument("--detector-conf", type=float, default=0.25)
    parser.add_argument("--detector-imgsz", type=int, default=960)
    parser.add_argument("--prompt-classes", default="person", help="Comma-separated detector classes to segment")
    parser.add_argument("--workers", type=int, default=4, help="Videos to process in parallel")
    args = parser.parse_args()

    videos = video_files(Path(args.input_dir))
    if not videos:
        raise SystemExit(f"No videos found in {args.input_dir}")
    summary = export_sam2_dataset(
        videos,
        args.output_dir,
        checkpoint=args.checkpoint,
        model_cfg=args.model_cfg,
        sample_interval=args.sample_interval,
        resize_width=args.resize_width,
        device=args.device,
        points_per_side=args.points_per_side,
        min_area=args.min_area,
        val_count=args.val_count,
        mode=args.mode,
        detector_weights=args.detector_weights,
        detector_conf=args.detector_conf,
        detector_imgsz=args.detector_imgsz,
        prompt_classes=[part.strip() for part in args.prompt_classes.split(",") if part.strip()],
        workers=args.workers,
    )
    print(f"Exported {summary.frames} frames and {summary.masks} masks to {summary.output_dir}")
    print(f"Split: {summary.train_frames} train, {summary.val_frames} validation")


if __name__ == "__main__":
    main()
