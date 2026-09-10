"""Shared immutable geometry and pixel-center contract for review and UNetR."""
import hashlib,json
from pathlib import Path
import numpy as np
from volume_sampling import Volume,Surface

ROOT=Path(__file__).resolve().parent
def atomic(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_name(path.name+'.tmp');temp.write_text(json.dumps(value,indent=2));temp.replace(path)

def make_surface(case,level=0,sign=1):
    matrix=np.asarray(case.get('matrix_to_hr') or [[1,0,0,0],[0,1,0,0],[0,0,1,0]],np.float64)
    if level:
        factor=2**level;matrix=matrix.copy();matrix[:,3]-=(factor-1)/2;matrix/=factor
    return Surface(ROOT/case['mesh'],case['geometry_um'],case['hr_um']*2**level,matrix,sign,case.get('geometry_shape'))

def geometry_fingerprint(case):
    values={k:case.get(k) for k in ['geometry_um','geometry_shape','matrix_to_hr','hr_um','target_um','volume_url']}
    if case.get('geometry_contract') == 'vc3d_legacy_flatboi50_uv20_alignz_v1':
        values['geometry_contract']=case['geometry_contract']
        values['uv_origin']=case['pixel_coordinate_convention']
        values['render_config']=case['render_config']
        if case.get('native_ct_metadata_hash'):
            values['native_ct_metadata_hash']=case['native_ct_metadata_hash']
    else:
        values['uv_origin']='first mesh vertex; output centers=(index+0.5)*target_um'
    values['mesh']={}
    for name in ['x.tif','y.tif','z.tif','meta.json']:
        digest=hashlib.sha256()
        with (ROOT/case['mesh']/name).open('rb') as stream:
            for chunk in iter(lambda:stream.read(8*1024**2),b''):digest.update(chunk)
        values['mesh'][name]=digest.hexdigest()
    return hashlib.sha256(json.dumps(values,sort_keys=True,separators=(',',':')).encode()).hexdigest()
