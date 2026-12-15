"""Offline experiments only. Never feeds modified costs back to a navigation session."""
import argparse
import csv
import json
import math
from collections import defaultdict, deque
from pathlib import Path

import numpy as np
from archive import events, indexed, pairs, read
from trace_grid import filtered, voxels, world_grid, associate, pack_key


def write_csv(path, rows):
    if not rows:
        raise ValueError(f"No records for {path}")
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def window(a, radius=1):
    return np.lib.stride_tricks.sliding_window_view(
        np.pad(a, radius, mode='reflect'), (radius * 2 + 1,) * 2)


def variants(h):
    # Test two-sided Sobel, filtering before Sobel, and restricting edges to
    # the elevated side. Do not conflate a missing height with free space.
    edge = filtered(np.zeros_like(h), h)[1]
    w = window(h)
    known = (w >= 0).all(axis=(2, 3))
    mid = np.median(w, axis=(2, 3)).astype(np.int16)
    smooth = np.where(known, mid, h)
    low = (known & (h <= 80) & (np.abs(h - mid) <= 2) &
           (w.max(axis=(2, 3)) - h >= 10) & (h - w.min(axis=(2, 3)) <= 2))
    # In the last ablation require that an existing high-side edge remains.
    supported = (window(edge) & (w >= h[..., None, None] + 10)).any(axis=(2, 3))
    # A fourth test only smooths variations of one voxel or less, away
    # from high surfaces and unknown cells. Never create new edges here.
    mild = np.where(known & (np.abs(mid - h) <= 5), mid, h)
    mild_edge = filtered(np.zeros_like(h), mild)[1]
    eligible = known & (w.max(axis=(2, 3)) <= 80)
    guarded = edge & (~eligible | mild_edge)
    return dict(original=edge, median=filtered(np.zeros_like(h), smooth)[1],
                guarded=guarded,
                low_side=edge & ~low, paired=edge & ~(low & supported))


def reachable(cost):
    # Axial reachability equals eight-connected reachability with no corner cuts.
    clear = (cost <= 90) | (cost >= 255)
    if not clear[40, 40]:
        return False
    todo = deque([(40, 40)])
    clear[40, 40] = False
    while todo:
        y, x = todo.popleft()
        if x in (0, 79) or y in (0, 79):
            return True
        for i, j in ((y+1, x), (y-1, x), (y, x+1), (y, x-1)):
            if clear[i, j]:
                clear[i, j] = False
                todo.append((i, j))
    return False


def inflate(base):
    peak = window(np.maximum(base, 0), 3).max(axis=(2, 3))
    return np.where(base < 0, 50, np.where((base == 0) & (peak > 0), 20, peak))


def projection(view):
    matrix = np.asarray(view['camera_to_world_row_major'], np.float32).reshape(4, 4)
    theta = float(np.float32(math.atan2(matrix[1, 0], matrix[0, 0])))
    c, s = math.cos(theta), math.sin(theta)
    if view['resolution_m'] != .2:
        raise ValueError('Expected a 20 cm phone grid')
    if view.get('origin_reference') == 'cell_center':
        index = 40
    elif view.get('origin_xy_m') == [-7.9, -7.9]:
        index = 39
    else:
        raise ValueError('Unrecognized grid origin')
    y, x = (np.indices((80, 80)) - index) * .2
    col = np.floor((c*x - s*y + 7.9)/.2).astype(int)
    row = np.floor((s*x + c*y + 7.9)/.2).astype(int)
    valid = (row >= 0) & (col >= 0) & (row < 80) & (col < 80)

    def rotate(grid, fallback):
        result = np.full((80, 80), fallback)
        result[valid] = grid[row[valid], col[valid]]
        return result
    return matrix[:3, 3].astype(float), rotate


def center_gradient(h):
    """The same uint8 Sobel as filtered(), at world cell (39,39)."""
    w = h[38:41,38:41].astype(int) & 255
    return max(abs(int((w[:,2] - w[:,0]) @ [1,2,1])),
               abs(int((w[2] - w[0]) @ [1,2,1])))


