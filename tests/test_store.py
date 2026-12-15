import concurrent.futures
from pathlib import Path
import sqlite3
import tempfile
import unittest
from collaboration.workspace import WorkspaceManager
from collaboration.store import AgentStore, ConflictError

class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.workspace = WorkspaceManager(root/'workspaces').create('test')
        self.store = AgentStore(root/'ledger.db')
        self.store.register_workspace(self.workspace)
    def submit(self, key='req', recipient='developer', content='implement'):
        return self.store.submit(self.workspace.id,key,recipient,content)
    def test_reopen(self):
        r=self.submit()
        s=AgentStore(self.store.path)
        s.register_workspace(self.workspace)
        self.assertEqual(s.get_task(r['task_id'])['status'],'queued')
        self.assertEqual(s.events_after(r['run_id'])[0]['kind'],'task_queued')
    def test_idempotency(self):
        a,b=self.submit(),self.submit()
        self.assertTrue(a['created']); self.assertFalse(b['created'])
        self.assertEqual(a['task_id'],b['task_id'])
        with self.assertRaises(ConflictError): self.submit(content='other')
    def test_concurrent_submit(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            rows=list(pool.map(lambda _: self.submit(),range(16)))
        self.assertEqual(sum(r['created'] for r in rows),1)
        self.assertEqual(len({r['task_id'] for r in rows}),1)
    def test_atomic_claim(self):
        r=self.submit()
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            rows=list(pool.map(lambda _: self.store.claim(r['task_id']),range(16)))
        self.assertEqual(sum(x is not None for x in rows),1)
    def test_agent_serial_and_parallel(self):
        a,b,c=self.submit('a'),self.submit('b'),self.submit('c','reviewer')
        self.assertIsNotNone(self.store.claim(a['task_id']))
        self.assertIsNone(self.store.claim(b['task_id']))
        self.assertIsNotNone(self.store.claim(c['task_id']))
        self.assertTrue(self.store.finish(a['task_id'],1,'succeeded'))
        self.assertIsNotNone(self.store.claim(b['task_id']))
    def test_fencing(self):
        r=self.submit(); tid=r['task_id']; self.store.claim(tid)
        self.assertFalse(self.store.finish(tid,2,'succeeded'))
        self.assertTrue(self.store.finish(tid,1,'interrupted'))
        self.assertFalse(self.store.finish(tid,1,'succeeded'))
        self.assertEqual(self.store.get_task(tid)['status'],'interrupted')
    def test_delegate(self):
        r=self.submit(); args=(r['run_id'],'d','developer','reviewer','review',r['message_id'])
        a,b=self.store.delegate(*args),self.store.delegate(*args)
        self.assertEqual(a['task_id'],b['task_id']); self.assertFalse(b['created'])
        with self.assertRaises(ValueError): self.store.delegate(r['run_id'],'x','architect','reviewer','bad',r['message_id'])
    def test_rollback(self):
        with self.assertRaises(sqlite3.IntegrityError): self.submit(recipient='missing')
        self.assertTrue(self.submit()['created'])
    def test_event_replay(self):
        a,b=self.submit('a'),self.submit('b','reviewer')
        self.store.claim(a['task_id']); self.store.finish(a['task_id'],1,'succeeded',{'ok':True})
        first=self.store.events_after(a['run_id'],limit=1)
        rest=self.store.events_after(a['run_id'],first[0]['seq'])
        self.assertEqual([e['kind'] for e in rest],['task_started','task_succeeded'])
        self.assertEqual(len(self.store.events_after(b['run_id'])),1)
    def test_finish_rollback(self):
        r=self.submit(); tid=r['task_id']; self.store.claim(tid)
        with self.assertRaises(TypeError): self.store.finish(tid,1,'succeeded',object())
        self.assertEqual(self.store.get_task(tid)['status'],'running')
        self.assertTrue(self.store.finish(tid,1,'succeeded'))

if __name__=='__main__': unittest.main(verbosity=2)
