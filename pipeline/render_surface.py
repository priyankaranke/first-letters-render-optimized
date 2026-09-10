"""Immutable legacy flatboi/UV20 geometry and native VC 31-plane rendering."""
from __future__ import annotations
import os
for _key in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','MKL_NUM_THREADS','PASTIX_NUM_THREADS'):
    os.environ[_key]='1'
os.environ['CUDA_VISIBLE_DEVICES']=''
import argparse,hashlib,json,shlex,subprocess,time
from pathlib import Path
import numpy as np
from PIL import Image
from surface_sampling import ROOT,atomic,geometry_fingerprint
from volume_sampling import fetch
Image.MAX_IMAGE_PIXELS=None
GEOMETRY_CONTRACT='vc3d_legacy_flatboi50_uv20_alignz_v1'
CANONICAL_SUFFIX='-legacyuv20-v1'
VC_IMAGE='sha256:bad516f66001abca759454cc43e4fd11e5b19aa55d36bdc2043817291c8083c4'
PIXEL_CONVENTION='Native vc_render_tifxyz full canvas; group 0, scale 1; no crop, resize, rotation or flip'

def canonical_case(case):
    """Return a new geometry revision; never repurpose a published Lasagna ID."""
    if case.get('geometry_contract')==GEOMETRY_CONTRACT:return dict(case)
    source=case['id'];result=dict(case);logical=case.get('logical_surface_id');current=case;seen=set()
    while not logical and current['id'] not in seen:
        seen.add(current['id']);parent=current.get('legacy_source_case_id') or current.get('extends_case_id')
        if not parent:logical=current['id'];break
        saved=ROOT/'review'/parent/'case.json'
        if not saved.exists():logical=parent;break
        current=json.loads(saved.read_text());logical=current.get('logical_surface_id')
    for key in ('flatten_map','flatten_source_revision','flatten_config','geometry_fingerprint','review'):
        result.pop(key,None)
    result.update(id=source+CANONICAL_SUFFIX,name=case['name']+' · legacy UV20',
        mesh=case.get('source_mesh',case['mesh']),source_mesh=case.get('source_mesh',case['mesh']),
        geometry_contract=GEOMETRY_CONTRACT,legacy_source_case_id=source,
        logical_surface_id=logical or source)
    return result

def digest_file(path):
    digest=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda:stream.read(8*1024**2),b''):digest.update(chunk)
    return digest.hexdigest()

def run_vc(args,cpus,threads=1):
    # Four 10 GiB VC containers plus Python working sets fit the renderer budget.
    cmd=['sudo','-n','docker','run','--rm','--network','host','--user',f'{os.getuid()}:{os.getgid()}',
        '--cpuset-cpus',cpus,'--cpus',str(min(4,len(os.sched_getaffinity(0)))),
        '--memory',os.environ.get('FIRST_LETTERS_RENDER_MEMORY_GIB','10')+'g',
        '--memory-swap',os.environ.get('FIRST_LETTERS_RENDER_MEMORY_GIB','10')+'g','-e','CUDA_VISIBLE_DEVICES=',
        '-e','OPENBLAS_NUM_THREADS=1','-e','MKL_NUM_THREADS=1','-e','PASTIX_NUM_THREADS=1','-e','WANDB_DISABLED=1',
        '-e',f'OMP_NUM_THREADS={threads}','-v',str(ROOT)+':/work','--entrypoint','/bin/bash',
        VC_IMAGE,'-lc','exec '+shlex.join(args)]
    if args[0]=='flatboi':cmd[4:4]=['-e','LD_PRELOAD=/work/render-runtime/libpastix_affinity.so']
    if os.environ.get('FIRST_LETTERS_RENDER_CGROUP_PARENT'):
        cmd[4:4]=['--cgroup-parent='+os.environ['FIRST_LETTERS_RENDER_CGROUP_PARENT']]
    if os.environ.get('FIRST_LETTERS_RENDER_CASE_ID'):
        cmd[4:4]=['--label','first_letters.role=render','--label',
                  'first_letters.case_id='+os.environ['FIRST_LETTERS_RENDER_CASE_ID']]
    print('VC',shlex.join(args),flush=True);subprocess.run(cmd,check=True)

