import json, os, statistics, sys, time
import bpy, numpy as np
sys.path.insert(0, os.path.expanduser("~/workspace/Blender-Pilot-Research/04_Execution_System"))
from example_04_queue_incremental import IncrementalRegionEdit
R={}
def med(fn,reps=9):
    ts=[]
    for _ in range(reps):
        t0=time.perf_counter(); fn(); ts.append(1000*(time.perf_counter()-t0))
    return {"median_ms":round(statistics.median(ts),3),"min_ms":round(min(ts),3),"max_ms":round(max(ts),3)}
for subdiv in (99,315,706,999):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=subdiv,y_subdivisions=subdiv,size=2.0)
    obj=bpy.context.active_object; n=len(obj.data.vertices)
    buf=np.empty(n*3,dtype=np.float32)
    obj.data.attributes["position"].data.foreach_get("vector",buf)
    coords=buf.reshape(-1,3); r=np.hypot(coords[:,0],coords[:,1]); mask=r<0.3
    edit=IncrementalRegionEdit(obj,np.nonzero(mask)[0],np.clip(1-r[mask]/0.3,0,1)**2)
    steps={}
    for label,fn in [("raise",lambda:edit.add_increment(0.1)),("again",lambda:edit.add_increment(0.1)),
                     ("halve_last",edit.halve_last_increment),("restore",edit.restore)]:
        t0=time.perf_counter(); amp=fn(); steps[label]={"amp":round(amp,4),"ms":round(1000*(time.perf_counter()-t0),3)}
    obj.data.attributes["position"].data.foreach_get("vector",buf)
    err=float(np.abs(buf.reshape(-1,3)[edit.indices]-edit.base).max())
    apply_med=med(lambda:edit.apply(0.15))
    # depsgraph after apply (no modifiers)
    edit.apply(0.16); dg=med(lambda:bpy.context.view_layer.update(),reps=5)
    edit.restore()
    R[str(n)]={"affected":int(mask.sum()),"snapshot_bytes":edit.snapshot_bytes,
               "steps":steps,"restore_max_err":err,"apply_attribute_path":apply_med,
               "view_layer_update_after_apply":dg}
    print(n, R[str(n)])
json.dump(R,open(os.path.expanduser("~/workspace/Blender-Pilot-Research/04_Execution_System/benchmark_04c_results.json"),"w"),indent=1)
