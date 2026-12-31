"""Run with blender -b --factory-startup --python-exit-code 1 -P ai_test.py"""
import sys, os, json, tempfile, time, subprocess
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
import bpy,bmos as b

mock="""
from http.server import BaseHTTPRequestHandler,HTTPServer
import json
class Mock(BaseHTTPRequestHandler):
    def send_json(self,obj):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(obj).encode())
    def do_GET(self):
        assert self.path=='/v1/models'
        self.send_json({'data':[{'id':'embed'},{'id':'test-chat'}]})
    def do_POST(self):
        payload=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        assert self.path=='/v1/chat/completions'
        assert set(payload)=={'model','stream','messages'}
        line=payload['messages'][1]['content']
        if payload['model']=='personal': assert self.headers['Authorization']=='Bearer secret'
        cmd={'帮忙把细分调成3级':'["subsurf",3]','往上抬一步':'up','给这儿抬一抬':'up','降下来':'down'}.get(line,'delete')
        self.send_json({'choices':[{'message':{'content':cmd}}]})
try: server=HTTPServer(('127.0.0.1',11434),Mock)
except OSError: server=HTTPServer(('127.0.0.1',0),Mock)
print(server.server_port,flush=True)
server.serve_forever()
"""
def wait():
    while b.job:
        if b.job['proc'].poll() is not None:
            bpy.app.timers.unregister(b.collect)
            b.collect()
        else: time.sleep(.01)
    print(b.history[-1])

b.register()
c=bpy.context
b.state['area']=next(a.as_pointer() for a in c.screen.areas if a.type=='VIEW_3D')
o=c.object
base=b.coords(o.data)
srv=subprocess.Popen(['python3','-c',mock],stdout=subprocess.PIPE,text=True)
try:
    port=int(srv.stdout.readline())
    with tempfile.TemporaryDirectory() as tmp:
        b.folder=Path(tmp)
        b.settings_file=b.folder/'ai.json'
        if port==11434:
            bpy.ops.bmos.connect(mode='LOCAL')
            wait()
            assert b.ai['model']=='test-chat'
        bpy.ops.bmos.connect(mode='CUSTOM',base='http://127.0.0.1:%s/v1'%port,model='personal',token='secret')
        wait()
        assert b.ai['model']=='personal' and 'secret' not in b.settings_file.read_text()
        assert (base==b.coords(o.data)).all()
        b.remember(o,[0])
        def say(s): bpy.ops.bmos.input(prompt=s)
        say('给这儿抬一抬')
        wait()
        assert b.coords(o.data)[0,2]>base[0,2]
        say('恢复')
        say('删除整个场景')
        wait()
        assert (base==b.coords(o.data)).all()
        say('降下来')
        say('取消')
        assert not b.job
        say('帮忙把细分调成3级')
        wait()
        assert o.modifiers[0].levels==3
        o.modifiers.remove(o.modifiers[0])
        b.remember(o,[0])
        say('断开AI')
        assert not b.ai and not b.settings_file.exists()
        bpy.ops.bmos.connect(mode='CUSTOM',base='http://127.0.0.1:0/v1',model='x')
        wait()
        assert not b.ai
        say('降低')
        assert b.coords(o.data)[0,2]<base[0,2]
finally:
    srv.terminate()
    srv.wait()
    b.unregister()
print('AI PASS')
