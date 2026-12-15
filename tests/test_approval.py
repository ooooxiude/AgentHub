import asyncio
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from collaboration.workspace import WorkspaceManager
from collaboration.store import AgentStore, ConflictError
from collaboration.message_bus import PersistentMessageBus
from collaboration.approval import ApprovalManager
from collaboration.tool_bridge import ToolBridge, EXTENSION
from tests.test_tool_bridge import FakePi, post

async def setup_approval(self):
    tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
    root=Path(tmp.name)
    self.ws=WorkspaceManager(root/'ws').create('approval')
    self.store=AgentStore(root/'db.sqlite3')
    self.bus=PersistentMessageBus(self.store,self.ws)
    await self.bus.initialize()
    await self.bus.submit('req','developer','test')
    self.d=await self.bus.receive('developer')
    self.a=ApprovalManager(self.store,self.ws,timeout=10)


class ApprovalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await setup_approval(self)

    async def test_policy(self):
        for tool,args,expected in [('read',{'path':'x.txt'},'allow'),('read',{'path':'../workspace.json'},'deny'),('read',{'path':'.env'},'deny'),('write',{'path':'x.txt'},'ask'),('edit',{'path':'x.txt'},'ask'),('bash',{'command':'echo ok'},'ask'),('powershell',{'command':'Write-Output ok'},'ask'),('unknown',{},'deny')]:
            self.assertEqual(self.a.policy(tool,args),expected)

    async def test_one_use_and_binding(self):
        args={'command':'echo ok'}
        first=self.a.gate(self.d,'call','bash',args)
        self.assertEqual(first['decision'],'pending')
        self.assertEqual(self.a.gate(self.d,'call','bash',args),first)
        with self.assertRaises(ConflictError): self.a.gate(self.d,'call','bash',{'command':'different'})
        self.assertTrue(self.a.decide(first['approval_id'],True))
        self.assertFalse(self.a.decide(first['approval_id'],False))
        self.assertEqual(self.a.gate(self.d,'call','bash',args)['decision'],'allow')
        self.assertEqual(self.a.gate(self.d,'call','bash',args)['decision'],'deny')
        kinds=[e['kind'] for e in self.store.events_after(self.d.run_id)]
        self.assertEqual(kinds.count('approval_requested'),1)
        self.assertIn('approval_consumed',kinds)

    async def test_denied_and_expired(self):
        args={'command':'echo ok'}
        first=self.a.gate(self.d,'deny','bash',args)
        self.assertTrue(self.a.decide(first['approval_id'],False))
        self.assertEqual(self.a.gate(self.d,'deny','bash',args)['decision'],'deny')
        short=ApprovalManager(self.store,self.ws,timeout=.01)
        second=short.gate(self.d,'expire','bash',args)
        await asyncio.sleep(.03)
        self.assertFalse(short.decide(second['approval_id'],True))
        self.assertEqual(short.gate(self.d,'expire','bash',args)['decision'],'deny')

    async def test_stale_and_reopen(self):
        first=self.a.gate(self.d,'call','write',{'path':'x.txt','content':'hi'})
        reopened=ApprovalManager(AgentStore(self.store.path),self.ws)
        self.assertEqual(reopened.pending(self.d.run_id)[0]['id'],first['approval_id'])
        await self.bus.finish(self.d,'interrupted')
        self.assertFalse(reopened.decide(first['approval_id'],True))
        self.assertEqual(reopened.pending(self.d.run_id),[])
        with self.assertRaises(PermissionError): reopened.gate(self.d,'new','read',{'path':'x.txt'})

    @unittest.skipUnless(shutil.which('node'),'Node not installed')
    async def test_node_pre_execution_gate(self):
        script=r'''
const {default:extension}=await import(process.argv[1]);
const hooks=new Map(); extension({registerTool(){},on(n,f){hooks.set(n,f)}});
await hooks.get('before_agent_start')();
const hook=hooks.get('tool_call');
const invoke=(id,tool,input)=>hook({toolCallId:id,toolName:tool,input});
if(!(await invoke('outside','read',{path:'../workspace.json'}))?.block) throw Error('outside allowed');
if(await invoke('read','read',{path:'local.txt'})) throw Error('local read blocked');
if(await invoke('yes','write',{path:'allowed.txt',content:'ok'})) throw Error('approval not honored');
if(!(await invoke('no','powershell',{command:'Write-Output denied'}))?.block) throw Error('denial not honored');
await hooks.get('agent_end')();
if(!(await invoke('late','read',{path:'local.txt'}))?.block) throw Error('late allowed');
'''
        async with ToolBridge(self.bus,approval_timeout=5) as bridge:
            async def callback(options):
                proc=await asyncio.create_subprocess_exec('node','--experimental-strip-types','--input-type=module','-e',script,EXTENSION.as_uri(),env={**os.environ,**options['extra_env']},stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
                async def approve():
                    for _ in range(100):
                        for row in await asyncio.to_thread(bridge.approvals.pending,self.d.run_id):
                            await asyncio.to_thread(bridge.approvals.decide,row['id'],row['tool_name']=='write')
                        await asyncio.sleep(.05)
                watcher=asyncio.create_task(approve())
                try:
                    out,err=await asyncio.wait_for(proc.communicate(),15)
                    self.assertEqual(proc.returncode,0,err.decode(errors='replace'))
                finally:
                    watcher.cancel(); await asyncio.gather(watcher,return_exceptions=True)
                    if proc.returncode is None: proc.kill(); await proc.wait()
            async with bridge.make_team(factory=lambda **kw:FakePi(callback,**kw)) as team:
                await bridge.run_turn(team,self.d)
        kinds=[e['kind'] for e in self.store.events_after(self.d.run_id)]
        self.assertIn('approval_consumed',kinds); self.assertIn('approval_denied',kinds)

if __name__=='__main__': unittest.main(verbosity=2)