def audit_phone(root, config, out):
    rows = events(root)
    inputs = indexed(rows)
    palette = {tuple(a['color']): (i, float(np.float32(a['degree'])))
               for i, a in enumerate(json.loads(config.read_text())['labels'])}
    views, display, plans = defaultdict(list), {}, {}
    for _, a in pairs(rows, 'artifact'):
        m = a['metadata']
        if m.get('camera_source') != 'phone':
            continue
        if a['artifact_type'] == 'local_cost_grid':
            views[m['inference_id']].append(a)
        if a['artifact_type'] == 'display_cost_grid':
            display[m['inference_id'], m['projection']['capture_elapsed_ms']] = a
    for _, a in pairs(rows, 'local_plan'):
        if a.get('camera_source') == 'phone' and a.get('projection') and a.get('planned'):
            plans[a['evidence']['inference_id'], a['projection']['capture_elapsed_ms']] = int(a['success'])
    measurements, origins = [], []
    last, history = {}, {}
    previous_leaves = None
    last_id = None
    for m, leaves in voxels(root, rows):
        obs = m['inference_id']
        frame = m['camera_frame_number']
        if m['sequence'] == 1:
            last, history = {}, {}
            last_id = None
            previous_leaves = None
        associate(root, inputs[obs], history)
        capture = np.asarray(m['capture_pose']['camera_to_world_row_major']).reshape(4,4)
        capture_gradient = center_gradient(world_grid(leaves, capture[:3,3], palette)[1])
        # Same voxel and class is only a candidate match, not unique attribution.
        for a in views[obs]:
            v = a['metadata']
            ts = v['projection']['capture_elapsed_ms']
            if v.get('origin_reference') != 'cell_center':
                raise ValueError('Height experiment requires the current phone grid')
            loc, rotate = projection(v)
            raw, h, cells = world_grid(leaves, loc, palette)
            med, edge, base, original = filtered(raw, h)
            record = np.frombuffer(read(root, a), '<i4').reshape(80, 80)
            seen = np.frombuffer(read(root, display[obs, ts]), '<i4').reshape(80, 80)
            if not np.array_equal(record, rotate(original, 50)):
                raise ValueError(f'Planner grid mismatch {ts}')
            if not np.array_equal(seen, rotate(np.where(base < 0, raw, base), -1)):
                raise ValueError(f'Display grid mismatch {ts}')
            prior = '' if previous_leaves is None else center_gradient(
                world_grid(previous_leaves, loc, palette)[1])
            common = dict(frame=frame, projection_ms=ts, same_cloud=int(last_id == obs),
                          result=plans.get((obs, ts), ''), camera_x=loc[0], camera_y=loc[1],
                          gradient=center_gradient(h), previous_cloud_gradient=prior,
                          capture_gradient=capture_gradient)
            if edge[39, 39] or (last_id == obs and last.get('center', False)):
                for y in range(38, 41):
                    for x in range(38, 41):
                        if not cells[y, x]:
                            continue
                        _, label, xyz = max(cells[y, x], key=lambda item: item[2][2])
                        hit = history.get(int(pack_key(np.asarray(xyz))) * 128 + label, ['']*6)
                        origins.append(dict(**common, dr=y-39, dc=x-39, code=int(h[y,x]),
                            world_x=xyz[0], world_y=xyz[1], world_z=xyz[2], label=label,
                            matched_frame=hit[0], u=hit[1], v=hit[2], depth_m=hit[3], votes=hit[4]))
            for name, mask in variants(h).items():
                candidate = np.where(mask, 100, med)
                grid = rotate(inflate(candidate), 50)
                image = rotate(np.where(candidate < 0, raw, candidate), -1)
                if name == 'original' and not np.array_equal(grid, record):
                    raise ValueError('Inflation mismatch')
                front = image[41:56, 38:43] > 90
                previous = last.get(name, front)
                measurements.append(dict(**common, rule=name, center=int(image[40,40]),
                    start=int(grid[40,40]), front_red=int(front.sum()),
                    new_red=int((front & ~previous).sum()), reachable=int(reachable(grid)),
                    cleared_blocked=int(((record[40:56, 36:45]>90) &
                                         (grid[40:56, 36:45]<=90)).sum())))
                last[name] = front
            last['center'] = edge[39,39]
            last_id = obs
        previous_leaves = leaves
    write_csv(out/'views.csv', measurements)
    if origins:
        write_csv(out/'sources.csv', origins)
    for name in dict.fromkeys(r['rule'] for r in measurements):
        group = [r for r in measurements if r['rule'] == name]
        print(root.name[:17], name, len(group), 'red, new, center, opened, lost, cleared',
              sum(r['front_red'] for r in group), sum(r['new_red'] for r in group),
              sum(r['center']>90 for r in group),
              sum(r['result']==0 and r['reachable']==1 for r in group),
              sum(r['result']==1 and r['reachable']==0 for r in group),
              sum(r['cleared_blocked'] for r in group))


def depth_grid(z, rays, pose, valid):
    # Paired one-view geometry test. Same rays, reference validity and pose.
    # Snap XYZ to the 20 cm native voxel centers before sampling the local map.
    xyz = (rays[valid] * z[valid, None]) @ pose[:3,:3].T + pose[:3,3]
    xyz = ((np.floor(xyz / .2) + .5) * .2).astype('f').astype(float)
    x, y, dz = (xyz - pose[:3,3]).T
    in_map = (abs(x)<=7.5) & (abs(y)<=7.5) & (dz>=-2.5) & (dz<=0)
    row = ((y[in_map]+7.9)/.2).astype(int)
    col = ((x[in_map]+7.9)/.2).astype(int)
    surface = np.full((80,80), -4.04)
    np.maximum.at(surface, (row,col), dz[in_map])
    return ((surface+4.04)*101/4.04-1).astype(np.int16)


