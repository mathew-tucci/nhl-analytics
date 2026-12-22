"""Tests for video download metadata and SAM2/YOLO dataset formatting."""

import json

import numpy as np
import pytest
import responses

import nhl_analytics.vision.sam2_dataset as sam2_dataset

cv2 = pytest.importorskip("cv2")

from nhl_analytics.videos import BRIGHTCOVE_PLAYBACK, GAMECENTER, condensed_game_video
from nhl_analytics.vision.sam2_dataset import (
    FrameRecord,
    _normalize_prompted_masks,
    _video_name_prefixes,
    choose_video_split,
    export_video_frames,
    masks_to_yolo_lines,
    write_split,
)


def test_masks_to_yolo_lines_writes_normalized_polygon():
    mask = np.zeros((100, 200), dtype=bool)
    mask[10:60, 40:120] = True
    lines, scores = masks_to_yolo_lines(
        [{"segmentation": mask, "area": int(mask.sum()), "predicted_iou": 0.9, "class_id": 2}],
        200,
        100,
    )
    assert len(lines) == 1
    parts = lines[0].split()
    assert parts[0] == "2"
    coords = [float(value) for value in parts[1:]]
    assert len(coords) >= 6 and len(coords) % 2 == 0
    assert min(coords[0::2]) >= 0.19 and max(coords[0::2]) <= 0.61
    assert min(coords[1::2]) >= 0.09 and max(coords[1::2]) <= 0.61
    assert scores == [0.9]


def test_single_prompted_mask_keeps_full_frame_shape():
    mask = np.ones((1, 20, 30), dtype=bool)
    normalized = _normalize_prompted_masks(mask, 1)
    assert normalized.shape == (1, 1, 20, 30)
    assert normalized[0, 0].shape == (20, 30)


def test_atomic_write_text_respects_group_read_permission(tmp_path):
    target = tmp_path / "label.txt"
    sam2_dataset._atomic_write_text(target, "0 0.1 0.1 0.2 0.2\n")
    assert target.stat().st_mode & 0o040


def test_choose_video_split_is_disjoint_and_deterministic():
    videos = [f"game{n}.mp4" for n in range(10)]
    train, val = choose_video_split(videos, val_count=2, seed=17)
    assert len(val) == 2
    assert len(train) == 8
    assert not train & val
    assert (train, val) == choose_video_split(videos, val_count=2, seed=17)


def test_write_split_materializes_yolo_layout(tmp_path):
    image = tmp_path / "images" / "all" / "game1_f000000.jpg"
    label = tmp_path / "labels" / "all" / "game1_f000000.txt"
    image.parent.mkdir(parents=True)
    label.parent.mkdir(parents=True)
    image.write_bytes(b"jpg")
    label.write_text("0 0.1 0.1 0.2 0.1 0.2 0.2\n")
    record = FrameRecord(
        video="game1.mp4",
        image="images/all/game1_f000000.jpg",
        label="labels/all/game1_f000000.txt",
        frame_index=0,
        timestamp=0.0,
        width=100,
        height=100,
        mask_count=1,
        mean_iou=0.9,
    )
    assert write_split(tmp_path, [record], val_count=0, class_names=["person"]) == (1, 0)
    assert (tmp_path / "images" / "train" / image.name).read_bytes() == b"jpg"
    assert (tmp_path / "labels" / "train" / "game1_f000000.txt").exists()
    yaml_text = (tmp_path / "dataset.yaml").read_text()
    assert "train: images/train" in yaml_text
    assert "0: person" in yaml_text


def test_write_split_removes_stale_split_files(tmp_path):
    image = tmp_path / "images" / "all" / "game1_f000000.jpg"
    label = tmp_path / "labels" / "all" / "game1_f000000.txt"
    image.parent.mkdir(parents=True)
    label.parent.mkdir(parents=True)
    image.write_bytes(b"jpg")
    label.write_text("0 0.1 0.1 0.2 0.1 0.2 0.2\n")
    stale = tmp_path / "images" / "val" / "stale.jpg"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"old")
    (tmp_path / "labels" / "val").mkdir(parents=True)
    (tmp_path / "labels" / "val" / "stale.txt").write_text("old")
    record = FrameRecord(
        video="game1.mp4",
        image="images/all/game1_f000000.jpg",
        label="labels/all/game1_f000000.txt",
        frame_index=0,
        timestamp=0.0,
        width=100,
        height=100,
        mask_count=1,
        mean_iou=0.9,
    )
    write_split(tmp_path, [record], val_count=0, class_names=["person"])
    assert not stale.exists()
    assert not (tmp_path / "labels" / "val" / "stale.txt").exists()


