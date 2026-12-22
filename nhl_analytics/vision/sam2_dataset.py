"""Turn condensed-game video into SAM2 pseudo-labels in YOLO segmentation format."""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import random
import shutil
import subprocess
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable, Sequence


@dataclass
class FrameRecord:
    video: str
    image: str
    label: str
    frame_index: int
    timestamp: float
    width: int
    height: int
    mask_count: int
    mean_iou: float | None
    objects: list[dict] = field(default_factory=list)
    settings_fingerprint: str = ""
    source_identity: str = ""


@dataclass
class DatasetSummary:
    videos: list[str]
    frames: int
    masks: int
    train_frames: int = 0
    val_frames: int = 0
    output_dir: str = ""
    records: list[FrameRecord] = field(default_factory=list)


def _require_cv2():
    try:
        import cv2
    except ImportError as exc:
        raise RuntimeError("Install the vision dependencies before using this module") from exc
    return cv2


def video_files(input_dir: str | Path) -> list[Path]:
    exts = {".mp4", ".mov", ".mkv", ".webm", ".avi"}
    return sorted(p for p in Path(input_dir).iterdir() if p.suffix.lower() in exts)


def _frame_times(video_path: Path, sample_interval: float) -> tuple[float, int, list[float]]:
    cv2 = _require_cv2()
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise ValueError(f"Could not open video: {video_path}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    cap.release()
    duration = frames / fps if frames else 0.0
    times = []
    t = 0.0
    while t < duration:
        times.append(t)
        t += sample_interval
    return fps, frames, times


def masks_to_yolo_lines(
    masks: Sequence[dict],
    width: int,
    height: int,
    *,
    class_id: int = 0,
    min_area: int = 200,
    max_area_ratio: float = 0.85,
    epsilon_ratio: float = 0.002,
) -> tuple[list[str], list[float]]:
    """Convert SAM automatic-mask dictionaries to normalized YOLO polygon rows."""
    cv2 = _require_cv2()
    import numpy as np

    lines: list[str] = []
    scores: list[float] = []
    frame_area = width * height
    for item in masks:
        segmentation = item.get("segmentation")
        area = float(item.get("area") or 0)
        if segmentation is None or area < min_area or area > frame_area * max_area_ratio:
            continue
        mask = np.asarray(segmentation, dtype=np.uint8)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            continue
        contour = max(contours, key=cv2.contourArea)
        epsilon = epsilon_ratio * cv2.arcLength(contour, True)
        polygon = cv2.approxPolyDP(contour, epsilon, True).reshape(-1, 2)
        if len(polygon) < 3:
            continue
        coords = []
        valid = True
        for x, y in polygon:
            nx = min(max(float(x) / width, 0.0), 1.0)
            ny = min(max(float(y) / height, 0.0), 1.0)
            if not (0.0 <= nx <= 1.0 and 0.0 <= ny <= 1.0):
                valid = False
                break
            coords.extend((nx, ny))
        if not valid:
            continue
        lines.append(str(int(item.get("class_id", class_id))) + " " + " ".join(f"{v:.6f}" for v in coords))
        scores.append(float(item.get("predicted_iou") or item.get("stability_score") or item.get("score") or 0.0))
    return lines, scores


def _load_generator(checkpoint: str | Path, model_cfg: str, device: str | None, points_per_side: int):
    try:
        import torch
        from sam2.automatic_mask_generator import SAM2AutomaticMaskGenerator
        from sam2.build_sam import build_sam2
    except ImportError as exc:
        raise RuntimeError("SAM2 and torch are required; install requirements-vision.txt") from exc

    if device is None:
        device = "cuda" if torch.cuda.is_available() else "cpu"
    torch.set_num_threads(max(1, int(os.environ.get("SAM2_TORCH_THREADS", "2"))))
    model = build_sam2(model_cfg, str(checkpoint), device=device)
    return SAM2AutomaticMaskGenerator(
        model,
        points_per_side=points_per_side,
        points_per_batch=32,
        pred_iou_thresh=0.80,
        stability_score_thresh=0.90,
        crop_n_layers=0,
        min_mask_region_area=100,
    )


def _normalize_prompted_masks(masks, box_count: int):
    """Restore SAM2's batch axis when one prompted box is squeezed away."""
    if box_count == 1 and getattr(masks, "ndim", 0) == 3:
        return masks[None, ...]
    return masks


class PromptedSam2Generator:
    """Generate class-aware SAM2 masks by prompting SAM2 with detector boxes."""

    def __init__(
        self,
        checkpoint: str | Path,
        model_cfg: str,
        detector_weights: str | Path,
        device: str | None,
        class_names: Sequence[str],
        detector_conf: float = 0.25,
        detector_imgsz: int = 960,
    ):
        try:
            import torch
            from sam2.build_sam import build_sam2
            from sam2.sam2_image_predictor import SAM2ImagePredictor
            from ultralytics import YOLO
        except ImportError as exc:
            raise RuntimeError("SAM2, torch and ultralytics are required; install requirements-vision.txt") from exc

        if device is None:
            device = "cuda" if torch.cuda.is_available() else "cpu"
        torch.set_num_threads(max(1, int(os.environ.get("SAM2_TORCH_THREADS", "2"))))
        self.detector = YOLO(str(detector_weights))
        self.predictor = SAM2ImagePredictor(build_sam2(model_cfg, str(checkpoint), device=device))
        self.class_names = list(class_names)
        self.detector_conf = detector_conf
        self.detector_imgsz = detector_imgsz
        detector_names = {v: k for k, v in self.detector.names.items()}
        missing = [name for name in self.class_names if name not in detector_names]
        if missing:
            raise ValueError(f"Detector does not provide classes: {', '.join(missing)}")
        self.source_class_ids = {detector_names[name]: index for index, name in enumerate(self.class_names)}

    def generate(self, rgb):
        import numpy as np

        result = self.detector.predict(
            rgb,
            verbose=False,
            imgsz=self.detector_imgsz,
            conf=self.detector_conf,
        )[0]
        if not len(result.boxes):
            return []
        boxes = result.boxes.xyxy.cpu().numpy()
        source_classes = result.boxes.cls.cpu().numpy().astype(int)
        confidences = result.boxes.conf.cpu().numpy()
        keep = [i for i, cls in enumerate(source_classes) if cls in self.source_class_ids]
        if not keep:
            return []
        boxes = boxes[keep]
        source_classes = source_classes[keep]
        confidences = confidences[keep]
        self.predictor.set_image(rgb)
        masks, ious, _ = self.predictor.predict(box=boxes, multimask_output=False)
        masks = _normalize_prompted_masks(masks, len(boxes))
        output = []
        for index, box in enumerate(boxes):
            segmentation = np.asarray(masks[index, 0], dtype=bool)
            output.append({
                "segmentation": segmentation,
                "area": int(segmentation.sum()),
                "bbox": [float(box[0]), float(box[1]), float(box[2] - box[0]), float(box[3] - box[1])],
                "predicted_iou": float(ious[index][0] if ious.ndim > 1 else ious[index]),
                "score": float(confidences[index]),
                "class_id": self.source_class_ids[int(source_classes[index])],
            })
        return output


def _load_prompted_generator(
    checkpoint: str | Path,
    model_cfg: str,
    detector_weights: str | Path,
    device: str | None,
    class_names: Sequence[str],
    detector_conf: float,
    detector_imgsz: int,
):
    return PromptedSam2Generator(
        checkpoint,
        model_cfg,
        detector_weights,
        device,
        class_names,
        detector_conf=detector_conf,
        detector_imgsz=detector_imgsz,
    )


def _video_identity(video_path: Path) -> str:
    stat = video_path.stat()
    return f"{stat.st_dev}:{stat.st_ino}:{stat.st_size}:{stat.st_mtime_ns}"


def _video_name_prefixes(video_paths: Sequence[str | Path]) -> dict[str, str]:
    paths = [Path(video) for video in video_paths]
    stem_counts = {}
    for video in paths:
        stem = video.stem.replace(" ", "_")
        stem_counts[stem] = stem_counts.get(stem, 0) + 1
    prefixes = {}
    for video in paths:
        stem = video.stem.replace(" ", "_")
        key = str(video.resolve())
        if stem_counts[stem] == 1:
            prefixes[key] = stem
        else:
            digest = hashlib.sha256(key.encode()).hexdigest()[:8]
            prefixes[key] = f"{stem}_{digest}"
    return prefixes


def export_video_frames(
    video_path: str | Path,
    images_dir: str | Path,
    labels_dir: str | Path,
    generator,
    *,
    sample_interval: float = 10.0,
    resize_width: int = 960,
    min_area: int = 200,
    settings_fingerprint: str = "",
    name_prefix: str | None = None,
) -> list[FrameRecord]:
    """Sample one video and write images plus YOLO segmentation labels.

    ffmpeg decodes keyframes and emits frames at the requested interval.
    This is much faster than decoding every frame or random-access seeking.
    """
    cv2 = _require_cv2()
    video_path = Path(video_path)
    images_dir = Path(images_dir)
    labels_dir = Path(labels_dir)
    images_dir.mkdir(parents=True, exist_ok=True)
    labels_dir.mkdir(parents=True, exist_ok=True)
    dataset_root = labels_dir.parent.parent
    metadata_dir = dataset_root / "metadata" / "all"
    metadata_dir.mkdir(parents=True, exist_ok=True)

    fps, _, _ = _frame_times(video_path, sample_interval)
    source_identity = _video_identity(video_path)
    stem = name_prefix or video_path.stem.replace(" ", "_")
    temporary_dir = images_dir / f".{stem}_frames"
    if temporary_dir.exists():
        shutil.rmtree(temporary_dir)
    temporary_dir.mkdir(parents=True)
    filters = [f"fps={1.0 / sample_interval:.8f}"]
    if resize_width:
        filters.append(f"scale={resize_width}:-2")
    pattern = temporary_dir / "frame_%06d.jpg"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-skip_frame",
            "nokey",
            "-i",
            str(video_path),
            "-vf",
            ",".join(filters),
            "-q:v",
            "3",
            str(pattern),
        ],
        check=True,
    )

    records: list[FrameRecord] = []
    try:
        for sequence_number, sampled_path in enumerate(sorted(temporary_dir.glob("frame_*.jpg")), start=1):
            timestamp = (sequence_number - 1) * sample_interval
            frame_index = max(0, int(round(timestamp * fps)))
            name = f"{stem}_f{frame_index:06d}"
            image_path = images_dir / f"{name}.jpg"
            label_path = labels_dir / f"{name}.txt"
            metadata_path = metadata_dir / f"{name}.json"
            if image_path.exists() and label_path.exists() and metadata_path.exists():
                try:
                    cached = FrameRecord(**json.loads(metadata_path.read_text()))
                except (TypeError, json.JSONDecodeError):
                    cached = None
                if cached and cached.source_identity == source_identity and (
                    not settings_fingerprint or cached.settings_fingerprint == settings_fingerprint
                ):
                    records.append(cached)
                    continue
            metadata_path.unlink(missing_ok=True)
            sampled_path.replace(image_path)
            frame = cv2.imread(str(image_path))
            if frame is None:
                continue
            height, width = frame.shape[:2]
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            masks = generator.generate(rgb)
            lines, scores = masks_to_yolo_lines(masks, width, height, min_area=min_area)
            image_rel = f"images/all/{name}.jpg"
            label_rel = f"labels/all/{name}.txt"
            _atomic_write_text(labels_dir / f"{name}.txt", "\n".join(lines) + ("\n" if lines else ""))
            record = FrameRecord(
                video=video_path.name,
                image=image_rel,
                label=label_rel,
                frame_index=frame_index,
                timestamp=timestamp,
                width=width,
                height=height,
                mask_count=len(lines),
                mean_iou=(sum(scores) / len(scores)) if scores else None,
                objects=[{
                    "class_id": int(item.get("class_id", 0)),
                    "area": int(item.get("area") or 0),
                    "bbox": item.get("bbox"),
                    "predicted_iou": item.get("predicted_iou"),
                    "detector_score": item.get("score"),
                } for item in masks],
                settings_fingerprint=settings_fingerprint,
                source_identity=source_identity,
            )
            _atomic_write_text(metadata_path, json.dumps(asdict(record)))
            records.append(record)
    finally:
        shutil.rmtree(temporary_dir, ignore_errors=True)
    return records


