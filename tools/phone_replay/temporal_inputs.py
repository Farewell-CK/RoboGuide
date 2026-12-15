"""Build capture-ordered replay inputs from an existing paired D455f depth run."""
import json
import shutil
from pathlib import Path

from archive import events, indexed, check_pair


def prepare(clips, depth, output):
    output.mkdir(parents=True, exist_ok=True)
    tables = {}
    frames = []
    for entry in json.loads((depth/'index.json').read_text()):
        session = entry['session']
        if session not in tables:
            tables[session] = indexed(events(clips/session))
        row = tables[session][entry['inference_id']]
        if 'octomap_local_delta' not in row:
            continue
        check_pair(row, ['inference_rgb', 'inference_aligned_depth'])
        md = row['inference_aligned_depth']['metadata']
        camera = md['capture']['color_intrinsic']
        meta = row['octomap_local_delta']['metadata']
        pose = meta['capture_pose']
        if (not pose['initialized'] or abs(pose['timestamp_seconds'] - entry['camera_seconds']) > .001
                or abs(md['camera_seconds'] - entry['camera_seconds']) > .001):
            raise ValueError('Mismatched capture')
        name = str(int(entry['frame']))
        # Inverse of the pixel-center convention for the 360 x 270 crop.
        scale = 448 / 360
        frames.append(dict(**entry, pose=pose['camera_to_world_row_major'],
                           projection=pose['camera_to_world_row_major'],
                           fx_px=camera['fx']*scale, fy_px=camera['fy']*scale,
                           cx_px=(camera['ppx']-140+.5)*scale-.5,
                           cy_px=(camera['ppy']-150+.5)*scale-.5,
                           sequence=meta['sequence'], generation=meta['generation']))
        shutil.copyfile(depth/(name+'.pred'), output/(name+'.depth'))
        shutil.copyfile(depth/(name+'.png'), output/(name+'.png'))
    frames.sort(key=lambda f: (f['session'], f['camera_seconds']))
    for i, frame in enumerate(frames):
        frame['reset'] = i == 0 or frame['sequence'] == 1 or any(
            frame[k]!=frames[i-1][k] for k in ['session','generation'])
    (output/'frames.json').write_text(json.dumps(frames))
    root = Path(__file__).resolve().parents[2]/'navoutdoor/src/main/assets/source_port'
    shutil.copyfile(root/'semantic/dataconfig_mapillary.json',output/'colors.json')
    shutil.copyfile(root/'planning/dataconfig_mapillary_extend.json',output/'costs.json')
    print(len(frames), 'inputs',sum(f['reset'] for f in frames), 'sessions')


if __name__ == '__main__':
    import sys
    prepare(*map(Path, sys.argv[1:]))
