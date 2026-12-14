"""Regenerate an offline navigation audit. Requires NumPy, plus OpenCV for geometry."""
import argparse, collections, json, statistics, math
from pathlib import Path
from archive import events,pairs,write_inputs
from trace_grid import trace
from motion import diagnostics
ASSETS=Path(__file__).resolve().parents[2]/'navoutdoor/src/main/assets/source_port'

def stats(samples):
    s=sorted(samples)
    if not s:return {'n':0}
    return dict(n=len(s),p50=statistics.median(s),p95=s[math.ceil(.95*len(s))-1],max=s[-1])

def audit(root, dest, geometry=False):
    dest.mkdir(parents=True,exist_ok=True)
    rows=events(root)
    data=trace(root,ASSETS/'planning/dataconfig_mapillary_extend.json',dest/'trace.json')
    write_inputs(root,dest/'frames',ASSETS)
    if geometry:
        from multiview import geometry as compare
        (dest/'multiview.json').write_text(json.dumps(compare(dest/'frames')))
    projections=[x for x in data if x['searched']]
    hard=[x for x in projections if x['hard']]
    out=dict(projections=len(data),checked_cells=6400*len(data),matched_searches=len(projections),hard_start=len(hard),
             before_dilation=sum(x['pre']>90 for x in hard),from_neighbours=sum(x['pre']<=90 for x in hard))
    out['sources']=dict(collections.Counter('both' if any(x['edge'] for x in r['seeds']) and any(x['median']>90 for x in r['seeds']) else 'height' if any(x['edge'] for x in r['seeds']) else 'semantic' for r in hard))
    plans=[x for _,x in pairs(rows,'local_plan') if x.get('camera_source')=='phone' and x.get('planned')]
    out['recorded_searches']=len(plans)
    out['recorded_success']=sum(bool(x['success']) for x in plans)
    out['motion']=diagnostics(root,rows)
    # Only compare adjacent successful plans in the same camera segment and route.
    turn=[]
    for a,b in zip(plans,plans[1:]):
        if not (a.get('success') and b.get('success')):continue
        if a.get('camera_segment')!=b.get('camera_segment'):continue
        if a['evidence'].get('generation')!=b['evidence'].get('generation'):continue
        if None not in (a.get('steering_degrees'),b.get('steering_degrees')):
            turn.append(abs((a['steering_degrees']-b['steering_degrees']+180)%360-180))
    out['consecutive_successful_steering_change_degrees']=stats(turn)
    def phone(kind):
        return [(t,x) for t,x in pairs(rows,kind) if x.get('camera_source')=='phone']
    stamps=[t for t,_ in pairs(rows,'navigation.requested')]
    out['navigation_requests']=len(stamps)
    if not stamps:raise ValueError('No navigation request')
    stamps.append(math.inf)
    out['sessions']=[]
    for a,b in zip(stamps,stamps[1:]):
        drawn={}
        for t,x in phone('local_map_drawn'):
            if a<=t<b:drawn.setdefault(x['evidence']['inference_id'],x)
        pose=[(t,x) for t,x in phone('vins_pose') if a<=t<b and x.get('accepted')]
        times=[x['drawn_elapsed_ms'] for x in drawn.values()]
        start=[t for t,x in phone('phone_vins_restart') if a<=t<b]
        seg=dict(first_pose_ms=pose[0][0]-a if pose else None,first_map_ms=times[0]-a if times else None,
            restarts=len(start),recovery_ms=[next((t-r for t,x in pose if r<t<stop),None) for r,stop in zip(start,start[1:]+[b])],
            draw_ms=stats([x['capture_to_draw_ms'] for x in drawn.values()]),
            refresh_ms=stats([y-x for x,y in zip(times,times[1:])]),
            new_draw_hz=(len(times)-1)*1000/(times[-1]-times[0]) if len(times)>1 and times[-1]>times[0] else None)
        out['sessions'].append(seg)
    out['astar_ms']=stats([x['astar_ns']/1e6 for _,x in phone('phone_planner_timing') if x['astar_searches']])
    # Check the actual accepted cloud and first draw. Never count a reprojected old
    # observation as a recovered frame on an automatic route change.
    starts={x['inference_id']:t for t,x in phone('phone_semantic_started')}
    ends={x['inference_id']:t for t,x in phone('phone_semantic_completed')}
    uses={x['inference_id']:x['status'] for t,x in phone('inference_result_use')}
    redraw={x['evidence']['inference_id'] for t,x in phone('local_map_drawn')}
    changes=[t for t,x in pairs(rows,'navigation_audit') if x.get('message','').startswith('AUTO_REROUTE_SUCCESS')]
    out['reroute_inference']=[dict(frame=x.get('camera_frame_number'),result=uses.get(uid),drawn=uid in redraw)
                              for t,x in phone('phone_semantic_completed')
                              for uid in [x['inference_id']] if uid in starts and
                              any(starts[uid] <= change <= ends[uid] for change in changes)]
    out['timing_ms']={}
    for name in ['phone_map_queue_timing','phone_map_insert_timing','phone_semantic_started','phone_semantic_completed']:
        for field in ('capture_to_admit_ns','waiting_for_model_ns','preprocess_ns','model_ns','decode_ns',
                      'queued_ns','cloud_ns','weight_ns','octomap_ns','archive_ns','cloud_record_ns','local_delta_ns'):
            ts=[x[field]/1e6 for t,x in phone(name) if field in x and x[field]>=0]
            if ts:out['timing_ms'][field[:-3]]=stats(ts)
    (dest/'summary.json').write_text(json.dumps(out,indent=2,allow_nan=False))
    return out

if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('archive',type=Path)
    ap.add_argument('out',type=Path)
    ap.add_argument('--geometry',action='store_true')
    args=ap.parse_args()
    print(json.dumps(audit(args.archive,args.out,args.geometry),indent=2))
