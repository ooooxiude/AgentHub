import unittest
from tests import test_approval as approval_fixture
from tests import test_progress_api as fixture_module
from collaboration.approval import ApprovalManager

class PermissionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await approval_fixture.setup_approval(self)
    async def test_roles_and_modes(self):
        for role,tool,path,expected in [('architect','write','main.py','deny'),('architect','write','SPEC.md','allow'),('developer','edit','main.py','allow'),('reviewer','edit','main.py','deny'),('reviewer','write','test_main.py','allow'),('developer','write','requirements.txt','ask'),('developer','read','.env','deny'),('developer','read','../workspace.json','deny')]:
            self.assertEqual(self.a.policy(tool,{'path':path},role,'workspace'),expected)
        self.assertEqual(self.a.policy('bash',{'command':'python -m unittest'},'reviewer','workspace'),'ask')
        self.assertEqual(self.a.policy('write',{'path':'main.py'},'developer','strict'),'ask')
    async def test_audit_and_mode_persistence(self):
        self.a.set_mode('workspace')
        self.assertEqual(ApprovalManager(self.store,self.ws).mode(),'workspace')
        self.assertEqual(self.a.gate(self.d,'auto','write',{'path':'main.py'})['decision'],'allow')
        self.assertEqual(self.a.gate(self.d,'auto','write',{'path':'main.py'})['decision'],'deny')
        self.assertEqual(self.a.gate(self.d,'denied','read',{'path':'.env'})['decision'],'deny')
        self.assertEqual(self.a.gate(self.d,'shell','bash',{'command':'python -m unittest'})['decision'],'pending')
        rows=[e['payload'] for e in self.store.events_after(self.d.run_id) if e['kind']=='policy_decision']
        self.assertEqual([r['decision'] for r in rows],['allow','deny','ask'])
        self.assertTrue(all(r['attempt']==self.d.attempt for r in rows))

class PermissionAPITests(unittest.TestCase):
    def test_modes_api(self):
        f=fixture_module.ProgressTests('test_disconnect_replay_and_approval'); f.setUp(); self.addCleanup(f.doCleanups)
        f.svc.permission_default='workspace'
        url=f'/api/workspaces/{f.wid}/permission'
        self.assertEqual(f.client.get(url).json(),{'mode':'workspace'})
        self.assertEqual(f.client.post(url,json={'mode':'invalid'}).status_code,400)
        self.assertEqual(f.client.post(url,json={'mode':'strict'}).json(),{'mode':'strict'})
        rid=f.submit()
        self.assertEqual(f.client.post(url,json={'mode':'workspace'}).status_code,409)
        self.assertEqual(f.client.post(f.base+'/'+rid+'/stop',json={}).status_code,200)
        self.assertEqual(f.client.post(url,json={'mode':'workspace'}).json(),{'mode':'workspace'})

if __name__=='__main__': unittest.main(verbosity=2)
