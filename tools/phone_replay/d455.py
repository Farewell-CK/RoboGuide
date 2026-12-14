"""Aligned D455f holdout evaluation. Fit corrections on one clip only."""
import argparse, gzip, io, json
from pathlib import Path
import numpy as np
from PIL import Image
from archive import events, indexed, read, check_pair

def prepare(src,out):
    files=[]
    out.mkdir(exist_ok=True,parents=True)
    for folder in sorted(src.glob('nav-*')):
        for row in indexed(events(folder)).values():
            if 'inference_aligned_depth' not in row or 'inference_rgb' not in row: continue
            check_pair(row,['inference_aligned_depth','inference_rgb'])
            m=row['inference_aligned_depth']['metadata']
            img=Image.open(io.BytesIO(read(folder,row['inference_rgb']))).convert('RGB')
            assert img.size==(m['width'],m['height'])==(640,480)
            name=str(len(files))
            img.crop((140,150,500,420)).resize((448,336),Image.Resampling.NEAREST).save(out/(name+'.png'))
            arr=np.frombuffer(gzip.decompress(read(folder,row['inference_aligned_depth'])),'<u2')
            z=arr.reshape(480,m['stride_bytes']//2)[150:420,140:500].astype('<f4')*m['depth_unit_m']
            z.tofile(out/(name+'.ref'))
            files.append(dict(frame=name,session=folder.name,fx=m['capture']['color_intrinsic']['fx']*448/360,
                          camera_seconds=m['camera_seconds'],inference_id=m['inference_id']))
    (out/'index.json').write_text(json.dumps(files))
    print(len(files),'pairs')

if __name__=='__main__':
    import sys
    prepare(Path(sys.argv[1]),Path(sys.argv[2]))
