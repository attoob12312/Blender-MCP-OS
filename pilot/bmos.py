# SPDX-License-Identifier: GPL-3.0-or-later
bl_info = dict(name="BMOS • Blender Pilot", author="BMOS", version=(0,4,1),
               blender=(4,3,0), category="3D View", location="3D View • Ctrl Enter")
import sys

def ai_request(cfg, text, key):
    import json, urllib.request as url
    from urllib.parse import urlsplit
    from urllib.error import HTTPError

    class NoRedirect(url.HTTPRedirectHandler):
        def redirect_request(self,*args):
            return None

    opener=url.build_opener(url.ProxyHandler({}),NoRedirect())
    def send(base,path,payload=None):
        u=urlsplit(base)
        local=u.hostname in ('localhost','127.0.0.1','::1')
        if not (u.scheme=='https' or (local and u.scheme=='http')) or not u.hostname or u.username or u.query or u.fragment:
            raise ValueError('请填写本机 HTTP 或 HTTPS 接口根地址')
        headers={'Content-Type':'application/json'}
        if key: headers['Authorization']='Bearer '+key
        body=json.dumps(payload).encode() if payload else None
        req=url.Request(base.rstrip('/')+path,body,headers)
        with opener.open(req,timeout=25 if body else 3) as response:
            return json.loads(response.read(1048576))

    if cfg['mode']=='LOCAL':
        key=''
        for base in ['http://127.0.0.1:11434/v1','http://127.0.0.1:1234/v1']:
            try:
                models=send(base,'/models')['data']
                model=next(m['id'] for m in models if not any(t in m['id'].lower() for t in ['embed','rerank']))
                break
            except Exception:
                continue
        else: return {'error':'没找到模型，请启动 Ollama 或 LM Studio 本地服务'}
    else:
        base,model=cfg['base'],cfg['model']
        if not model: return {'error':'请填写模型 ID'}
    system=('将圈选区域的编辑要求归类，仅返回一个英文词。up 沿世界Z轴向上一步，down 向下一步，'
            'again 重复上次，half 上次位移减半，reset 恢复圈选初始位置。'
            '其他任务、问题、否定、歧义、指定距离或组合操作一律 unknown。')
    if cfg.get('choices'):
        system=('仅输出JSON数组 [动作ID,数字]。可选 '+cfg['choices']+
                '。subsurf 指视口细分等级，其他为创建。须有明确数字。拒绝否定、疑问、组合或不符的请求，返回 []。')
    if cfg.get('markers'):
        system=('仅输出JSON数组 [起点颜色,终点颜色,秒数,部件数组]。可用颜色单字:'+cfg['markers']+
                '。无运动终点填空字符串，默认2秒。部件为[形状,x,y,z,宽,深,高]，形状限cube,uv_sphere,ico_sphere,cylinder,cone,plane,circle。'
                '围绕起点用相对坐标拼成一个模型，Z向上，最多24件，单件中心必须0,0,0。移动已有物体部件填[]。不支持的要求、否定、疑问返回[]。')
    payload=dict(model=model,stream=False,messages=[dict(role='system',content=system),
                 dict(role='user',content=text or '往上抬一步')])
    try:
        out=send(base,'/chat/completions',payload)
    except HTTPError as e:
        return {'error':'HTTP %s · 请检查密钥、模型和地址'%e.code}
    cmd=out['choices'][0]['message']['content'].strip().lower()
    if not text and cmd!='up': return {'error':'模型未通过指令测试，请换用对话模型'}
    return dict(cmd=cmd,model=model,base=base)

if __name__=='__main__' and '--bmos-worker' in sys.argv:
    import json
    try: result=ai_request(*json.load(sys.stdin.buffer))
    except Exception: result={'error':'连接失败，请检查服务、地址和网络'}
    print(json.dumps(result))
    sys.exit(0)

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
    if job: stop_ai()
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

# Local operator index follows Muse's idname/label schema, resolved against installed RNA.
from functools import lru_cache

shapes={
    'cube':('立方体|方块|正方体','size','边长'),
    'plane':('平面','size','边长'),
    'uv_sphere':('uv球体|uv球|球体|球','radius','半径'),
    'ico_sphere':('棱角球|二十面球','radius','半径'),
    'cylinder':('圆柱体|圆柱','radius','半径'),
    'cone':('圆锥体|圆锥','radius1','半径'),
    'circle':('圆环线|圆形','radius','半径'),
}
native={k:'mesh.primitive_'+k+'_add' for k in shapes}
native['subsurf']='object.modifier_add'
digits=str.maketrans('零一二两三四五六七八九','01223456789')

