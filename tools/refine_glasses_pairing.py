#!/usr/bin/env python3
"""Refine proposed video/depth frame pairs against the archived keyframe RGB image."""

import argparse
import json
from pathlib import Path
from zipfile import ZipFile

import cv2
import numpy as np

from track_glasses_video import MIN_RGB_SIMILARITY


def fingerprint(image):
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    small = cv2.resize(gray, (112, 84), interpolation=cv2.INTER_AREA)[4:-4, 4:-4].astype(np.float32)
    channels = (small - small.mean(), small - cv2.GaussianBlur(small, (0, 0), 1.3))
    norms = [np.linalg.norm(channel) for channel in channels]
    if min(norms) <= 1e-6:
        return np.zeros(small.size * 2, dtype=np.float32)
    return np.concatenate([channel.ravel() / norm for channel, norm in zip(channels, norms)]) / np.sqrt(2)


def refine_pairs(video_path, depth_capture, pairs, radius):
    if not pairs:
        return []
    indices = [pair["video_idx"] for pair in pairs]
    if indices[0] < 0 or any(a >= b for a, b in zip(indices, indices[1:])):
        raise ValueError("Proposed video indices must be non-negative and strictly increasing")
    suspect = [i for i, pair in enumerate(pairs) if pair["rgb_similarity"] < MIN_RGB_SIMILARITY]
    if not suspect:
        return pairs

    # Clip the search to preserve chronological, one-to-one matching.
    windows = {}
    for i in suspect:
        center = indices[i]
        left = max(0 if i == 0 else indices[i - 1] + 1, center - radius)
        right = min(center + radius + 1, indices[i + 1] if i + 1 < len(indices) else center + radius + 1)
        windows[i] = range(left, right)
    wanted = set().union(*windows.values())
    video = cv2.VideoCapture(str(video_path))
    images = {}
    try:
        if not video.isOpened():
            raise ValueError(f"Cannot open video {video_path}")
        for index in range(max(wanted) + 1):
            if not video.grab():
                break
            if index in wanted:
                ok, image = video.retrieve()
                if not ok:
                    raise ValueError(f"Cannot decode video frame {index}")
                images[index] = fingerprint(image)
    finally:
        video.release()

    result = [dict(pair) for pair in pairs]
    for i, window in windows.items():
        pair = result[i]
        with ZipFile(depth_capture / pair["depth_file"]) as archive:
            encoded = np.frombuffer(archive.read("rgb.jpg"), dtype=np.uint8)
        rgb = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
        if rgb is None:
            raise ValueError(f"Cannot read keyframe image from {pair['depth_file']}")
        signature = fingerprint(rgb)
        lower = result[i - 1]["video_idx"] if i else -1
        candidates = [(float(np.dot(signature, images[index])), index)
                      for index in window if index in images and index > lower]
        if not candidates:
            continue
        score, index = max(candidates)
        if score >= MIN_RGB_SIMILARITY:
            pair.update(video_idx=index, rgb_similarity=min(score, 1.0),
                        previous_video_idx=pair["video_idx"], previous_rgb_similarity=pair["rgb_similarity"])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pairing_json", type=Path)
    parser.add_argument("video_directory", type=Path)
    parser.add_argument("capture_directory", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--radius", type=int, default=2)
    args = parser.parse_args()
    if args.radius < 1:
        parser.error("--radius must be positive")
    data = json.loads(args.pairing_json.read_text())
    for sequence in data["sequences"]:
        pairs = refine_pairs(args.video_directory / sequence["file"],
                             args.capture_directory / sequence["depth_capture"],
                             sequence["candidate_pairs"], args.radius)
        sequence["candidate_pairs"] = pairs
        retained = sum(pair["rgb_similarity"] >= MIN_RGB_SIMILARITY for pair in pairs)
        repaired = sum("previous_video_idx" in pair for pair in pairs)
        print(f"AB-{sequence['sequence']:02d}  {retained}/{len(pairs)} verified pairs, {repaired} repaired")
    args.output.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
