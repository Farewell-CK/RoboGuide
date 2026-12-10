#!/usr/bin/env python3
"""Estimate camera poses between aligned Metric3D samples using continuous RGB video."""

import argparse
from itertools import count
import json
from pathlib import Path

import cv2
import numpy as np

from export_glasses_point_cloud import read_frame, write_ply
from reconstruct_glasses_map import estimate_pose, features, fit_pose, match_features, voxel_average

TRACK_LIMIT = 450
SEED_SPACING_PX = 7
MIN_RGB_SIMILARITY = 0.98
RECOVERY_ANCHOR_LIMIT = 8


def track_between(previous, current, pixels):
    if len(pixels) == 0:
        return pixels, np.empty(0, dtype=int)
    initial = pixels.astype(np.float32).reshape(-1, 1, 2)
    forward, first, _ = cv2.calcOpticalFlowPyrLK(previous, current, initial, None, winSize=(21, 21), maxLevel=3)
    destination = forward[:, 0]
    within = (destination >= 2).all(axis=1) & (destination < np.array(current.shape[::-1]) - 2).all(axis=1)
    active = np.flatnonzero((first.ravel() != 0) & within)
    if not len(active):
        return pixels[:0], active
    backward, second, _ = cv2.calcOpticalFlowPyrLK(current, previous, forward[active], None, winSize=(21, 21), maxLevel=3)
    consistent = (second.ravel() != 0) & (np.linalg.norm(backward[:, 0] - initial[active, 0], axis=1) <= 0.9)
    active = active[consistent]
    return destination[active].astype(np.float64), active


def seed_depth(gray, frame, camera_to_world, pixels, points):
    count = TRACK_LIMIT - len(pixels)
    if count <= 0:
        return pixels, points
    mask = (np.isfinite(frame.depth) & (frame.depth >= 0.25) & (frame.depth <= 6.0)).astype(np.uint8) * 255
    for x, y in np.rint(pixels).astype(int):
        cv2.circle(mask, (x, y), SEED_SPACING_PX, 0, -1)
    corners = cv2.goodFeaturesToTrack(gray, count, 0.006, SEED_SPACING_PX, mask=mask, blockSize=5)
    if corners is None:
        return pixels, points
    new_pixels = corners[:, 0].astype(np.float64)
    columns, rows = np.rint(new_pixels).astype(int).T
    new_points = frame.deproject(new_pixels, frame.depth[rows, columns])
    new_points = new_points @ camera_to_world[:3, :3].T + camera_to_world[:3, 3]
    return np.vstack((pixels, new_pixels)), np.vstack((points, new_points))


def pose_inliers(points, pixels, frame, world_to_camera):
    rotation = cv2.Rodrigues(world_to_camera[:3, :3])[0]
    translation = world_to_camera[:3, 3]
    projected, _ = cv2.projectPoints(points, rotation, translation, frame.matrix, frame.distortion)
    residual = np.linalg.norm(projected.reshape(-1, 2) - pixels, axis=1)
    return residual <= 2.0


def recover_pose(gray, frame, anchors, detector, matcher):
    keypoints, descriptors = detector.detectAndCompute(gray, None)
    target_features = np.asarray([keypoint.pt for keypoint in keypoints], dtype=np.float64), descriptors
    solutions = []
    for anchor, reference_features, camera_to_world in reversed(anchors[-RECOVERY_ANCHOR_LIMIT:]):
        source, target = match_features(reference_features, target_features, matcher)
        relative, metrics = estimate_pose(anchor, frame, source, target)
        if relative is not None:
            columns, rows = np.rint(source).astype(int).T
            depth = anchor.depth[rows.clip(0, anchor.depth.shape[0] - 1), columns.clip(0, anchor.depth.shape[1] - 1)]
            valid = np.isfinite(depth) & (depth >= 0.25) & (depth <= 6)
            source, target = source[valid], target[valid]
            map_points = anchor.deproject(source, depth[valid])
            world_points = map_points @ camera_to_world[:3, :3].T + camera_to_world[:3, 3]
            world_to_camera = relative @ np.linalg.inv(camera_to_world)
            good = pose_inliers(world_points, target, frame, world_to_camera)
            solutions.append((metrics["inliers"], world_to_camera, target[good], world_points[good], metrics))
    if not solutions:
        return None, np.empty((0, 2)), np.empty((0, 3)), {"reason": "relocalization_failed"}
    _, pose, pixels, points, metrics = max(solutions, key=lambda result: result[0])
    return pose, pixels, points, metrics


