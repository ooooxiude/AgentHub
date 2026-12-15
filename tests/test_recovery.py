import tempfile, unittest
from pathlib import Path
from fastapi.testclient import TestClient
from collaboration.store import AgentStore, ConflictError
from collaboration.workspace import WorkspaceManager
from collaboration.approval import ApprovalManager
from collaboration.message_bus import Delivery
from collaboration.run_service import RunService
from collaboration.progress_api import create_app
from tests.test_progress_api import FakeBridge

class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name); self.manager=WorkspaceManager(self.root/'ws'); self.store=AgentStore(self.root/'db')
        self.ws=self.manager.create('recovery'); self.wid=self.ws.id
        self.store.register_workspace(self.ws)
        self.base=f'/api/workspaces/{self.wid}/runs'
        self.svc=RunService(self.store,self.manager,bridge_factory=FakeBridge)
        self.client=TestClient(create_app(self.svc,allowed_hosts=['testserver'])); self.client.__enter__(); self.addCleanup(self.client.__exit__,None,None,None)
    def new(self,request='req'):
        return self.store.submit(self.wid,request,'developer','write')
    def test_stop_fence(self):
        r=self.new(); rid=r['run_id']; d=Delivery.from_row(self.store.claim(r['task_id']))
        child=self.store.delegate_active(d.task_id,d.attempt,'child','reviewer','review')
        a=ApprovalManager(self.store,self.ws); aid=a.gate(d,'call','write',{'path':'x','content':'x'})['approval_id']
        self.assertTrue(a.decide(aid,True)); self.assertTrue(self.store.request_stop(self.wid,rid)); self.assertFalse(self.store.request_stop(self.wid,rid))
        self.assertFalse(a.decide(aid,True)); self.assertEqual(a.pending(rid),[])
        with self.assertRaises(PermissionError): a.gate(d,'call','write',{'path':'x','content':'x'})
        with self.assertRaises(ConflictError): self.store.delegate_active(d.task_id,d.attempt,'late','reviewer','review')
        self.assertIsNone(self.store.claim(child['task_id'])); self.assertFalse(self.store.finish(d.task_id,d.attempt,'succeeded')); self.assertFalse(self.store.record_tool_event(d.task_id,d.attempt,{}))
        self.assertIsNone(self.store.settle_run(self.wid,rid)); self.assertEqual(self.store.settle_run(self.wid,rid,True)['status'],'interrupted')
        self.assertEqual(self.store.get_task(child['task_id'])['status'],'cancelled')
        self.assertEqual(sum(e['kind']=='stop_requested' for e in self.store.events_after(rid)),1)
    def test_queued_stop(self):
        r=self.new(); self.store.request_stop(self.wid,r['run_id']); self.assertIsNone(self.store.claim(r['task_id'])); self.assertEqual(self.store.settle_run(self.wid,r['run_id'],True)['status'],'cancelled')
    def test_stop_during_approval(self):
        r=self.client.post(self.base,json={'request_id':'req','recipient':'developer','content':'write'}).json(); rid=r['run_id']; base=self.base+'/'+rid
        with self.client.websocket_connect(f'/ws/workspaces/{self.wid}/runs/{rid}') as ws:
            while True:
                e=ws.receive_json()
                if e['kind']=='approval_requested': break
            aid=e['payload']['approval_id']
            self.assertEqual(self.client.post(base+'/stop').json()['status'],'interrupted')
            self.assertEqual(self.client.post(base+'/stop').json()['status'],'interrupted')
            self.assertEqual(self.client.post(base+'/approvals/'+aid,json={'allow':True}).status_code,409)
            while e['kind']!='run_settled': e=ws.receive_json()
        self.assertFalse((self.ws.files/'result.txt').exists()); self.assertEqual(self.store.get_task(r['task_id'])['attempt'],1)
        self.assertEqual(self.client.post(self.base,json={'request_id':'req','recipient':'developer','content':'write'}).json()['run_id'],rid)
    def test_recovery_requires_confirmation(self):
        r=self.new(); rid=r['run_id']; self.store.claim(r['task_id']); base=self.base+'/'+rid
        self.assertEqual(self.client.get(base).json()['status'],'recovery_required')
        self.assertEqual(self.client.post(base+'/stop').status_code,409)
        self.assertEqual(self.client.post(base+'/recover',json={'confirmed':False}).status_code,409)
        self.assertEqual(self.client.post(base+'/recover',json={'confirmed':True}).json()['status'],'interrupted')
        self.assertEqual(self.client.post(base+'/recover',json={'confirmed':True}).json()['status'],'interrupted')
        self.assertEqual(self.store.get_task(r['task_id'])['attempt'],1)
        self.assertNotIn(self.wid,self.svc._runtimes)
    def test_recovery_scope(self):
        r=self.new(); other=self.manager.create('other'); self.assertEqual(self.client.post(f'/api/workspaces/{other.id}/runs/{r["run_id"]}/recover',json={'confirmed':True}).status_code,404)

if __name__=='__main__': unittest.main(verbosity=2)
