import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from collaboration.execution_budget import TurnBudget, BudgetExceeded
from collaboration.workspace import WorkspaceManager
from collaboration.store import AgentStore
from collaboration.message_bus import PersistentMessageBus
from collaboration.tool_bridge import ToolBridge
from collaboration.scheduler import AgentScheduler
from tests.test_tool_bridge import FakePi
from tests import test_progress_api as fixtures


class ClockTests(unittest.TestCase):
    def test_approval_pause_has_fixed_expiry(self):
        now = [0.0]
        b = TurnBudget(10, 40, 8, 12, clock=lambda:now[0])
        now[0] = 2
        b.gate('one','pending')
        now[0] = 8
        b.gate('one','pending') # duplicate polls cannot extend expiry
        now[0] = 15
        self.assertEqual(b.usage()['active_seconds'],3)
        self.assertEqual(b.usage()['approval_wait_seconds'],12)
        now[0] = 22
        self.assertTrue(b.expired())
        self.assertEqual(b.reason,'turn_active_timeout')

    def test_tool_timeout_excludes_approval(self):
        now=[0.0]; b=TurnBudget(100,200,5,20,clock=lambda:now[0])
        b.event({'type':'tool_execution_start','toolCallId':'a','toolName':'write'})
        now[0]=1; b.gate('a','pending')
        now[0]=15; b.gate('a','allow')
        self.assertFalse(b.expired())
        now[0]=19; self.assertTrue(b.expired())
        self.assertEqual(b.reason,'tool_execution_timeout')

    def test_wall_limit_cannot_be_paused(self):
        now=[0.0]; b=TurnBudget(10,5,8,20,clock=lambda:now[0])
        b.gate('a','pending'); now[0]=5
        self.assertTrue(b.expired()); self.assertEqual(b.reason,'turn_wall_timeout')

    def test_approval_denial_clears_tool(self):
        now=[0.0]; b=TurnBudget(20,100,2,10,clock=lambda:now[0])
        b.event({'type':'tool_execution_start','toolCallId':'a','toolName':'write'})
        b.gate('a','pending'); now[0]=3; b.gate('a','deny')
        now[0]=6; self.assertFalse(b.expired())
        self.assertEqual(b.usage()['active_seconds'],3)

    def test_other_tool_approval_does_not_pause_running_tool(self):
        now=[0.0]; b=TurnBudget(100,200,5,20,clock=lambda:now[0])
        b.event({'type':'tool_execution_start','toolCallId':'running','toolName':'read'})
        b.gate('different','pending')
        now[0]=5; self.assertTrue(b.expired())
        self.assertEqual(b.reason,'tool_execution_timeout')

    def test_model_event_cannot_pause_clock(self):
        now=[0.0]; b=TurnBudget(3,100,20,20,clock=lambda:now[0])
        b.event({'type':'approval_requested','toolCallId':'fake','toolName':'write'})
        now[0]=3; self.assertTrue(b.expired())
        self.assertEqual(b.reason,'turn_active_timeout')


class BridgeBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        self.ws=WorkspaceManager(root/'ws').create('budget')
        self.store=AgentStore(root/'db')
        self.bus=PersistentMessageBus(self.store,self.ws)
        await self.bus.initialize()
        await self.bus.submit('req','developer','work')
        self.d=await self.bus.receive('developer')
        self.bridge=await ToolBridge(self.bus,approval_timeout=2,turn_wall_timeout=4,tool_timeout=.15).start()
        self.addAsyncCleanup(self.bridge.close)
        self.team=None

    async def send(self,options,tool,call,params,nonce):
        return await self.bridge.dispatch(options['extra_env']['AGENTHUB_TOOL_TOKEN'],{'tool':tool,'call_id':call,'params':params,'turn_nonce':nonce})

    async def bind(self,options):
        return (await self.bridge.dispatch(options['extra_env']['AGENTHUB_TOOL_TOKEN'],{'action':'bind_turn'}))['turn_nonce']

    async def test_real_gate_pauses_turn_and_records_budget(self):
        async def callback(opts):
            nonce=await self.bind(opts)
            args={'tool_name':'write','arguments':{'path':'test.txt','content':'ok'}}
            pending=await self.send(opts,'__approval_gate','write',args,nonce)
            self.assertEqual(pending['decision'],'pending')
            await asyncio.sleep(.65)  # longer than active limit
            self.assertTrue(await asyncio.to_thread(self.bridge.approvals.decide,pending['approval_id'],True))
            permit=await self.send(opts,'__approval_gate','write',args,nonce)
            self.assertEqual(permit['decision'],'allow')
            await self.send(opts,'complete_task','done',{'summary':'approved'},nonce)
        self.team=self.bridge.make_team(timeout=.5,factory=lambda **kw:FakePi(callback,**kw))
        self.addAsyncCleanup(self.team.close)
        turn=await self.bridge.run_turn(self.team,self.d)
        self.assertEqual(turn.completion,'approved')
        await self.bus.finish(self.d,'succeeded')
        event=next(e for e in self.store.events_after(self.d.run_id) if e['kind']=='execution_budget')['payload']
        self.assertGreaterEqual(event['approval_wait_seconds'],.5)
        self.assertLess(event['active_seconds'],.5)
        self.assertIsNone(event['reason'])

    async def test_tool_timeout_closes_session_and_fences_bridge(self):
        captured={}
        outer=self
        class Pi(FakePi):
            async def prompt(self,text,timeout,on_event):
                if timeout is not None: raise AssertionError("nested wall timer not disabled")
                captured['opts']=self.options; captured['nonce']=await outer.bind(self.options)
                await on_event({'type':'tool_execution_start','toolCallId':'slow','toolName':'read'})
                await asyncio.sleep(2)
        self.team=self.bridge.make_team(timeout=2,factory=lambda **kw:Pi(None,**kw))
        self.addAsyncCleanup(self.team.close)
        scheduler=AgentScheduler(self.bus,self.bridge,self.team,persist_tools=True)
        await scheduler._execute(self.d)
        row=self.store.run_snapshot(self.ws.id,self.d.run_id)[0]
        self.assertEqual(row['status'],'interrupted'); self.assertEqual(row['attempt'],1)
        self.assertEqual(row['result']['budget']['reason'],'tool_execution_timeout')
        self.assertEqual(self.team.snapshot()[1]['state'],'failed'); self.assertIsNone(self.team.snapshot()[1]['pid'])
        with self.assertRaises(PermissionError):
            await self.send(captured['opts'],'complete_task','late',{'summary':'late'},captured['nonce'])

    async def test_active_timeout(self):
        async def callback(opts): await asyncio.sleep(2)
        self.team=self.bridge.make_team(timeout=.12,factory=lambda **kw:FakePi(callback,**kw))
        self.addAsyncCleanup(self.team.close)
        with self.assertRaises(BudgetExceeded) as error:
            await self.bridge.run_turn(self.team,self.d)
        self.assertEqual(error.exception.reason,'turn_active_timeout')
        self.assertIsNone(self.team.snapshot()[1]['pid'])

    async def test_hard_wall_during_approval(self):
        self.bridge.turn_wall_timeout=.30
        async def callback(opts):
            nonce=await self.bind(opts)
            await self.send(opts,'__approval_gate','pending',{'tool_name':'write','arguments':{'path':'test.txt'}},nonce)
            await asyncio.sleep(2)
        self.team=self.bridge.make_team(timeout=2,factory=lambda **kw:FakePi(callback,**kw))
        self.addAsyncCleanup(self.team.close)
        with self.assertRaises(BudgetExceeded) as error:
            await self.bridge.run_turn(self.team,self.d)
        self.assertEqual(error.exception.reason,'turn_wall_timeout')
        self.assertEqual(self.bridge.approvals.pending(self.d.run_id),[])


class RunBudgetTests(unittest.TestCase):
    def test_run_timeout_fences_approval_and_settles_once(self):
        f=fixtures.ProgressTests('test_disconnect_replay_and_approval'); f.setUp(); self.addCleanup(f.doCleanups)
        f.svc.run_timeout=.4
        rid=f.submit(); url=f.base+'/'+rid
        deadline=time.monotonic()+5
        while time.monotonic()<deadline:
            info=f.client.get(url).json()
            if info['terminal']: break
            time.sleep(.03)
        self.assertEqual(info['status'],'interrupted',info)
        events=f.store.events_after(rid)
        approval=next(e['payload']['approval_id'] for e in events if e['kind']=='approval_requested')
        self.assertEqual(f.client.post(url+'/approvals/'+approval,json={'allow':True}).status_code,409)
        self.assertEqual([e['payload']['reason'] for e in events if e['kind']=='stop_requested'],['run_wall_timeout'])
        self.assertEqual(sum(e['kind']=='run_settled' for e in events),1)
        self.assertFalse((f.manager.load(f.wid).files/'result.txt').exists())
        self.assertEqual(f.submit(),rid)
        self.assertEqual(f.store.run_snapshot(f.wid,rid)[0]['attempt'],1)

if __name__=='__main__': unittest.main(verbosity=2)
