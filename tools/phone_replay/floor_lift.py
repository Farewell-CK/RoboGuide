"""Offline replay of upward-only corrections to registered camera-Z estimates.

Never feeds guidance. Supply the capture-time camera pose in a Z-up world,
calibrated model intrinsics, and causal tracks as (id, u, v, z, height).
Do not use reference depth as an input. Reserve odd tracks for evaluation.
"""
import numpy as np


def interior(valid, radius=3):
    """All pixels of the square neighbourhood must be supported."""
    width = 2 * radius + 1
    sums = np.pad(valid, ((radius + 1, radius),) * 2).cumsum(0).cumsum(1)
    return (sums[width:, width:] + sums[:-width, :-width]
            - sums[width:, :-width] - sums[:-width, width:]) == width * width


def trials(z, labels, confidence, frame, tracks, *, height):
    if z.shape != (336, 448) or z.shape != labels.shape or z.shape != confidence.shape:
        raise ValueError('Expected registered 448x336 arrays')
    if not np.isfinite(height) or height <= 0 or confidence.dtype != np.uint8:
        raise ValueError('Positive height and byte confidence required')
    out = dict(base=z, floor=z, local=z, scale=z)
    if frame.get('pose') is None:
        return out
    pose = np.asarray(frame['pose'], np.float32).reshape(4, 4)
    fx, fy, cx, cy = (frame[k] for k in ('fx', 'fy', 'cx', 'cy'))
    if not np.isfinite(pose).all() or not np.isfinite([fx, fy, cx, cy]).all() or min(fx, fy) <= 0:
        return out
    v, u = np.ogrid[:336, :448]
    down = -(pose[2, 0] * (u - cx) / fx + pose[2, 1] * (v - cy) / fy + pose[2, 2])
    # Only interior pixels of the app's three walkable ground classes.
    foot = np.isin(labels, (11, 15, 23)) & (confidence >= 179)
    obs = foot & (v >= 144) & (down > .35) & (z >= .35) & (z <= 5)
    if obs.sum() < 3500:
        return out
    below = z * down
    lo, med, hi = np.percentile(below[obs], [20, 50, 80])
    if not .4 <= med < height or hi - lo > .4 * med:
        return out
    valid = (z > 1.2) & (z < 3.0)
    plane = height / np.maximum(.35, down)
    use = interior(obs & valid & (np.abs(below - med) <= .25 * med)) & (plane <= 3.5)
    ramp = np.clip((z - 1.2) / .60, 0, 1) * np.clip((3. - z) / .5, 0, 1)
    lift = np.clip((plane - z) * .5, 0, .30) * ramp
    out['floor'] = np.where(use, z + lift, z).astype(np.float32)
    support = np.zeros(z.shape, dtype=np.float32)
    ratios = []
    for i, x, y, distance, drop in tracks:
        if i % 2 or not (3 <= x < 445 and 3 <= y < 333 and .45 < distance < 4.5):
            continue
        sample = z[y, x]
        if not (.45 < sample < 4) or not np.ptp(z[y-2:y+3, x-2:x+3]) < .20:
            continue
        ratios.append(distance / sample)
        if (not foot[y, x] or abs(drop - height) > .20 or distance - sample < .12):
            continue
        # Require local support, taper with pixel distance and reject depth jumps.
        ys = slice(max(0, y-48), min(y+49, 336))
        xs = slice(max(0, x-48), min(x+49, 448))
        weight = np.maximum(0., 1. - ((u[:, xs] - x)**2 + (v[ys] - y)**2) / 48**2)
        amount = weight * min(.30, .5 * (distance - sample))
        candidate = np.where(abs(z[ys, xs] - sample) < .25, amount, 0)
        np.maximum(support[ys, xs], candidate, out=support[ys, xs])
    out['local'] = np.where(use, z + np.minimum(lift, support), z).astype(np.float32)
    if len(ratios) >= 5:
        low, ratio, high = np.percentile(ratios, [20, 50, 80])
        if high - low <= .4 * ratio and ratio > 1.05:
            # Comparison only. This wider correction includes vertical surfaces.
            factor = min(height / med, ratio, 1.2)
            extra = np.clip(z * (factor - 1), 0, .30) * ramp
            out['scale'] = np.where(interior(valid), z + extra, z).astype(np.float32)
    return out
