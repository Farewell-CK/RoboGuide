"""Offline, causal counterfactuals for old height samples. No navigation outputs."""
import argparse
import csv
import itertools
import json
from collections import defaultdict
from pathlib import Path

import numpy as np

from archive import events, indexed, pairs, phone_input, read
from height_audit import center_gradient, projection, reachable, write_csv
from trace_grid import filtered, pack_key, voxels, world_grid

CORNERS = np.array(list(itertools.product((-.10, .10), repeat=3)))
RULES = ('base', 'center1', 'center2', 'box1', 'box2', 'box3', 'moving2')
CONFIG = (Path(__file__).resolve().parents[2] /
          'navoutdoor/src/main/assets/source_port/planning/dataconfig_mapillary_extend.json')


def backproject(depth, pose, k):
    """All measured pixels, including thin foreground that would be lost to sampling."""
    fx, fy, cx, cy = k
    v, u = np.nonzero((depth >= .25) & (depth <= 10))
    z = depth[v, u]
    xyz = np.stack(((u-cx)*z/fx, (v-cy)*z/fy, z), axis=1)
    return pack_key(xyz @ pose[:3,:3].T + pose[:3,3])


def evidence(xyz, pose, k, depth, margin=.20):
    """Never infer free space from occlusion, holes, or a partially visible cube."""
    fx, fy, cx, cy = k
    h, w = depth.shape
    camera = (xyz - pose[:3,3]) @ pose[:3,:3]
    center = np.zeros(len(xyz), bool)
    full = center.copy()
    valid = (depth >= .25) & (depth <= 10)
    zmap = np.where(valid, depth, 0.)
    idx = np.where((camera[:,2] > .25) & (camera[:,2] <= 3.))[0]
    points = camera[idx]
    u = np.rint(points[:,0]*fx/points[:,2]+cx).astype(int)
    v = np.rint(points[:,1]*fy/points[:,2]+cy).astype(int)
    usable = (u>=1)&(v>=1)&(u<w-1)&(v<h-1)
    p = points[:,None,:] + CORNERS @ pose[:3,:3]
    px = p[:,:,0]*fx/p[:,:,2]+cx
    py = p[:,:,1]*fy/p[:,:,2]+cy
    left = np.floor(px.min(axis=1)).astype(int)-1
    right = np.ceil(px.max(axis=1)).astype(int)+1
    top = np.floor(py.min(axis=1)).astype(int)-1
    bottom = np.ceil(py.max(axis=1)).astype(int)+1
    contained = (left>=0)&(top>=0)&(right<w)&(bottom<h)
    zmax = p[:,:,2].max(axis=1)
    for j in np.flatnonzero(usable):
        i = idx[j]
        if zmap[v[j]-1:v[j]+2, u[j]-1:u[j]+2].min() <= points[j,2]+margin:
            continue
        center[i] = True
        if contained[j]:
            roi = zmap[top[j]:bottom[j]+1,left[j]:right[j]+1]
            full[i] = roi.min() > zmax[j]+margin
    return center, full


class History:
    def __init__(self):
        self.prev = {}
        self.at = None
        self.origin = None

    def update(self, leaves, depth, pose, k, at, generation):
        if not np.isfinite(pose).all() or not np.allclose(pose[:3,:3].T @ pose[:3,:3],
                                                         np.eye(3), atol=1e-4):
            raise ValueError('Invalid pose')
        if self.origin != generation or (self.at is not None and at-self.at > 6):
            self.prev.clear()
        elif self.at is not None and at <= self.at:
            raise ValueError('Repeated or unordered capture')
        self.origin, self.at = generation, at
        keys = pack_key(leaves[:,:3])
        if len(set(keys)) != len(keys):
            raise ValueError('Duplicate voxel key')
        hit = np.isin(keys, backproject(depth, pose, k))
        center, box = evidence(leaves[:,:3], pose, k, depth)
        state = {}
        origin = pose[:3,3].copy()
        flags = np.zeros((len(keys),len(RULES)),bool)
        for j, key in enumerate(keys):
            old = self.prev.get(key)
            single = whole = 0
            start = origin
            if old is not None and not hit[j] and leaves[j,3] <= old[0] + 1e-6:
                if center[j]:
                    single = old[1]+1
                if box[j]:
                    whole = old[2]+1
                    if old[2]:
                        start = old[3]
            state[key] = (leaves[j,3], single, whole, start)
            flags[j,1:] = (single>=1, single>=2, whole>=1, whole>=2, whole>=3,
                           whole>=2 and np.linalg.norm(start-pose[:3,3]) >= .1)
        self.prev = state
        if flags[hit].any():
            raise AssertionError('A current depth hit was excluded')
        return flags, hit


