"""BMOS single-client stdio adapter. Python 3.10+. No arbitrary code."""
import json, sys, time, uuid
from pathlib import Path

folder=Path.home()/'.bmos01'
commands=['status','route','up','down','again','half','reset','find','subsurf','cube','plane','uv_sphere','ico_sphere','cylinder','cone','circle']
tool=dict(name='bmos',description='route: query e.g. 红圈生成一个球向蓝圈前进. status includes marker centers. find: query operator names. subsurf: active mesh viewport level 1-4. Primitives: value=size for cube/plane, radius otherwise, Blender units. up/down/again/half/reset: circled region.',
          inputSchema=dict(type='object',properties={'query':dict(type='string',maxLength=80),'value':dict(type='number'),'cmd':dict(type='string',enum=commands)},required=['cmd'],additionalProperties=False))

def call(cmd,query="",value=None):
    if cmd not in commands or not folder.is_dir(): raise ValueError('Check command and enable MCP in BMOS')
    token=uuid.uuid4().hex
    tmp=folder/(token+'.tmp')
    tmp.write_text(json.dumps(dict(id=token,cmd=cmd,query=query,value=value,time=time.time())))
    tmp.replace(folder/'request')
    until=time.monotonic()+3
    while time.monotonic()<until:
        time.sleep(.025)
        try: obj=json.loads((folder/'reply').read_bytes())
        except FileNotFoundError: continue
        if obj['id']==token: return obj['result']
    raise TimeoutError('No reply. Check Blender before retrying.')

def respond(r):
    method=r.get('method')
    if method=='initialize':
        return dict(protocolVersion='2025-06-18',capabilities={'tools':{}},serverInfo=dict(name='BMOS',version='0.4.0'))
    if method=='ping': return {}
    if method=='tools/list': return {'tools':[tool]}
    if method=='tools/call':
        try:
            args=r['params']
            if args['name']!='bmos': raise ValueError('Unknown tool')
            result=call(**args['arguments'])
            return dict(content=[dict(type='text',text=json.dumps(result,ensure_ascii=False))],isError=not result.get('ok',True))
        except Exception as e:
            return dict(content=[dict(type='text',text=str(e))],isError=True)
    raise KeyError(method)

if __name__=='__main__':
    for line in sys.stdin:
        reply=dict(jsonrpc='2.0',id=None)
        try:
            r=json.loads(line)
            if 'id' not in r: continue
            reply['id']=r['id']
            reply['result']=respond(r)
        except Exception:
            reply['error']=dict(code=-32601,message='Invalid or unsupported request')
        print(json.dumps(reply),flush=True)