def _creation_mode() -> int:
    umask = os.umask(0)
    os.umask(umask)
    return 0o666 & ~umask


def _atomic_write_text(path: Path, content: str) -> None:
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent, text=True)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, _creation_mode())
        with os.fdopen(fd, "w") as handle:
            handle.write(content)
        Path(temporary_name).replace(path)
    except Exception:
        Path(temporary_name).unlink(missing_ok=True)
        raise


def _hardlink_or_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def choose_video_split(videos: Sequence[str | Path], val_count: int = 2, seed: int = 17) -> tuple[set[str], set[str]]:
    names = sorted(Path(v).stem for v in videos)
    if len(names) < 2 or val_count < 1:
        return set(names), set()
    val = set(random.Random(seed).sample(names, min(val_count, len(names) - 1)))
    return set(names) - val, val


def write_split(
    output_dir: str | Path,
    records: Iterable[FrameRecord],
    *,
    val_count: int = 2,
    seed: int = 17,
    class_names: Sequence[str] = ("object",),
) -> tuple[int, int]:
    """Materialize train/val hard links and dataset.yaml from an images/all export."""
    output_dir = Path(output_dir)
    records = list(records)
    train_videos, val_videos = choose_video_split({r.video for r in records}, val_count, seed)
    for split in ("train", "val"):
        shutil.rmtree(output_dir / "images" / split, ignore_errors=True)
        shutil.rmtree(output_dir / "labels" / split, ignore_errors=True)
    counts = {"train": 0, "val": 0}
    for record in records:
        split = "val" if Path(record.video).stem in val_videos else "train"
        counts[split] += 1
        src_image = output_dir / record.image
        src_label = output_dir / record.label
        name = src_image.name
        _hardlink_or_copy(src_image, output_dir / "images" / split / name)
        _hardlink_or_copy(src_label, output_dir / "labels" / split / name.replace(".jpg", ".txt"))
    dataset_yaml = "\n".join([
        f"path: {output_dir.resolve()}",
        "train: images/train",
        "val: images/val",
        "names:",
        *[f"  {index}: {name}" for index, name in enumerate(class_names)],
        "",
    ])
    (output_dir / "dataset.yaml").write_text(dataset_yaml)
    return counts["train"], counts["val"]


