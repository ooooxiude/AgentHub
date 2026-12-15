import unittest
from tests import test_progress_api as fixtures
from collaboration.store import AgentStore

class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.ProgressTests('test_disconnect_replay_and_approval'); self.f.setUp(); self.addCleanup(self.f.doCleanups)
        self.c=self.f.client
    def test_manage_and_preserve(self):
        f=self.f; c=self.c; rid=f.submit(); url=f.base+'/'+rid
        self.assertEqual(c.delete(url).status_code,409)
        self.assertEqual(c.patch(url,json={'title':'new'}).status_code,409)
        self.assertEqual(c.post(url+'/stop',json={}).status_code,200)
        self.assertEqual(c.patch(url,json={'title':'  LRU  '}).json(),{'title':'LRU'})
        self.assertEqual(c.get(f.base).json()[0]['title'],'LRU')
        self.assertEqual(c.patch(url,json={'title':'   '}).status_code,400)
        self.assertEqual(AgentStore(f.store.path).list_runs(f.wid)[0]['title'],'LRU')
        file=f.manager.load(f.wid).files/'keep.py'; file.write_text('keep')
        with c.websocket_connect(f'/ws/workspaces/{f.wid}/runs/{rid}') as ws:
            ws.receive_json()
            self.assertEqual(c.delete(url).status_code,200)
        self.assertEqual(c.delete(url).status_code,200)
        self.assertEqual(c.get(f.base).json(),[])
        self.assertEqual(c.get(url).status_code,404)
        self.assertEqual(c.get(url+'/events').status_code,404)
        self.assertEqual(c.post(f.base,json=f.body).status_code,410)
        self.assertEqual(file.read_text(),'keep')
        self.assertEqual(AgentStore(f.store.path).list_runs(f.wid),[])
        self.assertEqual(sum(e['kind']=='history_deleted' for e in f.store.events_after(rid)),1)
        self.assertEqual(c.post(f.base,json={**f.body,'request_id':'new'}).status_code,202)
    def test_scope_and_recovery(self):
        f=self.f; c=self.c; f.store.register_workspace(f.manager.load(f.wid))
        rid=f.store.submit(f.wid,'req','developer','write')['run_id']; url=f.base+'/'+rid
        other=c.post('/api/workspaces',json={'name':'other'}).json()['id']; foreign=f'/api/workspaces/{other}/runs/{rid}'
        self.assertEqual(c.delete(foreign).status_code,404)
        self.assertEqual(c.patch(foreign,json={'title':'x'}).status_code,404)
        self.assertEqual(c.delete(url).status_code,409)
        self.assertEqual(c.post(url+'/recover',json={'confirmed':True}).status_code,200)
        self.assertEqual(c.delete(url).status_code,200)

if __name__=='__main__': unittest.main(verbosity=2)