def appearance_signature(gray):
    image = cv2.resize(gray, (40, 30), interpolation=cv2.INTER_AREA).astype(np.float32)
    detail = image - cv2.GaussianBlur(image, (0, 0), 1.6)
    image -= image.mean()
    return np.concatenate([array.ravel() / max(np.linalg.norm(array), 1.0) for array in (image, detail)])


def older_anchors(gray, signatures, anchors):
    older_count = len(anchors) - RECOVERY_ANCHOR_LIMIT
    if older_count <= 0:
        return []
    query = appearance_signature(gray)
    scores = np.asarray(signatures[:older_count]) @ query
    # Each signature concatenates two unit vectors. This score ranks candidates only.
    # Geometric pose checks still decide whether an earlier view can be reused.
    selected = []
    for index in np.argsort(-scores):
        if scores[index] < 0.25:
            break
        if all(abs(index - other) >= 2 for other in selected):
            selected.append(index)
        if len(selected) >= RECOVERY_ANCHOR_LIMIT:
            break
    return [anchors[index] for index in selected]


def run_video(video_path, capture_dir, pairs, calibration, output, fps=15, step=4,
              voxel_size=0.035, *, low_contrast_recovery=False, through_video_end=False,
              earlier_view_recovery=False):
    aligned = {pair["video_idx"]: read_frame(capture_dir / pair["depth_file"], calibration)
               for pair in pairs if pair["rgb_similarity"] >= MIN_RGB_SIMILARITY}
    if len(aligned) < 2:
        raise ValueError("At least two visually aligned RGB/depth keyframes are required")
    first, last = min(aligned), max(aligned)
    geometry = aligned[first]
    height, width = geometry.depth.shape
    video = cv2.VideoCapture(str(video_path))
    if not video.isOpened() or num_fps_invalid(video.get(cv2.CAP_PROP_FPS)):
        raise ValueError(f"Cannot read video or frame rate for {video_path}")
    stride = max(1, round(video.get(cv2.CAP_PROP_FPS) / fps))
    detector = cv2.SIFT_create(nfeatures=1400)
    rescue_detector = (cv2.SIFT_create(nfeatures=1900, contrastThreshold=0.018)
                       if low_contrast_recovery else None)
    rescue_features = {}
    matcher = cv2.BFMatcher(cv2.NORM_L2)
    pixels, points = np.empty((0, 2)), np.empty((0, 3))
    anchors, clouds, trajectory, losses = [], [], [], []
    previous = None
    signatures = []
    lost_since = None
    try:
        for index in count():
            if not through_video_end and index > last:
                break
            ok, image = video.read()
            if not ok:
                if index <= last:
                    raise ValueError(f"Truncated video at frame {index}")
                break
            if index < first or (index % stride and index not in aligned):
                continue
            timestamp = video.get(cv2.CAP_PROP_POS_MSEC) / 1000
            frame = aligned.get(index)
            gray = cv2.resize(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), (width, height), interpolation=cv2.INTER_AREA)
            if index == first:
                world_to_camera = np.eye(4)
                metrics = {"inliers": 0}
                method = "origin"
            else:
                pixels, active = track_between(previous, gray, pixels)
                points = points[active]
                world_to_camera, metrics = fit_pose(points, pixels, geometry)
                method = "flow"
                if world_to_camera is None:
                    world_to_camera, pixels, points, metrics = recover_pose(gray, geometry, anchors, detector, matcher)
                    method = "relocalized"
                    if world_to_camera is None and rescue_detector is not None:
                        rescue_anchors = []
                        for anchor, _, transform in anchors[-RECOVERY_ANCHOR_LIMIT:]:
                            anchor_id = anchor.metadata["frame"]
                            if anchor_id not in rescue_features:
                                rescue_features[anchor_id] = features(anchor, rescue_detector)
                            rescue_anchors.append((anchor, rescue_features[anchor_id], transform))
                        world_to_camera, pixels, points, metrics = recover_pose(
                            gray, geometry, rescue_anchors, rescue_detector, matcher
                        )
                        method = "relocalized_low_contrast"
                    if world_to_camera is None and earlier_view_recovery:
                        earlier = older_anchors(gray, signatures, anchors)
                        if earlier:
                            world_to_camera, pixels, points, metrics = recover_pose(
                                gray, geometry, earlier, detector, matcher
                            )
                            method = "relocalized_earlier_view"
                else:
                    keep = pose_inliers(points, pixels, geometry, world_to_camera)
                    pixels, points = pixels[keep], points[keep]
            previous = gray
            if world_to_camera is None:
                if lost_since is None:
                    lost_since = {"start_s": timestamp, "video_idx": index}
                    losses.append(lost_since)
                trajectory.append({"video_idx": index, "time_s": timestamp, "method": "lost", **metrics})
                continue
            if lost_since is not None:
                lost_since["recovered_s"] = timestamp
                lost_since = None
            camera_to_world = np.linalg.inv(world_to_camera)
            record = dict(metrics, video_idx=index, time_s=timestamp, method=method,
                          world_from_camera=camera_to_world.tolist())
            if frame is not None:
                pixels, points = seed_depth(gray, frame, camera_to_world, pixels, points)
                anchors.append((frame, features(frame, detector), camera_to_world))
                if earlier_view_recovery:
                    signatures.append(appearance_signature(gray))
                if len(anchors) > RECOVERY_ANCHOR_LIMIT:
                    retired = anchors[-RECOVERY_ANCHOR_LIMIT - 1][0].metadata["frame"]
                    rescue_features.pop(retired, None)
                xyz, colors = frame.cloud(step)
                clouds.append((xyz @ camera_to_world[:3, :3].T + camera_to_world[:3, 3], colors))
                record["depth_frame"] = frame.metadata["frame"]
            trajectory.append(record)
    finally:
        video.release()
    if len(clouds) < 2:
        raise ValueError("Fewer than two valid keyframe poses for cloud fusion")
    xyz, colors = (np.concatenate(chunks) for chunks in zip(*clouds))
    xyz, colors = voxel_average(xyz, colors, voxel_size)
    write_ply(output, xyz, colors)
    return {"input_video": video_path.name, "target_tracking_fps": fps, "aligned_depth_frames": len(aligned),
            "registered_depth_frames": len(clouds), "rgb_updates": len(trajectory), "loss_events": losses,
            "points": len(xyz), "trajectory": trajectory}


