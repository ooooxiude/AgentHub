import unittest
from tests import test_progress_api as fixture_module

class WorkspaceUITests(unittest.TestCase):
    def test_history_and_static(self):
        fixture=fixture_module.ProgressTests('test_disconnect_replay_and_approval')
        fixture.setUp()
        try:
            c=fixture.client
            self.assertEqual(c.get('/').status_code,200)
            self.assertIn('协作轨迹',c.get('/').text)
            self.assertNotIn('Single Agent',c.get('/').text)
            self.assertNotIn('127.0.0.1:8000',c.get('/').text)
            self.assertIn('MULTI-AGENT',c.get('/').text)
            self.assertEqual(c.get('/workspace-assets/app.js').status_code,200)
            self.assertEqual(c.get('/api/workspaces').json()[0]['id'],fixture.wid)
            self.assertEqual(c.get(fixture.base).json(),[])
            rid=fixture.submit()
            rows=c.get(fixture.base).json()
            self.assertEqual(len(rows),1)
            self.assertEqual(rows[0]['id'],rid)
            self.assertEqual(rows[0]['payload']['content'],'write')
            self.assertEqual(c.get(fixture.base+'/'+rid).status_code,200)
            self.assertEqual(fixture.submit(),rid)
            self.assertEqual(len(c.get(fixture.base).json()),1)
            self.assertEqual(c.post(fixture.base+'/'+rid+'/stop',json={}).status_code,200)
            self.assertIsNotNone(c.get(fixture.base).json()[0]['terminal'])
        finally:
            fixture.doCleanups()

if __name__=='__main__': unittest.main(verbosity=2)