def cache_call(action,payload):
    import requests
    base=os.environ.get('FIRST_LETTERS_CT_CACHE_URL','http://127.0.0.1:23980').rstrip('/')
    response=requests.post(base+'/control/'+action,json=payload,timeout=(10,3600))
    response.raise_for_status();return response.json()

def stage_native_ct(case,out,cpus,progress):
    """Stage a claimed native footprint durably; never fall back to bbox HTTP."""
    progress['phase']='native_chunk_planning';atomic(out/'render-progress.json',progress)
    work='/work/'+str(out.relative_to(ROOT));planpath=out/'native-chunks.json'
    source=cache_call('register',dict(url=case['volume_url']))
    key=source['source_key'];base=os.environ.get('FIRST_LETTERS_CT_CACHE_URL','http://127.0.0.1:23980').rstrip('/')
    proxy=base+'/'+key+'/'
    if case.get('native_ct_metadata_hash') and case['native_ct_metadata_hash']!=source['metadata_hash']:
        raise RuntimeError('Native CT metadata identity changed for immutable geometry revision')
    if not planpath.exists():
        started=time.monotonic()
        run_vc(['/work/render-runtime/vc_render_tifxyz','-v',work+'/volume-cache','--remote-url',proxy,
            '-g','0','--scale','1','-s',work+'/normalized-tifxyz','-n','31','--slice-step','1',
            '--tif-output',work+'/plan-only','--pyramid','0','--chunk-plan-output',work+'/native-chunks.json',
            '--log-path',work+'/native-plan.log'],cpus,threads=len(os.sched_getaffinity(0)))
        progress['native_plan_seconds']=time.monotonic()-started
    plan=json.loads(planpath.read_text());raw=json.loads(fetch(proxy+'0/.zarray'))
    if plan['group']!=0 or plan['shape'][0]!=31 or plan['chunk_shape']!=raw['chunks']:
        raise RuntimeError('Native chunk plan differs from source sampling contract')
    sep=raw.get('dimension_separator','.')
    keys=['0/'+sep.join(map(str,xyz)) for xyz in plan['chunks']]
    cache_call('claim',dict(source_key=key,case_id=case['id'],keys=keys))
    case.update(native_ct_source_key=key,native_ct_metadata_hash=source['metadata_hash'],
        canonical_chunk_plan=str(planpath.relative_to(ROOT)),canonical_chunk_plan_sha256=digest_file(planpath),
        canonical_render_shape=plan['shape'],geometry_shape=raw['shape'],
        renderer_binary_sha256=digest_file(ROOT/'render-runtime/vc_render_tifxyz'),
        sampling_column_block=128)
    case['geometry_fingerprint']=geometry_fingerprint(case);atomic(out/'case.json',case)
    progress.update(phase='prefetching_native_ct',planned_native_chunks=len(keys));atomic(out/'render-progress.json',progress)
    started=time.monotonic();result=cache_call('prefetch',dict(case_id=case['id']))
    if result.get('ready',0)+result.get('missing',0)!=len(keys):
        raise RuntimeError('Durable native chunk stage did not account for every planned key')
    elapsed=time.monotonic()-started
    if 'native_prefetch_seconds' in progress:progress['native_prefetch_reuse_seconds']=elapsed
    else:progress['native_prefetch_seconds']=elapsed
    case['native_ct_stage']=result;atomic(out/'case.json',case);atomic(out/'render-progress.json',progress)
    return case,proxy

