#!/usr/bin/env python3
"""Measure metric camera motion in native glasses footage of a fixed checkerboard."""

import argparse
import json
from pathlib import Path

import cv2
import numpy as np


def board_points(shape, square_mm):
    columns, rows = shape
    points = np.zeros((columns * rows, 3), dtype=np.float64)
    points[:, :2] = np.mgrid[:columns, :rows].T.reshape(-1, 2) * (square_mm / 1000.0)
    return points


def measure_pose(points, corners, matrix, distortion):
    count, rotations, translations, _ = cv2.solvePnPGeneric(
        points, corners, matrix, distortion, flags=cv2.SOLVEPNP_IPPE
    )
    best = None
    for index in range(count):
        rotation, translation = cv2.solvePnPRefineLM(
            points, corners, matrix, distortion, rotations[index], translations[index]
        )
        board_to_camera, _ = cv2.Rodrigues(rotation)
        if np.min((points @ board_to_camera.T + translation.ravel())[:, 2]) <= 0:
            continue
        projected, _ = cv2.projectPoints(points, rotation, translation, matrix, distortion)
        residual = projected.reshape(-1, 2) - corners.reshape(-1, 2)
        rms = float(np.sqrt(np.mean(np.sum(residual ** 2, axis=1))))
        if np.isfinite(rms) and (best is None or rms < best[0]):
            camera_to_board = np.eye(4)
            camera_to_board[:3, :3] = board_to_camera.T
            camera_to_board[:3, 3] = -board_to_camera.T @ translation.ravel()
            best = (rms, camera_to_board)
    return best


def measure_video(path, calibration, interval, max_rms):
    shape = tuple(calibration["inner_corners"])
    square_mm = calibration["square_size_mm"]
    size = (calibration["image_width"], calibration["image_height"])
    matrix = np.asarray(calibration["camera_matrix"], dtype=float)
    distortion = np.asarray(calibration["distortion_coefficients"], dtype=float)
    points = board_points(shape, square_mm)
    video = cv2.VideoCapture(str(path))
    samples = []
    previous_corners = None
    board_to_reference = None
    next_sample_s = 0.0
    scanned = 0
    decoded = 0
    previous_time_s = -1.0
    try:
        if not video.isOpened():
            raise ValueError(f"Cannot open {path}")
        while video.grab():
            index = decoded
            decoded += 1
            time_s = video.get(cv2.CAP_PROP_POS_MSEC) / 1000.0
            if not np.isfinite(time_s) or time_s < previous_time_s:
                raise ValueError(f"Invalid video timestamp at frame {index}")
            previous_time_s = time_s
            if time_s < next_sample_s:
                continue
            next_sample_s = time_s + interval
            ok, frame = video.retrieve()
            if not ok:
                raise ValueError(f"Cannot decode frame {index}")
            if frame.shape[1::-1] != size:
                raise ValueError(f"Use native {size[0]}x{size[1]} footage")
            scanned += 1
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            found, corners = cv2.findChessboardCornersSB(
                gray, shape, cv2.CALIB_CB_NORMALIZE_IMAGE | cv2.CALIB_CB_ACCURACY
            )
            if not found:
                samples.append({"video_idx": index, "time_s": time_s, "status": "board_not_found"})
                continue
            # A plain checkerboard identifies its corners up to a 180-degree rotation.
            if previous_corners is not None:
                centered = corners - corners.mean(axis=0)
                if np.linalg.norm(centered[::-1] - previous_corners) < np.linalg.norm(centered - previous_corners):
                    corners = corners[::-1].copy()
            result = measure_pose(points, corners, matrix, distortion)
            sample = {"video_idx": index, "time_s": time_s, "status": "invalid_pose"}
            if result is not None:
                rms, camera_to_board = result
                sample["reprojection_rms_px"] = rms
                if rms <= max_rms:
                    if board_to_reference is None:
                        board_to_reference = np.linalg.inv(camera_to_board)
                    sample["status"] = "measured"
                    sample["reference_from_camera"] = (board_to_reference @ camera_to_board).tolist()
                    columns = shape[0]
                    sample["inner_quad_px"] = corners.reshape(-1, 2)[[0, columns - 1, -1, -columns]].tolist()
                    previous_corners = corners - corners.mean(axis=0)
                else:
                    sample["status"] = "reprojection_limit"
            samples.append(sample)
    finally:
        video.release()
    return {
        "video": str(path.resolve()),
        "units": "metres",
        "reference": "first accepted camera pose; the checkerboard must remain fixed throughout the recording",
        "inner_corners": list(shape),
        "square_size_mm": square_mm,
        "sample_interval_s": interval,
        "reprojection_limit_px": max_rms,
        "decoded_frames": decoded,
        "sampled_frames": scanned,
        "measured_frames": sum(sample["status"] == "measured" for sample in samples),
        "reference_from_board": board_to_reference.tolist() if board_to_reference is not None else None,
        "samples": samples,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("--calibration", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--interval", type=float, default=0.2, help="Sample interval in seconds")
    parser.add_argument("--max-rms", type=float, default=1.0, help="Maximum reprojection RMS in pixels")
    args = parser.parse_args()
    if not all(np.isfinite(value) and value > 0 for value in (args.interval, args.max_rms)):
        parser.error("--interval and --max-rms must be positive and finite")
    try:
        calibration = json.loads(args.calibration.read_text(encoding="utf-8"))
        result = measure_video(args.video, calibration, args.interval, args.max_rms)
        args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    except (ValueError, OSError, cv2.error) as error:
        parser.exit(1, f"Motion measurement failed: {error}\n")
    print(f"Measured {result['measured_frames']} of {result['sampled_frames']} sampled frames.")
    if result["measured_frames"] < 2:
        parser.exit(1, "At least two accepted checkerboard poses are needed to measure motion.\n")


if __name__ == "__main__":
    main()
