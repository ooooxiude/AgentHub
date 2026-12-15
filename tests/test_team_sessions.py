import asyncio
import tempfile
import unittest
from types import SimpleNamespace
from collaboration.workspace import WorkspaceManager
from collaboration.team_sessions import TeamSessions


class FakePi:
    def __init__(self, **config):
        self.config = config
        self.pid = id(self)
        self.messages = []
        self.active = 0
        self.closed = False

    async def start(self):
        pass

    async def prompt(self, text, timeout, on_event):
        assert not self.active
        self.active += 1
        try:
            self.messages.append(text)
            await asyncio.sleep(.01)
            return SimpleNamespace(success=text != 'fail', output=text, error='failure')
        finally:
            self.active -= 1

    async def close(self):
        self.closed = True
        self.pid = None


class TeamTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.workspace = WorkspaceManager(self.tmp.name).create('test')
        self.created = []
        def factory(**kw):
            obj = FakePi(**kw)
            self.created.append(obj)
            return obj
        self.team = TeamSessions(self.workspace, factory=factory)
        self.addAsyncCleanup(self.team.close)

    async def test_lazy_and_reuse(self):
        self.assertEqual(self.created, [])
        await self.team.prompt('developer', 'one')
        await self.team.prompt('developer', 'two')
        self.assertEqual(len(self.created), 1)
        self.assertIn('Role:', self.created[0].messages[0])
        self.assertEqual(self.created[0].messages[1], 'two')
        self.assertEqual(self.team.snapshot()[1]['turns'], 2)

    async def test_isolation(self):
        await asyncio.gather(self.team.prompt('developer', 'a'), self.team.prompt('reviewer', 'b'))
        self.assertEqual(len(self.created), 2)
        self.assertNotEqual(self.created[0].pid, self.created[1].pid)
        self.assertEqual(self.created[0].config['workspace'], self.created[1].config['workspace'])
        self.assertEqual([len(s.messages) for s in self.created], [1, 1])

    async def test_serial(self):
        await asyncio.gather(*(self.team.prompt('developer', str(i)) for i in range(5)))
        self.assertEqual(len(self.created), 1)
        self.assertEqual(len(self.created[0].messages), 5)

    async def test_parallel(self):
        a = asyncio.create_task(self.team.prompt('developer', 'a'))
        b = asyncio.create_task(self.team.prompt('reviewer', 'b'))
        await asyncio.sleep(0)
        self.assertEqual([s.active for s in self.created], [1, 1])
        await asyncio.gather(a, b)

    async def test_failure_reset(self):
        await self.team.prompt('developer', 'first')
        result = await self.team.prompt('developer', 'fail')
        self.assertFalse(result.success)
        self.assertTrue(self.created[0].closed)
        with self.assertRaises(RuntimeError):
            await self.team.prompt('developer', 'no replay')
        await self.team.reset('developer')
        await self.team.prompt('developer', 'new')
        self.assertEqual(len(self.created), 2)
        self.assertEqual(self.team.snapshot()[1]['generation'], 2)

    async def test_cancel(self):
        task = asyncio.create_task(self.team.prompt('developer', 'a'))
        await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(self.created[0].closed)
        self.assertEqual(self.team.snapshot()[1]['state'], 'failed')

    async def test_close(self):
        await self.team.prompt('developer', 'a')
        await self.team.close()
        self.assertTrue(self.created[0].closed)
        with self.assertRaises(RuntimeError):
            await self.team.prompt('reviewer', 'b')
        self.assertTrue(all(s['state'] == 'closed' for s in self.team.snapshot()))

    async def test_invalid(self):
        with self.assertRaises(KeyError):
            await self.team.prompt('unknown', 'a')
        with self.assertRaises(ValueError):
            await self.team.prompt('developer', '')
        self.assertEqual(self.created, [])

if __name__ == '__main__':
    unittest.main(verbosity=2)