def _build_generator(
    mode: str,
    checkpoint: str | Path,
    model_cfg: str,
    device: str | None,
    points_per_side: int,
    detector_weights: str | Path,
    detector_conf: float,
    detector_imgsz: int,
    prompt_classes: Sequence[str],
):
    if mode == "prompted":
        return _load_prompted_generator(
            checkpoint,
            model_cfg,
            detector_weights,
            device,
            prompt_classes,
            detector_conf,
            detector_imgsz,
        )
    if mode == "automatic":
        return _load_generator(checkpoint, model_cfg, device, points_per_side)
    raise ValueError("mode must be 'prompted' or 'automatic'")


def _export_video_worker(video: str | Path, output_dir: str | Path, settings: dict) -> list[FrameRecord]:
    generator = _build_generator(
        settings["mode"],
        settings["checkpoint"],
        settings["model_cfg"],
        settings["device"],
        settings["points_per_side"],
        settings["detector_weights"],
        settings["detector_conf"],
        settings["detector_imgsz"],
        settings["prompt_classes"],
    )
    output_dir = Path(output_dir)
    records = export_video_frames(
        video,
        output_dir / "images" / "all",
        output_dir / "labels" / "all",
        generator,
        sample_interval=settings["sample_interval"],
        resize_width=settings["resize_width"],
        min_area=settings["min_area"],
        settings_fingerprint=settings["fingerprint"],
        name_prefix=settings["name_prefixes"].get(str(Path(video).resolve())),
    )
    print(f"finished {Path(video).name}: {len(records)} frames, {sum(r.mask_count for r in records)} masks", flush=True)
    return records


