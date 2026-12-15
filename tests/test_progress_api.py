import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from fastapi.testclient import TestClient
from collaboration.workspace import WorkspaceManager
from collaboration.store import AgentStore
from collaboration.tool_bridge import TurnResult
from collaboration.approval import ApprovalManager
from collaboration.run_service import RunService
from collaboration.progress_api import create_app

class FakeBridge:
    def __init__(self,bus):
        self.bus=bus; self.approvals=ApprovalManager(bus.store,bus.workspace,10)
        self.calls=0
    async def start(self): return self
    async def close(self): pass
    def make_team(self):
        async def close(): pass
        return SimpleNamespace(snapshot=lambda:[],close=close)
    async def run_turn(self,team,d,on_event=None):
        self.calls+=1
        if on_event: await on_event({'type':'tool_execution_start','toolCallId':'one','toolName':'write','args':{'path':'result.txt','content':'not recorded'}})
        args={'path':'result.txt','content':'ok'}
        for _ in range(300):
            gate=await asyncio.to_thread(self.approvals.gate,d,'one','write',args)
            if gate['decision']!='pending': break
            await asyncio.sleep(.02)
        else: raise RuntimeError('test approval timeout')
        if gate['decision']=='allow': (self.bus.workspace.files/'result.txt').write_text('ok')
        if on_event: await on_event({'type':'tool_execution_end','toolCallId':'one','toolName':'write','isError':gate['decision']!='allow'})
        return TurnResult(SimpleNamespace(success=True,output='finished',error=''),'finished')

class ProgressTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        root=Path(self.tmp.name); self.manager=WorkspaceManager(root/'ws'); self.store=AgentStore(root/'db')
        self.svc=RunService(self.store,self.manager,bridge_factory=FakeBridge)
        self.client=TestClient(create_app(self.svc,allowed_hosts=['testserver'])); self.client.__enter__(); self.addCleanup(self.client.__exit__,None,None,None)
        self.wid=self.client.post('/api/workspaces',json={'name':'test'}).json()['id']
        self.base=f'/api/workspaces/{self.wid}/runs'; self.body={'request_id':'req','recipient':'developer','content':'write'}
    def submit(self):
        r=self.client.post(self.base,json=self.body); self.assertEqual(r.status_code,202,r.text); return r.json()['run_id']
    def test_disconnect_replay_and_approval(self):
        rid=self.submit(); url=f'/ws/workspaces/{self.wid}/runs/{rid}'; base=self.base+'/'+rid
        with self.client.websocket_connect(url) as ws:
            while True:
                e=ws.receive_json()
                if e['kind']=='approval_requested': break
            cursor=e['seq']; aid=e['payload']['approval_id']
        self.assertEqual(self.client.get(base).json()['status'],'running')
        self.assertEqual(self.submit(),rid)
        self.assertEqual(self.client.post(self.base,json={**self.body,'request_id':'another'}).status_code,409)
        self.assertEqual(self.client.get(base+'/approvals').json()[0]['id'],aid)
        self.assertEqual(self.client.post(base+'/approvals/'+aid,json={'allow':True}).status_code,200)
        with self.client.websocket_connect(url+f'?last_seq={cursor}') as ws:
            replay=[]
            while True:
                e=ws.receive_json(); replay.append(e)
                if e['kind']=='run_settled': break
        self.assertTrue(all(e['seq']>cursor for e in replay)); self.assertEqual(len({e['seq'] for e in replay}),len(replay))
        self.assertIn('approval_consumed',[e['kind'] for e in replay]); self.assertIn('tool_event',[e['kind'] for e in replay])
        self.assertEqual(self.client.get(base).json()['status'],'succeeded')
        self.assertEqual(self.submit(),rid); self.assertEqual(self.svc._runtimes[self.wid].bridge.calls,1)
        self.assertEqual((self.manager.load(self.wid).files/'result.txt').read_text(),'ok')
        self.assertEqual(self.client.post(base+'/approvals/'+aid,json={'allow':True}).status_code,409)
    def test_scope_conflict_and_origins(self):
        rid=self.submit(); other=self.client.post('/api/workspaces',json={'name':'other'}).json()['id']
        self.assertEqual(self.client.get(f'/api/workspaces/{other}/runs/{rid}/events').status_code,404)
        self.assertEqual(self.client.post(self.base,json={**self.body,'content':'different'}).status_code,409)
        self.assertEqual(self.client.get(self.base+'/'+rid,headers={'origin':'https://example.org'}).status_code,403)
    def test_reopen_does_not_restart(self):
        ws=self.manager.load(self.wid); self.store.register_workspace(ws)
        r=self.store.submit(self.wid,'req','developer','write')
        self.assertEqual(self.submit(),r['run_id'])
        self.assertEqual(self.client.get(self.base+'/'+r['run_id']).json()['status'],'recovery_required')
        self.assertEqual(self.svc._runtimes[self.wid].bridge.calls,0)
    def test_two_observers_and_paged_replay(self):
        rid=self.submit(); base=self.base+'/'+rid; url=f'/ws/workspaces/{self.wid}/runs/{rid}'
        with self.client.websocket_connect(url) as one, self.client.websocket_connect(url) as two:
            first=one.receive_json(); second=two.receive_json()
            self.assertEqual(first,second)
            while first['kind']!='approval_requested': first=one.receive_json()
            aid=first['payload']['approval_id']
            self.assertEqual(self.client.post(base+'/approvals/'+aid,json={'allow':False}).status_code,200)
            while first['kind']!='run_settled': first=one.receive_json()
            while second['kind']!='run_settled': second=two.receive_json()
            self.assertEqual(first,second)
        cursor=0; all_events=[]
        while True:
            rows=self.client.get(base+'/events',params={'last_seq':cursor,'limit':2}).json()
            if not rows: break
            self.assertTrue(all(e['seq']>cursor for e in rows)); cursor=rows[-1]['seq']; all_events.extend(rows)
        self.assertEqual(all_events,self.store.events_after(rid))
        self.assertFalse((self.manager.load(self.wid).files/'result.txt').exists())

    def test_unsettled_terminal_tasks_need_recovery(self):
        ws=self.manager.load(self.wid); self.store.register_workspace(ws)
        r=self.store.submit(self.wid,'req','developer','write'); self.store.claim(r['task_id'])
        self.store.finish(r['task_id'],1,'succeeded')
        self.assertEqual(self.client.get(self.base+'/'+r['run_id']).json()['status'],'recovery_required')
        self.assertEqual(self.client.post(self.base,json={**self.body,'request_id':'new'}).status_code,409)

    def test_stale_tool_event(self):
        ws=self.manager.load(self.wid); self.store.register_workspace(ws)
        r=self.store.submit(self.wid,'x','developer','write'); self.store.claim(r['task_id'])
        self.assertTrue(self.store.record_tool_event(r['task_id'],1,{'phase':'start'}))
        self.store.finish(r['task_id'],1,'interrupted')
        self.assertFalse(self.store.record_tool_event(r['task_id'],1,{'phase':'end'}))

if __name__=='__main__': unittest.main(verbosity=2)
