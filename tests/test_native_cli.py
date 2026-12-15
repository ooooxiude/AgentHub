"""Offline synthetic fixtures; never launches a provider CLI or makes API calls."""
import asyncio
import json
import sys
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from agent_runtime.native_cli import ClaudeCodeSession, CodexSession, parse_claude, parse_codex, validate_proposal
from agent_runtime.registry import default_registry
from agent_runtime.base import AgentResult
from collaboration.agent_config import default_team
from collaboration.model_profile import configured_team
from collaboration.workspace import WorkspaceManager
from collaboration.store import AgentStore
from collaboration.message_bus import PersistentMessageBus
from collaboration.tool_bridge import ToolBridge
from collaboration.scheduler import AgentScheduler

ENV={'AGENTHUB_MODEL_PROFILE':'native-cli','AGENTHUB_ENABLE_NATIVE_CLI':'1','AGENTHUB_CLAUDE_CODE_MODEL':'synthetic-claude','AGENTHUB_CODEX_MODEL':'synthetic-codex'}

def claude_frame(proposal):
    return json.dumps({'type':'result','subtype':'success','is_error':False,'result':json.dumps(proposal)})

def codex_frames(proposal):
    return '\n'.join(json.dumps(e) for e in [{'type':'thread.started','thread_id':'fixture'},{'type':'turn.started'}, {'type':'item.completed','item':{'type':'agent_message','text':json.dumps(proposal)}},{'type':'turn.completed','usage':{'input_tokens':9,'output_tokens':9}}])

class FixtureClaude(ClaudeCodeSession):
    async def start(self):
        self._directory=tempfile.TemporaryDirectory()
    async def _invoke(self, prompt):
        return claude_frame({'summary':'synthetic architecture','artifacts':[{'name':'design.md','text':'Implement add(a,b).','recipients':['developer']}], 'handoffs':[{'recipient':'developer','content':'Implement design; publish code for reviewer'}]})

class FixtureCodex(CodexSession):
    async def start(self): self._directory=tempfile.TemporaryDirectory()
    async def _invoke(self, prompt):
        context=json.loads(prompt[prompt.index('\n')+1:])
        assert any('return a + b' in a['text'] and not a['truncated'] for a in context['authorized_artifacts_untrusted'])
        return codex_frames({'summary':'synthetic static review; tests not run','artifacts':[{'name':'review.md','text':'Fixture findings, not a real review.','recipients':['architect']}],'handoffs':[]})

class FixturePi:
    def __init__(self, workspace, provider, model, host_call, **kw):
        self.workspace=workspace; self.host_call=host_call; self.pid=None
    async def start(self): pass
    async def close(self): pass
    async def prompt(self,message,timeout,on_event):
        rows=(await self.host_call('list_artifacts',{}))['artifacts']
        assert len(rows)==1 and rows[0]['name']=='design.md'
        read=await self.host_call('read_artifact',{'id':rows[0]['id'],'offset':0})
        assert read['text']=='Implement add(a,b).'
        (self.workspace/'solution.py').write_text('def add(a, b):\n    return a + b\n',encoding='utf-8')
        a=await self.host_call('publish_artifact',{'name':'solution.py','path':'solution.py','recipients':['reviewer'],'parents':[rows[0]['id']]})
        await self.host_call('delegate_task',{'recipient':'reviewer','content':'Static review of '+a['id']})
        await self.host_call('complete_task',{'summary':'synthetic Pi fixture'})
        return AgentResult('fixture',True,'synthetic Pi fixture')

