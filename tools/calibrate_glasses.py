#!/usr/bin/env python3
"""Fit pinhole intrinsics from native G11M Pro video or stills of a 9x6 checkerboard."""

import argparse
import json
from pathlib import Path

import cv2
import numpy as np

FRAME_SIZE = (1632, 1224)
BOARD = (9, 6)
MIN_VIEWS = 10
VIDEO_EXTENSIONS = {".mp4", ".mkv", ".avi", ".mov", ".ts", ".m4v", ".mpg", ".webm"}


def frames(paths, interval):
    for path in paths:
        if path.suffix.lower() not in VIDEO_EXTENSIONS:
            image = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
            if image is None:
                raise ValueError(f"Cannot read {path}")
            yield path.name, image
            continue

        video = cv2.VideoCapture(str(path))
        try:
            fps = video.get(cv2.CAP_PROP_FPS)
            if not video.isOpened() or not np.isfinite(fps) or fps <= 0:
                raise ValueError(f"Cannot read video frame rate for {path}")
            step = max(1, round(interval * fps))
            index = 0
            while video.grab():
                if index % step == 0:
                    ok, frame = video.retrieve()
                    if ok:
                        yield f"{path.name}@{index / fps:.2f}s", cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                index += 1
        finally:
            video.release()


def collect_views(paths, interval):
    labels, corners, poses = [], [], []
    scanned = detected = 0
    for label, gray in frames(paths, interval):
        scanned += 1
        if gray.shape[::-1] != FRAME_SIZE:
            raise ValueError(f"{label} is {gray.shape[1]}x{gray.shape[0]}. Use native {FRAME_SIZE[0]}x{FRAME_SIZE[1]} frames.")
        found, points = cv2.findChessboardCornersSB(
            gray, BOARD, cv2.CALIB_CB_NORMALIZE_IMAGE | cv2.CALIB_CB_ACCURACY
        )
        if not found:
            continue
        detected += 1
        # Opposite board orientations can describe the same pose. Ignore repeated views.
        quad = points.reshape(-1, 2)[[0, BOARD[0] - 1, -BOARD[0], -1]] / FRAME_SIZE
        if any(min(np.linalg.norm(quad - prior), np.linalg.norm(quad[::-1] - prior)) < 0.045
               for prior in poses):
            continue
        labels.append(label)
        corners.append(points)
        poses.append(quad)
    print(f"Scanned {scanned} frames, detected {detected} boards, retained {len(corners)} different views.")
    if len(corners) < MIN_VIEWS:
        raise ValueError(f"Need at least {MIN_VIEWS} distinct clear views. Move and tilt the board across the image.")
    return labels, corners


def calibrate(labels, corners, square_mm):
    target = np.zeros((BOARD[0] * BOARD[1], 3), np.float32)
    target[:, :2] = np.mgrid[:BOARD[0], :BOARD[1]].T.reshape(-1, 2) * square_mm
    rms, matrix, distortion, _, _, _, _, view_errors = cv2.calibrateCameraExtended(
        [target] * len(corners), corners, FRAME_SIZE, None, None
    )
    if not (np.isfinite(rms) and np.isfinite(matrix).all() and np.isfinite(distortion).all()):
        raise ValueError("Calibration produced non-finite parameters.")
    points = np.vstack(corners).reshape(-1, 2) / FRAME_SIZE
    coverage_min = points.min(axis=0)
    coverage_max = points.max(axis=0)
    notes = []
    if np.any(coverage_min > 0.15) or np.any(coverage_max < 0.85):
        notes.append("Some image edges have little corner coverage. Add views near the corners of the frame.")
    return {
        "image_width": FRAME_SIZE[0],
        "image_height": FRAME_SIZE[1],
        "inner_corners": list(BOARD),
        "square_size_mm": square_mm,
        "distortion_model": "opencv_pinhole_k1_k2_p1_p2_k3",
        "camera_matrix": matrix.tolist(),
        "fx_px": float(matrix[0, 0]),
        "fy_px": float(matrix[1, 1]),
        "cx_px": float(matrix[0, 2]),
        "cy_px": float(matrix[1, 2]),
        "distortion_coefficients": distortion.ravel().tolist(),
        "reprojection_rms_px": float(rms),
        "views": [{"frame": label, "reprojection_rms_px": float(error)}
                  for label, error in zip(labels, view_errors.ravel())],
        "notes": notes,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", nargs="+", type=Path, help="Original eye-glasses video or 1632x1224 stills")
    parser.add_argument("--square-mm", required=True, type=float, help="Measured width of one square on the printed board")
    parser.add_argument("--interval", type=float, default=0.8, help="Video sampling interval in seconds")
    parser.add_argument("--output", required=True, type=Path, help="Output calibration JSON")
    args = parser.parse_args()
    if not all(np.isfinite(value) and value > 0 for value in (args.square_mm, args.interval)):
        parser.error("--square-mm and --interval must be positive and finite")
    try:
        labels, corners = collect_views(args.input, args.interval)
        result = calibrate(labels, corners, args.square_mm)
        args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    except (ValueError, OSError, cv2.error) as error:
        parser.exit(1, f"Calibration failed: {error}\n")
    print(f"fx={result['fx_px']:.2f} px  fy={result['fy_px']:.2f} px  RMS={result['reprojection_rms_px']:.3f} px")
    for note in result["notes"]:
        print(note)


if __name__ == "__main__":
    main()
