import asyncio
import tempfile
import unittest
from pathlib import Path
from dataclasses import replace
from collaboration.cost_routing import CostRouter, CostLedger, RoutingDenied
from collaboration.agent_config import default_team
from collaboration.workspace import WorkspaceManager
from collaboration.store import AgentStore
from collaboration.message_bus import PersistentMessageBus
from collaboration.tool_bridge import ToolBridge
from collaboration.scheduler import AgentScheduler
from agent_runtime.base import AgentResult
from tests.test_tool_bridge import post


def config():
    # Synthetic prices/tiers, not supplier quotes or benchmark results.
    base=dict(provider='deepseek',runtime='pi',capabilities=['communicate'],context_window=100000,output_tokens=1000,max_concurrency=1)
    return dict(profiles=[dict(base,model='flash-test',tier=1,input_price=1,output_price=2),dict(base,model='pro-test',tier=2,input_price=3,output_price=6)],agents={a.id:dict(capabilities=['communicate'],models=['flash-test','pro-test']) for a in default_team()},run_budget_usd=0.5,task_budget_usd=0.2,input_overhead_tokens=0)

class CostTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        root=Path(tmp.name); self.ws=WorkspaceManager(root/'ws').create('cost',default_team()); self.store=AgentStore(root/'db'); self.bus=PersistentMessageBus(self.store,self.ws); await self.bus.initialize()
    async def delivery(self,request='one',agent='architect',content='hello'):
        await self.bus.submit(request,agent,content); return await self.bus.receive(agent)
    def ledger(self,cfg=None): return CostLedger(self.store,CostRouter(cfg or config()))
    async def test_filter_cost_context_capability(self):
        c=config(); r=CostRouter(c); a=self.ws.agent('architect'); self.assertEqual(r.candidates(a,'hello')[0][0].model,'flash-test')
        self.assertEqual(r.candidates(a,'hello',1)[0][0].model,'pro-test')
        c['agents']['architect']['capabilities']=['missing']; self.assertRaises(RoutingDenied,CostRouter(c).candidates,a,'hello')
        self.assertRaises(RoutingDenied,r.candidates,a,'x'*100000)
        self.assertRaises(RoutingDenied,r.candidates,replace(a,provider='other'),'hello')
    async def test_reserve_settle_idempotent(self):
        d=await self.delivery(); l=self.ledger(); a=self.ws.agent(d.recipient); p=l.reserve(d,a,'hello'); self.assertRaises(RoutingDenied,l.reserve,d,a,'hello')
        self.assertTrue(l.finish(d,p,{'input':100,'output':50})); self.assertFalse(l.finish(d,p,{'input':1,'output':1}))
        with self.store._connection() as db:
            row=db.execute('SELECT * FROM cost_decisions').fetchone(); self.assertEqual(row['actual'],200); self.assertEqual(row['state'],'settled')
    async def test_concurrency_and_unknown(self):
        d=await self.delivery(); l=self.ledger(); p=l.reserve(d,self.ws.agent('architect'),'hello'); await self.bus.delegate(d,'child','developer','hello'); child=await self.bus.receive('developer')
        q=l.reserve(child,self.ws.agent('developer'),'hello'); self.assertEqual(q.model,'pro-test')
        l.finish(d,p,{}); self.assertTrue(l.finish(child,q,{'input':1,'output':1})); await self.bus.delegate(child,'third','reviewer','hello'); third=await self.bus.receive('reviewer')
        self.assertRaises(RoutingDenied,l.reserve,third,self.ws.agent('reviewer'),'hello')
    async def test_run_budget(self):
        cfg=config(); cfg['run_budget_usd']=cfg['task_budget_usd']=0.003; l=self.ledger(cfg); d=await self.delivery(); l.reserve(d,self.ws.agent('architect'),'hello'); await self.bus.delegate(d,'child','developer','hello'); child=await self.bus.receive('developer'); self.assertRaises(RoutingDenied,l.reserve,child,self.ws.agent('developer'),'hello')
    async def test_scheduler_real_bridge_mock_model(self):
        seen=[]
        class Probe:
            def __init__(self,**kw): self.kw=kw; self.pid=1; seen.append(kw['model'])
            async def start(self): pass
            async def close(self): self.pid=None
            async def prompt(self,text,timeout,on_event):
                _,b=await asyncio.to_thread(post,self.kw,{'action':'bind_turn'})
                code,_=await asyncio.to_thread(post,self.kw,{'tool':'complete_task','params':{'summary':'done'},'call_id':'done','turn_nonce':b['turn_nonce']})
                assert code==200
                return AgentResult('mock',True,output='done',usage={'input':100,'output':50})
        async with ToolBridge(self.bus,cost_router=CostRouter(config())) as bridge:
            async with bridge.make_team(factory=Probe) as team:
                result=await AgentScheduler(self.bus,bridge,team).run('live','architect','hello')
        self.assertEqual(result['status'],'succeeded'); self.assertEqual(seen,['flash-test'])
        with self.store._connection() as db:
            self.assertEqual(db.execute('SELECT actual FROM cost_decisions').fetchone()[0],200)
            self.assertEqual(db.execute("SELECT count(*) FROM events WHERE kind='model_routed'").fetchone()[0],1)
    async def test_explicit_new_run_escalation(self):
        c=config(); c['escalate_next_run']=True; l=self.ledger(c); d=await self.delivery(); a=self.ws.agent('architect'); p=l.reserve(d,a,'hello'); l.finish(d,p,{'input':1,'output':1}); await self.bus.finish(d,'failed'); self.store.settle_run(self.ws.id,d.run_id)
        d2=await self.delivery('two'); self.assertEqual(l.reserve(d2,a,'hello').model,'pro-test')
    async def test_cache_cost(self):
        c=config(); c['profiles'][0]['cache_read_price']=0.1; p=CostRouter(c).profiles[0]; self.assertEqual(p.actual({'input':100,'output':50,'cacheRead':100}),210); self.assertIsNone(p.actual({'input':100}))

    async def test_capability_delegation_idempotent_load(self):
        d=await self.delivery(); l=self.ledger()
        first=l.delegate_capability(d,'c1','communicate','relay',self.ws,32)
        duplicate=l.delegate_capability(d,'c1','communicate','relay',self.ws,32)
        second=l.delegate_capability(d,'c2','communicate','relay',self.ws,32)
        self.assertEqual({first['recipient'],second['recipient']},{'developer','reviewer'})
        self.assertEqual(first['task_id'],duplicate['task_id']); self.assertFalse(duplicate['created'])
        self.assertRaises(RoutingDenied,l.delegate_capability,d,'c1','other','relay',self.ws,32)
        self.assertRaises(RoutingDenied,l.delegate_capability,d,'c3','missing','relay',self.ws,32)
        await self.bus.finish(d,'succeeded')
        self.assertRaises(RoutingDenied,l.delegate_capability,d,'c4','communicate','relay',self.ws,32)

    async def test_capability_http_scheduler(self):
        c=config(); c['agents']['reviewer']['capabilities']=['communicate','review-text']
        for p in c['profiles']: p['capabilities'].append('review-text')
        seen=[]
        class Probe:
            def __init__(self,**kw): self.kw=kw; self.pid=1; seen.append(kw['model'])
            async def start(self): pass
            async def close(self): self.pid=None
            async def prompt(self,text,timeout,on_event):
                _,b=await asyncio.to_thread(post,self.kw,{'action':'bind_turn'})
                async def call(n,p,cid): return await asyncio.to_thread(post,self.kw,{'tool':n,'params':p,'call_id':cid,'turn_nonce':b['turn_nonce']})
                if 'Current task from user.' in text:
                    status,agents=await call('list_agents',{},'list'); assert status==200
                    assert 'review-text' in agents['agents'][-1]['capabilities']
                    status,r=await call('delegate_task',{'recipient':'capability:review-text','content':'relay'},'delegate'); assert status==200 and r['recipient']=='reviewer',r
                status,_=await call('complete_task',{'summary':'done'},'done'); assert status==200
                return AgentResult('mock',True,output='done',usage={'input':100,'output':50})
        async with ToolBridge(self.bus,cost_router=CostRouter(c)) as bridge:
            async with bridge.make_team(factory=Probe) as team:
                result=await AgentScheduler(self.bus,bridge,team).run('cap','architect','hello')
        self.assertEqual(result['status'],'succeeded'); self.assertEqual([t['recipient'] for t in result['tasks']],['architect','reviewer'])
        self.assertEqual(seen,['flash-test','flash-test'])
        with self.store._connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM events WHERE kind='agent_routed'").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT count(*) FROM cost_decisions WHERE state='settled'").fetchone()[0],2)

    async def test_parallel_admission_atomic(self):
        c=config(); c['profiles']=c['profiles'][:1]; l=self.ledger(c)
        d=await self.delivery(); await self.bus.delegate(d,'child','developer','hello'); child=await self.bus.receive('developer')
        results=await asyncio.gather(*(asyncio.to_thread(l.reserve,x,self.ws.agent(x.recipient),'hello') for x in (d,child)),return_exceptions=True)
        self.assertEqual(sum(isinstance(x,RoutingDenied) for x in results),1)
        with self.store._connection() as db: self.assertEqual(db.execute('SELECT count(*) FROM cost_decisions').fetchone()[0],1)

    async def test_managed_usage_multiround(self):
        import os
        from unittest.mock import patch
        from agent_runtime.managed_acp_worker import Worker
        rounds=[]
        def request(url,key,body):
            if body=={'action':'bind_turn'}: return {'turn_nonce':'n'}
            if 'tool' in body: return {'accepted':True}
            rounds.append(body)
            msg={'content':'done'} if len(rounds)==2 else {'content':None,'tool_calls':[{'id':'1','function':{'name':'complete_task','arguments':'{"summary":"done"}'}}]}
            return {'choices':[{'message':msg,'finish_reason':'stop' if len(rounds)==2 else 'tool_calls'}],'usage':{'prompt_tokens':100,'completion_tokens':20,'prompt_cache_hit_tokens':40}}
        with patch.dict(os.environ,{'DEEPSEEK_API_KEY':'mock','AGENTHUB_TOOL_URL':'http://127.0.0.1:1/tool','AGENTHUB_TOOL_TOKEN':'mock'}):
            w=Worker('deepseek-flash',request=request,output=lambda **kw:None); sid=w.handle('session/new',{})['sessionId']; result=w.prompt({'sessionId':sid,'prompt':[{'type':'text','text':'hello'}]})
        self.assertEqual(result['_meta']['agenthubUsage'],{'input':120,'output':40,'cacheRead':80,'cacheWrite':0})

    async def test_other_provider_registry_mock_only(self):
        c=config(); c['profiles'].append(dict(c['profiles'][0],provider='relay-claude',model='mock-claude'))
        c['agents']['architect']['models'].append('mock-claude')
        a=replace(self.ws.agent('architect'),provider='relay-claude')
        self.assertRaises(RoutingDenied,CostRouter(c).candidates,a,'test')
        c['deepseek_only']=False
        self.assertEqual(CostRouter(c).candidates(a,'test')[0][0].model,'mock-claude')

    async def test_actual_overrun_blocks_next_admission(self):
        import json
        c=config(); c['run_budget_usd']=0.1; c['task_budget_usd']=0.05
        l=self.ledger(c); d=await self.delivery(); p=l.reserve(d,self.ws.agent('architect'),'hello')
        await self.bus.delegate(d,'child','developer','hello'); child=await self.bus.receive('developer')
        l.finish(d,p,{'input':200000,'output':0})
        self.assertRaises(RoutingDenied,l.reserve,child,self.ws.agent('developer'),'hello')
        with self.store._connection() as db:
            e=json.loads(db.execute("SELECT payload FROM events WHERE kind='model_usage'").fetchone()[0])
            self.assertTrue(e['task_budget_exceeded']); self.assertTrue(e['run_budget_exceeded'])
