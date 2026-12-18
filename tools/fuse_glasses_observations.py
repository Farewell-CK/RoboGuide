#!/usr/bin/env python3
"""Replay causal multi-view confirmation of glasses depth in a tracked local map."""

import argparse
from collections import deque
from dataclasses import dataclass
import json
from pathlib import Path
import warnings

import cv2
import numpy as np

from export_glasses_point_cloud import read_frame, write_ply
from reconstruct_glasses_map import MIN_INLIERS, voxel_average
from track_glasses_video import MIN_RGB_SIMILARITY

MIN_DEPTH_M = 0.25
MAX_DEPTH_M = 4.0
HISTORY_SECONDS = 5.0
HISTORY_FRAMES = 12
MIN_FRAME_INTERVAL_SECONDS = 0.25
MIN_VIEW_TRANSLATION_M = 0.035
RECOVERY_SETTLE_SECONDS = 0.25
MIN_PRIOR_SUPPORT = 2
MAX_POSE_RMSE_PX = 1.5


@dataclass
class Observation:
    time_s: float
    camera_from_world: np.ndarray
    depth: np.ndarray


def usable_pose(row, last_loss_s):
    if row["method"] == "origin":
        return True
    return (row["inliers"] >= MIN_INLIERS and row["rmse_px"] <= MAX_POSE_RMSE_PX
            and row["time_s"] - last_loss_s >= RECOVERY_SETTLE_SECONDS)


def projectable_samples(frame, step):
    height, width = frame.depth.shape
    rows, columns = np.mgrid[:height:step, :width:step]
    depth = frame.depth[rows, columns]
    good = np.isfinite(depth) & (depth >= MIN_DEPTH_M) & (depth <= MAX_DEPTH_M)
    rows, columns, depth = rows[good], columns[good], depth[good]
    rays = (frame.deproject(np.column_stack((columns, rows)).astype(float), np.ones(len(depth)))
            if len(depth) else np.empty((0, 3)))
    return rows, columns, depth, rays


def supported_depth(frame, pose, depth, rays, history):
    points = rays * depth[:, None]
    shape = frame.depth.shape
    votes = np.full((len(history), len(depth)), np.nan)
    displaced = np.zeros(len(depth), dtype=bool)
    for reference_index, reference in enumerate(history):
        target_from_current = reference.camera_from_world @ pose
        rotated_rays = rays @ target_from_current[:3, :3].T
        offset = target_from_current[:3, 3]
        target_points = points @ target_from_current[:3, :3].T + offset
        indices = np.flatnonzero(target_points[:, 2] >= MIN_DEPTH_M)
        if not len(indices):
            continue
        projected, _ = cv2.projectPoints(target_points[indices], np.zeros(3), np.zeros(3),
                                        frame.matrix, frame.distortion)
        pixels = np.rint(projected.reshape(-1, 2)).astype(int)
        in_bounds = ((pixels >= 0) & (pixels < np.array(shape[::-1]))).all(axis=1)
        indices = indices[in_bounds]
        x, y = pixels[in_bounds].T
        observed = reference.depth[y, x]
        expected = target_points[indices, 2]
        tolerance = np.clip(expected * 0.04, 0.055, 0.11)
        agrees = (np.isfinite(observed) & (np.abs(observed - expected) <= tolerance)
                  & (observed >= MIN_DEPTH_M) & (observed <= MAX_DEPTH_M)
                  & (rotated_rays[indices, 2] > 0.4))
        indices = indices[agrees]
        votes[reference_index, indices] = (observed[agrees] - offset[2]) / rotated_rays[indices, 2]
        if np.linalg.norm(offset) >= MIN_VIEW_TRANSLATION_M:
            displaced[indices] = True
    accepted = displaced & (np.isfinite(votes).sum(axis=0) >= MIN_PRIOR_SUPPORT)
    if np.any(accepted):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            fused = np.nanmedian(np.vstack((depth[accepted], votes[:, accepted])), axis=0)
    else:
        fused = np.empty(0)
    return accepted, fused


def fuse_observations(capture_dir, pairs, trajectory, calibration, step=4):
    """Yield per-frame samples and confirmation masks using previously seen frames only."""
    pairs_by_index = {pair["video_idx"]: pair for pair in pairs
                      if pair["rgb_similarity"] >= MIN_RGB_SIMILARITY}
    history = deque(maxlen=HISTORY_FRAMES)
    last_loss_s = -np.inf
    for row in trajectory:
        time_s = row["time_s"]
        if row["method"] == "lost":
            last_loss_s = time_s
        match = pairs_by_index.get(row["video_idx"])
        if match is None:
            continue
        if "world_from_camera" not in row or not usable_pose(row, last_loss_s):
            yield row, None
            continue
        frame = read_frame(capture_dir / match["depth_file"], calibration)
        pose = np.asarray(row["world_from_camera"])
        while history and time_s - history[0].time_s > HISTORY_SECONDS:
            history.popleft()
        prior = [reference for reference in history
                 if time_s - reference.time_s >= MIN_FRAME_INTERVAL_SECONDS]
        y, x, depth, rays = projectable_samples(frame, step)
        confirmed, fused = supported_depth(frame, pose, depth, rays, prior)
        xyz = (rays[confirmed] * fused[:, None]) @ pose[:3, :3].T + pose[:3, 3]
        colors = frame.image[y[confirmed], x[confirmed], ::-1]
        yield row, (y, x, depth, confirmed, fused, xyz, colors)
        if not history or time_s - history[-1].time_s >= MIN_FRAME_INTERVAL_SECONDS:
            history.append(Observation(time_s, np.linalg.inv(pose), frame.depth))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture_directory", type=Path)
    parser.add_argument("pairs_json", type=Path, help="JSON list of aligned video/depth pairs")
    parser.add_argument("trajectory_json", type=Path, help="Output from track_glasses_video.py")
    parser.add_argument("calibration_json", type=Path)
    parser.add_argument("output", type=Path, help="Confirmed observations in PLY format")
    args = parser.parse_args()
    pairs = json.loads(args.pairs_json.read_text())
    trajectory = json.loads(args.trajectory_json.read_text())["trajectory"]
    calibration = json.loads(args.calibration_json.read_text())
    results, points, colors = [], [], []
    for row, observation in fuse_observations(args.capture_directory, pairs, trajectory, calibration):
        if observation is None:
            results.append({"video_idx": row["video_idx"], "time_s": row["time_s"], "pose_accepted": False})
            continue
        _, _, depth, confirmed, _, xyz, rgb = observation
        results.append({"video_idx": row["video_idx"], "time_s": row["time_s"], "pose_accepted": True,
                        "samples": len(depth), "confirmed": int(confirmed.sum()),
                        "unconfirmed": int((~confirmed).sum())})
        if len(xyz):
            points.append(xyz)
            colors.append(rgb)
    if points:
        xyz, rgb = voxel_average(np.concatenate(points), np.concatenate(colors), 0.035)
    else:
        xyz, rgb = np.empty((0, 3)), np.empty((0, 3), dtype=np.uint8)
    write_ply(args.output, xyz, rgb)
    summary = {"points": len(xyz), "frames": results}
    args.output.with_suffix(".json").write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n")
    print(f"Exported {len(xyz)} confirmed points from {len(results)} matched RGB/depth frames")


if __name__ == "__main__":
    main()
