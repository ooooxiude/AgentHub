import asyncio
import shutil
import tempfile
import unittest
from pathlib import Path
from collaboration.workspace import WorkspaceManager
from collaboration.worktree import WorktreeManager, WorktreeError
from collaboration.maintenance_lock import MaintenanceLock
from collaboration.integration import IntegrationManager
from collaboration.run_service import RunService
from collaboration.store import AgentStore, ConflictError
from tests.test_progress_api import FakeBridge


@unittest.skipUnless(shutil.which('git'), 'Git required')
class IntegrationTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.manager=WorkspaceManager(self.root/'ws')
        self.ws=self.manager.create('integration')
        self.g=WorktreeManager(self.ws)
        self.g._git('init','-b','integration')
        self.g._git('config','user.name','Test'); self.g._git('config','user.email','test@example.invalid')
        (self.ws.files/'base.txt').write_text('base\n')
        self.g._git('add','.'); self.g._git('commit','-m','base')
        self.g.enable()
        self.m=IntegrationManager(self.ws)

    def commit(self,agent,path,content='ok\n'):
        cwd=self.ws.agent_files(agent); p=cwd/path; p.parent.mkdir(parents=True,exist_ok=True); p.write_text(content)
        self.g._git('add','--',path,cwd=cwd); self.g._git('commit','-m','worker',cwd=cwd)

    def reserve(self,agent,path): return self.m.reserve(agent,'task-label',[path])['id']

    def test_scope_conflict_and_release(self):
        a=self.reserve('developer','src')
        with self.assertRaises(WorktreeError): self.reserve('reviewer','SRC/a.py')
        with self.assertRaises(ValueError): self.reserve('reviewer','../escape')
        self.m.cancel(a)
        self.reserve('reviewer','src/a.py')

    def test_fifo_persistent_merge(self):
        a=self.reserve('developer','a.txt'); b=self.reserve('reviewer','b.txt')
        self.commit('developer','a.txt'); self.commit('reviewer','b.txt')
        self.m.enqueue(b); self.m.enqueue(a)
        m=IntegrationManager(self.ws)
        self.assertEqual(m.apply_next()['id'],b)
        self.assertEqual(m.apply_next()['id'],a)
        self.assertIsNone(m.apply_next())
        self.assertTrue((self.ws.files/'a.txt').exists()); self.assertTrue((self.ws.files/'b.txt').exists())

    def test_scope_violation(self):
        a=self.reserve('developer','allowed.txt'); self.commit('developer','outside.txt')
        with self.assertRaises(WorktreeError): self.m.enqueue(a)
        self.assertEqual(self.m._get(a)['state'],'reserved')

    def test_stale_source(self):
        a=self.reserve('developer','src'); self.commit('developer','src/a'); self.m.enqueue(a)
        self.commit('developer','src/b')
        with self.assertRaises(WorktreeError): self.m.apply_next()
        self.assertFalse((self.ws.files/'src').exists())

    def test_validation_abort(self):
        a=self.reserve('developer','bad.txt'); self.commit('developer','bad.txt','bad  \n'); self.m.enqueue(a)
        head=self.g._base()
        with self.assertRaises(WorktreeError): self.m.apply_next()
        self.assertEqual(self.g._base(),head); self.g._clean(self.ws.files)
        self.assertEqual(self.m._get(a)['state'],'failed')
        self.assertTrue((self.ws.agent_files('developer')/'bad.txt').exists())

    def test_recovery_barrier(self):
        a=self.reserve('developer','a'); self.commit('developer','a'); self.m.enqueue(a)
        self.m._update(a,state='applying',before_head=self.g._base())
        with self.assertRaises(WorktreeError): IntegrationManager(self.ws).apply_next()
        self.assertEqual(self.m.recover(a)['state'],'failed')

    def test_recover_committed_merge(self):
        a=self.reserve('developer','a'); self.commit('developer','a'); self.m.enqueue(a)
        self.m._update(a,state='applying',before_head=self.g._base())
        self.g.merge('developer')
        self.assertEqual(self.m.recover(a)['state'],'merged')

    def test_overlap_with_landed_changes(self):
        a=self.reserve('developer','base.txt'); self.commit('developer','base.txt','A\n'); self.m.enqueue(a)
        self.commit('reviewer','base.txt','B\n'); self.g.merge('reviewer')
        with self.assertRaises(WorktreeError): self.m.apply_next()
        self.assertEqual((self.ws.files/'base.txt').read_text(),'B\n')

    def test_lock_and_host(self):
        async def go():
            svc=RunService(AgentStore(self.root/'store.sqlite'),self.manager,bridge_factory=FakeBridge)
            with MaintenanceLock(self.ws):
                with self.assertRaises(ConflictError): await svc._runtime(self.ws.id)
            await svc._runtime(self.ws.id)
            try:
                with self.assertRaises(WorktreeError): MaintenanceLock(self.ws).acquire()
            finally: await svc.close()
            with MaintenanceLock(self.ws): pass
        asyncio.run(go())

    def test_scope_approval(self):
        from collaboration.approval import ApprovalManager
        policy=ApprovalManager.__new__(ApprovalManager); policy.workspace=self.ws
        a=self.reserve('developer','src')
        self.assertEqual(policy.policy('write',{'path':'src/a.py'},'developer','workspace',agent_id='developer'),'allow')
        self.assertEqual(policy.policy('write',{'path':'outside.py'},'developer','workspace',agent_id='developer'),'deny')
        self.assertEqual(policy.policy('write',{'path':'tests/test_a.py'},'reviewer','workspace',agent_id='reviewer'),'deny')
        self.commit('developer','src/a.py'); self.m.enqueue(a)
        self.assertEqual(policy.policy('write',{'path':'src/a.py'},'developer','workspace',agent_id='developer'),'deny')
        self.m.cancel(a)
        self.assertEqual(policy.policy('write',{'path':'outside.py'},'developer','workspace',agent_id='developer'),'allow')
