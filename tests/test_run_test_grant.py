import unittest
from tests import test_approval as fixture
from collaboration.approval import ApprovalManager, reusable_test

class RunTestGrantTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixture.setup_approval(self)
        self.a.set_mode('workspace')

    async def test_grant_scope_and_audit(self):
        args={'command':'python -m unittest -v'}
        first=self.a.gate(self.d,'one','bash',args)
        self.assertEqual(first['decision'],'pending')
        self.assertTrue(self.a.pending(self.d.run_id)[0]['can_allow_run_tests'])
        self.assertTrue(self.a.decide(first['approval_id'],True,True))
        self.assertEqual(self.a.gate(self.d,'one','bash',args)['decision'],'allow')
        self.assertEqual(self.a.gate(self.d,'one','bash',args)['decision'],'deny')
        child=await self.bus.delegate(self.d,'review','reviewer','review')
        await self.bus.finish(self.d,'succeeded')
        reviewer=await self.bus.receive('reviewer')
        reopened=ApprovalManager(self.store,self.ws)
        self.assertEqual(reopened.gate(reviewer,'two','powershell',{'command':'py -3 -m unittest'})['decision'],'allow')
        self.assertEqual(reopened.gate(reviewer,'two','powershell',{'command':'py -3 -m unittest'})['decision'],'deny')
        self.assertEqual(reopened.gate(reviewer,'three','bash',{'command':'python -m unittest; echo x'})['decision'],'pending')
        self.assertEqual(reopened.gate(reviewer,'four','read',{'path':'.env'})['decision'],'deny')
        events=self.store.events_after(self.d.run_id)
        self.assertEqual(sum(e['kind']=='run_test_granted' for e in events),1)
        self.assertTrue(any(e['payload'].get('authorization')=='run_test_grant' for e in events))
        await self.bus.finish(reviewer,'succeeded')
        await self.bus.submit('next','developer','next')
        nxt=await self.bus.receive('developer')
        self.assertEqual(reopened.gate(nxt,'new','bash',args)['decision'],'pending')

    async def test_strict_and_noneligible_and_once(self):
        args={'command':'python -m unittest'}
        self.a.set_mode('strict')
        first=self.a.gate(self.d,'one','bash',args)
        self.assertFalse(self.a.pending(self.d.run_id)[0]['can_allow_run_tests'])
        with self.assertRaises(ValueError): self.a.decide(first['approval_id'],True,True)
        self.a.set_mode('workspace')
        other=self.a.gate(self.d,'other','bash',{'command':'pip install x'})
        with self.assertRaises(ValueError): self.a.decide(other['approval_id'],True,True)
        with self.assertRaises(ValueError): self.a.decide(first['approval_id'],False,True)
        self.assertTrue(self.a.decide(first['approval_id'],True))
        self.assertEqual(self.a.gate(self.d,'one','bash',args)['decision'],'allow')
        self.assertEqual(self.a.gate(self.d,'next','bash',args)['decision'],'pending')

    def test_literal_matching(self):
        for command in ['python -m unittest -v','python3 -m unittest discover -v','py -3 -m unittest']:
            self.assertTrue(reusable_test('bash',{'command':command}))
        for command in ['python -m unittest && whoami','python -m unittest\nwhoami','python -m unittest $(whoami)','python -m unittest -v > out','python -m unittest test_module','python -m unittest -v ']:
            self.assertFalse(reusable_test('bash',{'command':command}))
        self.assertFalse(reusable_test('bash',{'command':'python -m unittest','cwd':'..'}))
        self.assertTrue(reusable_test('bash',{'command':'python -m unittest','timeout':30}))
        self.assertFalse(reusable_test('bash',{'command':'python -m unittest','timeout':600}))

class GrantAPITests(unittest.TestCase):
    def test_api_grant_and_reuse(self):
        import asyncio, time
        from types import SimpleNamespace
        from tests import test_progress_api as pf
        from collaboration.tool_bridge import TurnResult
        class TestBridge(pf.FakeBridge):
            async def run_turn(self,team,d,on_event=None):
                args={'command':'python -m unittest -v'}
                for _ in range(200):
                    decision=await asyncio.to_thread(self.approvals.gate,d,'first','bash',args)
                    if decision['decision']!='pending': break
                    await asyncio.sleep(.02)
                if decision['decision']!='allow': raise RuntimeError('expected test grant')
                second=await asyncio.to_thread(self.approvals.gate,d,'second','powershell',args)
                if second['decision']!='allow': raise RuntimeError('expected reusable grant')
                return TurnResult(SimpleNamespace(success=True,output='simulated tests',error=''),'finished')
        f=pf.ProgressTests('test_disconnect_replay_and_approval'); f.setUp(); self.addCleanup(f.doCleanups)
        f.svc.bridge_factory=TestBridge
        f.svc.permission_default='workspace'
        rid=f.submit(); base=f.base+'/'+rid
        for _ in range(100):
            pending=f.client.get(base+'/approvals').json()
            if pending: break
            time.sleep(.03)
        self.assertTrue(pending)
        self.assertTrue(pending[0]['can_allow_run_tests'])
        url=base+'/approvals/'+pending[0]['id']
        self.assertEqual(f.client.post(url,json={'allow':True,'allow_run_tests':True}).status_code,200)
        for _ in range(100):
            snap=f.client.get(base).json()
            if snap['status']!='running': break
            time.sleep(.03)
        self.assertEqual(snap['status'],'succeeded')
        events=f.client.get(base+'/events').json()
        self.assertEqual(sum(e['kind']=='approval_requested' for e in events),1)
        self.assertEqual(sum(e['kind']=='run_test_granted' for e in events),1)
        self.assertTrue(any(e['payload'].get('authorization')=='run_test_grant' for e in events))

if __name__=='__main__': unittest.main(verbosity=2)
