# SPDX-License-Identifier: GPL-3.0-or-later
bl_info = dict(name="BMOS • Blender Pilot", author="BMOS", version=(0,1,0),
               blender=(4,3,0), category="3D View", location="3D View • Ctrl Alt Space")
import bpy, blf, gpu, numpy as np
from gpu_extras.batch import batch_for_shader
from bpy_extras import view3d_utils as vu
from bpy.app.handlers import persistent
from pathlib import Path
import re, time, json, hashlib, math
from collections import deque

state = {}
keys = []
history = deque(maxlen=3)
folder = Path.home()/".bmos01"
handle = None

def note(msg):
    history.append(msg)
    for a in getattr(bpy.context.screen,'areas',()):
        if a.type == 'VIEW_3D':
            a.tag_redraw()

def check(ok, msg):
    if not ok:
        raise ValueError(msg)

def target(c):
    o = c.active_object
    check(o and o.type=='MESH' and o.select_get() and c.mode=='OBJECT', '请在物体模式选中网格')
    check(o.data.users==1 and not o.data.shape_keys and not o.library and not o.data.library,
          '仅支持独立、可编辑且无形态键的网格')
    check(not any(m.show_viewport for m in o.modifiers), '请先关闭视口修改器')
    return o

def coords(m):
    a = np.empty((len(m.vertices),3),np.float32)
    m.attributes['position'].data.foreach_get('vector',a.ravel())
    return a

def fingerprint(o,a):
    h=hashlib.blake2b(a,digest_size=16)
    h.update(np.asarray(o.matrix_world).tobytes())
    for data,prop,size in [(o.data.edges,'vertices',2),(o.data.loops,'vertex_index',1),(o.data.polygons,'loop_start',1)]:
        buf=np.empty(len(data)*size,np.int32)
        data.foreach_get(prop,buf)
        h.update(buf)
    return o.as_pointer(),o.data.as_pointer(),h.digest()

def inside(x,y,path):
    hit=np.zeros(x.shape,bool)
    u,v=path[-1]
    for p,q in path:
        if q!=v:
            hit ^= ((y>q)!=(y>v)) & (x < (u-p)*(y-q)/(v-q)+p)
        u,v=p,q
    return hit

def pick(c,o,path):
    reg,rv=c.region,c.region_data
    a=coords(o.data)
    mat=np.asarray(rv.perspective_matrix @ o.matrix_world,dtype=np.float32)
    lo,hi=np.min(path,axis=0),np.max(path,axis=0)
    ids=[]
    tested=0
    normal_matrix=o.matrix_world.to_3x3().inverted().transposed()
    graph=c.evaluated_depsgraph_get()
    eps=max(o.dimensions.length*1e-5,1e-7)
    for start in range(0,len(a),32768):
        clip=a[start:start+32768]@mat[:,:3].T+mat[:,3]
        w=clip[:,3]
        valid=np.flatnonzero((w>0)&(np.abs(clip[:,2])<=w))
        xy=(clip[valid,:2]/w[valid,None]+1)*[reg.width/2,reg.height/2]
        mask=np.flatnonzero(((xy>=lo)&(xy<=hi)).all(axis=1))
        for j in mask[inside(*xy[mask].T,path)]:
            i=int(valid[j]+start)
            tested+=1
            check(tested<=16000,"候选点过多，请缩小范围")
            vert=o.data.vertices[i]
            if vert.hide: continue
            pt=o.matrix_world@vert.co
            eye=vu.region_2d_to_origin_3d(reg,rv,xy[j])
            d=pt-eye
            if d.length<=eps: continue
            ray=d.normalized()
            if (normal_matrix@vert.normal).dot(ray)>=0: continue
            if not c.scene.ray_cast(graph,eye,ray,distance=d.length-eps)[0]:
                ids.append(i)
            check(len(ids)<=6000,'圈选过大，请缩小范围')
    return ids

