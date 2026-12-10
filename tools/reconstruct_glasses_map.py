#!/usr/bin/env python3
"""Register a short, overlapping RoboGuide RGB/depth capture and export a local PLY map."""

import argparse
import json
from pathlib import Path

import cv2
import numpy as np

from export_glasses_point_cloud import read_frame, write_ply


MAX_FRAME_GAP_MS = 2500
MAX_REPROJECTION_PX = 2.0
MIN_INLIERS = 24


def features(frame, detector):
    keypoints, descriptors = detector.detectAndCompute(cv2.cvtColor(frame.image, cv2.COLOR_BGR2GRAY), None)
    return np.asarray([keypoint.pt for keypoint in keypoints], dtype=np.float64), descriptors


def match_features(reference_features, current_features, matcher):
    reference_points, reference_descriptors = reference_features
    current_points, current_descriptors = current_features
    if reference_descriptors is None or current_descriptors is None:
        return np.empty((0, 2)), np.empty((0, 2))

    def ratio_matches(first, second):
        return {best.queryIdx: best.trainIdx for pair in matcher.knnMatch(first, second, k=2)
                if len(pair) == 2 for best, next_best in [pair] if best.distance < 0.75 * next_best.distance}

    forward = ratio_matches(reference_descriptors, current_descriptors)
    reverse = ratio_matches(current_descriptors, reference_descriptors)
    matches = [(i, j) for i, j in forward.items() if reverse.get(j) == i]
    if not matches:
        return np.empty((0, 2)), np.empty((0, 2))
    left, right = np.asarray(matches).T
    return reference_points[left], current_points[right]


def estimate_pose(reference, current, source_pixels, target_pixels):
    # Each reference RGB feature has a 3D point from Metric3D's optical-axis depth.
    height, width = reference.depth.shape
    columns, rows = np.rint(source_pixels).astype(int).T
    depths = reference.depth[rows.clip(0, height - 1), columns.clip(0, width - 1)]
    valid = np.isfinite(depths) & (depths >= 0.25) & (depths <= 6.0)
    target_pixels = target_pixels[valid]
    if len(target_pixels) < MIN_INLIERS:
        return None, {"reason": "insufficient_depth_matches", "matches": int(valid.sum())}
    source_points = reference.deproject(source_pixels[valid], depths[valid])
    return fit_pose(source_points, target_pixels, current)


def fit_pose(source_points, target_pixels, current):
    if len(target_pixels) < MIN_INLIERS:
        return None, {"reason": "insufficient_depth_matches", "matches": len(target_pixels)}
    ok, rotation, translation, indices = cv2.solvePnPRansac(
        source_points, target_pixels, current.matrix, current.distortion,
        iterationsCount=200, reprojectionError=MAX_REPROJECTION_PX, confidence=0.999,
        flags=cv2.SOLVEPNP_EPNP,
    )
    count = 0 if indices is None else len(indices)
    metrics = {"matches": len(target_pixels), "inliers": count}
    if not ok or count < MIN_INLIERS or count < 0.5 * len(target_pixels):
        return None, dict(metrics, reason="insufficient_inliers")
    inliers = indices.ravel()
    region = np.ptp(target_pixels[inliers], axis=0) / np.array(current.depth.shape[::-1])
    if np.any(region < 0.2):
        return None, dict(metrics, reason="concentrated_inliers")
    rotation, translation = cv2.solvePnPRefineLM(
        source_points[inliers], target_pixels[inliers], current.matrix, current.distortion, rotation, translation,
    )
    predictions, _ = cv2.projectPoints(source_points[inliers], rotation, translation, current.matrix, current.distortion)
    residuals = np.linalg.norm(predictions.reshape(-1, 2) - target_pixels[inliers], axis=1)
    current_from_reference = np.eye(4)
    current_from_reference[:3, :3] = cv2.Rodrigues(rotation)[0]
    current_from_reference[:3, 3] = translation.ravel()
    current_points = source_points[inliers] @ current_from_reference[:3, :3].T + translation.ravel()
    rmse = float(np.sqrt(np.mean(residuals**2)))
    metrics.update(rmse_px=rmse, translation_m=float(np.linalg.norm(translation)))
    if not np.isfinite(current_from_reference).all() or not np.isfinite(rmse) or rmse > MAX_REPROJECTION_PX:
        return None, dict(metrics, reason="invalid_pose_or_reprojection")
    if np.any(current_points[:, 2] <= 0):
        return None, dict(metrics, reason="point_behind_camera")
    return current_from_reference, metrics


