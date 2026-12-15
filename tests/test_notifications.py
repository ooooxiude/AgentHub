import asyncio
import tempfile
from pathlib import Path
import unittest
from collaboration.workspace import WorkspaceManager
from collaboration.store import AgentStore, ConflictError
from collaboration.message_bus import PersistentMessageBus
from collaboration.tool_bridge import ToolBridge
from tests.test_tool_bridge import FakePi, post

class NotificationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        self.ws=WorkspaceManager(root/'ws').create('notices')
        self.store=AgentStore(root/'db.sqlite3')
        self.bus=PersistentMessageBus(self.store,self.ws,max_messages=4)
        await self.bus.initialize()
        await self.bus.submit('initial','architect','plan')
        self.a=await self.bus.receive('architect')

    async def test_passive_and_durable(self):
        n=await self.bus.notify(self.a,'notice','reviewer','FYI only')
        self.assertIsNone(n['task_id']); self.assertIsNone(await self.bus.receive('reviewer'))
        self.assertEqual(len(self.store.run_snapshot(self.ws.id,self.a.run_id)),1)
        reopened=AgentStore(self.store.path)
        self.assertEqual(reopened.notifications(self.ws.id,self.a.run_id,'reviewer')[0]['content'],'FYI only')
        self.assertEqual(reopened.notifications(self.ws.id,self.a.run_id,'developer'),[])
        self.assertTrue(any(e['kind']=='notification_sent' for e in reopened.events_after(self.a.run_id)))
        await self.bus.finish(self.a,'succeeded')
        self.assertEqual(self.store.settle_run(self.ws.id,self.a.run_id)['status'],'succeeded')

    async def test_idempotency_and_budget(self):
        results=await asyncio.gather(*(self.bus.notify(self.a,'same','reviewer','notice') for _ in range(8)))
        self.assertEqual(sum(r['created'] for r in results),1)
        with self.assertRaises(ConflictError): await self.bus.delegate(self.a,'same','reviewer','notice')
        with self.assertRaises(ConflictError): await self.bus.notify(self.a,'same','reviewer','changed')
        await self.bus.delegate(self.a,'work','developer','do work')
        await self.bus.notify(self.a,'another','reviewer','another')
        with self.assertRaises(ConflictError): await self.bus.notify(self.a,'over','reviewer','over')
        await self.bus.finish(self.a,'interrupted')
        with self.assertRaises(ConflictError): await self.bus.notify(self.a,'late','reviewer','late')

    async def test_bridge_notification_and_later_context(self):
        async with ToolBridge(self.bus) as bridge:
            prompts=[]
            class Pi(FakePi):
                async def prompt(self,text,timeout,on_event):
                    prompts.append(text)
                    return await super().prompt(text,timeout,on_event)
            async def callback(opts):
                code,data=await asyncio.to_thread(post,opts,{'action':'bind_turn'})
                self.assertEqual(code,200)
                nonce=data['turn_nonce']
                if len(prompts)==1:
                    code,data=await asyncio.to_thread(post,opts,{'tool':'notify','call_id':'n','params':{'recipient':'reviewer','content':'PREP_ONLY_MARKER'},'turn_nonce':nonce})
                    self.assertEqual(code,200); self.assertIsNone(data['task_id'])
                code,data=await asyncio.to_thread(post,opts,{'tool':'complete_task','call_id':'done','params':{'summary':'done'},'turn_nonce':nonce})
                self.assertEqual(code,200)
            async with bridge.make_team(factory=lambda **kw:Pi(callback,**kw)) as team:
                await bridge.run_turn(team,self.a)
                self.assertIsNone(await self.bus.receive('reviewer'))
                await self.bus.delegate(self.a,'review','reviewer','review existing code')
                await self.bus.finish(self.a,'succeeded')
                r=await self.bus.receive('reviewer')
                await bridge.run_turn(team,r)
                self.assertIn('PREP_ONLY_MARKER',prompts[-1])
                self.assertIn('never poll',prompts[-1].lower())
                await self.bus.finish(r,'succeeded')

if __name__=='__main__': unittest.main(verbosity=2)
