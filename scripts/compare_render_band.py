"""Compare pinned native rendering with candidate batching on a real band."""
import argparse,json,sys,time
from pathlib import Path
import numpy as np
from PIL import Image
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'pipeline'))
from render_surface import ROOT,run_vc
import os
p=argparse.ArgumentParser();p.add_argument('case',type=Path);p.add_argument('--y',type=int,required=True);p.add_argument('--height',type=int,default=16);a=p.parse_args()
case=json.loads(a.case.read_text());out=ROOT/'review'/case['id']/'sampling-comparison';out.mkdir(exist_ok=True)
cpus=','.join(map(str,sorted(os.sched_getaffinity(0))));times={}
for key,program,extra in [('baseline','vc_render_tifxyz',[]),('candidate','/work/render-runtime/vc_render_tifxyz',['--sampling-column-block','128'])]:
    folder=out/key;folder.mkdir(exist_ok=True);work='/work/'+str(folder.relative_to(ROOT));start=time.monotonic()
    run_vc([program,'-v',work+'/volume-cache','--remote-url',case['volume_url'],'-g','0','--scale','1',
        '-s','/work/'+case['mesh'],'-n','31','--slice-step','1','--tif-output',work+'/rendered-31',
        '--cache-gb','2','--pyramid','0','--crop-y',str(a.y),'--crop-height',str(a.height),
        '--crop-width',str(case['normalized_shape'][1]*20),
        '--log-path',work+'/render.log',*extra],cpus,threads=len(os.sched_getaffinity(0)))
    times[key]=time.monotonic()-start
counts=[];maximum=0;total=0
for index in range(31):
    x=np.asarray(Image.open(out/'baseline'/'rendered-31'/f'{index:02d}.tif'))
    y=np.asarray(Image.open(out/'candidate'/'rendered-31'/f'{index:02d}.tif'))
    assert x.dtype==y.dtype==np.uint8 and x.shape==y.shape
    counts.append(int(np.count_nonzero(x!=y)));maximum=max(maximum,int(np.abs(x.astype(np.int16)-y).max()));total+=x.size
result=dict(case_id=case['id'],crop_y=a.y,crop_height=a.height,shape=[31,*x.shape],
    baseline_seconds=times['baseline'],candidate_seconds=times['candidate'],speedup=times['baseline']/times['candidate'],
    total_native_uint8_values=total,different_values=sum(counts),per_plane_different_values=counts,max_abs_difference=maximum,
    sampling_change='Same full-band base/normal generation and readMultiSlice arithmetic; only prefetch/sample column grouping changes')
print(json.dumps(result,indent=2));(out/'comparison.json').write_text(json.dumps(result,indent=2)+'\n')
raise SystemExit(0 if not sum(counts) else 1)