def native_source(case,out):
    """Apply growth-to-native affine before measuring UV-to-3D scale."""
    source=ROOT/case['source_mesh'];matrix=np.asarray(case.get('matrix_to_hr') or np.eye(4)[:3],np.float64)
    if matrix.shape!=(3,4) or not np.isfinite(matrix).all():raise RuntimeError('Invalid source-to-native coordinate mapping')
    if np.linalg.det(matrix[:,:3])<=0:raise RuntimeError('Reflected/degenerate source transform needs explicit winding mapping')
    if np.array_equal(matrix,np.eye(4)[:3]):
        if float(case['geometry_um'])!=float(case['hr_um']):raise RuntimeError('Identity transform has inconsistent physical pitches')
        return source
    dest=out/'native-source.tifxyz';dest.mkdir(exist_ok=True)
    points=np.stack([np.asarray(Image.open(source/(key+'.tif')),np.float32) for key in 'xyz'],-1)
    valid=np.isfinite(points).all(-1)&(points>=0).all(-1)
    transformed=points@matrix[:,:3].astype(np.float32).T+matrix[:,3].astype(np.float32);transformed[~valid]=-1
    for channel,key in enumerate('xyz'):
        Image.fromarray(transformed[:,:,channel]).save(dest/(key+'.tif'),compression='tiff_lzw')
    metadata=json.loads((source/'meta.json').read_text())
    metadata.update(uuid=dest.name,bbox=[transformed[valid].min(0).tolist(),transformed[valid].max(0).tolist()])
    atomic(dest/'meta.json',metadata);return dest

def flatten(case,out,cpus,progress):
    if 'normalize_seconds' in progress:
        saved=json.loads((out/'case.json').read_text())
        if saved.get('geometry_contract')!=GEOMETRY_CONTRACT:raise RuntimeError('Different saved geometry contract')
        return saved
    source=ROOT/case['source_mesh']
    source_hashes={name:digest_file(source/name) for name in ['x.tif','y.tif','z.tif','meta.json']}
    case=dict(case,source_geometry_sha256=source_hashes)
    native=native_source(case,out);work='/work/'+str(out.relative_to(ROOT));obj=out/'surface.obj';flatobj=out/'surface_flatboi.obj'
    for key,cmd in [('obj',['vc_tifxyz2obj','/work/'+str(native.relative_to(ROOT)),work+'/surface.obj']),
                    # This pinned binary predates --tol and always runs all
                    # max_iter iterations; its fixed loop has no early stop.
                    ('flatboi',['flatboi',work+'/surface.obj','50','symmetric_dirichlet'])]:
        if key+'_seconds' not in progress:
            progress['phase']=key;atomic(out/'render-progress.json',progress);started=time.monotonic()
            run_vc(cmd,cpus,threads=1);progress[key+'_seconds']=time.monotonic()-started;atomic(out/'render-progress.json',progress)
    progress['phase']='normalize';atomic(out/'render-progress.json',progress);started=time.monotonic()
    energies=np.loadtxt(out/'surface_energies_flatboi.txt')
    if energies.shape!=(51,) or not np.isfinite(energies).all():raise RuntimeError('Flatboi did not finish exactly 50 finite iterations')
    import legacy_uv_normalize as legacy
    vertices,uvs,faces,uv_faces=legacy.load_obj(flatobj)
    if not np.isfinite(vertices).all() or not np.isfinite(uvs).all():raise RuntimeError('Nonfinite flatboi geometry')
    angle=legacy.z_alignment_angle(vertices,uvs,faces,uv_faces)
    if angle:uvs=np.asarray(legacy.rotate_uv(uvs,angle),np.float32)
    import legacy_uv_normalize_fast as accelerated
    points,measured_scale,full_resolution=accelerated.rasterize(vertices,uvs,faces,uv_faces,20.)
    normalized=out/'normalized-tifxyz';legacy.save_tifxyz(normalized,points,20.)
    case.update(mesh=str(normalized.relative_to(ROOT)),geometry_um=case['hr_um'],target_um=case['hr_um'],
        matrix_to_hr=np.eye(4)[:3].tolist(),geometry_contract=GEOMETRY_CONTRACT,flatten_source_revision=VC_IMAGE,
        flatten_config='vc_tifxyz2obj; flatboi 50 symmetric_dirichlet (pinned fixed-iteration CLI, no early stop; equivalent tol=0); legacy_uv_normalize --step 20 --align-z',
        normalizer_sha256=digest_file(Path(legacy.__file__)),rotation_degrees=int(angle),normalized_shape=list(points.shape[:2]),
        normalizer_acceleration_sha256=digest_file(Path(accelerated.__file__)),
        normalizer_kernel_sha256=digest_file(ROOT/'render-runtime/liblegacy_uv_raster.so'),
        directional_scale=measured_scale.tolist(),full_resolution=full_resolution.tolist(),
        normalized_valid_points=int(np.count_nonzero(points[:,:,0]>=0)),flattened_obj=str(flatobj.relative_to(ROOT)),
        source_obj=str(obj.relative_to(ROOT)),pixel_coordinate_convention=PIXEL_CONVENTION,
        canonical_render_dir=str((out/'rendered-31').relative_to(ROOT)),
        render_config=dict(group=0,scale=1,pyramid=0,slices=31,slice_step=1,quick_tif=False,source_dtype='uint8',image=VC_IMAGE))
    case.setdefault('volume_id',case['source_volume']);case['geometry_fingerprint']=geometry_fingerprint(case)
    atomic(out/'case.json',case);progress['normalize_seconds']=time.monotonic()-started;atomic(out/'render-progress.json',progress)
    return case

