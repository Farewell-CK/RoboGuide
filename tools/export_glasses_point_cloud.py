#!/usr/bin/env python3
"""Project one archived RoboGuide glasses RGB/depth pair to a camera-frame PLY."""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
from zipfile import ZipFile

import cv2
import numpy as np


@dataclass
class Frame:
    metadata: dict
    depth: np.ndarray
    image: np.ndarray
    matrix: np.ndarray
    distortion: np.ndarray

    def deproject(self, pixels, depths):
        rays = cv2.undistortPoints(pixels.reshape(-1, 1, 2), self.matrix, self.distortion).reshape(-1, 2)
        return np.column_stack((rays * depths[:, None], depths))

    def cloud(self, step):
        height, width = self.depth.shape
        rows, columns = np.mgrid[:height:step, :width:step]
        values = self.depth[rows, columns]
        valid = np.isfinite(values) & (values > 0)
        if not valid.any():
            raise ValueError("Frame has no valid depth samples.")
        rows, columns, z = rows[valid], columns[valid], values[valid]
        pixels = np.column_stack((columns, rows)).astype(np.float64)
        return self.deproject(pixels, z), self.image[rows, columns, ::-1]


def read_frame(frame_zip, calibration):
    with ZipFile(frame_zip) as archive:
        metadata = json.loads(archive.read("metadata.json"))
        width, height = metadata["width"], metadata["height"]
        depth = np.frombuffer(archive.read("depth.f32"), dtype="<f4").reshape(height, width)
        image = cv2.imdecode(np.frombuffer(archive.read("rgb.jpg"), dtype=np.uint8), cv2.IMREAD_COLOR)

    source_width, source_height = metadata["source_width"], metadata["source_height"]
    if (source_width, source_height) != (calibration["image_width"], calibration["image_height"]):
        raise ValueError("Calibration and video resolutions differ.")
    if metadata["depth_format"] != "little_endian_float32_m_z":
        raise ValueError("Unsupported depth format.")
    if calibration["distortion_model"] != "opencv_pinhole_k1_k2_p1_p2_k3":
        raise ValueError("Unsupported distortion model.")
    if image is None or image.shape[:2] != depth.shape:
        raise ValueError("Archived RGB and depth dimensions differ.")
    matrix = np.asarray(calibration["camera_matrix"], dtype=np.float64)
    distortion = np.asarray(calibration["distortion_coefficients"], dtype=np.float64)
    if not np.isclose(matrix[0, 0] * width / source_width, metadata["input_fx_px"], atol=1e-3, rtol=0):
        raise ValueError("Archived depth used a different fx. Use the matching camera calibration.")

    # Resize the calibrated intrinsics with a pixel-center transform.
    scale_x, scale_y = width / source_width, height / source_height
    resize = np.array([[scale_x, 0, (scale_x - 1) / 2], [0, scale_y, (scale_y - 1) / 2], [0, 0, 1]])
    return Frame(metadata, depth, image, resize @ matrix, distortion)


def write_ply(output, xyz, colors):
    with output.open("w", encoding="ascii", newline="\n") as handle:
        handle.write(
            "ply\nformat ascii 1.0\ncomment axes in the first camera frame, meters: x right, y down, z forward\n"
            f"element vertex {len(xyz)}\nproperty float x\nproperty float y\nproperty float z\n"
            "property uchar red\nproperty uchar green\nproperty uchar blue\nend_header\n"
        )
        np.savetxt(handle, np.column_stack((xyz, colors)), fmt="%.6f %.6f %.6f %d %d %d")
    return len(xyz)


def export_cloud(frame_zip, calibration_json, output, step):
    calibration = json.loads(calibration_json.read_text(encoding="utf-8"))
    xyz, colors = read_frame(frame_zip, calibration).cloud(step)
    return write_ply(output, xyz, colors)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("frame_zip", type=Path, help="One glasses_rgb_depth artifact from the navigation archive")
    parser.add_argument("calibration_json", type=Path, help="Native video calibration for these glasses")
    parser.add_argument("output", type=Path, help="Output PLY path")
    parser.add_argument("--step", type=int, default=4, help="Sample every Nth pixel in both dimensions")
    args = parser.parse_args()
    if args.step < 1:
        parser.error("--step must be at least 1")
    count = export_cloud(args.frame_zip, args.calibration_json, args.output, args.step)
    print(f"Wrote {count} camera-frame points to {args.output}")


if __name__ == "__main__":
    main()