def refine_track(frames, frame_features, initial, matcher):
    """Anchor the first pose and add only mutually consistent short-range pose constraints."""
    try:
        from scipy.optimize import least_squares
        from scipy.sparse import lil_matrix
        from scipy.spatial.transform import Rotation
    except ImportError as error:
        raise ValueError("--refine-poses requires SciPy.") from error

    constraints = [
        (i, i + 1, np.linalg.inv(initial[i + 1]) @ initial[i], 1.0)
        for i in range(len(initial) - 1)
    ]
    chain_edges = len(constraints)
    for i, reference in enumerate(frames):
        # Limit the search to nearby frames for which overlap is still plausible.
        for j in range(i + 2, min(i + 5, len(frames))):
            current = frames[j]
            elapsed = current.metadata["sample_elapsed_ms"] - reference.metadata["sample_elapsed_ms"]
            if not 0 < elapsed <= 4500:
                continue
            source, target = match_features(frame_features[i], frame_features[j], matcher)
            forward, front = estimate_pose(reference, current, source, target)
            if forward is None:
                continue
            backward, back = estimate_pose(current, reference, target, source)
            if backward is None:
                continue
            closure = backward @ forward
            drift = np.linalg.norm(closure[:3, 3])
            angle = Rotation.from_matrix(closure[:3, :3]).magnitude()
            if drift > 0.04 or angle > np.deg2rad(2.0):
                continue
            inverse = np.linalg.inv(backward)
            observation = np.eye(4)
            observation[:3, :3] = Rotation.from_matrix([forward[:3, :3], inverse[:3, :3]]).mean().as_matrix()
            observation[:3, 3] = (forward[:3, 3] + inverse[:3, 3]) / 2
            weight = min(1.4, np.sqrt(min(front["inliers"], back["inliers"]) / 65))
            constraints.append((i, j, observation, weight))

    extra_edges = len(constraints) - chain_edges
    if not extra_edges:
        return initial, {"extra_edges": 0, "applied": False}

    source_ids, target_ids = np.asarray([(i, j) for i, j, _, _ in constraints]).T
    transforms = np.asarray([transform for _, _, transform, _ in constraints])
    weights = np.asarray([weight for _, _, _, weight in constraints])[:, None]
    expected_rotation = transforms[:, :3, :3]
    expected_translation = transforms[:, :3, 3]

    def unpack(state):
        values = np.vstack((np.zeros(6), state.reshape(-1, 6)))
        return Rotation.from_rotvec(values[:, :3]).as_matrix(), values[:, 3:]

    def residual(state):
        rotations, positions = unpack(state)
        world_to_target = rotations[target_ids].transpose(0, 2, 1)
        relative_rotation = world_to_target @ rotations[source_ids]
        relative_translation = (world_to_target @ (positions[source_ids] - positions[target_ids])[..., None])[..., 0]
        rotation_residual = Rotation.from_matrix(
            expected_rotation.transpose(0, 2, 1) @ relative_rotation
        ).as_rotvec()
        # A one-radian error is given the same residual scale as a one-meter error.
        return (np.hstack((rotation_residual, relative_translation - expected_translation)) * weights).ravel()

    sparsity = lil_matrix((6 * len(constraints), 6 * (len(initial) - 1)), dtype=int)
    for edge, (i, j, _, _) in enumerate(constraints):
        for node in (i, j):
            if node > 0:
                sparsity[edge * 6:edge * 6 + 6, (node - 1) * 6:node * 6] = 1
    seed = np.column_stack((Rotation.from_matrix(initial[:, :3, :3]).as_rotvec(), initial[:, :3, 3]))
    fit = least_squares(residual, seed[1:].ravel(), jac_sparsity=sparsity.tocsr(),
                        loss="soft_l1", f_scale=0.012, max_nfev=100)
    diagnostics = {"extra_edges": extra_edges, "applied": bool(fit.success), "iterations": fit.nfev}
    if not fit.success:
        return initial, diagnostics
    refined = np.repeat(np.eye(4)[None], len(initial), axis=0)
    refined[:, :3, :3], refined[:, :3, 3] = unpack(fit.x)
    return refined, diagnostics


