"""Reconstruct observed source voxels behind each projection. No navigation writes."""
from collections import Counter,defaultdict
import math,struct,json
from pathlib import Path
import numpy as np
from archive import events,pairs,indexed,read,phone_input

def voxels(root,rows):
    tree={}
    for _,a in pairs(rows,'artifact'):
        if a['artifact_type']!='octomap_local_delta' or a['metadata'].get('camera_source')!='phone':continue
        m=a['metadata']
        if m['sequence']==1:tree.clear()
        data=read(root,a)
        n,r=struct.unpack_from('<II',data)
        for v in np.frombuffer(data,'<f4',8*n,8).reshape(-1,8):tree[tuple(v[:3])]=v
        for v in np.frombuffer(data,'<f4',3*r,8+32*n).reshape(-1,3):tree.pop(tuple(v))
        if len(tree)!=m['exported_leaf_count']:raise ValueError("Incomplete local delta chain")
        yield m,np.asarray(list(tree.values())).reshape(-1,8)

def world_grid(leaves,center,palette):
    buckets=defaultdict(list)
    raw=np.full((80,80),-1,np.int16)
    h=np.full((80,80),-4.04)
    for leaf in leaves:
        x,y,z,occ,r,g,b,_=map(float,leaf)
        dx,dy,dz=x-center[0],y-center[1],z-center[2]
        if not (occ>=.5 and abs(dx)<=7.5 and abs(dy)<=7.5 and -2.5<=dz<=0):continue
        lab=palette.get((int(b),int(g),int(r)))
        if lab is None:continue
        key=(int((dy+7.9)/.2),int((dx+7.9)/.2))
        metric=1 if -2.5<dz<=-.4 else 1-((dz+.4)/.2)**2 if -.4<dz<=-.2 else 0
        buckets[key].append((lab[1]*metric,lab[0],(x,y,z)))
        h[key]=max(h[key],dz)
    for key,v in buckets.items():raw[key]=int(100*(sum(x[0] for x in v)/len(v)))
    height=((h+4.04)*101/4.04-1).astype(np.int16)
    return raw,height,buckets

def filtered(raw,height):
    # eLabrador casts unknown (-1) to uint8 before median and Sobel.
    w=np.lib.stride_tricks.sliding_window_view(np.pad(raw & 255,1,'edge'),(3,3))
    median=np.median(w,axis=(-2,-1)).astype(np.int16)
    median[median==255]=-1
    z=np.pad(height & 255,1,'reflect')
    x=z[:-2,2:]+2*z[1:-1,2:]+z[2:,2:]-z[:-2,:-2]-2*z[1:-1,:-2]-z[2:,:-2]
    y=z[2:,:-2]+2*z[2:,1:-1]+z[2:,2:]-z[:-2,:-2]-2*z[:-2,1:-1]-z[:-2,2:]
    grad=np.maximum(abs(x),abs(y))
    edge=(grad>=50)&(grad<=120)
    base=np.where(edge,100,median)
    peak=np.lib.stride_tricks.sliding_window_view(np.pad(np.maximum(base,0),3),(7,7)).max(axis=(-1,-2))
    plan=np.where(base<0,50,np.where((base==0)&(peak>0),20,peak))
    return median,edge,base,plan

def pack_key(xyz):
    # 20 cm native octree. Retain one representative pixel per voxel, label and frame.
    return np.floor(xyz/.2).astype(np.int64)@np.array([1<<40,1<<20,1],np.int64)

def associate(root,row,history):
    depth,labels,conf,cam,pose=phone_input(root,row)
    M=np.asarray(pose['camera_to_world_row_major'],np.float32).reshape(4,4)
    y,x=np.indices(labels.shape)
    sx,sy=x*448//384,y*336//288
    z=depth[sy,sx]
    valid=(z>=.25)&(z<=10)&(labels<65)
    u,v=sx[valid],sy[valid]
    z=np.floor(z[valid]*1000+.5).astype(np.float32)*.001
    xyz=np.stack([(u.astype('f')-cam['cx_px'])/cam['fx_px']*z,(v.astype('f')-cam['cy_px'])/cam['fy_px']*z,z],axis=1)
    key=pack_key(xyz@M[:3,:3].T+M[:3,3])
    labs=labels[valid]
    k,indices,counts=np.unique(key*128+labs,return_index=True,return_counts=True)
    for a,b,c in zip(k,indices,counts):
        history[int(a)]=(cam['camera_frame_number'],int(u[b]),int(v[b]),round(float(z[b]),3),int(c),pose['generation'])

