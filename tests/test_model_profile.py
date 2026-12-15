import os
import tempfile
import unittest
from unittest.mock import patch, AsyncMock
from types import SimpleNamespace
from pathlib import Path
from collaboration.model_profile import configured_team, relay_config, RELAY_KEYS
from collaboration.workspace import WorkspaceManager
from agent_runtime.pi_session import PiSession
from scripts.configure_relay import merge_providers


def relay_env():
    env = {'AGENTHUB_MODEL_PROFILE': 'relay'}
    for family in ('CLAUDE', 'GPT', 'DEEPSEEK'):
        p = 'AGENTHUB_' + family + '_'
        env.update({p+'API_KEY': 'dummy', p+'BASE_URL': 'https://example.invalid/v1', p+'MODEL': family.lower()+'-test'})
    return env


class ProfileTests(unittest.TestCase):
    def test_default(self):
        self.assertTrue(all(a.provider == 'deepseek' and a.model == 'deepseek-flash' for a in configured_team({})))

    def test_role_snapshot_and_no_keys(self):
        env = relay_env()
        with tempfile.TemporaryDirectory() as root:
            m = WorkspaceManager(root, team_factory=lambda: configured_team(env))
            w = m.create('relay')
            self.assertEqual([a.provider for a in w.agents], ['relay-claude', 'relay-gpt', 'relay-deepseek'])
            self.assertEqual([a.model for a in w.agents], ['claude-test', 'gpt-test', 'deepseek-test'])
            self.assertNotIn('dummy', (w.directory/'workspace.json').read_text(encoding='utf-8'))
            env['AGENTHUB_MODEL_PROFILE'] = 'deepseek'
            self.assertEqual(m.load(w.id), w)
            self.assertEqual(m.create('default').agents[0].provider, 'deepseek')

    def test_invalid_and_merge(self):
        env = relay_env()
        config = relay_config(env)
        self.assertEqual(config['relay-claude']['apiKey'], '$AGENTHUB_CLAUDE_API_KEY')
        self.assertNotIn('dummy', str(config))
        self.assertIn('existing', merge_providers({'providers': {'existing': {}}}, config)['providers'])
        env['AGENTHUB_GPT_BASE_URL'] = 'https://user:secret@example.invalid/v1'
        with self.assertRaises(ValueError): relay_config(env)
        with self.assertRaises(ValueError): configured_team({'AGENTHUB_MODEL_PROFILE': 'relay'})


class ProcessEnvTests(unittest.IsolatedAsyncioTestCase):
    async def test_other_relay_keys_not_inherited(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, relay_env(), clear=True):
            session = PiSession(Path(root), 'relay-gpt', 'gpt-test', command=['dummy'])
            process = SimpleNamespace(stderr=SimpleNamespace(read=AsyncMock(return_value=b'')))
            with patch('asyncio.create_subprocess_exec', new_callable=AsyncMock, return_value=process) as spawn:
                await session.start()
                await session._stderr_task
                env = spawn.call_args.kwargs['env']
                self.assertEqual(env[RELAY_KEYS['relay-gpt']], 'dummy')
                self.assertNotIn(RELAY_KEYS['relay-claude'], env)
                self.assertNotIn(RELAY_KEYS['relay-deepseek'], env)

if __name__ == '__main__': unittest.main(verbosity=2)