def remember(o,ids):
    check(len(ids)>0,'未圈中可见顶点')
    a=coords(o.data)
    step=max(o.dimensions.length*0.01,1e-6)
    vec=o.matrix_world.to_3x3().inverted().col[2]*step
    state['patch']=dict(ids=ids,base=a[ids].copy(),delta=np.array(vec),total=0.,last=0.,key=fingerprint(o,a))
    note('已圈选 %d 个点'%len(ids))

def change(c,cmd):
    o=target(c)
    p=state.get('patch')
    check(p,'请先右键拖动画圈')
    a=coords(o.data)
    check(p['key']==fingerprint(o,a),'网格或目标已变化，请重新圈选')
    total,last=p['total'],p['last']
    if cmd=='reset':
        total=last=0.
    elif cmd=='half':
        last*=0.5
        total-=last
    else:
        last={'up':1.,'down':-1.,'again':last}[cmd]
        check(last,'还没有上一次位移')
        total+=last
    check(abs(total)<=10,'累计位移达到限制，请重新圈选')
    ids=p['ids']
    before=a[ids].copy()
    a[ids]=p['base']+total*p['delta']
    check(np.isfinite(a[ids]).all(),'坐标无效')
    m=o.data
    try:
        m.attributes['position'].data.foreach_set('vector',a.ravel())
        m.update()
        key=fingerprint(o,a)
    except Exception:
        a[ids]=before
        m.attributes['position'].data.foreach_set('vector',a.ravel())
        m.update()
        raise
    p.update(key=key,last=last,total=total)
    return '%d 点 · Z %+.2f 步'%(len(ids),total)

aliases={word:op for op,words in {
    'up':'抬高 抬高一点 这里抬高一点 把这里抬高一点 再高一点 上移 up',
    'down':'降低 降低一点 再低一点 下移 down',
    'again':'再来一次 再来 again','half':'减半 退回一半 刚才增加的幅度减半 half',
    'reset':'恢复 恢复最初状态 还原 reset'}.items() for word in words.split()}

class BMOS_OT_change(bpy.types.Operator):
    bl_idname='bmos.change'
    bl_label='BMOS • 局部位移'
    bl_options={'UNDO'}
    cmd:bpy.props.StringProperty()
    def execute(self,c):
        try:
            note(change(c,self.cmd))
            return {'FINISHED'}
        except Exception as e:
            note(str(e))
            return {'CANCELLED'}

def run(cmd):
    return 'FINISHED' in bpy.ops.bmos.change(cmd=cmd)

class BMOS_OT_input(bpy.types.Operator):
    bl_idname='bmos.input'
    bl_label='BMOS'
    prompt:bpy.props.StringProperty(name='指令',options={'SKIP_SAVE'})
    def invoke(self,c,e):
        self.prompt=''
        return c.window_manager.invoke_props_dialog(self,width=360)
    def draw(self,c):
        row=self.layout.row()
        row.activate_init=True
        row.prop(self,'prompt',text='')
    def execute(self,c):
        s=re.sub(r'[，。！？\s]','',self.prompt.lower())
        if s in aliases: run(aliases[s])
        elif s in ('打开工具栏','关闭工具栏'):
            c.space_data.show_region_toolbar=s.startswith('打开')
        elif s in ('开启mcp','关闭mcp'):
            bridge(s.startswith('开启'))
        else: note('可用：抬高、降低、再来一次、减半、恢复')
        return {'FINISHED'}

def active(c):
    return c.area and state.get('area')==c.area.as_pointer()

