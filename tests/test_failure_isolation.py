import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from collaboration.workspace import WorkspaceManager
from collaboration.store import AgentStore
from collaboration.message_bus import PersistentMessageBus
from collaboration.scheduler import AgentScheduler
from collaboration.tool_bridge import TurnResult
from collaboration.execution_budget import BudgetExceeded


def success(): return TurnResult(SimpleNamespace(success=True,output='ok',error=''), 'ok')
def failure(): return TurnResult(SimpleNamespace(success=False,output='',error='failed'),None)


class FailureIsolationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        root=Path(tmp.name); self.ws=WorkspaceManager(root/'ws').create('test'); self.store=AgentStore(root/'db')
        self.bus=PersistentMessageBus(self.store,self.ws); await self.bus.initialize()
        self.team=SimpleNamespace(snapshot=lambda:[]); self.calls=[]
    def scheduler(self,fn,parallel=1): return AgentScheduler(self.bus,SimpleNamespace(run_turn=fn),self.team,max_parallel=parallel)
    async def test_sibling_continues_and_failed_agent_quarantined(self):
        async def turn(team,d):
            self.calls.append(d.content)
            if d.content=='start':
                await self.bus.delegate(d,'dev','developer','fail')
                await self.bus.delegate(d,'review','reviewer','independent')
                await self.bus.delegate(d,'dev2','developer','same failed agent')
            elif d.content=='fail':
                await self.bus.delegate(d,'child','reviewer','failed parent child')
                return failure()
            elif d.content=='independent':
                await self.bus.delegate(d,'report','architect','independent report')
                await self.bus.delegate(d,'blocked','developer','late failed agent')
            return success()
        s=self.scheduler(turn); r=await s.run('r','architect','start')
        self.assertEqual(r['status'],'partial_success')
        self.assertEqual(self.calls,['start','fail','independent','independent report'])
        self.assertEqual(r['counts'],{'succeeded':3,'failed':1,'cancelled':3})
        self.assertTrue(all(t['attempt']==0 for t in r['tasks'] if t['status']=='cancelled'))
        again=await s.run('r','architect','start'); self.assertEqual(again['status'],'partial_success'); self.assertEqual(len(self.calls),4)
        self.assertEqual(sum(e['kind']=='run_settled' for e in self.store.events_after(r['run_id'])),1)
    async def test_child_waits_for_parent_even_with_parallel_slots(self):
        queued=asyncio.Event(); release=asyncio.Event(); entered=asyncio.Event()
        async def turn(team,d):
            if d.content=='start':
                await self.bus.delegate(d,'a','developer','branch')
                await self.bus.delegate(d,'b','reviewer','other')
            elif d.content=='branch':
                await self.bus.delegate(d,'child','architect','child')
                queued.set(); await release.wait(); return failure()
            elif d.content=='other':
                await queued.wait(); entered.set()
            else: self.fail('Failed parent child executed')
            return success()
        task=asyncio.create_task(self.scheduler(turn,2).run('r','architect','start'))
        try:
            await asyncio.wait_for(entered.wait(),2); await asyncio.sleep(.05)
            rid=self.store.lookup_request(self.ws.id,'r')
            self.assertEqual(next(t for t in self.store.run_snapshot(self.ws.id,rid) if t['content']=='child')['status'],'queued')
        finally: release.set()
        r=await asyncio.wait_for(task,2); self.assertEqual(r['status'],'partial_success')
        self.assertEqual(next(t for t in r['tasks'] if t['content']=='child')['status'],'cancelled')
    async def test_mutation_failure_fenced_and_not_settled(self):
        async def turn(team,d):
            if d.content=='start':
                await self.bus.delegate(d,'dev','developer','write')
                await self.bus.delegate(d,'review','reviewer','other')
                return success()
            if d.content=='write':
                self.store.record_tool_event(d.task_id,d.attempt,{'tool_name':'write','phase':'start','tool_call_id':'w'})
                return failure()
            self.fail('Uncertain mutation must stop other work')
        with self.assertRaisesRegex(RuntimeError,'recovery required'):
            await self.scheduler(turn).run('r','architect','start')
        rid=self.store.lookup_request(self.ws.id,'r'); info=self.store.run_info(self.ws.id,rid)
        self.assertTrue(info['stop_requested']); self.assertIsNone(info['terminal'])
        rows=self.store.run_snapshot(self.ws.id,rid); self.assertEqual([t['status'] for t in rows],['succeeded','failed','cancelled'])
        self.assertIsNone(self.store.settle_run(self.ws.id,rid))
        self.assertEqual(self.store.settle_run(self.ws.id,rid,True)['status'],'interrupted')
    async def test_unexpected_exception_requires_recovery(self):
        async def turn(team,d): raise OSError('host error')
        with self.assertRaisesRegex(RuntimeError,'recovery required'): await self.scheduler(turn).run('r','architect','start')
        rid=self.store.lookup_request(self.ws.id,'r'); info=self.store.run_info(self.ws.id,rid)
        self.assertTrue(info['stop_requested']); self.assertIsNone(info['terminal'])
    async def test_read_only_timeout_isolated(self):
        async def turn(team,d):
            if d.recipient=='architect':
                await self.bus.delegate(d,'d','developer','slow read'); await self.bus.delegate(d,'r','reviewer','other')
            elif d.recipient=='developer':
                self.store.record_tool_event(d.task_id,d.attempt,{'tool_name':'read','phase':'start','tool_call_id':'r'})
                raise BudgetExceeded('turn_active_timeout', {'reason':'turn_active_timeout'})
            return success()
        r=await self.scheduler(turn).run('r','architect','start')
        self.assertEqual(r['status'],'partial_success'); self.assertEqual(r['counts'],{'interrupted':1,'succeeded':2})
        self.assertFalse(self.store.run_info(self.ws.id,r['run_id'])['stop_requested'])

if __name__=='__main__': unittest.main(verbosity=2)
