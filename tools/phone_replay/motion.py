"""Offline motion, feature-track retention and video diagnostics for phone archives."""
import math
import struct
import statistics
from collections import defaultdict

import numpy as np

from archive import pairs, read


def median(values):
    return statistics.median(values) if values else None


def feature_sets(root, artifact):
    blob = read(root, artifact)
    off = 0
    for _ in range(artifact['metadata']['frame_count']):
        stamp, generation, count = struct.unpack_from('<dqi', blob, off)
        off += 20
        if count < 0 or off + 64 * count > len(blob):
            raise ValueError('Bad VINS feature count')
        features = np.frombuffer(blob, '<f8', 8 * count, off).reshape(count, 8)
        off += 64 * count
        yield (generation, round(stamp * 1000)), set(features[:, 0].tolist())
    if off != len(blob):
        raise ValueError('Unexpected VINS feature bytes')


def diagnostics(root, rows):
    tracks = {}
    videos = defaultdict(list)
    for _, artifact in pairs(rows, 'artifact'):
        meta = artifact['metadata']
        if meta.get('camera_source') != 'phone':
            continue
        segment = meta.get('camera_segment')
        if artifact['artifact_type'] == 'vins_features':
            for key, ids in feature_sets(root, artifact):
                tracks[(segment, *key)] = ids
        if artifact['artifact_type'] == 'navigation_video':
            frames = meta.get('frames', [])
            if len(frames) != meta['frame_count']:
                raise ValueError('Video index incomplete')
            videos[segment, meta['target_fps']].extend(f['capture_elapsed_ns'] for f in frames)
    video = []
    for (segment, target), stamps in videos.items():
        if len(stamps) < 2 or target <= 0:
            continue
        gaps = np.diff(stamps) / 1e9
        if np.min(gaps) <= 0:
            raise ValueError('Non-monotonic video index')
        video.append(dict(segment=segment, frames=len(stamps), target_fps=target,
                          measured_fps=float(1 / gaps.mean()), max_gap_ms=float(gaps.max() * 1000),
                          gaps_over_1_5_periods=int((gaps > 1.5 / target).sum())))
    buckets = {'below_30': [], '30_to_60': [], 'at_least_60': []}
    previous = None
    td = []
    for _, pose in pairs(rows, 'vins_pose'):
        if pose.get('camera_source') != 'phone' or not pose['accepted']:
            previous = None
            continue
        key = pose.get('camera_segment'), pose['generation']
        stamp = pose['capture_elapsed_ms']
        ids = tracks.get((*key, stamp))
        if pose.get('time_offset_seconds') is not None:
            td.append(pose['time_offset_seconds'] * 1000)
        rotation = np.array(pose['pose']['camera_to_world_row_major']).reshape(4, 4)[:3,:3]
        if previous is not None:
            group, t, prev_ids, old_rotation = previous
            if group == key and 0 < stamp-t <= 200 and prev_ids and ids is not None:
                cos_angle = (np.trace(old_rotation.T @ rotation) - 1) / 2
                rate = math.degrees(math.acos(max(-1., min(1., cos_angle)))) * 1000 / (stamp-t)
                name = 'below_30' if rate < 30 else '30_to_60' if rate < 60 else 'at_least_60'
                buckets[name].append(len(ids & prev_ids) / len(prev_ids))
        previous = key, stamp, ids, rotation
    return dict(video=video, time_offset_ms_median=median(td),
                feature_id_retention_by_deg_per_s={k:dict(n=len(v), median=median(v)) for k,v in buckets.items()})
