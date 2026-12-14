"""Evaluate a frozen correction against other sessions, with no reference-depth bin leakage."""
import collections
import json
from pathlib import Path
import numpy as np
from PIL import Image

BANDS=[(.25,1.2),(1.2,2),(2,3),(.25,3),(3,6)]
def examples(root):
    for i in json.loads((root/'index.json').read_text()):
        x=root/i['frame']
        z=np.fromfile(x.with_suffix('.ref'),'<f4').reshape(270,360)
        pred=np.fromfile(x.with_suffix('.pred'),'<f4').reshape(336,448)
        pred=np.asarray(Image.fromarray(pred).resize((360,270),Image.Resampling.BILINEAR))
        yield i,z,pred

def metrics(z,p):
    result={}
    for a,b in BANDS:
        sel=(z>=a)&(z<b)
        valid=sel&np.isfinite(p)&(p>0)
        e=p[valid]-z[valid]
        result[f'{a}-{b}']=dict(valid=int(e.size),reference=int(sel.sum()),
            mae=float(np.abs(e).mean()) if e.size else None,
            bias=float(e.mean()) if e.size else None,
            p95=float(np.percentile(abs(e),95)) if e.size else None,
            over_50cm=int((e>.5).sum()))
    return result

def evaluate(root,out,train):
    samples=list(examples(root))
    a=[s for s in samples if s[0]['session']==train]
    b=[s for s in samples if s[0]['session']!=train]
    if not a or not b:raise ValueError('Need distinct training and holdout sessions')
    z,p=[np.stack(x) for x in zip(*(s[1:] for s in a))]
    # Use prediction bins available at runtime and test without extrapolation into the closest range.
    knots=np.arange(.25,6.251,.25)
    res=[]
    for low,high in zip(knots,knots[1:]):
        mask=(z>=.25)&(z<6)&(p>=low)&(p<high)
        res.append(float(np.median(z[mask]-p[mask])) if mask.sum()>=500 else 0.)
    def run(batch):
        z,p=[np.stack(x) for x in zip(*(s[1:] for s in batch))]
        corrections=np.interp(p,knots[:-1]+.125,res,left=0,right=0)
        candidate=p+np.clip(corrections,-.3,.3)*np.clip((p-1.2)/.5,0,1)
        return {'original':metrics(z,p),'candidate':metrics(z,candidate)}
    sessions=sorted({s[0]['session'] for s in b})
    result={'train_count':len(a),'holdout_count':len(b),'train':run(a),'test':run(b),
            'session':{k:run([s for s in b if s[0]['session']==k]) for k in sessions},
            'frames':[dict(s[0],**run([s])) for s in samples],'fit':res}
    out.write_text(json.dumps(result,allow_nan=False,indent=1))
    for kind in ['train','test']:
        print(kind,[(k,*(round(result[kind][m][k]['mae'],3) for m in ['original','candidate'])) for k in result[kind]['original']])
if __name__=='__main__':
    import sys
    evaluate(Path(sys.argv[1]),Path(sys.argv[2]),sys.argv[3])