def grid_hash(grid):
    # Java Arrays.hashCode(int[]).
    value = 1
    for x in grid.ravel():
        value = (value*31 + int(x)) & 0xffffffff
    return value - (1<<32) if value >= (1<<31) else value


def palette():
    return {tuple(a['color']):(i,float(np.float32(a['degree'])))
            for i,a in enumerate(json.loads(CONFIG.read_text())['labels'])}


def score(leaves, flags, view, expected, colors, recorded=None):
    loc, rotate = projection(view)
    raw, h, _ = world_grid(leaves, loc, colors)
    old_display = old_plan = None
    results = []
    cache = {}
    for i, rule in enumerate(RULES):
        # Only exclude a sample from height estimation if a lower surface
        # exists. Preserve the entire semantic layer and the native tree.
        hidden = flags[:,i]
        key = hidden.tobytes()
        if key not in cache:
            new = h
            if hidden.any():
                _, other, _ = world_grid(leaves[~hidden], loc, colors)
                new = np.where(other<0, h, other)
            _, _, base, plan = filtered(raw, new)
            display = rotate(np.where(base<0,raw,base),-1)
            grid = rotate(plan,50)
            if i == 0:
                old_display, old_plan = display, grid
                if recorded is not None and (not np.array_equal(display, recorded[0]) or
                                             not np.array_equal(grid, recorded[1])):
                    raise ValueError('Recorded phone grid mismatch')
                if expected is not None and grid_hash(grid) != expected:
                    raise ValueError('Native grid mismatch')
            front = np.s_[41:56,38:43]
            region = np.s_[40:56,36:45]
            cache[key] = dict(candidates=int(hidden.sum()), changed_heights=int((new!=h).sum()),
                gradient=center_gradient(new), center=int(display[40,40]), start=int(grid[40,40]),
                red=int((display[front]>90).sum()), reachable=int(reachable(grid)),
                lost_red=int(((old_display[front]>90)&(display[front]<=90)).sum()),
                new_red=int(((old_display[front]<=90)&(display[front]>90)).sum()),
                cleared=int(((old_plan[region]>90)&(grid[region]<=90)).sum()),
                added=int(((old_plan[region]<=90)&(grid[region]>90)).sum()))
        results.append(dict(rule=rule, **cache[key]))
    return results


def run_phone(root):
    rows = events(root)
    inputs = indexed(rows)
    views = defaultdict(list)
    display, plans = {}, {}
    for _, item in pairs(rows, 'artifact'):
        m = item['metadata']
        if m.get('camera_source') != 'phone':
            continue
        if item['artifact_type']=='local_cost_grid':
            views[m['inference_id']].append(item)
        if item['artifact_type']=='display_cost_grid':
            display[m['inference_id'],m['projection']['capture_elapsed_ms']] = item
    for _, p in pairs(rows,'local_plan'):
        if p.get('projection') and p.get('planned') and p.get('camera_source')=='phone':
            plans[p['evidence']['inference_id'],p['projection']['capture_elapsed_ms']] = int(p['success'])
    colors = palette()
    temporal = History()
    for md, leaves in voxels(root,rows):
        uid = md['inference_id']
        frame = md['camera_frame_number']
        z, _, _, cam, p = phone_input(root,inputs[uid])
        pose = np.asarray(p['camera_to_world_row_major']).reshape(4,4)
        k = [cam[tag] for tag in ('fx_px','fy_px','cx_px','cy_px')]
        if md['sequence'] == 1:
            temporal = History()
        gen = (p.get('generation'),md.get('camera_segment'),md.get('generation'))
        flags,hit = temporal.update(leaves,z,pose,k,p['timestamp_seconds'],gen)
        for idx, item in enumerate(views[uid]):
            view = item['metadata']
            ts = view['projection']['capture_elapsed_ms']
            def load(artifact):
                return np.frombuffer(read(root,artifact),'<i4').reshape(80,80)
            grids = load(display[uid,ts]),load(item)
            for r in score(leaves,flags,view,None,colors,grids):
                yield dict(frame=frame, at=ts, first=int(idx==0), hits=int(hit.sum()),
                           plan=plans.get((uid,ts),''), **r)


