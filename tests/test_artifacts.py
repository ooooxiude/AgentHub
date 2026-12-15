import asyncio
import tempfile
import unittest
from pathlib import Path
from dataclasses import replace
from types import SimpleNamespace
from collaboration.workspace import WorkspaceManager
from collaboration.store import AgentStore
from collaboration.message_bus import PersistentMessageBus
from collaboration.artifacts import ArtifactManager
from collaboration.tool_bridge import ToolBridge
from collaboration.agent_config import default_team
from tests.test_tool_bridge import post

class ArtifactTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        root=Path(tmp.name); a,b,r=default_team()
        self.ws=WorkspaceManager(root/'ws').create('artifacts',[a,b,replace(r,runtime='acp-managed')]); self.store=AgentStore(root/'db')
        self.bus=PersistentMessageBus(self.store,self.ws); await self.bus.initialize()
        self.manager=ArtifactManager(self.store,self.ws)
        await self.bus.submit('r','architect','plan'); self.a=await self.bus.receive('architect')
    def pub(self,call='x',**kw):
        return self.manager.publish(self.a,call,{'name':'design.md','text':'设计','recipients':['developer'],'parents':[],**kw})
    async def deliver(self,recipient):
        await self.bus.delegate(self.a,recipient,recipient,'read'); return await self.bus.receive(recipient)
    async def test_versions_dedup_restart(self):
        a=self.pub(); self.assertEqual(a,self.pub()); b=self.pub('y'); self.assertEqual(b['version'],2); self.assertNotEqual(a['id'],b['id']); self.assertEqual(a['digest'],b['digest'])
        with self.store._connection() as db: self.assertEqual(db.execute('SELECT count(*) FROM artifact_blobs').fetchone()[0],1)
        d=await self.deliver('developer'); m=ArtifactManager(self.store,self.ws); self.assertEqual(m.read(d,a['id'],0,10)['text'],'设计')
        with self.assertRaises(ValueError): self.pub(text='changed')
    async def test_acl_and_lineage(self):
        a=self.pub(); d=await self.deliver('developer'); r=await self.deliver('reviewer')
        self.assertEqual(self.manager.list(r),[])
        with self.assertRaises(PermissionError): self.manager.read(r,a['id'],0,10)
        b=self.manager.publish(d,'b',{'name':'code.py','text':'pass','recipients':['reviewer'],'parents':[a['id']]})
        self.assertEqual(self.manager.read(r,b['id'],0,10)['artifact']['parents'],[a['id']])
        with self.assertRaises(PermissionError): self.manager.publish(r,'c',{'name':'x','text':'x','recipients':['architect'],'parents':[a['id']]})
    async def test_file_snapshot_and_path(self):
        p=self.ws.files/'design.md'; p.write_text('first',encoding='utf-8'); a=self.manager.publish(self.a,'file',{'name':'design.md','path':'design.md','recipients':['developer'],'parents':[]}); p.write_text('second',encoding='utf-8'); self.assertEqual(self.manager.read(self.a,a['id'],0,10)['text'],'first')
        for path in ('../secret','.env','.git/config','missing.md'):
            with self.assertRaises((ValueError,OSError)): self.manager.publish(self.a,path,{'name':'x','path':path,'recipients':['developer'],'parents':[]})
    async def test_integrity_and_bounds(self):
        a=self.pub(text='a'*5000); self.assertEqual(self.manager.read(self.a,a['id'],0,4000)['next_offset'],4000)
        with self.assertRaises(ValueError): self.manager.read(self.a,a['id'],0,4001)
        with self.assertRaises(ValueError): self.pub('large',text='a'*65537)
        with self.store._write() as db: db.execute('UPDATE artifact_blobs SET data=?',(b'bad',))
        with self.assertRaises(ValueError): self.manager.read(self.a,a['id'],0,10)
    async def test_fence_and_run_isolation(self):
        a=self.pub(); await self.bus.finish(self.a,'succeeded'); await self.bus.submit('other','architect','new'); b=await self.bus.receive('architect')
        self.assertEqual(self.manager.list(b),[])
        with self.assertRaises(PermissionError): self.manager.read(b,a['id'],0,10)
        with self.assertRaises(PermissionError): self.pub('late')
    async def test_bridge_handoff_budget(self):
        # Existing turn identity and actual HTTP transport, simulated Agent sessions.
        await self.bus.finish(self.a,'succeeded'); await self.bus.submit('bridge','architect','publish'); a=await self.bus.receive('architect'); outer=self; shared={}
        class Probe:
            def __init__(self,**kw): self.options=kw; self.pid=1
            async def start(self): pass
            async def close(self): self.pid=None
            async def prompt(self,text,timeout,on_event):
                _,b=await asyncio.to_thread(post,self.options,{'action':'bind_turn'})
                async def call(name,args,cid): return await asyncio.to_thread(post,self.options,{'tool':name,'params':args,'call_id':cid,'turn_nonce':b['turn_nonce']})
                if not shared:
                    status,m=await call('publish_artifact',{'name':'x.md','text':'z'*20000,'recipients':['reviewer'],'parents':[]},'pub'); outer.assertEqual(status,200,m); shared['id']=m['id']; await call('delegate_task',{'recipient':'reviewer','content':m['id']},'delegate')
                else:
                    outer.assertIn(shared['id'],text)
                    for i in range(4):
                        code,r=await call('read_artifact',{'id':shared['id'],'offset':i*4000},str(i)); outer.assertEqual(code,200,r); outer.assertEqual(len(r['text']),4000)
                    outer.assertEqual((await call('read_artifact',{'id':shared['id'],'offset':16000},'limit'))[0],409)
                    outer.assertEqual((await call('publish_artifact',{'name':'x','path':'x','recipients':['architect'],'parents':[]},'file'))[0],403)
                await call('complete_task',{'summary':'done'},'done'); return SimpleNamespace(success=True,output='done',error='')
        async with ToolBridge(self.bus) as bridge:
            async with bridge.make_team(factory=Probe) as team:
                await bridge.run_turn(team,a); await self.bus.finish(a,'succeeded'); r=await self.bus.receive('reviewer'); await bridge.run_turn(team,r)

    async def test_worktree_file_transfer(self):
        import shutil
        from collaboration.worktree import WorktreeManager
        if not shutil.which('git'): self.skipTest('Git required')
        m=WorktreeManager(self.ws)
        m._git('init','-b','integration'); m._git('config','user.name','Test'); m._git('config','user.email','test@example.invalid')
        (self.ws.files/'base.txt').write_text('base',encoding='utf-8'); m._git('add','base.txt'); m._git('commit','-m','base'); m.enable()
        (self.ws.agent_files('architect')/'design.md').write_text('isolated design',encoding='utf-8')
        a=self.manager.publish(self.a,'file',{'name':'design.md','path':'design.md','recipients':['developer'],'parents':[]})
        d=await self.deliver('developer')
        self.assertFalse((self.ws.agent_files('developer')/'design.md').exists())
        self.assertEqual(self.manager.read(d,a['id'],0,100)['text'],'isolated design')

    async def test_managed_acp_artifact_roundtrip(self):
        # Real ACP subprocess and HTTP bridge; only model responses are simulated.
        import os
        import sys
        import json
        from unittest.mock import patch
        from agent_runtime.registry import RuntimeRegistry, RuntimeRegistration
        from agent_runtime.managed_acp import ManagedACPSession
        from collaboration.scheduler import AgentScheduler
        await self.bus.finish(self.a,'succeeded')
        fixture=Path(self.store.path).parent/'artifact_worker.py'
        fixture.write_text('''import sys,json,importlib.util
spec=importlib.util.spec_from_file_location('worker',sys.argv[1]); mod=importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
count=0; aid=None; received=None
def fake(url,key,body):
 global count,aid,received
 if url.startswith('http://127.0.0.1:'):
  result=mod.post(url,key,body)
  if body.get('tool')=='list_artifacts': aid=result['artifacts'][0]['id']
  if body.get('tool')=='read_artifact': received=result['text']
  return result
 assert url.startswith('https://') and key=='mock-only'
 count+=1
 if count==1: name,args='list_artifacts',{}
 elif count==2: name,args='read_artifact',{'id':aid,'offset':0}
 elif count==3:
  assert received=='artifact over ACP'
  name,args='publish_artifact',{'name':'reply.md','text':received,'recipients':['architect'],'parents':[aid]}
 elif count==4: name,args='complete_task',{'summary':received}
 else: return {'choices':[{'finish_reason':'stop','message':{'content':'done'}}]}
 return {'choices':[{'finish_reason':'tool_calls','message':{'content':None,'tool_calls':[{'id':str(count),'function':{'name':name,'arguments':json.dumps(args)}}]}}]}
w=mod.Worker('deepseek-flash',request=fake)
for line in sys.stdin:
 f=json.loads(line)
 try: mod.emit(id=f['id'],result=w.handle(f['method'],f.get('params',{})))
 except Exception: mod.emit(id=f['id'],error={'code':-32603,'message':'fixture failed'})
''',encoding='utf-8')
        source=Path(__file__).resolve().parents[1]/'agent_runtime'/'managed_acp_worker.py'
        def managed(**kw):
            s=ManagedACPSession(**kw); s.command=(sys.executable,'-I','-X','utf8',str(fixture),str(source)); return s
        outer=self
        class PiProbe:
            def __init__(self,**kw): self.options=kw; self.pid=1
            async def start(self): pass
            async def close(self): self.pid=None
            async def prompt(self,text,timeout,on_event):
                status,b=await asyncio.to_thread(post,self.options,{'action':'bind_turn'}); outer.assertEqual(status,200)
                async def call(name,args):
                    status,r=await asyncio.to_thread(post,self.options,{'tool':name,'params':args,'call_id':name,'turn_nonce':b['turn_nonce']}); outer.assertEqual(status,200,r); return r
                artifact=await call('publish_artifact',{'name':'design.md','text':'artifact over ACP','recipients':['reviewer'],'parents':[]})
                await call('delegate_task',{'recipient':'reviewer','content':artifact['id']}); await call('complete_task',{'summary':'published'})
                return SimpleNamespace(success=True,output='done',error='')
        registry=RuntimeRegistry([RuntimeRegistration('pi',PiProbe,True),RuntimeRegistration('acp-managed',managed,True)])
        async with ToolBridge(self.bus) as bridge:
            with patch.dict(os.environ,{'DEEPSEEK_API_KEY':'mock-only'}):
                async with bridge.make_team(registry=registry) as team:
                    result=await AgentScheduler(self.bus,bridge,team,persist_tools=True).run('artifact-mixed','architect','publish')
        self.assertEqual(result['status'],'succeeded',result)
        self.assertEqual(result['counts'],{'succeeded':2})
        self.assertEqual(result['tasks'][-1]['result']['summary'],'artifact over ACP')
        with self.store._connection() as db:
            rows=db.execute('SELECT id,producer,parents,digest FROM artifact_versions WHERE run=? ORDER BY rowid',(result['run_id'],)).fetchall()
            self.assertEqual(len(rows),2); self.assertEqual(rows[1]['producer'],'reviewer'); self.assertEqual(json.loads(rows[1]['parents']),[rows[0]['id']]); self.assertEqual(rows[1]['digest'],rows[0]['digest'])