def render(case,ignore_hold=False):
    if case.get('geometry_contract')!=GEOMETRY_CONTRACT:raise RuntimeError('Create canonical_case(case) as a separate immutable job first')
    out=ROOT/'review'/case['id'];out.mkdir(parents=True,exist_ok=True)
    if (out/'review.json').exists():
        review=json.loads((out/'review.json').read_text())
        if review.get('geometry_contract')!=GEOMETRY_CONTRACT:raise RuntimeError('Refusing to overwrite published geometry')
        return review
    progresspath=out/'render-progress.json';progress=json.loads(progresspath.read_text()) if progresspath.exists() else {}
    # Production has already reserved this job's CPU and memory. Admission
    # closes in the coordinator; an admitted child must finish to drain safely.
    production_admitted=(os.environ.get('FIRST_LETTERS_RENDER_CGROUP_PARENT')=='firsttenhelpers.slice'
                         and os.environ.get('FIRST_LETTERS_RENDER_CASE_ID')==case['id'])
    while not (ignore_hold or production_admitted) and (ROOT/'engine.json').exists() and json.loads((ROOT/'engine.json').read_text()).get('defer_new_renders'):
        if progress.get('phase')!='waiting_for_engine_reload':
            progress['phase']='waiting_for_engine_reload';atomic(progresspath,progress);print('RENDER IDLE FOR ENGINE RELOAD',case['id'],flush=True)
        time.sleep(5)
    cpulist=sorted(os.sched_getaffinity(0))
    if len(cpulist)>4:raise RuntimeError('Renderer requires its allocated four-core CPU set')
    cpus=','.join(map(str,cpulist));raw=json.loads(fetch(case['volume_url'].rstrip('/')+'/0/.zarray'))
    if np.dtype(raw['dtype'])!=np.dtype('uint8'):raise RuntimeError('Expected native uint8 source; refuse intensity conversion')
    case=flatten(case,out,cpus,progress);stackdir=out/'rendered-31'
    if 'render_seconds' not in progress:
        case,source_url=stage_native_ct(case,out,cpus,progress)
        progress['phase']='render31';atomic(progresspath,progress);work='/work/'+str(out.relative_to(ROOT));started=time.monotonic()
        run_vc(['/work/render-runtime/vc_render_tifxyz','-v',work+'/volume-cache','--remote-url',source_url,
            '-g','0','--scale','1','-s',work+'/normalized-tifxyz','-n','31','--slice-step','1',
            '--tif-output',work+'/rendered-31','--cache-gb','2','--pyramid','0',
            '--sampling-column-block','128','--chunks-already-staged',
            '--log-path',work+'/vc-render.log'],cpus,threads=len(cpulist))
        progress['render_seconds']=time.monotonic()-started;atomic(progresspath,progress)
    composite=valid=shape=None
    comparison_path=out/'sampling-comparison/comparison.json'
    reference_band=json.loads(comparison_path.read_text()) if comparison_path.exists() else None
    for index in range(31):
        data=np.asarray(Image.open(stackdir/f'{index:02d}.tif'))
        if data.dtype!=np.uint8 or data.ndim!=2 or (shape and data.shape!=shape):raise RuntimeError('Invalid canonical native TIFF stack')
        if shape is None:shape=data.shape;composite=np.zeros(shape,np.uint8);valid=np.zeros(shape,bool)
        if case.get('canonical_render_shape') and list(data.shape)!=case['canonical_render_shape'][1:]:
            raise RuntimeError('Rendered canvas differs from canonical native chunk plan')
        if reference_band:
            reference=np.asarray(Image.open(out/'sampling-comparison/baseline/rendered-31'/f'{index:02d}.tif'))
            y=reference_band['crop_y'];height=reference_band['crop_height']
            if not np.array_equal(data[y:y+height],reference):
                raise RuntimeError('Cached full render differs from existing pinned native reference band')
        # The cache may release its last source copy after publication. Commit
        # every completed TIFF to disk before asserting that consumer is done.
        with (stackdir/f'{index:02d}.tif').open('rb') as stream:os.fsync(stream.fileno())
        valid|=data>0
        if 14<=index<=17:np.maximum(composite,data,out=composite)
    directory_fd=os.open(stackdir,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(directory_fd)
    finally:os.close(directory_fd)
    Image.fromarray(composite).save(out/'middle4.png');Image.fromarray(valid.astype(np.uint8)*255).save(out/'valid.png')
    overview=Image.fromarray(composite);overview.thumbnail((1500,1500));overview.save(out/'overview.png')
    h,w=shape;pitch=float(case['hr_um']);meta=dict(case)
    meta.update(shape=[31,h,w],width=w,height=h,pitch_um=pitch,area_cm2=case['growth_reported_area_cm2'],
        valid_area_cm2=int(valid.sum())*(pitch/10000)**2,flattened_mesh=case['mesh'],geometry='Legacy flatboi50, native UV20 aligned to Z',
        review_status='unreviewed',status='ready',inference_source='canonical_rendered31',
        layers=[dict(id='middle4',name='Middle four layers · MAX',file='middle4.png')],default_layer='middle4',
        reference_depth_count=65,reference_center_index=32,composite_depth_indices=[31,32,33,34],
        composite_rendered31_indices=[14,15,16,17],composite_offsets_voxels=[-1,0,1,2],
        composite_offsets_um=(np.arange(-1,3)*pitch).tolist(),composite_operation='pixelwise MAX',
        center_convention='31-plane center index15 at zero; review14–17 equals reference65 indices31–34',
        raw_pyramid_level=0,source_dtype='uint8',mask_convention='Any nonzero native pixel across canonical 31-plane stack',
        source_volume_url=case['volume_url'],source_revision=VC_IMAGE,ready_at=time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),
        render_measurements={key:value for key,value in progress.items() if key.endswith('_seconds')})
    atomic(out/'review.json',meta);progress['phase']='ready';atomic(progresspath,progress)
    if case.get('native_ct_source_key'):
        try:
            released=cache_call('release',dict(case_id=case['id'],committed_tiffs=31))
            atomic(out/'native-ct-receipt.json',released)
            summary={key:value for key,value in released.items() if key!='keys'}
            summary['receipt']=str((out/'native-ct-receipt.json').relative_to(ROOT))
            case['native_ct_release']=summary;meta['native_ct_release']=summary
            atomic(out/'case.json',case);atomic(out/'review.json',meta)
        except Exception as error:
            print('CT CACHE RELEASE PENDING',case['id'],str(error),flush=True)
    print('SURFACE READY',case['id'],h,w,json.dumps(meta['render_measurements']),flush=True);return meta

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('case_file')
    parser.add_argument('--canonical-child',action='store_true',help='Create a new immutable child of a source case')
    parser.add_argument('--ignore-hold',action='store_true',help='Only for separately allocated render optimizer')
    args=parser.parse_args();case=json.loads(Path(args.case_file).read_text())
    render(canonical_case(case) if args.canonical_child else case,ignore_hold=args.ignore_hold)
