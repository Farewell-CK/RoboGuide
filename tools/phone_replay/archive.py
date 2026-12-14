"""Archive readers shared by offline, on-device and RGB-D replay."""
import collections
import gzip
import hashlib
import json
from pathlib import Path
import numpy as np

def events(root):
    rows = []
    for p in sorted(Path(root).glob('events*.jsonl')):
        with p.open() as src:
            rows.extend(json.loads(line) for line in src if line.strip())
    if not rows:
        raise ValueError(f'No events in {root}')
    return sorted(rows, key=lambda e: e['elapsed_time_ns'])

def pairs(rows, kind):
    return [(e['elapsed_time_ns']/1e6,e['data']) for e in rows if e['type']==kind]

def read(root, item):
    path = (root / item['path']).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError('Artifact outside archive')
    b = path.read_bytes()
    if len(b) != item['size'] or hashlib.sha256(b).hexdigest() != item['sha256']:
        raise ValueError(f'Corrupt {path}')
    return b

def indexed(rows):
    out=collections.defaultdict(dict)
    for _,a in pairs(rows,'artifact'):
        m = a['metadata']
        key=m.get('inference_id')
        if key:
            row=out[key]
            kind=a['artifact_type']
            if kind in row and kind in ('phone_metric_depth','semantic_labels','semantic_confidence','inference_rgb','inference_aligned_depth'):
                raise ValueError(f'Duplicate {kind} for {key}')
            row.setdefault(kind,a)
    return out

def check_pair(row, kinds):
    for tag in ('inference_id','camera_segment','camera_frame_number','capture_elapsed_ns','capture_elapsed_ms'):
        values={row[k]['metadata'].get(tag) for k in kinds}
        if len(values)!=1:
            raise ValueError(f'Unpaired {tag}: {values}')

def phone_input(root,row):
    kinds=['inference_rgb','phone_metric_depth','semantic_labels','semantic_confidence','octomap_local_delta','local_cost_grid']
    check_pair(row,kinds)
    depth=np.frombuffer(gzip.decompress(read(root,row['phone_metric_depth'])),'<f4').reshape(336,448)
    labels=np.frombuffer(read(root,row['semantic_labels']),np.uint8).reshape(288,384)
    conf=np.frombuffer(read(root,row['semantic_confidence']),'<f4').reshape(288,384)
    m=row['phone_metric_depth']['metadata']
    pose=row['octomap_local_delta']['metadata']['capture_pose']
    if abs(pose['timestamp_seconds']*1000-m['capture_elapsed_ms'])>1.001:
        raise ValueError('Capture pose timestamp mismatch')
    return depth,labels,conf,m,pose

def write_inputs(root, dest, assets):
    """Export complete observations in fusion order for the Android driver."""
    dest.mkdir(parents=True,exist_ok=True)
    rows=events(root)
    table=indexed(rows)
    frames=[]
    for _,a in pairs(rows,'artifact'):
        m=a['metadata']
        if a['artifact_type']!='octomap_local_delta' or m.get('camera_source')!='phone':
            continue
        row=table[m['inference_id']]
        depth,lab,conf,cam,pose=phone_input(root,row)
        name=str(len(frames))
        (dest/(name+'.png')).write_bytes(read(root,row['inference_rgb']))
        depth.tofile(dest/(name+'.depth'))
        lab.tofile(dest/(name+'.labels'))
        conf.tofile(dest/(name+'.confidence'))
        frames.append(dict(frame=name,source_frame=m['camera_frame_number'],inference_id=m['inference_id'],
                    capture_ns=cam['capture_elapsed_ns'],pose=pose['camera_to_world_row_major'],
                    projection=row['local_cost_grid']['metadata']['camera_to_world_row_major'],
                    generation=pose['generation'],route_generation=m['generation'],
                    **{k:cam[k] for k in ['fx_px','fy_px','cx_px','cy_px']}))
    if not frames:
        raise ValueError("No paired rear-camera observations")
    (dest/'frames.json').write_text(json.dumps(frames))
    for f,src in [('colors','semantic/dataconfig_mapillary.json'),('costs','planning/dataconfig_mapillary_extend.json')]:
        (dest/(f+'.json')).write_bytes((assets/src).read_bytes())
