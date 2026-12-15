import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from collaboration.agent_config import AgentConfig, default_team
from collaboration.workspace import WorkspaceManager


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.manager = WorkspaceManager(self.root)

    def test_default_team(self):
        w = self.manager.create('LRU')
        self.assertEqual([a.id for a in w.agents], ['architect', 'developer', 'reviewer'])
        self.assertTrue(all((a.provider, a.model) == ('deepseek', 'deepseek-flash') for a in w.agents))
        self.assertEqual(len({w.session_id(a.id) for a in w.agents}), 3)
        self.assertTrue(w.files.is_dir())

    def test_reload_preserves_identity_and_artifacts(self):
        w = self.manager.create('LRU')
        (w.files / 'hello.txt').write_bytes(b'hello')
        restored = WorkspaceManager(self.root).load(w.id)
        self.assertEqual(w, restored)
        self.assertEqual((restored.files / 'hello.txt').read_bytes(), b'hello')
        self.assertEqual(w.session_id('developer'), restored.session_id('developer'))
        self.assertEqual([x.id for x in self.manager.list()], [w.id])

    def test_workspace_isolation(self):
        a = self.manager.create('same title')
        b = self.manager.create('same title')
        self.assertNotEqual(a.files, b.files)
        self.assertNotEqual(a.session_id('developer'), b.session_id('developer'))
        (a.files / 'only_a.txt').touch()
        self.assertFalse((b.files / 'only_a.txt').exists())

    def test_custom_model_without_changing_role(self):
        team = default_team()
        custom = replace(team[0], provider='example-provider', model='example-model')
        w = self.manager.create('custom', (custom, *team[1:]))
        loaded = self.manager.load(w.id)
        self.assertEqual(loaded.agent('architect'), custom)
        self.assertEqual(loaded.agent('developer'), team[1])
        self.assertEqual(loaded.agent('architect').role, 'architect')

    def test_reject_invalid_inputs(self):
        team = default_team()
        for name, agents in [('', team), ('valid', ()), ('valid', (team[0], team[0]))]:
            with self.assertRaises(ValueError):
                self.manager.create(name, agents)
        with self.assertRaises(ValueError):
            replace(team[0], id='../escape')
        for invalid in ('../escape', 'not-a-uuid'):
            with self.assertRaises(ValueError):
                self.manager.load(invalid)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_unknown_agent(self):
        w = self.manager.create('LRU')
        with self.assertRaises(KeyError):
            w.session_id('missing')


if __name__ == '__main__':
    unittest.main(verbosity=2)