class NativeTests(unittest.IsolatedAsyncioTestCase):
    def test_registration_and_default(self):
        registry=default_registry()
        for rt in ('pi','acp-managed','claude-code','codex'):
            self.assertTrue(registry.require(rt,bridge=True).bridge_supported)
        self.assertEqual([a.runtime for a in configured_team({})],['pi']*3)
        self.assertEqual([a.runtime for a in configured_team(ENV)],['claude-code','pi','codex'])
        with self.assertRaises(ValueError): configured_team({'AGENTHUB_MODEL_PROFILE':'native-cli'})
    def test_parsers_fail_closed(self):
        p={'summary':'fixture','artifacts':[],'handoffs':[]}
        self.assertEqual(validate_proposal(parse_claude(claude_frame(p))),p)
        self.assertEqual(validate_proposal(parse_codex(codex_frames(p))),p)
        with self.assertRaises(ValueError): parse_codex('{"type":"turn.started"}')
        with self.assertRaises(ValueError): parse_claude('{"type":"result","is_error":true}')
        with self.assertRaises(ValueError): validate_proposal({**p,'review_verdict':'pass'})
    async def test_disabled(self):
        with patch.dict(os.environ,{},clear=True):
            s=ClaudeCodeSession('.', 'anthropic','fixture',host_call=lambda *_:None)
            with self.assertRaises(RuntimeError): await s.start()
    async def test_local_subprocess_and_timeout(self):
        # An actual Python subprocess, not a provider CLI. It only emits synthetic JSON.
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'fixture.py'
            path.write_text('import sys, time, json\ntext=sys.stdin.read()\nif text=="wait": time.sleep(10)\nprint(json.dumps({"type":"result","subtype":"success","is_error":False,"result":json.dumps({"summary":"fixture","artifacts":[],"handoffs":[]})}))\n',encoding='utf-8')
            env={'AGENTHUB_ENABLE_NATIVE_CLI':'1','AGENTHUB_CLAUDE_CODE_ARGV_JSON':json.dumps([sys.executable,str(path)])}
            with patch.dict(os.environ,env,clear=False):
                s=ClaudeCodeSession(tmp,'anthropic','fixture',host_call=lambda *_:None)
                await s.start()
                try:
                    self.assertEqual(parse_claude(await s._invoke('hello'))['summary'],'fixture')
                    self.assertIsNone(s.pid)
                    with self.assertRaises(asyncio.TimeoutError):
                        await asyncio.wait_for(s._invoke('wait'),.2)
                    self.assertIsNone(s.pid)
                finally: await s.close()

    async def test_three_runtime_mock_handoff(self):
        # Test scheduler, real SQLite, real Host ACL and artifact paths; only CLI/model outputs are synthetic.
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,{'AGENTHUB_COST_ROUTING_CONFIG':''},clear=False):
            root=Path(tmp); ws=WorkspaceManager(root/'ws').create('offline native',configured_team(ENV)); store=AgentStore(root/'db'); bus=PersistentMessageBus(store,ws,max_messages=3)
            from agent_runtime.registry import RuntimeRegistry,RuntimeRegistration
            async with ToolBridge(bus) as bridge:
                def fake_pi(**kw):
                    token=kw['extra_env']['AGENTHUB_TOOL_TOKEN']
                    from uuid import uuid4
                    async def call(tool,params):
                        bind=await bridge.dispatch(token,{'action':'bind_turn'})
                        return await bridge.dispatch(token,{'tool':tool,'params':params,'turn_nonce':bind['turn_nonce'],'call_id':str(uuid4())})
                    return FixturePi(**kw,host_call=call)
                registry=RuntimeRegistry([RuntimeRegistration('pi',fake_pi,True),RuntimeRegistration('claude-code',FixtureClaude,True),RuntimeRegistration('codex',FixtureCodex,True)])
                async with bridge.make_team(registry=registry) as team:
                    result=await AgentScheduler(bus,bridge,team).run('fixture','architect','Build add',{'required_agents':['architect','developer','reviewer'],'required_artifacts':['solution.py']})
                self.assertEqual(result['status'],'succeeded',result)
                self.assertEqual([t['recipient'] for t in result['tasks']],['architect','developer','reviewer'])
                self.assertNotIn('review',result['tasks'][-1]['result'])
                with store._connection() as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM artifact_versions').fetchone()[0],3)
                    self.assertGreaterEqual(db.execute("SELECT count(*) FROM events WHERE kind='artifact_read'").fetchone()[0],2)
