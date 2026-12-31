import sys,os,time,subprocess,tempfile,json
from pathlib import Path
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
import bmos as b, bpy,numpy as np
b.register()
c=bpy.context
o=b.target(c)
base=b.coords(o.data)
assert b.inside(np.array([1,7]),np.array([1,1]),[(0,0),(4,0),(4,4),(0,4)]).tolist()==[True,False]
b.remember(o,[0,1])
for cmd,n in [('up',1),('again',2),('half',1.5),('reset',0)]:
    assert b.run(cmd)
    a=b.coords(o.data)
    assert np.array_equal(a[2:],base[2:])
    assert np.allclose(a[:2],base[:2]+n*b.state['patch']['delta'])
assert np.array_equal(base,a)
o.data.vertices[3].co.x+=1
assert not b.run('down')
b.remember(o,[0])
with tempfile.TemporaryDirectory() as home:
    b.folder=Path(home)/'.bmos01'
    b.state["area"]=next(a.as_pointer() for a in c.screen.areas if a.type=="VIEW_3D")
    b.bridge(True)
    proc=subprocess.Popen(['python3',str(Path(__file__).with_name('mcp_stdio.py'))],env=dict(os.environ,HOME=home),stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
    for i,m in enumerate(['initialize','tools/list','tools/call']):
        print(json.dumps(dict(jsonrpc='2.0',id=i,method=m,params=dict(name='bmos',arguments=dict(cmd='down')))),file=proc.stdin,flush=True)
        if i==2:
            for _ in range(100):
                if (b.folder/'request').exists(): break
                time.sleep(.01)
            b.poll_bridge()
        r=json.loads(proc.stdout.readline())
        assert 'result' in r and not r['result'].get('isError'),r
    assert b.coords(o.data)[0,2]<base[0,2]
    for cmd in ['find','subsurf']:
        print(json.dumps(dict(jsonrpc='2.0',id=cmd,method='tools/call',params=dict(name='bmos',arguments=dict(cmd=cmd,query='细分',value=2)))),file=proc.stdin,flush=True)
        for _ in range(100):
            if (b.folder/'request').exists(): break
            time.sleep(.01)
        b.poll_bridge()
        r=json.loads(proc.stdout.readline())
        assert not r['result']['isError'],r
        if cmd=='find': assert 'object.modifier_add' in str(r)
        else: assert o.modifiers[0].levels==2
    proc.stdin.close()
    proc.wait(2)
    b.bridge(False)
b.unregister()
print('BMOS PASS')