def voxel_average(points, colors, size):
    cells = np.floor(points / size).astype(np.int64)
    _, inverse, counts = np.unique(cells, axis=0, return_inverse=True, return_counts=True)
    attributes = np.column_stack((points, colors))
    averaged = np.column_stack([np.bincount(inverse, weights=column) / counts for column in attributes.T])
    return averaged[:, :3], np.rint(averaged[:, 3:]).astype(np.uint8)


def reconstruct(input_dir, calibration_path, output, report, step, voxel_size, refine_poses=False):
    calibration = json.loads(calibration_path.read_text(encoding="utf-8"))
    files = sorted(input_dir.glob("frame-*.zip"))
    if len(files) < 2:
        raise ValueError("At least two captured frame bundles are required.")
    detector = cv2.SIFT_create(nfeatures=1400)
    matcher = cv2.BFMatcher(cv2.NORM_L2)
    reference = read_frame(files[0], calibration)
    reference_features = features(reference, detector)
    world_from_reference = np.eye(4)
    poses = [{"frame": reference.metadata["frame"], "world_from_camera": world_from_reference.tolist()}]
    skipped = []
    accepted = [(reference, reference_features)]
    for path in files[1:]:
        current = read_frame(path, calibration)
        elapsed = current.metadata["sample_elapsed_ms"] - reference.metadata["sample_elapsed_ms"]
        if not 0 < elapsed <= MAX_FRAME_GAP_MS:
            skipped.append({"frame": current.metadata["frame"], "reason": "frame_gap"})
            continue
        current_features = features(current, detector)
        source_pixels, target_pixels = match_features(reference_features, current_features, matcher)
        current_from_reference, metrics = estimate_pose(reference, current, source_pixels, target_pixels)
        if current_from_reference is None:
            skipped.append(dict(metrics, frame=current.metadata["frame"]))
            continue
        world_from_current = world_from_reference @ np.linalg.inv(current_from_reference)
        accepted.append((current, current_features))
        poses.append(dict(metrics, frame=current.metadata["frame"], reference_frame=reference.metadata["frame"],
                          world_from_camera=world_from_current.tolist()))
        reference, reference_features, world_from_reference = current, current_features, world_from_current

    transforms = np.asarray([pose["world_from_camera"] for pose in poses])
    refinement = None
    if refine_poses and len(poses) > 2:
        frames, descriptions = zip(*accepted)
        transforms, refinement = refine_track(frames, descriptions, transforms, matcher)
        for pose, transform in zip(poses, transforms):
            pose["world_from_camera"] = transform.tolist()
    clouds = []
    for (frame, _), transform in zip(accepted, transforms):
        xyz, colors = frame.cloud(step)
        clouds.append((xyz @ transform[:3, :3].T + transform[:3, 3], colors))
    points, colors = (np.concatenate(chunks) for chunks in zip(*clouds))
    points, colors = voxel_average(points, colors, voxel_size)
    result = {
        "capture": input_dir.name, "input_frames": len(files), "registered_frames": len(poses),
        "rejected_frames": len(skipped), "points": len(points), "voxel_m": voxel_size,
        "max_camera_displacement_m": float(np.max(np.linalg.norm(transforms[:, :3, 3], axis=1))),
        "poses": poses, "rejected": skipped,
    }
    if refinement is not None:
        result["pose_refinement"] = refinement
    report.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    if len(poses) < 2:
        raise ValueError(f"No second frame registered. See {report}.")
    write_ply(output, points, colors)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture_directory", type=Path)
    parser.add_argument("calibration_json", type=Path)
    parser.add_argument("output", type=Path, help="Output PLY file")
    parser.add_argument("--report", type=Path, help="Pose and rejection diagnostics JSON")
    parser.add_argument("--refine-poses", action="store_true", help="Optimize overlapping frame poses with SciPy")
    parser.add_argument("--step", type=int, default=4)
    parser.add_argument("--voxel-m", type=float, default=0.035)
    args = parser.parse_args()
    if args.step < 1 or not np.isfinite(args.voxel_m) or args.voxel_m <= 0:
        parser.error("--step and --voxel-m must be positive")
    report = args.report or args.output.with_suffix(".json")
    result = reconstruct(args.capture_directory, args.calibration_json, args.output, report, args.step, args.voxel_m, args.refine_poses)
    print(f"Registered {result['registered_frames']}/{result['input_frames']} frames, wrote {result['points']} points")


if __name__ == "__main__":
    main()