@lru_cache(maxsize=1)
def index():
    rows=[]
    for cat in dir(bpy.ops):
        if cat=='bmos': continue
        group=getattr(bpy.ops,cat)
        for name in dir(group):
            try:
                rna=getattr(group,name).get_rna_type()
                rows.append((cat+'.'+name,rna.name))
            except (AttributeError,RuntimeError): pass
    return rows

def lookup(text):
    q=text.strip().lower().replace(' ','_')
    if not q: return []
    intent=[k for k,(names,_,_) in shapes.items() if q==k or q in names.split('|')]
    if q in ('细分','表面细分','细分曲面','subsurf'): intent.append('subsurf')
    matches=[]
    for ident,label in index():
        if ident in [native[k] for k in intent] or q in ident or q in label.lower().replace(' ','_'):
            matches.append(dict(idname=ident,label=label))
            if len(matches)==4: break
    for k in intent:
        for row in matches:
            if row['idname']==native[k]: row['cmd']=k
    return matches

@lru_cache(maxsize=256)
def parse_native(s,scale_length=1.0):
    s=s.translate(digits)
    m=re.fullmatch(r'(?:请|帮我|请帮我)?(?:给|为)?(?:这个|当前|选中|选中的)?(?:模型|物体|对象|它)?(?:添加|加上|加|设置|设为|使用|做)?(?:1个)?(?:(\d+)级(?:的)?(?:表面细分|细分曲面|细分)|(?:表面细分|细分曲面|细分)(?:改为|设为|到)?(\d+)级)',s)
    if m: return 'subsurf',int(m[1] or m[2])
    for k,(names,prop,unit) in shapes.items():
        m=re.fullmatch(r'(?:请|帮我|请帮我)?(?:创建|新建|添加|生成|放置|做)(?:1个|个)?(?:'+unit+r'(?:为)?(\d+(?:\.\d+)?)(米|m|cm|厘米|mm|毫米)?(?:的)?)?(?:'+names+r')',s)
        if m:
            value=float(m[1]) if m[1] else (2 if prop=='size' else 1)
            scale={'厘米':.01,'cm':.01,'毫米':.001,'mm':.001}.get(m[2],1)
            return k,value*scale/(scale_length if m[2] else 1)
    return None

def context_key(c):
    o=c.active_object
    return (c.scene.as_pointer(),c.mode,o.as_pointer() if o else None,
            tuple(c.scene.cursor.location),tuple(sorted(x.as_pointer() for x in c.selected_objects)))

def apply_native(c,cmd,value):
    check(c.mode=='OBJECT','请切到物体模式')
    check(cmd in native and type(value) in (float,int) and math.isfinite(value),'参数无效')
    if cmd=='subsurf':
        o=c.active_object
        check(o and o.type=='MESH' and o.select_get() and o.is_editable,'请选中可编辑网格')
        check(value in (1,2,3,4),'细分仅支持 1–4 级')
        mods=[m for m in o.modifiers if m.type=='SUBSURF']
        check(len(mods)<=1,'存在多个细分修改器，无法确定目标')
        check(not any(m.show_viewport and m.type!='SUBSURF' for m in o.modifiers),'请先关闭其他视口修改器')
        check(max(len(o.data.loops),len(o.data.vertices))*4**(int(value)-1)<=1500000,'预计细分过密，请降低等级')
        mod=mods[0] if mods else o.modifiers.new('BMOS Subdivision','SUBSURF')
        old=mod.levels
        try:
            check(mod.show_viewport,'现有细分已隐藏')
            mod.levels=int(value)
            check(mod.levels==value,'细分等级回读失败')
        except Exception:
            if mods: mod.levels=old
            else: o.modifiers.remove(mod)
            raise
        return '视口细分 · %d 级'%mod.levels
    check(.00001<=value<=10000,'尺寸超出范围')
    prop=shapes[cmd][1]
    op=getattr(bpy.ops.mesh,native[cmd].split('.')[1])
    check(op.poll() and prop in op.get_rna_type().properties,'当前版本或上下文不支持')
    old=c.active_object
    check('FINISHED' in op(**{prop:value,'enter_editmode':False,'location':tuple(c.scene.cursor.location)}),'创建失败')
    obj=c.active_object
    check(obj and obj!=old and obj.type=='MESH' and len(obj.data.vertices)>0,'创建结果待核对')
    return '已创建 · '+obj.name