def audit_pairs(clips, dataset, out):
    from PIL import Image
    from archive import check_pair
    import gzip
    import io
    table = {}
    reports = []
    pixels = []
    y, x = np.indices((270,360))
    for item in json.loads((dataset/'index.json').read_text()):
        session = item['session']
        root = clips/session
        if session not in table:
            table[session] = indexed(events(root))
        row = table[session][item['inference_id']]
        name = item['frame']
        check_pair(row, ('inference_aligned_depth', 'inference_rgb'))
        with Image.open(io.BytesIO(read(root, row['inference_rgb']))) as rgb:
            crop = rgb.convert('RGB').crop((140,150,500,420)).resize(
                (448,336), Image.Resampling.NEAREST)
        with Image.open(dataset/(name+'.png')) as actual:
            if not np.array_equal(np.asarray(crop), np.asarray(actual)):
                raise ValueError(f'RGB input mismatch {name}')
        sample = row['inference_aligned_depth']
        md = sample['metadata']
        camera = md['capture']['color_intrinsic']
        if abs(camera['fx'] * 448 / 360 - item['fx']) > 1e-4:
            raise ValueError('Input focal length mismatch')
        z = np.fromfile(dataset/(name+'.ref'),'<f4').reshape(270,360)
        source = np.frombuffer(gzip.decompress(read(root,sample)), '<u2').reshape(
            480, md['stride_bytes']//2)[150:420,140:500].astype('f') * md['depth_unit_m']
        if not np.array_equal(source,z) or abs(md['camera_seconds']-item['camera_seconds']) > 1e-6:
            raise ValueError(f'Unmatched RGB-D pair {name}')
        prediction = np.fromfile(dataset/(name+'.pred'),'<f4').reshape(336,448)
        pred = np.asarray(Image.fromarray(prediction).resize((360,270),Image.Resampling.BILINEAR))
        valid = (z>=.25)&(z<=10)&(pred>=.25)&(pred<=10)&np.isfinite(pred)
        near = (z>=.25)&(z<3)&(pred>0)&np.isfinite(pred)
        pixels.append(dict(frame=name, session=session, near=int(near.sum()),
                           abs_sum_m=float(abs(pred[near]-z[near]).sum(dtype=float)),
                           error_sum_m=float((pred[near]-z[near]).sum(dtype=float))))
        if 'octomap_local_delta' not in row:
            continue
        captured = row['octomap_local_delta']['metadata']['capture_pose']
        if abs(captured['timestamp_seconds'] - md['camera_seconds']) > .001:
            raise ValueError('Capture-time pose unavailable')
        pose = np.asarray(captured['camera_to_world_row_major'], 'f').reshape(4,4)
        rays = np.stack([(x+140-camera['ppx'])/camera['fx'],
                         (y+150-camera['ppy'])/camera['fy'],np.ones_like(x)],axis=-1)
        a,b = [depth_grid(field,rays,pose,valid) for field in (z,pred)]
        gy,gx = (np.indices((80,80))-39)*.2
        yaw = math.atan2(pose[1,0],pose[0,0])
        region = (np.hypot(gy,gx)<=3.00001) & (gy*math.cos(yaw)-gx*math.sin(yaw)>0)
        shared = region & (a>=0) & (b>=0)
        known = region & window((a>=0)&(b>=0)).all(axis=(2,3))
        ref_edge = filtered(np.zeros_like(a),a)[1]
        masks = variants(b)
        for rule, trial in masks.items():
            removed = masks['original'] & ~trial
            reports.append(dict(frame=name, session=session, rule=rule, shared=int(shared.sum()),
                known=int(known.sum()), ref=int((ref_edge & known).sum()),
                hit=int((trial & ref_edge & known).sum()), extra=int((trial & ~ref_edge & known).sum()),
                lost=int((removed & ref_edge & known).sum()),
                removed_near_ref=int((removed & known & window(ref_edge).any(axis=(2,3))).sum()),
                removed_unknown=int((removed & region & ~known).sum()),
                removed_ref_surface=int((removed & shared & (a>=80)).sum())))
    write_csv(out/'pairs.csv', reports)
    write_csv(out/'depth.csv', pixels)
    n=sum(r['near'] for r in pixels)
    print(len(pixels), 'depth frames / valid pixels / MAE / bias',n,
          sum(r['abs_sum_m'] for r in pixels)/n,sum(r['error_sum_m'] for r in pixels)/n)
    for rule in dict.fromkeys(r['rule'] for r in reports):
        group=[r for r in reports if r['rule']==rule]
        print(rule,len(group),{k:sum(r[k] for r in group) for k in list(group[0])[3:]})


if __name__=='__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('out',type=Path)
    mode=cli.add_mutually_exclusive_group(required=True)
    mode.add_argument('--phone',type=Path)
    mode.add_argument('--d455',type=Path,nargs=2,metavar=('ARCHIVES','PAIRS'))
    args=cli.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    if args.phone:
        cfg=Path(__file__).resolve().parents[2]/'navoutdoor/src/main/assets/source_port/planning/dataconfig_mapillary_extend.json'
        audit_phone(args.phone, cfg, args.out)
    else:
        audit_pairs(*args.d455, args.out)
