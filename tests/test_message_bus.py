import asyncio
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from collaboration.workspace import WorkspaceManager
from collaboration.store import AgentStore, ConflictError
from collaboration.message_bus import PersistentMessageBus

class BusTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.workspace = WorkspaceManager(self.root/'ws').create('test')
        self.store = AgentStore(self.root/'ledger.db')
        self.bus = PersistentMessageBus(self.store,self.workspace,max_messages=3)
        await self.bus.initialize()

    async def initial(self):
        await self.bus.submit('initial','architect','plan')
        return await self.bus.receive('architect')

    async def test_round_trip(self):
        a = await self.initial()
        r = await self.bus.delegate(a,'tool1','developer','implement')
        self.assertTrue(await self.bus.finish(a,'succeeded'))
        d = await self.bus.receive('developer')
        self.assertEqual((d.sender,d.parent_message_id,d.task_id),('architect',a.message_id,r['task_id']))
        await self.bus.delegate(d,'tool1','architect','feedback')
        await self.bus.finish(d,'succeeded')
        again = await self.bus.receive('architect')
        self.assertEqual(again.content,'feedback')
        self.assertEqual(again.run_id,a.run_id)
        self.assertTrue(await self.bus.finish(again,'succeeded'))

    async def test_fifo_and_parallel(self):
        a = await self.bus.submit('a','developer','first')
        b = await self.bus.submit('b','developer','second')
        await self.bus.submit('c','reviewer','review')
        self.assertEqual([r['id'] for r in await self.bus.inbox('developer')],[a['task_id'],b['task_id']])
        claims = await asyncio.gather(*(self.bus.receive('developer') for _ in range(16)))
        self.assertEqual(sum(x is not None for x in claims),1)
        d = next(x for x in claims if x)
        self.assertEqual(d.task_id,a['task_id'])
        self.assertIsNotNone(await self.bus.receive('reviewer'))
        await self.bus.finish(d,'succeeded')
        self.assertEqual((await self.bus.receive('developer')).task_id,b['task_id'])

    async def test_duplicate_and_budget(self):
        a=await self.initial()
        rows=await asyncio.gather(*(self.bus.delegate(a,'same','developer','work') for _ in range(12)))
        self.assertEqual(sum(r['created'] for r in rows),1)
        self.assertEqual(len({r['task_id'] for r in rows}),1)
        with self.assertRaises(ConflictError): await self.bus.delegate(a,'same','developer','different')
        await self.bus.delegate(a,'other','reviewer','review')
        self.assertFalse((await self.bus.delegate(a,'same','developer','work'))['created'])
        with self.assertRaises(ConflictError): await self.bus.delegate(a,'over','reviewer','more')

    async def test_stale_and_forged(self):
        a=await self.initial()
        with self.assertRaises(ValueError): await self.bus.delegate(replace(a,recipient='developer'),'x','reviewer','bad')
        with self.assertRaises(ValueError): await self.bus.delegate(a,'x','architect','self')
        await self.bus.finish(a,'interrupted')
        with self.assertRaises(ConflictError): await self.bus.delegate(a,'x','reviewer','late')
        self.assertFalse(await self.bus.finish(a,'succeeded'))

    async def test_restart_and_isolation(self):
        await self.bus.submit('x','developer','durable')
        other=WorkspaceManager(self.root/'ws').create('other')
        ob=PersistentMessageBus(self.store,other); await ob.initialize()
        self.assertEqual(await ob.inbox('developer'),[])
        reopened=PersistentMessageBus(AgentStore(self.store.path),self.workspace)
        d=await reopened.receive('developer')
        self.assertEqual(d.content,'durable')
        with self.assertRaises(ValueError): await ob.finish(d,'succeeded')
        self.assertIsNone(await reopened.receive('developer'))
        self.assertTrue(await reopened.finish(d,'succeeded'))

    async def test_invalid_target(self):
        a=await self.initial()
        with self.assertRaises(KeyError): await self.bus.delegate(a,'x','missing','bad')
        self.assertEqual(len(self.store.events_after(a.run_id)),2)

if __name__=='__main__': unittest.main(verbosity=2)