class BMOS_OT_native(bpy.types.Operator):
    bl_idname='bmos.native'
    bl_label='BMOS • 原生指令'
    bl_options={'UNDO'}
    cmd:bpy.props.StringProperty()
    value:bpy.props.FloatProperty()
    def execute(self,c):
        try:
            msg=apply_native(c,self.cmd,self.value)
            state.pop('patch',None)
            note(msg)
            return {'FINISHED'}
        except Exception as e:
            note(str(e))
            return {'CANCELLED'}

def direct(cmd,value):
    if job: stop_ai()
    if type(value) not in (int,float) or not (0<value<=10000):
        note('参数无效')
        return False
    return 'FINISHED' in bpy.ops.bmos.native(cmd=cmd,value=value)

def candidates(s):
    if re.search('细分|subdiv|subsurf',s): return ['subsurf']
    return [k for k,(names,_,_) in shapes.items() if re.search(names+'|'+k,s)][:3] if re.search('创建|生成|加个|做个|新建|放个|create|add',s) else []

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
    if job: stop_ai()
    return 'FINISHED' in bpy.ops.bmos.change(cmd=cmd)

import subprocess, shutil, os

ai={}
job={}
settings_file=folder/'ai.json'

def saved():
    try:
        cfg=json.loads(settings_file.read_text(encoding='utf8'))
        if cfg.get('mode') in ('LOCAL','CUSTOM') and all(isinstance(cfg.get(k),str) for k in ('base','model')):
            return cfg
    except Exception: pass
    return dict(mode='LOCAL',base='',model='')

def stop_ai():
    if bpy.app.timers.is_registered(collect): bpy.app.timers.unregister(collect)
    proc=job.get('proc')
    if proc:
        if proc.poll() is None: proc.kill()
        proc.communicate()
    job.clear()