def num_fps_invalid(fps):
    return not np.isfinite(fps) or fps <= 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("depth_capture", type=Path)
    parser.add_argument("pairing_json", type=Path)
    parser.add_argument("calibration_json", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--sequence", type=int, required=True)
    parser.add_argument("--fps", type=float, default=15)
    parser.add_argument("--through-video-end", action="store_true",
                        help="Continue tracking RGB after the last paired depth frame")
    parser.add_argument("--earlier-view-recovery", action="store_true",
                        help="Search older visually similar keyframes if recent views cannot relocalize")
    parser.add_argument("--low-contrast-recovery", action="store_true",
                        help="Try a second SIFT pass on low-contrast features after ordinary recovery fails")
    args = parser.parse_args()
    if num_fps_invalid(args.fps):
        parser.error("--fps must be positive and finite")
    sequences = json.loads(args.pairing_json.read_text())["sequences"]
    pairing = next((item for item in sequences if item["sequence"] == args.sequence), None)
    if pairing is None or pairing["file"] != args.video.name or pairing["depth_capture"] != args.depth_capture.name:
        parser.error("sequence pairing does not match the supplied video or depth capture")
    calibration = json.loads(args.calibration_json.read_text())
    result = run_video(args.video, args.depth_capture, pairing["candidate_pairs"], calibration,
                       args.output, args.fps, low_contrast_recovery=args.low_contrast_recovery,
                       through_video_end=args.through_video_end,
                       earlier_view_recovery=args.earlier_view_recovery)
    args.output.with_suffix(".json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    print(f"Tracked {result['rgb_updates']} RGB updates with {len(result['loss_events'])} interruptions")


if __name__ == "__main__":
    main()
