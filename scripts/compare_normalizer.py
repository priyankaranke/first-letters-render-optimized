"""Compare candidate float32 XYZ against an existing canonical production raster."""
import argparse,json,sys,time
from pathlib import Path
import numpy as np
from PIL import Image
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'pipeline'))
import legacy_uv_normalize as ref
import legacy_uv_normalize_fast as fast
p=argparse.ArgumentParser();p.add_argument('obj',type=Path);p.add_argument('reference',type=Path);args=p.parse_args()
t=time.monotonic();v,uv,f,uf=ref.load_obj(args.obj);angle=ref.z_alignment_angle(v,uv,f,uf)
if angle:uv=np.asarray(ref.rotate_uv(uv,angle),np.float32)
start=time.monotonic();xyz,scale,full=fast.rasterize(v,uv,f,uf,20.);raster_seconds=time.monotonic()-start
reference=np.stack([np.asarray(Image.open(args.reference/(axis+'.tif')),np.float32) for axis in 'xyz'],-1)
result=dict(vertices=len(v),faces=len(f),shape=list(xyz.shape),rotation_degrees=angle,
    candidate_raster_seconds=raster_seconds,candidate_load_align_raster_seconds=time.monotonic()-t,
    exact_mask=bool(np.array_equal(xyz[:,:,0]>=0,reference[:,:,0]>=0)),
    exact_xyz=bool(np.array_equal(xyz,reference)),different_values=int(np.count_nonzero(xyz!=reference)),
    max_abs_difference=float(np.abs(xyz-reference).max()))
print(json.dumps(result,indent=2));raise SystemExit(0 if result['exact_xyz'] else 1)