def export_sam2_dataset(
    video_paths: Sequence[str | Path],
    output_dir: str | Path,
    *,
    checkpoint: str | Path,
    model_cfg: str = "configs/sam2.1/sam2.1_hiera_t.yaml",
    sample_interval: float = 10.0,
    resize_width: int = 960,
    device: str | None = None,
    points_per_side: int = 16,
    min_area: int = 200,
    val_count: int = 2,
    seed: int = 17,
    workers: int = 1,
    mode: str = "prompted",
    detector_weights: str | Path = "models/yolo11n.pt",
    detector_conf: float = 0.25,
    detector_imgsz: int = 960,
    prompt_classes: Sequence[str] = ("person",),
) -> DatasetSummary:
    """Export a YOLO segmentation dataset using SAM2 masks.

    In `prompted` mode, detector boxes prompt SAM2 and supply semantic class
    labels. In `automatic` mode SAM2's class-agnostic automatic masks are all
    exported as class 0 (`object`).
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    unique_video_paths = []
    seen_videos = set()
    for video in video_paths:
        key = str(Path(video).resolve())
        if key not in seen_videos:
            seen_videos.add(key)
            unique_video_paths.append(video)
    video_paths = unique_video_paths
    class_names = list(prompt_classes) if mode == "prompted" else ["object"]
    settings = {
        "mode": mode,
        "checkpoint": checkpoint,
        "model_cfg": model_cfg,
        "device": device,
        "points_per_side": points_per_side,
        "detector_weights": detector_weights,
        "detector_conf": detector_conf,
        "detector_imgsz": detector_imgsz,
        "prompt_classes": list(prompt_classes),
        "sample_interval": sample_interval,
        "resize_width": resize_width,
        "min_area": min_area,
    }
    fingerprint_payload = json.dumps(settings, sort_keys=True, default=str)
    settings["fingerprint"] = hashlib.sha256(fingerprint_payload.encode()).hexdigest()[:16]
    settings["name_prefixes"] = _video_name_prefixes(video_paths)
    records: list[FrameRecord] = []
    if workers == 1:
        for video in video_paths:
            records.extend(_export_video_worker(video, output_dir, settings))
    else:
        with concurrent.futures.ProcessPoolExecutor(max_workers=workers) as executor:
            results = executor.map(
                _export_video_worker,
                video_paths,
                [output_dir] * len(video_paths),
                [settings] * len(video_paths),
            )
            for video_records in results:
                records.extend(video_records)
    train_count, val = write_split(output_dir, records, val_count=val_count, seed=seed, class_names=class_names)
    summary = DatasetSummary(
        videos=[Path(v).name for v in video_paths],
        frames=len(records),
        masks=sum(r.mask_count for r in records),
        train_frames=train_count,
        val_frames=val,
        output_dir=str(output_dir),
        records=records,
    )
    (output_dir / "manifest.json").write_text(json.dumps(asdict(summary), indent=2))
    with (output_dir / "frames.jsonl").open("w") as fh:
        for record in records:
            fh.write(json.dumps(asdict(record)) + "\n")
    return summary
