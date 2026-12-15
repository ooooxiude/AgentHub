import asyncio
import shutil
import tempfile
import unittest
from pathlib import Path
from collaboration.workspace import WorkspaceManager
from collaboration.worktree import WorktreeManager, WorktreeError
from collaboration.team_sessions import TeamSessions
from collaboration.approval import ApprovalManager


@unittest.skipUnless(shutil.which('git'), 'Git required')
class WorktreeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='agenthub git ')
        self.addCleanup(tmp.cleanup)
        self.ws = WorkspaceManager(Path(tmp.name)/'spaces').create('git')
        self.m = WorktreeManager(self.ws)
        self.git('init', '-b', 'integration')
        self.git('config', 'user.name', 'AgentHub Test')
        self.git('config', 'user.email', 'test@example.invalid')
        (self.ws.files/'base.txt').write_text('base\n')
        self.commit(self.ws.files, 'base.txt')

    def git(self, *args, cwd=None):
        return self.m._git(*args, cwd=cwd).stdout.strip()

    def commit(self, cwd, filename):
        self.git('add', '--', filename, cwd=cwd)
        self.git('commit', '-m', 'test commit', cwd=cwd)

    def test_isolation_and_reopen(self):
        self.assertEqual(self.ws.agent_files('developer'), self.ws.files)
        self.m.enable()
        a = self.ws.agent_files('developer')
        b = self.ws.agent_files('reviewer')
        self.assertNotEqual(a,b)
        self.assertEqual(self.git('rev-parse','HEAD',cwd=a), self.git('rev-parse','HEAD',cwd=b))
        (a/'base.txt').write_text('changed\n')
        self.assertEqual((b/'base.txt').read_text(),'base\n')
        loaded = WorkspaceManager(self.ws.directory.parent).load(self.ws.id)
        self.assertEqual(loaded.agent_files('developer'),a)
        self.m.enable()  # idempotent, does not erase dirty worker files
        self.assertEqual((a/'base.txt').read_text(),'changed\n')
        self.assertTrue(self.m.status()[1]['dirty'])

    def test_merge_cleanup(self):
        self.m.enable()
        a=self.ws.agent_files('developer')
        (a/'new.txt').write_text('new\n')
        with self.assertRaises(WorktreeError): self.m.remove('developer')
        with self.assertRaises(WorktreeError): self.m.merge('developer')
        self.commit(a,'new.txt')
        with self.assertRaises(WorktreeError): self.m.remove('developer')
        self.m.merge('developer')
        self.assertEqual((self.ws.files/'new.txt').read_text(),'new\n')
        self.m.remove('developer')
        with self.assertRaises(WorktreeError): self.ws.agent_files('developer')
        self.m.enable()  # reattach preserved branch
        self.assertEqual((self.ws.agent_files('developer')/'new.txt').read_text(),'new\n')
        for agent in self.ws.agents: self.m.remove(agent.id)
        self.m.disable()
        self.assertEqual(self.ws.agent_files('developer'),self.ws.files)

    def test_conflict_aborts(self):
        self.m.enable()
        a=self.ws.agent_files('developer')
        b=self.ws.agent_files('reviewer')
        for path,text in [(a,'A\n'),(b,'B\n')]:
            (path/'base.txt').write_text(text); self.commit(path,'base.txt')
        self.m.merge('developer')
        before=self.git('rev-parse','HEAD')
        with self.assertRaises(WorktreeError): self.m.merge('reviewer')
        self.assertEqual(self.git('rev-parse','HEAD'),before)
        self.assertEqual(self.git('status','--porcelain'),'')
        self.assertEqual((b/'base.txt').read_text(),'B\n')

    def test_sync_and_divergence(self):
        self.m.enable()
        a=self.ws.agent_files('developer'); b=self.ws.agent_files('reviewer')
        (a/'feature.txt').write_text('feature'); self.commit(a,'feature.txt')
        with self.assertRaises(WorktreeError): self.m.sync('developer')
        self.m.merge('developer')
        self.m.sync('reviewer')
        self.assertEqual((b/'feature.txt').read_text(),'feature')
        self.m.sync('developer')
        self.assertEqual(self.git('rev-parse','HEAD',cwd=a),self.git('rev-parse','HEAD'))

    def test_dirty_base_rejected(self):
        (self.ws.files/'untracked.txt').write_text('preserve')
        with self.assertRaises(WorktreeError): self.m.enable()
        self.assertFalse(self.m.enabled())

    def test_session_routing(self):
        self.m.enable()
        from tests.test_team_sessions import FakePi
        seen=[]
        def factory(**kw):
            seen.append(kw['workspace']); return FakePi(**kw)
        async def go():
            async with TeamSessions(self.ws,factory=factory) as team:
                await asyncio.gather(team.prompt('developer','a'),team.prompt('reviewer','b'))
        asyncio.run(go())
        self.assertEqual(set(seen),{self.ws.agent_files('developer'),self.ws.agent_files('reviewer')})

    def test_approval_scope(self):
        self.m.enable()
        # policy is pure with respect to the ledger; existing gate tests cover DB binding.
        manager=ApprovalManager.__new__(ApprovalManager)
        manager.workspace=self.ws
        a=self.ws.agent_files('developer'); b=self.ws.agent_files('reviewer')
        self.assertEqual(manager.policy('write',{'path':'new.py'},'developer','workspace',agent_id='developer'),'allow')
        self.assertEqual(manager.policy('read',{'path':str(b/'base.txt')},agent_id='developer'),'deny')
        self.assertEqual(manager.policy('read',{'path':str(self.ws.files/'base.txt')},agent_id='developer'),'deny')
        self.assertEqual(manager.policy('read',{'path':str(a/'.git')},agent_id='developer'),'deny')