def trace(root,config,out):
    rows=events(root)
    inputs=indexed(rows)
    palette={tuple(a['color']):(i,float(np.float32(a['degree']))) for i,a in enumerate(json.loads(config.read_text())['labels'])}
    views=defaultdict(list)
    for _,a in pairs(rows,'artifact'):
        if a['artifact_type']=='local_cost_grid' and a['metadata'].get('camera_source')=='phone':
            views[a['metadata']['inference_id']].append(a)
    plans={(p['evidence']['inference_id'],p['projection']['capture_elapsed_ms']):p for _,p in pairs(rows,'local_plan')
           if p.get('projection') and p.get('planned') and p.get('camera_source')=='phone'}
    history={}
    report=[]
    for m,leaves in voxels(root,rows):
        obs=m['inference_id']
        associate(root,inputs[obs],history)
        for a in views[obs]:
            v=a['metadata']
            pose=np.array(v['camera_to_world_row_major'],dtype='f').reshape(4,4)
            raw,height,buckets=world_grid(leaves,pose[:3,3].astype(float),palette)
            median,edges,base,plan=filtered(raw,height)
            yaw=float(np.float32(math.atan2(pose[1,0],pose[0,0])))
            index=40 if v.get('origin_reference')=='cell_center' else 39
            yy,xx=(np.indices((80,80))-index)*.2
            c,s=math.cos(yaw),math.sin(yaw)
            i=np.floor((c*xx-s*yy+7.9)/.2).astype(int)
            j=np.floor((s*xx+c*yy+7.9)/.2).astype(int)
            ok=(i>=0)&(j>=0)&(i<80)&(j<80)
            expected=np.full((80,80),50)
            expected[ok]=plan[j[ok],i[ok]]
            record=np.frombuffer(read(root,a),'<i4').reshape(80,80)
            errors=int((expected!=record).sum())
            r=q=39
            # Trace all equally costly seeds. Never treat a dilated cell as a fresh measurement.
            hard=int(plan[r,q])>90
            seeds=[]
            if hard:
                for dr,dc in np.argwhere(base[36:43,36:43]==plan[r,q])-3:
                    y,x=r+int(dr),q+int(dc)
                    contributors=[]
                    for rr in range(y-1,y+2):
                        for cc in range(x-1,x+2):
                            for cost,label,xyz in buckets.get((rr,cc),[]):
                                if cost<=.9:continue
                                code=int(pack_key(np.array(xyz)))*128+label
                                contributors.append([label,*xyz,history.get(code)])
                    seeds.append(dict(offset=[y-r,x-q],edge=bool(edges[y,x]),median=int(median[y,x]),
                                      semantic=int(raw[y,x]),heights=height[y-1:y+2,x-1:x+2].tolist(),
                                      nearby_votes=contributors))
            ts=v['projection']['capture_elapsed_ms']
            report.append(dict(frame=m['camera_frame_number'],id=obs,projection=ts,
                  searched=(obs,ts) in plans, original=int(record[40,40]),cost=int(plan[r,q]),
                  pre=int(base[r,q]),raw=int(raw[r,q]),height_edge=bool(edges[r,q]),
                  mismatch=errors,hard=hard,seeds=seeds))
    out.write_text(json.dumps(report,ensure_ascii=False))
    if not report or any(x['mismatch'] for x in report):
        raise ValueError(f"Grid mismatch: {sum(x['mismatch'] for x in report)} of {6400*len(report)}")
    return report

if __name__=='__main__':
    import sys
    data=trace(*map(Path,sys.argv[1:]))
    print(len(data),Counter((x['hard'],x['pre']>90,x['height_edge']) for x in data))
