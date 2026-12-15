import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from collaboration.completion import artifact_evidence,normalize_contract
from collaboration.workspace import WorkspaceManager
from collaboration.store import AgentStore,ConflictError
from collaboration.message_bus import PersistentMessageBus
from collaboration.scheduler import AgentScheduler
from collaboration.tool_bridge import ToolBridge,TurnResult
from tests.test_tool_bridge import FakePi
from tests import test_progress_api as fixtures

class CompletionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        root=Path(tmp.name); self.ws=WorkspaceManager(root/'ws').create('test'); self.store=AgentStore(root/'db'); self.bus=PersistentMessageBus(self.store,self.ws); await self.bus.initialize()
    def scheduler(self,fn):return AgentScheduler(self.bus,SimpleNamespace(run_turn=fn),SimpleNamespace(snapshot=lambda:[]))
    async def test_missing_agent_and_file(self):
        async def turn(team,d):return TurnResult(SimpleNamespace(success=True,output='done',error=''),'done')
        r=await self.scheduler(turn).run('r','architect','start',{'required_agents':['architect','reviewer'],'required_artifacts':['REVIEW.md']})
        self.assertEqual(r['status'],'incomplete');self.assertEqual(r['counts'],{'succeeded':1})
        self.assertEqual([c['passed'] for c in r['acceptance']['checks']],[True,False,False])
        self.assertEqual(AgentStore(self.store.path).run_info(self.ws.id,r['run_id'])['terminal']['acceptance'],r['acceptance'])
    async def test_unverified_legacy(self):
        async def turn(team,d):return TurnResult(SimpleNamespace(success=True,output='done',error=''),'done')
        r=await self.scheduler(turn).run('r','architect','start');self.assertEqual(r['status'],'succeeded');self.assertEqual(r['acceptance']['status'],'unverified')
    async def test_contract_idempotency_and_paths(self):
        c={'required_agents':['reviewer','architect'],'required_artifacts':['a.py']}
        first=await self.bus.submit('r','architect','start',c)
        again=await self.bus.submit('r','architect','start',{'required_agents':['architect','reviewer','architect'],'required_artifacts':['a.py']})
        self.assertEqual(first['run_id'],again['run_id']);self.assertFalse(again['created'])
        with self.assertRaises(ConflictError):await self.bus.submit('r','architect','start',{'required_agents':['developer']})
        with self.assertRaises(ValueError):await self.bus.submit('invalid','architect','start',{'required_agents':['unknown']})
        for path in ['../x','/x','C:/x','a\\x','.env','NUL','a//b']:
            with self.subTest(path=path),self.assertRaises(ValueError):normalize_contract({'required_artifacts':[path]})
        outside=self.ws.directory/'secret.txt';outside.write_text('secret')
        link=self.ws.files/'link.txt'
        try:link.symlink_to(outside)
        except OSError:pass
        else:self.assertIsNone(artifact_evidence(self.ws.files,'link.txt'))
    async def _review_run(self,req,verdict='pass',mutate=False,omit=False):
        p=self.ws.files/'code.py'; p.write_text('original')
        async def turn(team,d):
            if d.recipient=='architect' and d.content=='start':await self.bus.delegate(d,'review','reviewer','review')
            if d.recipient=='reviewer':
                if mutate:await self.bus.delegate(d,'report','architect','change file')
                if not omit:return TurnResult(SimpleNamespace(success=True,output='review',error=''),'review',{'verdict':verdict,'artifacts':{'code.py':artifact_evidence(self.ws.files,'code.py')}})
            if d.content=='change file':p.write_text('changed')
            return TurnResult(SimpleNamespace(success=True,output='done',error=''),'done')
        return await self.scheduler(turn).run(req,'architect','start',{'required_agents':['reviewer'],'required_artifacts':['code.py'],'require_review':True})
    async def test_review_pass(self):
        r=await self._review_run('r');self.assertEqual(r['status'],'succeeded');self.assertEqual(r['acceptance']['status'],'passed')
        self.assertTrue(all(c['passed'] for c in r['acceptance']['checks']))
    async def test_review_missing_failed_or_changed(self):
        for i,kwargs in enumerate([{'omit':True},{'verdict':'fail'},{'mutate':True}]):
            with self.subTest(kwargs=kwargs):
                r=await self._review_run(str(i),**kwargs);self.assertEqual(r['status'],'incomplete');self.assertFalse(r['acceptance']['checks'][-1]['passed'])
    async def test_bridge_review_attestation_role_and_digest(self):
        (self.ws.files/'code.py').write_text('actual code')
        async with ToolBridge(self.bus) as bridge:
            async def callback(options):
                token=options['extra_env']['AGENTHUB_TOOL_TOKEN']; nonce=(await bridge.dispatch(token,{'action':'bind_turn'}))['turn_nonce']
                async def call(tool,params,call_id):return await bridge.dispatch(token,{'tool':tool,'call_id':call_id,'params':params,'turn_nonce':nonce})
                if token==bridge._tokens.get('architect'):
                    with self.assertRaises(ValueError):await call('complete_task',{'summary':'fake','review_verdict':'pass'},'fake')
                    await call('delegate_task',{'recipient':'reviewer','content':'review'},'r');await call('complete_task',{'summary':'delegated'},'c')
                else:await call('complete_task',{'summary':'reviewed','review_verdict':'pass'},'c')
            async with bridge.make_team(factory=lambda **kw:FakePi(callback,**kw)) as team:
                r=await AgentScheduler(self.bus,bridge,team).run('r','architect','start',{'require_review':True,'required_artifacts':['code.py']})
        self.assertEqual(r['status'],'succeeded');self.assertEqual(r['tasks'][-1]['result']['review']['artifacts']['code.py'],artifact_evidence(self.ws.files,'code.py'))

class CompletionAPITests(unittest.TestCase):
    def test_api_persists_contract_and_marks_missing(self):
        f=fixtures.ProgressTests('test_disconnect_replay_and_approval');f.setUp();self.addCleanup(f.doCleanups)
        body={**f.body,'contract':{'required_agents':['reviewer'],'required_artifacts':['result.txt']}}
        response=f.client.post(f.base,json=body);self.assertEqual(response.status_code,202,response.text);rid=response.json()['run_id'];base=f.base+'/'+rid
        with f.client.websocket_connect(f'/ws/workspaces/{f.wid}/runs/{rid}') as ws:
            while True:
                e=ws.receive_json()
                if e['kind']=='approval_requested':break
            self.assertEqual(f.client.post(base+'/approvals/'+e['payload']['approval_id'],json={'allow':True}).status_code,200)
            while True:
                if ws.receive_json()['kind']=='run_settled':break
        info=f.client.get(base).json();self.assertEqual(info['status'],'incomplete');self.assertFalse(info['terminal']['acceptance']['checks'][0]['passed']);self.assertTrue(info['terminal']['acceptance']['checks'][1]['passed'])
        self.assertEqual(f.client.post(f.base,json=body).json()['run_id'],rid)
        self.assertEqual(f.client.post(f.base,json={**body,'contract':{'required_agents':['developer']}}).status_code,409)
        self.assertIn('验收条件',f.client.get('/').text)

if __name__=='__main__': unittest.main(verbosity=2)
