import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import patch
from types import SimpleNamespace
from agent_runtime.registry import default_registry, RuntimeRegistration, RuntimeRegistry
from agent_runtime.managed_acp import ManagedACPSession
from agent_runtime.managed_acp_worker import Worker
from agent_runtime.tool_events import acp_tool_event
from collaboration.agent_config import default_team
from collaboration.model_profile import configured_team
from collaboration.workspace import WorkspaceManager
from collaboration.store import AgentStore
from collaboration.message_bus import PersistentMessageBus
from collaboration.tool_bridge import ToolBridge
from collaboration.scheduler import AgentScheduler
from tests.test_tool_bridge import post

# Real subprocess, real JSON-RPC and HTTP ToolBridge, fake model response only.
FIXTURE = '''import sys,json,importlib.util
spec=importlib.util.spec_from_file_location('worker',sys.argv[1]); mod=importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
count=0
def fake(url,key,body):
 global count
 if url.startswith('http://127.0.0.1:'): return mod.post(url,key,body)
 assert url.startswith('https://') and key=='mock-only'
 count+=1
 if count==1: name,args='send_message',{'recipient':'architect','content':'ACP reply'}
 elif count==2: name,args='complete_task',{'summary':'ACP relay complete'}
 else: return {'choices':[{'finish_reason':'stop','message':{'content':'done'}}]}
 return {'choices':[{'finish_reason':'tool_calls','message':{'content':None,'tool_calls':[{'id':str(count),'function':{'name':name,'arguments':json.dumps(args)}}]}}]}
w=mod.Worker('deepseek-flash',request=fake)
for line in sys.stdin:
 f=json.loads(line)
 try: mod.emit(id=f['id'],result=w.handle(f['method'],f.get('params',{})))
 except Exception: mod.emit(id=f['id'],error={'code':-32603,'message':'fixture failed'})
'''

class PiStub:
    def __init__(self, **kwargs): self.options=kwargs; self.pid=1; self.turns=0
    async def start(self): pass
    async def close(self): self.pid=None
    async def prompt(self, text, timeout, on_event):
        self.turns+=1
        _,b=await asyncio.to_thread(post,self.options,{'action':'bind_turn'})
        async def call(name,args):
            code,result=await asyncio.to_thread(post,self.options,{'tool':name,'params':args,'call_id':name,'turn_nonce':b['turn_nonce']})
            assert code==200, result
        if self.turns==1: await call('delegate_task',{'recipient':'reviewer','content':'relay only'})
        await call('complete_task',{'summary':'Pi relay complete'})
        return SimpleNamespace(success=True,output='pi done',error='')

class ManagedTests(unittest.IsolatedAsyncioTestCase):
    def test_capability_and_default(self):
        self.assertTrue(default_registry().require('acp-managed',bridge=True).bridge_supported)
        with self.assertRaises(ValueError): default_registry().require('acp',bridge=True)
        self.assertTrue(all(a.runtime=='pi' for a in configured_team({})))
        self.assertEqual(configured_team({'AGENTHUB_REVIEWER_RUNTIME':'acp-managed'})[-1].runtime,'acp-managed')
        with self.assertRaises(ValueError): ManagedACPSession('.', 'claude','x')

    def test_event_mapping(self):
        self.assertEqual(acp_tool_event({'sessionUpdate':'tool_call','status':'in_progress','toolCallId':'a','title':'notify'})['type'],'tool_execution_start')
        self.assertTrue(acp_tool_event({'sessionUpdate':'tool_call_update','status':'failed','toolCallId':'a','title':'notify'})['isError'])
        self.assertIsNone(acp_tool_event({'sessionUpdate':'agent_message_chunk'}))

    def test_worker_rejects_non_allowlisted_tools(self):
        for name,args in [('bash',{}),('complete_task',{'summary':'x','review_verdict':'pass'})]:
            seen=[]
            def request(url,key,body):
                if body=={'action':'bind_turn'}: return {'turn_nonce':'nonce'}
                if 'tool' in body: seen.append(body); raise AssertionError('unexpected tool')
                return {'choices':[{'message':{'tool_calls':[{'id':'1','function':{'name':name,'arguments':json.dumps(args)}}]}}]}
            with patch.dict(os.environ,{'DEEPSEEK_API_KEY':'mock','AGENTHUB_TOOL_URL':'http://127.0.0.1:1/tool','AGENTHUB_TOOL_TOKEN':'mock'}):
                w=Worker('deepseek-flash',request=request,output=lambda **kw:None)
                sid=w.handle('session/new',{})['sessionId']
                with self.assertRaises(RuntimeError): w.prompt({'sessionId':sid,'prompt':[{'type':'text','text':'hello'}]})
            self.assertEqual(seen,[])

    async def test_cross_runtime_scheduler(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); fixture=root/'worker.py'; fixture.write_text(FIXTURE,encoding='utf-8')
            source=Path(__file__).resolve().parents[1]/'agent_runtime'/'managed_acp_worker.py'
            def managed(**kw):
                s=ManagedACPSession(**kw); s.command=(sys.executable,'-I','-X','utf8',str(fixture),str(source)); return s
            registry=RuntimeRegistry([RuntimeRegistration('pi',PiStub,True),RuntimeRegistration('acp-managed',managed,True)])
            a,_,r=default_team(); ws=WorkspaceManager(root/'ws').create('mixed',[a,replace(r,runtime='acp-managed')])
            store=AgentStore(root/'db'); bus=PersistentMessageBus(store,ws)
            await bus.initialize(); bridge=await ToolBridge(bus).start()
            try:
                with patch.dict(os.environ,{'DEEPSEEK_API_KEY':'mock-only'}):
                    async with bridge.make_team(registry=registry) as team:
                        result=await AgentScheduler(bus,bridge,team,persist_tools=True).run('test','architect','relay')
                        self.assertEqual(result['status'],'succeeded',result)
                        self.assertEqual(result['counts'],{'succeeded':3})
                        self.assertEqual({s['runtime'] for s in team.snapshot()},{'pi','acp-managed'})
                        self.assertTrue(any(t['recipient']=='reviewer' for t in result['tasks']))
            finally: await bridge.close()

    async def test_host_rejects_managed_approval_and_review_attestation(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); a=replace(default_team()[-1],runtime='acp-managed')
            ws=WorkspaceManager(root/'ws').create('restricted',[a]); store=AgentStore(root/'db')
            bus=PersistentMessageBus(store,ws); await bus.initialize()
            async with ToolBridge(bus) as bridge:
                class Probe(PiStub):
                    async def prompt(self, text, timeout, on_event):
                        _,b=await asyncio.to_thread(post,self.options,{'action':'bind_turn'})
                        async def call(name,args):
                            return await asyncio.to_thread(post,self.options,{'tool':name,'params':args,'call_id':name,'turn_nonce':b['turn_nonce']})
                        assert (await call('__approval_gate',{'tool_name':'bash','arguments':{}}))[0]==403
                        assert (await call('complete_task',{'summary':'fake','review_verdict':'pass'}))[0]==409
                        assert (await call('complete_task',{'summary':'relay'}))[0]==200
                        return SimpleNamespace(success=True,output='ok',error='')
                async with bridge.make_team(factory=Probe) as team:
                    await bus.submit('r',a.id,'probe'); delivery=await bus.receive(a.id)
                    result=await bridge.run_turn(team,delivery)
                    self.assertIsNone(result.review); self.assertEqual(result.completion,'relay')