class BMOS_OT_circle(bpy.types.Operator):
    bl_idname='bmos.circle'
    bl_label='BMOS • 圈选'
    def invoke(self,c,e):
        if not active(c) or c.mode!='OBJECT': return {'PASS_THROUGH'}
        state.pop('patch',None)
        state['path']=[(e.mouse_region_x,e.mouse_region_y)]
        c.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}
    def modal(self,c,e):
        path=state.get('path')
        if not path: return {'CANCELLED'}
        c.area.tag_redraw()
        if e.type in {'ESC','WINDOW_DEACTIVATE'}:
            state.pop('path')
            return {'CANCELLED'}
        if e.type=='MOUSEMOVE':
            pt=(e.mouse_region_x,e.mouse_region_y)
            if math.dist(path[-1],pt)>4: path.append(pt)
        if e.type=='RIGHTMOUSE' and e.value=='RELEASE':
            state.pop('path')
            try:
                check(len(path)>=3,'请按住右键画圈')
                o=target(c)
                remember(o,pick(c,o,path))
            except Exception as exc: note(str(exc))
            return {'FINISHED'}
        return {'RUNNING_MODAL'}

def bar(r):
    return max(4,(r.width-422)//2),28,min(422,r.width-8)

class BMOS_OT_click(bpy.types.Operator):
    bl_idname='bmos.click'
    bl_label='BMOS • 输入'
    def invoke(self,c,e):
        x,y,w=bar(c.region)
        if not active(c) or (e.type=='LEFTMOUSE' and not
           (x<=e.mouse_region_x<=x+w and y<=e.mouse_region_y<=y+38)):
            return {'PASS_THROUGH'}
        bpy.ops.bmos.input('INVOKE_DEFAULT')
        return {'FINISHED'}

def draw():
    c=bpy.context
    if not active(c): return
    x,y,w=bar(c.region)
    shader=gpu.shader.from_builtin('UNIFORM_COLOR')
    def paint(kind,points,color):
        batch=batch_for_shader(shader,kind,{'pos':points})
        shader.bind()
        shader.uniform_float('color',color)
        batch.draw(shader)
    orange=(1.,.25,.035,1.)
    def label(u,v,msg,col):
        blf.position(0,u,v,0)
        blf.size(0,15)
        blf.color(0,*col)
        blf.draw(0,msg)
    gpu.state.blend_set('ALPHA')
    try:
        paint('TRI_FAN',[(x,y),(x+w,y),(x+w,y+38),(x,y+38)],orange)
        label(x+14,y+12,'BMOS   /   输入指令     ·     右键画圈     ·     Ctrl Enter',(.05,.02,.01,1))
        for j,line in enumerate(reversed(history)):
            label(x+4,y+52+j*21,line[:48],(1,1,1,1-j*.22))
        if state.get('path'):
            paint('LINE_STRIP',state['path']+[state['path'][0]],orange)
        p=state.get('patch')
        o=c.active_object
        if p and o and o.as_pointer()==p['key'][0] and c.mode=='OBJECT':
            pts=p['base']+p['total']*p['delta']
            from mathutils import Vector
            dots=[vu.location_3d_to_region_2d(c.region,c.region_data,o.matrix_world@Vector(v)) for v in pts[::max(1,len(pts)//600)]]
            dots=[d for d in dots if d is not None]
            if dots:
                gpu.state.point_size_set(3)
                paint('POINTS',dots,orange)
    finally:
        gpu.state.point_size_set(1)
        gpu.state.blend_set('NONE')

def poll_bridge():
    if not state.get('mcp'): return None
    req=folder/'request'
    if not req.is_file(): return .1
    try:
        data=json.loads(req.read_bytes()[:1024])
        req.unlink()
        check(abs(time.time()-data['time'])<2,'expired')
        cmd=data['cmd']
        check(cmd in set(aliases.values())|{'status'},'unknown')
        if not any(a.as_pointer()==state.get('area') for a in getattr(bpy.context.screen,'areas',())):
            raise ValueError('BMOS 画布未激活')
        if cmd=='status':
            result={'points':len(state.get('patch',{}).get('ids',[]))}
        else:
            result={'ok':run(cmd),'message':history[-1]}
        tmp=folder/'out.tmp'
        tmp.write_text(json.dumps(dict(id=data['id'],result=result)))
        tmp.replace(folder/'reply')
    except Exception as exc:
        note('MCP: '+str(exc))
    return .1

def bridge(on):
    state['mcp']=False
    if bpy.app.timers.is_registered(poll_bridge):
        bpy.app.timers.unregister(poll_bridge)
    if on:
        folder.mkdir(mode=0o700,exist_ok=True)
        (folder/'request').unlink(missing_ok=True)
        state['mcp']=True
        bpy.app.timers.register(poll_bridge,first_interval=.1)
    note('MCP ON' if on else 'MCP OFF')

regions=('show_region_toolbar','show_region_ui','show_region_header','show_region_tool_header','show_region_hud')
def leave(c):
    if state.get('mcp'): bridge(False)
    for name,val in state.get('regions',{}).items():
        setattr(c.space_data,name,val)
    full=state.get('full')
    state.clear()
    history.clear()
    if full and c.screen.show_fullscreen:
        bpy.ops.screen.screen_full_area(use_hide_panels=True)

class BMOS_OT_focus(bpy.types.Operator):
    bl_idname='bmos.focus'
    bl_label='BMOS • 切换画布'
    @classmethod
    def poll(cls,c):
        return c.area and c.area.type=='VIEW_3D'
    def execute(self,c):
        if active(c):
            leave(c)
            return {'FINISHED'}
        if state.get('area'):
            if any(a.as_pointer()==state['area'] for a in c.screen.areas):
                return {'CANCELLED'}
            if state.get('mcp'): bridge(False)
            state.clear()
        win=c.window
        sp=c.space_data
        old={r:getattr(sp,r) for r in regions if hasattr(sp,r)}
        full=not c.screen.show_fullscreen
        if full:
            if 'FINISHED' not in bpy.ops.screen.screen_full_area(use_hide_panels=True):
                return {'CANCELLED'}
        area=next(a for a in win.screen.areas if a.type=='VIEW_3D' and a.spaces.active==sp)
        state.update(area=area.as_pointer(),regions=old,full=full)
        for r in old: setattr(sp,r,False)
        history.clear()
        area.tag_redraw()
        return {'FINISHED'}

@persistent
def clear_patch(*args):
    state.pop('patch',None)

@persistent
def loaded(*args):
    state.clear()
    history.clear()

classes=(BMOS_OT_change,BMOS_OT_input,BMOS_OT_click,BMOS_OT_circle,BMOS_OT_focus)
hooks=((bpy.app.handlers.undo_post,clear_patch),(bpy.app.handlers.redo_post,clear_patch),(bpy.app.handlers.load_post,loaded))
def register():
    global handle
    for cls in classes: bpy.utils.register_class(cls)
    for lst,fn in hooks: lst.append(fn)
    if bpy.app.background: return
    handle=bpy.types.SpaceView3D.draw_handler_add(draw,(),'WINDOW','POST_PIXEL')
    km=bpy.context.window_manager.keyconfigs.addon.keymaps.new(name='3D View',space_type='VIEW_3D')
    for op,key,ctrl,alt in [('focus','SPACE',True,True),('circle','RIGHTMOUSE',False,False),
                            ('click','LEFTMOUSE',False,False),('click','RET',True,False)]:
        item=km.keymap_items.new('bmos.'+op,key,'PRESS',ctrl=ctrl,alt=alt,head=True)
        keys.append((km,item))

def unregister():
    global handle
    if active(bpy.context): leave(bpy.context)
    if bpy.app.timers.is_registered(poll_bridge): bpy.app.timers.unregister(poll_bridge)
    loaded()
    if handle:
        bpy.types.SpaceView3D.draw_handler_remove(handle,'WINDOW')
        handle=None
    for km,item in keys: km.keymap_items.remove(item)
    keys.clear()
    for lst,fn in hooks: lst.remove(fn)
    for cls in reversed(classes): bpy.utils.unregister_class(cls)
