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

class SchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.ws=WorkspaceManager(Path(tmp.name)/'ws').create('test')
        self.store=AgentStore(Path(tmp.name)/'db.sqlite')
        self.bus=PersistentMessageBus(self.store,self.ws,max_messages=8)
        await self.bus.initialize()
        self.calls=[]
        self.team=SimpleNamespace(snapshot=lambda: [])
        self.bridge=SimpleNamespace(run_turn=self.turn)
        self.scheduler=AgentScheduler(self.bus,self.bridge,self.team)

    async def turn(self,team,d):
        self.calls.append((d.recipient,d.content))
        if d.content=='start':
            await self.bus.delegate(d,'one','developer','build')
        elif d.content=='build':
            await self.bus.delegate(d,'one','reviewer','review')
        elif d.content=='review':
            await self.bus.delegate(d,'one','developer','fix')
        elif d.content=='fix':
            await self.bus.delegate(d,'one','architect','done')
        return TurnResult(SimpleNamespace(success=True,output=d.content,error=''), 'ok')

    async def test_autonomous_and_duplicate(self):
        r=await self.scheduler.run('r','architect','start')
        self.assertEqual(r['status'],'succeeded'); self.assertEqual(len(self.calls),5)
        self.assertEqual([a for a,_ in self.calls],['architect','developer','reviewer','developer','architect'])
        r2=await self.scheduler.run('r','architect','start')
        self.assertEqual(r2['run_id'],r['run_id']); self.assertEqual(len(self.calls),5)
        self.assertEqual(sum(e['kind']=='run_settled' for e in self.store.events_after(r['run_id'])),1)

    async def test_failure_cancels_queued(self):
        async def fail(team,d):
            await self.bus.delegate(d,'one','developer','build')
            return TurnResult(SimpleNamespace(success=False,output='',error='bad'),None)
        self.bridge.run_turn=fail
        r=await self.scheduler.run('r','architect','start')
        self.assertEqual(r['counts'],{'failed':1,'cancelled':1})

    async def test_parallel(self):
        entered=set(); both=asyncio.Event()
        async def turn(team,d):
            if d.recipient=='architect':
                for a in ('developer','reviewer'): await self.bus.delegate(d,a,a,'work')
            else:
                entered.add(d.recipient)
                if len(entered)==2: both.set()
                await asyncio.wait_for(both.wait(),2)
            return TurnResult(SimpleNamespace(success=True,output='ok',error=''),'ok')
        self.bridge.run_turn=turn
        self.scheduler.max_parallel=2
        r=await self.scheduler.run('r','architect','start')
        self.assertEqual(r['status'],'succeeded'); self.assertEqual(len(entered),2)

    async def test_foreign_running(self):
        s=await self.bus.submit('r','architect','start'); await self.bus.receive('architect')
        with self.assertRaisesRegex(RuntimeError,'recovery required'):
            await self.scheduler.run('r','architect','start')
        self.assertEqual(self.store.get_task(s['task_id'])['status'],'running')
        self.assertEqual(self.calls,[])

    async def test_run_isolation(self):
        other=await self.bus.submit('other','developer','other')
        r=await self.scheduler.run('r','architect','start')
        self.assertEqual(r['status'],'succeeded')
        self.assertEqual(self.store.get_task(other['task_id'])['status'],'queued')

    async def test_interrupt(self):
        started=asyncio.Event()
        async def turn(team,d):
            started.set(); await asyncio.Event().wait()
        self.bridge.run_turn=turn
        task=asyncio.create_task(self.scheduler.run('r','architect','start'))
        await started.wait(); task.cancel()
        with self.assertRaises(asyncio.CancelledError): await task
        s=await self.bus.submit('r','architect','start')
        self.assertEqual(self.store.get_task(s['task_id'])['status'],'interrupted')

if __name__=='__main__': unittest.main(verbosity=2)