@responses.activate
def test_condensed_game_video_resolves_wide_mp4():
    game_id = 2026020568
    brightcove_id = 6409941074112
    responses.get(
        f"{GAMECENTER}/{game_id}/landing",
        json={"awayTeam": {"abbrev": "CGY"}, "homeTeam": {"abbrev": "FLA"}},
    )
    responses.get(
        f"{GAMECENTER}/{game_id}/right-rail",
        json={"gameVideo": {"condensedGame": brightcove_id}},
    )
    responses.get(
        f"{BRIGHTCOVE_PLAYBACK}/videos/{brightcove_id}",
        json={
            "name": "CGY at FLA | Condensed Game",
            "duration": 593340,
            "sources": [
                {"container": "MP4", "src": "https://cdn.example/small.mp4", "width": 640},
                {"container": "MP4", "src": "https://cdn.example/large.mp4", "width": 1280},
            ],
        },
    )
    video = condensed_game_video(game_id)
    assert video.filename == "2026020568_CGY-at-FLA.mp4"
    assert video.url == "https://cdn.example/large.mp4"
    assert video.duration_ms == 593340


class DummyGenerator:
    def generate(self, rgb):
        mask = np.zeros(rgb.shape[:2], dtype=bool)
        mask[4:16, 6:22] = True
        return [{"segmentation": mask, "area": int(mask.sum()), "predicted_iou": 0.95, "class_id": 0}]


def test_duplicate_video_stems_get_unique_output_prefixes(tmp_path):
    first_dir = tmp_path / "one"
    second_dir = tmp_path / "two"
    first_dir.mkdir()
    second_dir.mkdir()
    first = first_dir / "game.mp4"
    second = second_dir / "game.mp4"
    first.write_bytes(b"one")
    second.write_bytes(b"two")
    unique = tmp_path / "unique.mp4"
    unique.write_bytes(b"unique")
    prefixes = _video_name_prefixes([first, second, unique])
    assert prefixes[str(first.resolve())] != prefixes[str(second.resolve())]
    assert prefixes[str(first.resolve())].startswith("game_")
    assert prefixes[str(second.resolve())].startswith("game_")
    assert prefixes[str(unique.resolve())] == "unique"


def test_export_dataset_deduplicates_video_aliases(tmp_path, monkeypatch):
    video = tmp_path / "game.mp4"
    video.write_bytes(b"video")
    alias = tmp_path / "subdir" / ".." / "game.mp4"
    calls = []

    def fake_worker(video_path, output_dir, settings):
        calls.append(str(video_path))
        return []

    monkeypatch.setattr(sam2_dataset, "_export_video_worker", fake_worker)
    monkeypatch.setattr(sam2_dataset, "write_split", lambda *args, **kwargs: (0, 0))
    summary = sam2_dataset.export_sam2_dataset(
        [video, alias],
        tmp_path / "dataset",
        checkpoint="checkpoint.pt",
        workers=1,
    )
    assert len(calls) == 1
    assert summary.videos == ["game.mp4"]


def test_export_video_frames_uses_ffmpeg_sampling(tmp_path):
    video = tmp_path / "sample.mp4"
    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (64, 36))
    assert writer.isOpened()
    for index in range(20):
        frame = np.full((36, 64, 3), index * 10, dtype=np.uint8)
        writer.write(frame)
    writer.release()

    records = export_video_frames(
        video,
        tmp_path / "images" / "all",
        tmp_path / "labels" / "all",
        DummyGenerator(),
        sample_interval=0.5,
        resize_width=64,
        min_area=10,
    )
    assert len(records) == 4
    assert records[0].width == 64 and records[0].height == 36
    assert records[0].mask_count == 1
    label = tmp_path / "labels" / "all" / "sample_f000000.txt"
    assert label.exists()
    assert label.read_text().startswith("0 ")
    assert not (tmp_path / "images" / "all" / ".sample_frames").exists()


def test_export_video_frames_resumes_completed_frame_metadata(tmp_path):
    video = tmp_path / "sample.mp4"
    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (64, 36))
    for index in range(10):
        writer.write(np.full((36, 64, 3), index * 20, dtype=np.uint8))
    writer.release()
    images = tmp_path / "images" / "all"
    labels = tmp_path / "labels" / "all"
    first = export_video_frames(video, images, labels, DummyGenerator(), sample_interval=0.5, resize_width=64, min_area=10)

    class FailingGenerator:
        def generate(self, rgb):
            raise AssertionError("cache was not used")

    second = export_video_frames(video, images, labels, FailingGenerator(), sample_interval=0.5, resize_width=64, min_area=10)
    assert len(second) == len(first)
    assert second[0].mask_count == first[0].mask_count


