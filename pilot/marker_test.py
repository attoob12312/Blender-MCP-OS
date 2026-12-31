"""blender -b --factory-startup --python-exit-code 1 -P marker_test.py"""
import math,time,sys,os,json
from types import SimpleNamespace as NS
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
import bpy,bmos as b
b.register()
c=bpy.context
bpy.ops.object.select_all(action='SELECT')
bpy.ops.object.delete()
a=next(a for a in c.screen.areas if a.type=='VIEW_3D')
r=next(r for r in a.regions if r.type=='WINDOW')
def say(s):
    bpy.ops.bmos.input(prompt=s)
    print(s, b.history[-1])
def ring(i,x):
    u,v,w=b.bar(r)
    b.BMOS_OT_click.invoke(None,c,NS(type='LEFTMOUSE',mouse_region_x=u+16+i*28,mouse_region_y=v+17))
    b.state['path']=[(x*r.width+58*math.cos(k*math.pi/32),r.height*.5+58*math.sin(k*math.pi/32)) for k in range(64)]
    b.BMOS_OT_circle.modal(None,c,NS(type='RIGHTMOUSE',value='RELEASE'))
    print(b.history[-1])
with c.temp_override(area=a,region=r):
    b.state['area']=a.as_pointer()
    ring(1,.30)
    say('红圈生成一个球，向蓝圈前进')
    assert len(c.scene.objects)==0
    ring(2,.70)
    ring(3,.56)
    assert len(b.marks())==3
    b.draw_marks(c,lambda *a:None,lambda *a:None)
    start=b.marks()['红'][0]
    end=b.marks()['蓝'][0]
    def pos(o,f):
        c.scene.frame_set(f)
        return o.matrix_world.translation.copy()
    t=time.perf_counter()
    say('在这个红色的圈里生成一个球，蓝色的圈是它前进的方向')
    print('command_ms',(time.perf_counter()-t)*1000)
    assert len(c.scene.objects)==1
    o=c.object
    for f,pt in [(1,start),(25,(start+end)/2),(49,end)]:
        p=pos(o,f)
        print(f,p,(p-pt).length)
        assert (p-pt).length<.0001
    c.scene.frame_set(1)
    say('绿圈生成一个立方体')
    assert (c.object.location-b.marks()['绿'][0]).length<.0001
    say('从绿圈向蓝圈前进3秒')
    assert (pos(c.object,73)-end).length<.0001
    c.scene.frame_set(1)
    assert b.route(['红','蓝',2,[['cube',0,0,0,1,1,1],['uv_sphere',0,0,1,.8,.8,.8]]])
    root=c.object
    assert len(root.children)==2 and (pos(root,49)-end).length<.0001
    assert not b.route(['红','绿',2,[['exec',0,0,0,1,1,1]]])
    say('清空标记')
    assert not b.marks()
b.unregister()
print('MARKER PASS')
