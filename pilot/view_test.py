import sys,os
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
import bpy,bmos as b
from mathutils import Vector
b.register()
c=bpy.context
win=c.window
def override():
    a=next(a for a in win.screen.areas if a.type=='VIEW_3D')
    r=next(r for r in a.regions if r.type=='WINDOW')
    return c.temp_override(window=win,area=a,region=r)
with override():
    reg=c.region
    o=c.object
    path=[(0,0),(reg.width,0),(reg.width,reg.height),(0,reg.height)]
    selected=b.pick(c,o,path)
    assert selected
    index=selected[0]
    pt=o.matrix_world@o.data.vertices[index].co
    xy=b.vu.location_3d_to_region_2d(reg,c.region_data,pt)
    d=b.vu.region_2d_to_vector_3d(reg,c.region_data,xy)
    bpy.ops.mesh.primitive_uv_sphere_add(radius=.25,location=pt-d*.5)
    c.view_layer.update()
    assert index not in b.pick(c,o,path)
    bpy.ops.object.delete()
    c.view_layer.objects.active=o
    o.select_set(True)
    orig={r:getattr(c.space_data,r) for r in b.regions if hasattr(c.space_data,r)}
    assert 'FINISHED' in bpy.ops.bmos.focus()
with override():
    assert c.screen.show_fullscreen and b.active(c) and not c.space_data.show_region_header
    assert 'FINISHED' in bpy.ops.bmos.focus()
with override():
    assert not c.screen.show_fullscreen
    assert all(getattr(c.space_data,r)==v for r,v in orig.items())
    base=c.object.data.vertices[0].co.copy()
    b.remember(c.object,[0])
    bpy.ops.ed.undo_push(message='base')
    assert b.run('up')
    assert c.object.data.vertices[0].co!=base
    bpy.ops.ed.undo_push(message='after')
    assert 'FINISHED' in bpy.ops.ed.undo()
    assert c.object.data.vertices[0].co==base
b.unregister()
print('VIEW DATA PASS')
