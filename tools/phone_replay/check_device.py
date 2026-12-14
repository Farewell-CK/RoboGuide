"""Check full coverage, pixel identity and repeatability for the selected set."""
import sys,csv,json,statistics,math
from pathlib import Path
frames=json.loads(Path(sys.argv[1]).read_text())
rows=list(csv.DictReader(open(sys.argv[2])))
expected=[(r,x['frame']) for r in range(int(sys.argv[3])) for x in frames]
if not expected or [(int(x['round']),x['frame']) for x in rows]!=expected:
    raise ValueError('Missing, repeated or unordered frames')
hashes={}
for r in rows:
    if any(int(r[k]) for k in ('labels_diff','conf_diff','depth_diff')):
        raise ValueError('Input/output mismatch on frame '+r['frame'])
    if hashes.setdefault(r['frame'],r['gridHash'])!=r['gridHash']:
        raise ValueError('Repeatability failure on frame '+r['frame'])
for mode in sorted({r['mode'] for r in rows}):
    batch=[r for r in rows if r['mode']==mode]
    for keys in [('semantic_ns',),('depth_ns',),('map_ns',),('pair_ns','map_ns')]:
        t=sorted(sum(int(r[k]) for k in keys)/1e6 for r in batch)
        print(mode,'+'.join(keys),len(t),'P50/P95 ms',round(statistics.median(t),2),round(t[math.ceil(len(t)*.95)-1],2))