def test_export_video_frames_rejects_metadata_from_other_settings(tmp_path):
    video = tmp_path / "sample.mp4"
    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (64, 36))
    for index in range(10):
        writer.write(np.full((36, 64, 3), index * 20, dtype=np.uint8))
    writer.release()
    images = tmp_path / "images" / "all"
    labels = tmp_path / "labels" / "all"
    first = export_video_frames(
        video, images, labels, DummyGenerator(), sample_interval=0.5, resize_width=64, min_area=10, settings_fingerprint="one"
    )

    class EmptyGenerator:
        def generate(self, rgb):
            return []

    second = export_video_frames(
        video, images, labels, EmptyGenerator(), sample_interval=0.5, resize_width=64, min_area=10, settings_fingerprint="two"
    )
    assert first[0].mask_count == 1
    assert second[0].mask_count == 0
    assert second[0].settings_fingerprint == "two"


def test_interrupted_reexport_does_not_reuse_stale_metadata(tmp_path):
    video = tmp_path / "sample.mp4"
    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (64, 36))
    for index in range(10):
        writer.write(np.full((36, 64, 3), index * 20, dtype=np.uint8))
    writer.release()
    images = tmp_path / "images" / "all"
    labels = tmp_path / "labels" / "all"
    first = export_video_frames(
        video, images, labels, DummyGenerator(), sample_interval=0.5, resize_width=64, min_area=10, settings_fingerprint="one"
    )
    assert first[0].mask_count == 1

    class FailingGenerator:
        def generate(self, rgb):
            raise RuntimeError("interrupted")

    with pytest.raises(RuntimeError):
        export_video_frames(
            video, images, labels, FailingGenerator(), sample_interval=0.5, resize_width=64, min_area=10, settings_fingerprint="two"
        )

    class EmptyGenerator:
        def generate(self, rgb):
            return []

    rerun = export_video_frames(
        video, images, labels, EmptyGenerator(), sample_interval=0.5, resize_width=64, min_area=10, settings_fingerprint="one"
    )
    assert rerun[0].mask_count == 0


def test_export_video_frames_rejects_cache_when_source_identity_changes(tmp_path):
    video = tmp_path / "sample.mp4"
    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (64, 36))
    for index in range(10):
        writer.write(np.full((36, 64, 3), index * 20, dtype=np.uint8))
    writer.release()
    images = tmp_path / "images" / "all"
    labels = tmp_path / "labels" / "all"
    first = export_video_frames(
        video, images, labels, DummyGenerator(), sample_interval=0.5, resize_width=64, min_area=10, settings_fingerprint="one"
    )
    assert first[0].mask_count == 1
    replacement = tmp_path / "replacement.mp4"
    replacement.write_bytes(video.read_bytes())
    video.unlink()
    video.symlink_to(replacement)

    class FailingGenerator:
        def generate(self, rgb):
            raise RuntimeError("cache was reused")

    with pytest.raises(RuntimeError, match="cache was reused"):
        export_video_frames(
            video, images, labels, FailingGenerator(), sample_interval=0.5, resize_width=64, min_area=10, settings_fingerprint="one"
        )


def test_reexport_does_not_mutate_published_split_labels(tmp_path):
    video = tmp_path / "sample.mp4"
    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (64, 36))
    for index in range(10):
        writer.write(np.full((36, 64, 3), index * 20, dtype=np.uint8))
    writer.release()
    images = tmp_path / "images" / "all"
    labels = tmp_path / "labels" / "all"
    first = export_video_frames(
        video, images, labels, DummyGenerator(), sample_interval=0.5, resize_width=64, min_area=10, settings_fingerprint="one"
    )
    write_split(tmp_path, first, val_count=0, class_names=["person"])
    split_label = tmp_path / "labels" / "train" / "sample_f000000.txt"
    published = split_label.read_text()
    assert published.startswith("0 ")

    class EmptyGenerator:
        def generate(self, rgb):
            return []

    second = export_video_frames(
        video, images, labels, EmptyGenerator(), sample_interval=0.5, resize_width=64, min_area=10, settings_fingerprint="two"
    )
    assert second[0].mask_count == 0
    assert split_label.read_text() == published
    assert (labels / "sample_f000000.txt").read_text() == ""


@responses.activate
def test_condensed_game_video_prefers_hls_when_available():
    game_id = 2026020568
    brightcove_id = 6409941074112
    responses.get(
        f"{GAMECENTER}/{game_id}/landing",
        json={"awayTeam": {"abbrev": "CGY"}, "homeTeam": {"abbrev": "FLA"}},
    )
    responses.get(
        f"{GAMECENTER}/{game_id}/right-rail",
        json={"gameVideo": {"condensedGame": brightcove_id}},
    )
    responses.get(
        f"{BRIGHTCOVE_PLAYBACK}/videos/{brightcove_id}",
        json={
            "name": "CGY at FLA | Condensed Game",
            "duration": 593340,
            "sources": [
                {"container": "MP4", "src": "https://cdn.example/video.mp4", "width": 1280},
                {"type": "application/x-mpegURL", "src": "https://cdn.example/master.m3u8"},
            ],
        },
    )
    video = condensed_game_video(game_id)
    assert video.url == "https://cdn.example/master.m3u8"
    assert video.source_type == "hls"
