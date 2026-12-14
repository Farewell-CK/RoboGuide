"""Sparse geometric consistency diagnostic. Never feeds a guidance decision."""
from pathlib import Path
import json,sys
import numpy as np
import cv2

def geometry(folder):
    data=json.loads((folder/'frames.json').read_text())
    out=[]
    for a,b in zip(data,data[1:]):
        if a['generation']!=b['generation'] or a['route_generation']!=b['route_generation']:continue
        def camera(x):
            K=np.array([[x['fx_px'],0,x['cx_px']],[0,x['fy_px'],x['cy_px']],[0,0,1.]])
            P=np.array(x['pose']).reshape(4,4)
            im=cv2.imread(str(folder/(x['frame']+'.png')),0)
            z=np.fromfile(folder/(x['frame']+'.depth'),'<f4').reshape(336,448)
            return K,P,im,z
        K1,P1,I1,Z1=camera(a)
        K2,P2,I2,Z2=camera(b)
        R=np.linalg.inv(P2)@P1
        base=float(np.linalg.norm(R[:3,3]))
        if base<.05:continue
        # Require mutual ORB matches, positive depth and an independent angular baseline.
        orb=cv2.ORB_create(nfeatures=1500)
        u,f=orb.detectAndCompute(I1,None)
        v,g=orb.detectAndCompute(I2,None)
        if f is None or g is None:continue
        pairs=[m for m in cv2.BFMatcher(cv2.NORM_HAMMING,crossCheck=True).match(f,g) if m.distance<=40]
        if len(pairs)<2:continue
        x1=np.array([u[m.queryIdx].pt for m in pairs]).T
        x2=np.array([v[m.trainIdx].pt for m in pairs]).T
        X=cv2.triangulatePoints(K1@np.eye(3,4),K2@R[:3],x1,x2)
        with np.errstate(divide='ignore',invalid='ignore'):
            X=X/X[3]
            Y=R@X
            def error(K,X,x):
                q=K@X[:3]
                return np.linalg.norm(q[:2]/q[2]-x,axis=0)
            r1=X[:3]
            r2=R[:3,:3].T@Y[:3]
            angle=np.degrees(np.arccos(np.clip((r1*r2).sum(0)/np.linalg.norm(r1,axis=0)/np.linalg.norm(r2,axis=0),-1,1)))
            use=(error(K1,X,x1)<1)&(error(K2,Y,x2)<1)&(angle>=3)&(X[2]>=.25)&(X[2]<3)&(Y[2]>.25)
        z1=Z1[tuple(x1[::-1].round().astype(int))]
        z2=Z2[tuple(x2[::-1].round().astype(int))]
        mapped=(R[:3,:3]@(np.linalg.inv(K1)@np.vstack([x1,np.ones(x1.shape[1])])*z1))[2]+R[2,3]
        use&=np.isfinite(z1+z2)&(z1>0)&(z2>0)&(mapped>0)
        out.append(dict(start=a['source_frame'],end=b['source_frame'],base_m=base,
            matched=len(pairs),usable=int(use.sum()),geometric_gap_m=abs(z1-X[2])[use].tolist(),
            temporal_gap_m=abs(mapped-z2)[use].tolist()))
    def stat(k):
        a=[v for r in out for v in r[k]]
        return [float(np.median(a)),float(np.percentile(a,95))] if a else None
    return dict(pairs=out,points=sum(r['usable'] for r in out),geometry=stat('geometric_gap_m'),temporal=stat('temporal_gap_m'))
if __name__=='__main__':
    result=geometry(Path(sys.argv[1]))
    Path(sys.argv[2]).write_text(json.dumps(result))
    print(len(result.pop('pairs')),result)
