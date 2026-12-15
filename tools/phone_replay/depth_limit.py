"""Replay-only ablation of the v60 distance boost. No app or guidance hooks.

Inputs are co-registered at 448 x 336, in camera-Z metres, Mapillary IDs
and byte confidence. The pose must describe this exposure, in a Z-up
world. A camera height is required explicitly; it is not a device constant.
The output is only for comparing map projections in archived recordings.
"""
import numpy as np


def before_boost(depth):
    """Inverse of navoutdoor's PhoneDepthCalibration.kt for float32 metres."""
    return np.select(
        [depth <= 1.2, depth <= 1.8, depth <= 6.72],
        [depth, 1.2 + (depth - 1.2) / 1.5, 1.6 + (depth - 1.8) / 2.05],
        4 + (depth - 6.72) / 1.35,
    )


def limit_boost(depth, labels, confidence, frame, *, camera_height_m):
    """Return adjusted depths and the estimated ground height, or depth, None.

    Use no D455f values in this calculation. The floor candidates include
    road (13) for this experiment only. This does not change map weights.
    """
    if depth.shape != (336, 448) or depth.shape != labels.shape or depth.shape != confidence.shape:
        raise ValueError('Expected 448 x 336 co-registered rasters')
    if confidence.dtype != np.uint8 or depth.dtype != np.float32:
        raise ValueError('Expected byte confidence and float32 depth')
    if not np.isfinite(camera_height_m) or camera_height_m <= 0:
        raise ValueError('Specify a positive camera height in metres')
    if frame.get('pose') is None:
        return depth, None
    pose = np.asarray(frame['pose'], np.float32).reshape(4, 4)
    fx, fy, cx, cy = (frame[key] for key in ('fx', 'fy', 'cx', 'cy'))
    if (not np.isfinite([fx, fy, cx, cy]).all() or min(fx, fy) <= 0
            or not np.isfinite(pose).all()):
        return depth, None
    x = np.arange(448, dtype=np.float32)
    y = np.arange(336, dtype=np.float32)[:, None]
    down = -(pose[2, 0] * (x - cx) / fx + pose[2, 1] * (y - cy) / fy + pose[2, 2])
    valid = (np.isin(labels, [11, 15, 23, 13]) & (confidence >= 153)
             & (down > .22) & (depth >= .35) & (depth <= 5) & (y >= 144))
    if np.count_nonzero(valid) < 3500:
        return depth, None
    low, median, high = np.percentile(depth[valid] * down[valid], [20, 50, 80])
    if not .4 <= median <= 2 or high - low > .4 * median:
        return depth, None
    height = float(median)
    if height <= camera_height_m:
        return depth, height
    factor = np.float32(max(.7, camera_height_m / height))
    adjusted = np.maximum(before_boost(depth), depth * factor)
    return np.where(np.isfinite(depth) & (depth > 1.2), adjusted, depth), height
