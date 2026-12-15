import asyncio
import json
import os
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from collaboration.workspace import WorkspaceManager
from collaboration.store import AgentStore
from collaboration.message_bus import PersistentMessageBus
from collaboration.tool_bridge import ToolBridge, EXTENSION


def post(options, body, token=None):
    env = options['extra_env']
    req = Request(env['AGENTHUB_TOOL_URL'], data=json.dumps(body).encode(),
                  headers={'Content-Type':'application/json', 'Authorization':'Bearer '+(token or env['AGENTHUB_TOOL_TOKEN'])})
    try:
        with urlopen(req, timeout=35) as res:
            return res.status,json.load(res)
    except HTTPError as exc:
        return exc.code,json.load(exc)

class FakePi:
    def __init__(self, callback, **options):
        self.options=options; self.callback=callback; self.pid=id(self)
    async def start(self): pass
    async def close(self): self.pid=None
    async def prompt(self, text, timeout, on_event):
        await self.callback(self.options)
        return SimpleNamespace(success=True,output='done',error='')

class BridgeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        ws=WorkspaceManager(root/'ws').create('bridge')
        self.store=AgentStore(root/'db.sqlite3')
        self.bus=PersistentMessageBus(self.store,ws,max_messages=4)
        await self.bus.initialize()
        self.bridge=await ToolBridge(self.bus).start()
        self.addAsyncCleanup(self.bridge.close)
        self.options=None
        self.nonce=None

    async def initial(self):
        await self.bus.submit('req','architect','plan')
        return await self.bus.receive('architect')

    async def call(self, options, tool, params, call_id='tool1', nonce=None, token=None):
        return await asyncio.to_thread(post,options,{'tool':tool,'params':params,'call_id':call_id,'turn_nonce':nonce or self.nonce},token)

    async def bind(self, options):
        self.options=options
        code,data=await asyncio.to_thread(post,options,{'action':'bind_turn'})
        self.assertEqual(code,200)
        self.nonce=data['turn_nonce']

    def team(self, callback):
        team=self.bridge.make_team(factory=lambda **kw:FakePi(callback,**kw))
        self.addAsyncCleanup(team.close)
        return team

    async def test_http_round_trip(self):
        a=await self.initial()
        async def callback(options):
            await self.bind(options)
            code,data=await self.call(options,'list_agents',{})
            self.assertEqual(code,200); self.assertEqual(len(data['agents']),3)
            params={'recipient':'developer','content':'implement'}
            code,first=await self.call(options,'delegate_task',params)
            self.assertEqual(code,200); self.assertTrue(first['created'])
            code,again=await self.call(options,'delegate_task',params)
            self.assertEqual(code,200); self.assertFalse(again['created']); self.assertEqual(first['task_id'],again['task_id'])
            self.assertEqual((await self.call(options,'delegate_task',{**params,'content':'different'}))[0],409)
            self.assertEqual((await self.call(options,'complete_task',{'summary':'delegated'},'complete'))[1],{'accepted':True,'finalized':False})
            self.assertEqual(self.store.get_task(a.task_id)['status'],'running')
        result=await self.bridge.run_turn(self.team(callback),a)
        self.assertEqual(result.completion,'delegated')
        self.assertTrue(await self.bus.finish(a,'succeeded',{'summary':result.completion}))
        d=await self.bus.receive('developer'); self.assertEqual(d.sender,'architect')
        self.assertEqual(d.parent_message_id,a.message_id)
        self.assertEqual((await self.call(self.options,'list_agents',{}))[0],403)

    async def test_identity_and_stale(self):
        a=await self.initial()
        async def callback(options):
            await self.bind(options)
            self.assertEqual((await self.call(options,'list_agents',{},token='wrong'))[0],403)
            self.assertEqual((await self.call(options,'list_agents',{},nonce='old'))[0],403)
            self.assertEqual((await self.call(options,'delegate_task',{'recipient':'reviewer','content':'x','sender':'developer'}))[0],409)
            self.assertEqual((await self.call(options,'delegate_task',{'recipient':'missing','content':'x'}))[0],409)
            self.assertTrue(await self.bus.finish(a,'interrupted'))
            self.assertEqual((await self.call(options,'delegate_task',{'recipient':'reviewer','content':'late'}))[0],403)
        await self.bridge.run_turn(self.team(callback),a)
        self.assertEqual(await self.bus.inbox('reviewer'),[])

    async def test_nonce_rotates(self):
        a=await self.initial(); old=[]
        async def callback(options):
            await self.bind(options)
            if old:
                self.assertNotEqual(old[0],self.nonce)
                self.assertEqual((await self.call(options,'list_agents',{},nonce=old[0]))[0],403)
            old.append(self.nonce)
        team=self.team(callback)
        await self.bridge.run_turn(team,a); await self.bus.finish(a,'succeeded')
        await self.bus.submit('next','architect','next')
        b=await self.bus.receive('architect'); await self.bridge.run_turn(team,b)
        self.assertEqual(team.snapshot()[0]['turns'],2)

    @unittest.skipUnless(shutil.which('node'),'Node not installed')
    async def test_node_extension_http(self):
        a=await self.initial()
        script=r'''
const {default: extension}=await import(process.argv[1]);
const tools=new Map(), hooks=new Map();
extension({registerTool(t){tools.set(t.name,t)},on(n,f){hooks.set(n,f)}});
if(tools.size!==11 || !['publish_artifact','list_artifacts','read_artifact','list_run_tasks','plan_tasks','update_task_note'].every(n=>tools.has(n))) throw Error('missing tools');
await hooks.get('before_agent_start')();
let r=await tools.get('list_agents').execute('list',{});
if(r.details.agents.length!==3) throw Error('missing agents');
let a=await tools.get('publish_artifact').execute('artifact1',{name:'design.md',text:'node design',recipients:['developer'],parents:[]});
let page=await tools.get('read_artifact').execute('artifact2',{id:a.details.id,offset:0});
if(page.details.text!=='node design') throw Error('artifact mismatch');
r=await tools.get('delegate_task').execute('node1',{recipient:'developer',content:'Node tool call'});
if(!r.details.created) throw Error('not created');
r=await tools.get('send_message').execute('node2',{recipient:'reviewer',content:'Node feedback'});
if(!r.details.created) throw Error('not created');
await tools.get('complete_task').execute('node3',{summary:'Node complete'});
await hooks.get('agent_end')();
let rejected=false;try{await tools.get('list_agents').execute('late',{})}catch{rejected=true}
if(!rejected)throw Error('late call allowed');
'''
        async def callback(options):
            proc=await asyncio.create_subprocess_exec('node','--experimental-strip-types','--input-type=module','-e',script,EXTENSION.as_uri(),env={**os.environ,**options['extra_env']},stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
            out,err=await asyncio.wait_for(proc.communicate(),40)
            self.assertEqual(proc.returncode,0,err.decode(errors='replace'))
        result=await self.bridge.run_turn(self.team(callback),a)
        self.assertEqual(result.completion,'Node complete')
        self.assertEqual(len(await self.bus.inbox('developer')),1)
        self.assertEqual(len(await self.bus.inbox('reviewer')),1)

if __name__=='__main__': unittest.main(verbosity=2)