def run_device(folder, pairs_dir, log, conflicts):
    frames=json.loads((folder/'frames.json').read_text())
    with log.open() as f:
        table=list(csv.DictReader(f))
    if [r['frame'] for r in table]!=[e['frame'] for e in frames]:
        raise ValueError('Not every input was processed in order')
    colors = palette()
    temporal = History()
    for row,info in zip(table,frames):
        name=row['frame']
        if info['reset'] or not int(row['leaf_count']):
            temporal=History()
        if not int(row['leaf_count']):
            print('No valid points, skipping',name)
            continue
        clip = info['session']
        pose=np.asarray(info['pose']).reshape(4,4)
        leaves=np.fromfile(folder/(name+'.leaves'),'<f4').reshape(-1,8)
        if len(leaves)!=int(row['leaf_count']):
            raise ValueError('Truncated device snapshot')
        k = [info[tag] for tag in ('fx_px','fy_px','cx_px','cy_px')]
        z = np.fromfile(folder/(name+'.depth'),'<f4').reshape(336,448)
        flags,hit = temporal.update(leaves,z,pose,k,info['camera_seconds'],clip)
        ref = np.fromfile(pairs_dir/(name+'.ref'),'<f4').reshape(270,360)
        kr = [v*360/448 for v in k[:2]] + [(v+.5)*360/448-.5 for v in k[2:]]
        ref_keys = backproject(ref,pose,kr)
        keys, counts = np.unique(ref_keys,return_counts=True)
        codes = pack_key(leaves[:,:3])
        for j in np.flatnonzero(flags[:,RULES.index('box1')] & np.isin(codes,keys)):
            x,y,d = (leaves[j,:3]-pose[:3,3]) @ pose[:3,:3]
            u,v = (x*k[0]/d+k[2],y*k[1]/d+k[3])
            raw_u,raw_v = round((u+.5)*360/448-.5),round((v+.5)*360/448-.5)
            conflicts.append(dict(frame=name,session=clip,x=leaves[j,0],y=leaves[j,1],z=leaves[j,2],
                                  hits=counts[np.searchsorted(keys,codes[j])],
                                  u=round(u),v=round(v),center_z=d,
                                  prediction=z[round(v),round(u)],reference=ref[raw_v,raw_u]))
        supported=np.isin(codes,keys)
        strong=np.isin(codes,keys[counts>=10])
        _, clear=evidence(leaves[:,:3],pose,kr,ref)
        view=dict(camera_to_world_row_major=info['pose'],resolution_m=.2,origin_reference='cell_center')
        for i,r in enumerate(score(leaves,flags,view,int(row['gridHash']),colors)):
            removed=flags[:,i]
            yield dict(frame=name, session=clip, at=info['camera_seconds'], first=1, hits=int(hit.sum()),
                       ref_hits=int((removed&supported).sum()), ref_10=int((removed&strong).sum()),
                       ref_clear=int((removed&clear).sum()), **r)


def summarize(rows):
    for rule in RULES:
        g=[r for r in rows if r['rule']==rule]
        first=[r for r in g if r['first']]
        summary={k:sum(r[k] for r in first) for k in ('candidates','ref_hits','ref_10','ref_clear') if k in first[0]}
        summary.update({k:sum(r[k] for r in g) for k in ('red','lost_red','new_red','cleared','added')})
        summary.update(views=len(g), observations=len(first), center=sum(r['center']>90 for r in g),
                       hard=sum(r['start']>90 for r in g), reachable=sum(r['reachable'] for r in g),
                       opened=sum(r.get('plan')==0 and r['reachable']==1 for r in g),
                       closed=sum(r.get('plan')==1 and r['reachable']==0 for r in g))
        yield dict(rule=rule, **summary)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out',type=Path)
    source=parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--phone',type=Path)
    source.add_argument('--device',type=Path,nargs=3,metavar=('FRAMES','PAIRS','DEVICE_CSV'))
    args=parser.parse_args()
    args.out.mkdir(exist_ok=True,parents=True)
    conflicts=[]
    rows=list(run_phone(args.phone) if args.phone else run_device(*args.device,conflicts))
    if conflicts:
        write_csv(args.out/'conflicts.csv',conflicts)
    if not rows:
        raise ValueError('No observations')
    write_csv(args.out/'detail.csv',rows)
    write_csv(args.out/'summary.csv',list(summarize(rows)))
    print((args.out/'summary.csv').read_text(encoding='utf-8-sig'))
