from pathlib import Path
import sys,time,statistics
sys.path.insert(0,str(Path(__file__).resolve().parent))
import bpy,bmos as b
b.register()
c=bpy.context
o=c.object
b.ai['test']=True  # any unexpected network fallback fails
def say(s):
    bpy.ops.bmos.input(prompt=s)
say('给这个模型加三级细分')
assert len(o.modifiers)==1 and o.modifiers[0].levels==3,b.history
say('细分改为二级')
assert len(o.modifiers)==1 and o.modifiers[0].levels==2
say('给这个模型加九级细分')
say('给这个模型加三级细分？')
assert o.modifiers[0].levels==2
say('创建一个半径两米的球')
assert c.object!=o and abs(c.object.dimensions.x-4)<1e-4,(b.history,c.object.dimensions.x)
for key,(names,prop,unit) in b.shapes.items():
    old=c.object
    say('创建一个'+unit+'50厘米的'+names.split('|')[0])
    assert c.object!=old and abs(c.object.dimensions.x-(.5 if prop=='size' else 1))<.06,(key,b.history)
assert not b.direct('delete',1)
assert b.lookup('细分')[0]['cmd']=='subsurf'
assert b.lookup('uv球')[0]['cmd']=='uv_sphere'
print('Index',len(b.index()))
def bench(fn,n):
    times=[]
    for i in range(n):
        start=time.perf_counter_ns()
        fn(i)
        times.append((time.perf_counter_ns()-start)/1e6)
    print('median ms',statistics.median(times))
bench(lambda i:b.parse_native('给这个模型加三级细分'),1000)
bench(lambda i:say('细分改为'+str(1+i%3)+'级'),60)
b.unregister()
print('NATIVE PASS')