def start_ai(cfg,text='',key=''):
    if cfg['mode']=='CUSTOM' and not getattr(bpy.app,'online_access',True):
        if not cfg.get('base','').startswith(('http://127.0.0.1:','http://localhost:')):
            note('请先允许 Blender 联网，或使用本地服务')
            return
    if job:
        note('AI 忙，可输入「取消」')
        return
    opts=candidates(text.lower()) if text else []
    spatial=bool(text and re.search(r'[红蓝绿]色?的?圆?圈',text))
    if spatial: opts=['@marks']
    if not spatial and opts and re.search(r'厘米|毫米|米|[0-9]\s*(cm|mm|m)\b',text.lower()):
        note('请用“创建一个半径两米的球”这样的尺寸格式')
        return
    if text and not opts and not state.get('patch'):
        note('请先在模型上右键画圈')
        return
    exe=Path(sys.prefix)/('bin/python.exe' if os.name=='nt' else 'bin/python%d.%d'%sys.version_info[:2])
    if not exe.is_file(): exe=shutil.which('python3') or shutil.which('python')
    if not exe:
        note('未找到 Python，仍可离线操作')
        return
    try:
        proc=subprocess.Popen([str(exe),'-I',str(Path(__file__).resolve()),'--bmos-worker'],
             stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
             creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        job.update(proc=proc,patch=state.get('patch'),area=state.get('area'),deadline=time.monotonic()+35,
                   cfg=cfg,key=key,text=text,opts=opts,context=context_key(bpy.context))
        if spatial:
            cfg=dict(cfg,markers=''.join(marks()))
        elif opts:
            cfg=dict(cfg,choices=','.join(k+':'+(shapes[k][2] if k in shapes else '等级') for k in opts))
        proc.stdin.write(json.dumps([cfg,text,key],ensure_ascii=False).encode('utf8'))
        proc.stdin.close()
        proc.stdin=None
        bpy.app.timers.register(collect,first_interval=.08)
        note('AI 正在理解…' if text else '正在测试连接…')
    except Exception:
        stop_ai()
        note('AI 启动失败，仍可离线操作')

def collect():
    if not job: return None
    proc=job['proc']
    if proc.poll() is None:
        if time.monotonic()<job['deadline']: return .08
        proc.kill()
        proc.communicate()
        job.clear()
        note('AI 超时，仍可离线操作')
        return None
    j=job.copy()
    job.clear()
    try:
        data=json.loads(proc.communicate()[0])
        if 'error' in data:
            note(data['error'])
        elif not j['text']:
            ai.update(cfg=j['cfg'],key=j['key'],model=data['model'])
            try:
                folder.mkdir(mode=0o700,exist_ok=True)
                settings_file.write_text(json.dumps(j['cfg']),encoding='utf8')
            except OSError: note('设置只在本次会话生效')
            note('AI 已连接 · '+data['model'][:30])
        elif j['patch'] is not state.get('patch') or j['area']!=state.get('area') or not any(
             a.as_pointer()==j['area'] for a in getattr(bpy.context.screen,'areas',())):
            note('目标已改变，忽略旧回复')
        elif j['context']!=context_key(bpy.context):
            note('操作对象变化，忽略回复')
        elif j['opts']==['@marks']:
            plan=json.loads(data['cmd'])
            if isinstance(plan,list) and len(plan)==4 and all(not k or k in j['text'] for k in plan[:2]):
                route(plan)
            else: note('未得到有效的标记指令')
        elif j['opts']:
            plan=json.loads(data['cmd'])
            if isinstance(plan,list) and len(plan)==2 and plan[0] in j['opts']:
                direct(*plan)
            else: note('指令不明确，未执行')
        elif data['cmd'] in {'up','down','again','half','reset'}:
            run(data['cmd'])
        else: note('暂不支持该操作，模型未改动')
    except Exception:
        note('AI 回复无效，仍可离线操作')
    return None

class BMOS_OT_connect(bpy.types.Operator):
    bl_idname='bmos.connect'
    bl_label='连接 AI'
    mode:bpy.props.EnumProperty(items=[('LOCAL','自动找本机模型',''),('CUSTOM','自定义接口','')])
    base:bpy.props.StringProperty(name='地址',maxlen=256)
    model:bpy.props.StringProperty(name='模型 ID',maxlen=128)
    token:bpy.props.StringProperty(name='密钥',subtype='PASSWORD',options={'SKIP_SAVE','HIDDEN'},maxlen=512)
    def invoke(self,c,e):
        cfg=saved()
        self.mode,self.base,self.model,self.token=cfg['mode'],cfg['base'],cfg['model'],''
        return c.window_manager.invoke_props_dialog(self,width=390,confirm_text='测试并连接')
    def draw(self,c):
        ui=self.layout
        ui.prop(self,'mode',expand=True)
        if self.mode=='CUSTOM':
            for field in ('base','model','token'): ui.prop(self,field)
            ui.label(text='兼容 Chat Completions，地址通常以 /v1 结尾')
            ui.label(text='仅向该服务发送陌生指令，密钥本次有效')
        else:
            ui.label(text='自动查找 Ollama 或 LM Studio，需已启动服务')
        ui.label(text='输入「断开AI」回到离线模式')
    def execute(self,c):
        cfg=dict(mode=self.mode,base=self.base.strip() if self.mode=='CUSTOM' else '',
                 model=self.model.strip() if self.mode=='CUSTOM' else '')
        secret=self.token.strip() if self.mode=='CUSTOM' else ''
        self.token=''
        stop_ai()
        ai.clear()
        start_ai(cfg,key=secret)
        return {'FINISHED'}

from mathutils import Vector
pens={'橙':(1,.26,.02,1),'红':(1,.045,.05,1),'蓝':(.04,.32,1,1),'绿':(.06,.85,.27,1)}
names={'橙':'网格','红':'起点','蓝':'方向','绿':'标记'}
def pen():
    return state.get('pen','橙')

def choose(k):
    state['pen']=k
    note(k+'色 · '+names[k]+' · 右键拖动画圈')

def marks():
    if state.get('scene_id')!=bpy.context.scene.as_pointer():
        state['scene_id']=bpy.context.scene.as_pointer()
        state['marks']={}
        state.pop('plane',None)
    return state.setdefault('marks',{})

def anchor(c,path):
    from mathutils.geometry import intersect_line_plane
    points=marks()
    xy=np.asarray(path)
    lo,hi=xy.min(axis=0),xy.max(axis=0)
    check(min(hi-lo)>9,'请画一个更大的圈')
    rv=c.region_data
    plane=state.get('plane') or (c.scene.cursor.location.copy(),rv.view_rotation@Vector((0,0,1)))
    def project(pos):
        eye=vu.region_2d_to_origin_3d(c.region,rv,pos)
        ray=vu.region_2d_to_vector_3d(c.region,rv,pos)
        check(abs(ray.dot(plane[1]))>.04,'视角过斜，请转回或清空标记')
        pt=intersect_line_plane(eye,eye+ray,*plane)
        check(pt is not None and (pt-eye).dot(ray)>0,'该位置不可见')
        return pt
    center=project((lo+hi)/2)
    line=[project(p) for p in path[::max(1,len(path)//96)]]
    if job: stop_ai()
    state['plane']=plane
    points[pen()]=(center,line)
    note(pen()+'圈已定位 · 同色重画可替换')

def draw_marks(c,paint,label):
    def screen(v):
        return vu.location_3d_to_region_2d(c.region,c.region_data,v)
    for k,(center,path) in marks().items():
        pts=[screen(v) for v in path]
        mid=screen(center)
        if mid is None or any(v is None for v in pts): continue
        paint('LINE_STRIP',pts+[pts[0]],pens[k])
        label(mid.x-8,mid.y,k,pens[k])

def marker_input(s):
    m=re.fullmatch(r'(?:切换到|换成|画笔|切换|用)?([红蓝绿橙])色?(?:画笔|圈|笔)?',s)
    if m:
        choose(m[1])
        return True
    if s in ('清空标记','清除标记','清空圈','清除所有圈'):
        if job: stop_ai()
        marks().clear()
        state.pop('plane',None)
        note('彩圈已清空')
        return True
    return False

def route_text(s):
    # Local phrases carry color references, never the polygon or scene data.
    t=re.sub('([红蓝绿])色?(?:的)?(?:圆)?圈',r'\1圈',s)
    t=re.sub('(?:这个|那个|这一个|请帮我|帮我|请|然后|并且|并|再让它|让它)','',t)
    secs=re.search(r'([0-9]+)秒',t.translate(digits))
    duration=int(secs[1]) if secs else 2
    if secs: t=re.sub(r'[0-9一二两三四五六七八九]+秒(?:内)?','',t)
    m=re.fullmatch(r'(?:在|从)?([红蓝绿])圈(?:里|内|中|里面|这里)?(.+)',t)
    if not m: return
    start,tail=m.groups()
    dest=''
    end=re.search(r'(?:向|朝|往|移到|移动到|走到|到|去|朝着|沿着|飞到)?([红蓝绿])圈(?:是它的前进方向|是它前进的方向|是前进方向|方向|为方向|的方向)?(?:前进|移动|走|飞|运动|过去|移动过去)?$',tail)
    if end:
        dest=end[1]
        tail=tail[:end.start()]
    if tail in ('','出发','开始','出发后') and dest: return [start,dest,duration,[]]
    plan=parse_native(tail,bpy.context.scene.unit_settings.scale_length)
    if plan and plan[0] in shapes:
        k,v=plan
        size=v if shapes[k][1]=='size' else 2*v
        return [start,dest,duration,[[k,0,0,0,size,size,2 if k in ('cylinder','cone') else size]]]

def create_batch(c,plan):
    check(c.mode=='OBJECT','请切换到物体模式')
    start,end,secs,parts=plan
    pts=marks()
    check(start in pts and (not end or end in pts),'请先画对应颜色的圈')
    check(type(secs) in (float,int) and 0.1<=secs<=60,'时长范围 0.1–60 秒')
    check(isinstance(parts,list) and len(parts)<=48,'最多 48 个部件')
    src=pts[start][0]
    if end:
        dst=pts[end][0]
        check((src-dst).length>1e-5,'起点和方向重合')
    for row in parts:
        check(isinstance(row,list) and len(row)==7 and row[0] in shapes,'部件格式不支持')
        check(all(type(v) in (float,int) and abs(v)<=10000 for v in row[1:]) and min(row[4:])>=.0001,'尺寸或位置无效')
    scene=c.scene
    frame=scene.frame_current
    last=frame+max(1,round(secs*scene.render.fps/scene.render.fps_base))
    check(not end or last<=scene.frame_end,'动画超出时间轴，请回到起始帧')
    old=c.active_object
    selected=list(c.selected_objects)
    created=[]
    root=None
    before=None
    try:
        if parts:
            if len(parts)>1:
                root=bpy.data.objects.new('BMOS',None)
                c.collection.objects.link(root)
                created.append(root)
                root.location=src
            for k,x,y,z,w,d,h in parts:
                op=getattr(bpy.ops.mesh,native[k].split('.')[1])
                dim={shapes[k][1]:2.0 if shapes[k][1]=='size' else 1.0}
                if k in ('cone','cylinder'): dim['depth']=2.
                check(op.poll() and 'FINISHED' in op(enter_editmode=False,location=tuple(src),align='WORLD',**dim),'创建失败')
                obj=c.active_object
                created.append(obj)
                if root is None:
                    root=obj
                    check((x,y,z)==(0,0,0),'单体需要以圈心为原点')
                else:
                    obj.parent=root
                    obj.location=(x,y,z)
                obj.scale=(w/2,d/2,h/2)
        else:
            root=old
            check(end and root and root.select_get() and root.is_editable and root.type in ('MESH','EMPTY') and not root.parent and not root.constraints and not root.animation_data and not any(root.lock_location) and not root.delta_location.length,'请选择未绑定、无动画的独立物体')
            before=root.location.copy()
            root.location=src
        if end:
            check(root.keyframe_insert(data_path='location',frame=frame),'起点写入失败')
            root.location=dst
            check(root.keyframe_insert(data_path='location',frame=last),'终点写入失败')
            root.location=src
        for o in c.selected_objects: o.select_set(False)
        root.select_set(True)
        c.view_layer.objects.active=root
        c.view_layer.update()
        check((root.location-src).length<.001,'起点验证失败')
    except Exception:
        if before is not None:
            root.animation_data_clear()
            root.location=before
        for obj in reversed(created):
            mesh=obj.data
            bpy.data.objects.remove(obj,do_unlink=True)
            if mesh and not mesh.users: bpy.data.meshes.remove(mesh)
        for obj in selected: obj.select_set(True)
        c.view_layer.objects.active=old
        raise
    state.pop('patch',None)
    note(start+'圈'+(' → '+end+'圈 · %d–%d 帧 · 空格播放'%(frame,last) if end else ' · 已生成'))

class BMOS_OT_route(bpy.types.Operator):
    bl_idname='bmos.route'
    bl_label='BMOS • 按标记执行'
    bl_options={'UNDO'}
    payload:bpy.props.StringProperty(options={'SKIP_SAVE'})
    def execute(self,c):
        try:
            create_batch(c,json.loads(self.payload))
            return {'FINISHED'}
        except Exception as exc:
            note(str(exc))
            return {'CANCELLED'}

def route(plan):
    if job: stop_ai()
    return 'FINISHED' in bpy.ops.bmos.route(payload=json.dumps(plan))

class BMOS_OT_input(bpy.types.Operator):
    bl_idname='bmos.input'
    bl_label='BMOS 输入指令'
    prompt:bpy.props.StringProperty(name='指令',options={'SKIP_SAVE'})
    def invoke(self,c,e):
        self.prompt=''
        return c.window_manager.invoke_props_dialog(self,width=420,confirm_text='执行')
    def draw(self,c):
        row=self.layout.row()
        row.activate_init=True
        row.prop(self,'prompt',text='')
        if history: self.layout.label(text=history[-1][:36])
        if not active(c): self.layout.label(text='彩圈画布  Ctrl F7    ·    输入指令  Ctrl Enter')
    def execute(self,c):
        s=re.sub(r'[，。！？\s]','',self.prompt.lower())
        if any(ch in self.prompt for ch in '?？') or re.search('不要|别给|取消操作|能否|可不可以|能不能|是否|不想',s):
            note('疑问或否定，没有执行')
            return {'CANCELLED'}
        if not s: return {'CANCELLED'}
        if s in ('连接ai','设置ai'):
            bpy.ops.bmos.connect('INVOKE_DEFAULT')
        elif s in ('取消','断开ai'):
            stop_ai()
            if s=='断开ai':
                ai.clear()
                settings_file.unlink(missing_ok=True)
            note('已断开 AI' if s=='断开ai' else '已取消等待')
        elif marker_input(s): pass
        elif re.search(r'[红蓝绿]色?的?圆?圈',s):
            plan=route_text(s)
            if plan: route(plan)
            elif ai and marks(): start_ai(ai['cfg'],self.prompt.strip(),ai['key'])
            else: note('试试：红圈生成一个球，向蓝圈前进')
        elif s.startswith('查操作'):
            hits=lookup(s[3:])
            note(' · '.join(r['idname'] for r in hits) or '未找到操作')
        elif s in aliases: run(aliases[s])
        elif (plan:=parse_native(s,c.scene.unit_settings.scale_length)): direct(*plan)
        elif s in ('打开工具栏','关闭工具栏'):
            c.space_data.show_region_toolbar=s.startswith('打开')
        elif s in ('开启mcp','关闭mcp'):
            bridge(s.startswith('开启'))
        elif ai: start_ai(ai['cfg'],self.prompt.strip(),ai['key'])
        else: note('可用：抬高、降低、再来一次、减半、恢复')
        return {'FINISHED'}

def active(c):
    return c.area and state.get('area')==c.area.as_pointer()

class BMOS_OT_circle(bpy.types.Operator):
    bl_idname='bmos.circle'
    bl_label='BMOS • 圈选'
    def invoke(self,c,e):
        if not active(c) or c.mode!='OBJECT': return {'PASS_THROUGH'}
        if pen()=='橙': state.pop('patch',None)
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
                if pen()!='橙': anchor(c,path)
                else:
                    o=target(c)
                    remember(o,pick(c,o,path))
            except Exception as exc: note(str(exc))
            return {'FINISHED'}
        return {'RUNNING_MODAL'}

def bar(r):
    return max(4,(r.width-422)//2),28,min(422,r.width-8)

class BMOS_OT_click(bpy.types.Operator):
    bl_idname='bmos.click'
    bl_label='BMOS • 点击悬浮条'
    bl_options={'INTERNAL'}
    def invoke(self,c,e):
        x,y,w=bar(c.region)
        if not active(c) or (e.type=='LEFTMOUSE' and not
           (x<=e.mouse_region_x<=x+w and y<=e.mouse_region_y<=y+38)):
            return {'PASS_THROUGH'}
        if e.type=='LEFTMOUSE' and e.mouse_region_x<x+112:
            choose(list(pens)[int((e.mouse_region_x-x)//28)])
        elif e.type=='LEFTMOUSE' and e.mouse_region_x>=x+w-106:
            bpy.ops.bmos.connect('INVOKE_DEFAULT')
        else: bpy.ops.bmos.input('INVOKE_DEFAULT')
        return {'FINISHED'}

def draw():
    c=bpy.context
    if not active(c): return
    x,y,w=bar(c.region)
    shader=gpu.shader.from_builtin('UNIFORM_COLOR')
    def paint(kind,points,color):
        if kind=='TRI_FAN':
            points=[points[j] for i in range(1,len(points)-1) for j in (0,i,i+1)]
            kind='TRIS'
        batch=batch_for_shader(shader,kind,{'pos':[(v[0],v[1],0.) for v in points]})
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
        draw_marks(c,paint,label)
        paint('TRI_FAN',[(x,y),(x+w,y),(x+w,y+38),(x,y+38)],orange)
        paint('TRI_FAN',[(x+w-106,y+3),(x+w-3,y+3),(x+w-3,y+35),(x+w-106,y+35)],(.12,.05,.02,1))
        for i,(k,col) in enumerate(pens.items()):
            u=x+16+i*28
            for radius,tint in [(12,(1,1,1,1) if k==pen() else (.13,.05,.02,1)),(9,col)]:
                paint('TRI_FAN',[(u+radius*math.cos(j*math.pi/10),y+19+radius*math.sin(j*math.pi/10)) for j in range(20)],tint)
        if w>280: label(x+122,y+12,pen()+' · '+names[pen()]+('   /   输入指令' if w>385 else ''),(.05,.02,.01,1))
        label(x+w-90,y+12,'等待中…' if job else ('AI 已连接' if ai else '连接 AI'),(1,.85,.6,1))
        for j,line in enumerate(reversed(history)):
            label(x+4,y+52+j*21,line[:48],(1,1,1,1-j*.22))
        if state.get('path'):
            paint('LINE_STRIP',state['path']+[state['path'][0]],pens[pen()])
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
        check(cmd in set(aliases.values())|set(native)|{'status','find','route'},'unknown')
        if not any(a.as_pointer()==state.get('area') for a in getattr(bpy.context.screen,'areas',())):
            raise ValueError('BMOS 画布未激活')
        if cmd=='find':
            result={'matches':lookup(str(data.get('query',''))[:80])}
        elif cmd in native:
            result={'ok':direct(cmd,data.get('value')),'message':history[-1]}
        elif cmd=='status':
            result={'points':len(state.get('patch',{}).get('ids',[])),
                    'markers':{k:[round(v,4) for v in p[0]] for k,p in marks().items()}}
        elif cmd=='route':
            result={'ok':route(route_text(data['query'].replace('，','').replace(' ','')) or []),'message':history[-1]}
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
    if job: stop_ai()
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
        views=[a for a in win.screen.areas if a.type=='VIEW_3D']
        area=next((a for a in views if a.spaces.active==sp),None)
        if area is None and len(views)==1: area=views[0]
        if area is None:
            self.report({'WARNING'},'未能定位视口，按 Ctrl Enter 输入')
            return {'CANCELLED'}
        sp=area.spaces.active
        state.update(area=area.as_pointer(),regions=old,full=full,pen='红')
        for r in old: setattr(sp,r,False)
        history.clear()
        if not ai and settings_file.is_file() and saved()['mode']=='LOCAL':
            start_ai(saved())
        area.tag_redraw()
        return {'FINISHED'}

@persistent
def clear_patch(*args):
    state.pop('patch',None)

@persistent
def loaded(*args):
    if job: stop_ai()
    state.clear()
    history.clear()

def header_entry(self,c):
    row=self.layout.row(align=True)
    row.operator_context='INVOKE_REGION_WIN'
    row.operator('bmos.input',text='BMOS 输入')
    row.operator('bmos.focus',text='退出画布' if active(c) else '画布')

def view_entry(self,c):
    col=self.layout.column()
    col.operator_context='INVOKE_REGION_WIN'
    col.operator('bmos.input',text='BMOS 输入指令')
    col.operator('bmos.focus',text='BMOS 切换画布')

class BMOS_PT_access(bpy.types.Panel):
    bl_label='BMOS 0.4.1'
    bl_space_type='VIEW_3D'
    bl_region_type='UI'
    bl_category='BMOS'
    def draw(self,c):
        col=self.layout.column(align=True)
        col.operator_context='INVOKE_REGION_WIN'
        col.operator('bmos.input',text='输入指令   Ctrl Enter')
        col.operator('bmos.focus',text='退出画布' if active(c) else '进入画布')
        col.operator('bmos.connect',text='连接 AI')
        if history: col.label(text=history[-1][:28])

menu_hooks=((getattr(bpy.types,'VIEW3D_MT_editor_menus',bpy.types.VIEW3D_HT_header),header_entry),
            (bpy.types.VIEW3D_MT_view,view_entry))

def bind_keys(wm):
    kc=wm.keyconfigs.addon
    if kc is None: return
    km=kc.keymaps.new(name='3D View',space_type='VIEW_3D')
    for op,key,ctrl in [('focus','F7',True),('circle','RIGHTMOUSE',False),
                        ('click','LEFTMOUSE',False),('input','RET',True),('input','NUMPAD_ENTER',True)]:
        item=km.keymap_items.new('bmos.'+op,key,'PRESS',ctrl=ctrl,head=True)
        keys.append((km,item))

classes=(BMOS_PT_access,BMOS_OT_route,BMOS_OT_native,BMOS_OT_connect,BMOS_OT_change,BMOS_OT_input,BMOS_OT_click,BMOS_OT_circle,BMOS_OT_focus)
hooks=((bpy.app.handlers.undo_post,clear_patch),(bpy.app.handlers.redo_post,clear_patch),(bpy.app.handlers.load_post,loaded))
def register():
    global handle
    for cls in classes: bpy.utils.register_class(cls)
    for lst,fn in hooks: lst.append(fn)
    for menu,fn in menu_hooks: menu.append(fn)
    bind_keys(bpy.context.window_manager)
    if bpy.app.background: return
    handle=bpy.types.SpaceView3D.draw_handler_add(draw,(),'WINDOW','POST_PIXEL')

def unregister():
    index.cache_clear()
    parse_native.cache_clear()
    global handle
    if active(bpy.context): leave(bpy.context)
    if bpy.app.timers.is_registered(poll_bridge): bpy.app.timers.unregister(poll_bridge)
    loaded()
    ai.clear()
    if handle:
        bpy.types.SpaceView3D.draw_handler_remove(handle,'WINDOW')
        handle=None
    for menu,fn in menu_hooks: menu.remove(fn)
    for km,item in keys: km.keymap_items.remove(item)
    keys.clear()
    for lst,fn in hooks: lst.remove(fn)
    for cls in reversed(classes): bpy.utils.unregister_class(cls)
