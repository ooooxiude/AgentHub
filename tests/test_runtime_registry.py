import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from dataclasses import replace
from agent_runtime.registry import default_registry, RuntimeRegistry, RuntimeRegistration
from agent_runtime.acp_session import ACPSession
from collaboration.agent_config import default_team
from collaboration.workspace import WorkspaceManager
from collaboration.team_sessions import TeamSessions

MOCK = '''import sys,json
for line in sys.stdin:
 f=json.loads(line); m=f.get('method'); i=f.get('id')
 if m=='initialize': r={'protocolVersion':1}
 elif m=='session/new': r={'sessionId':'mock'}
 elif m=='session/prompt':
  print(json.dumps({'jsonrpc':'2.0','method':'session/update','params':{'sessionId':'mock','update':{'sessionUpdate':'agent_message_chunk','content':{'type':'text','text':'hello'}}}}),flush=True)
  r={'stopReason':'end_turn'}
 else: continue
 print(json.dumps({'jsonrpc':'2.0','id':i,'result':r}),flush=True)
'''

class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    def test_registry(self):
        r=default_registry()
        self.assertTrue(r.require('pi',bridge=True).bridge_supported)
        with self.assertRaises(ValueError): r.require('acp',bridge=True)
        with self.assertRaises(ValueError): r.require('unknown')
        with self.assertRaises(ValueError): RuntimeRegistry([RuntimeRegistration('x',ACPSession)]*2)

    async def test_acp_two_turns_and_routing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            script=root/'mock.py'; script.write_text(MOCK)
            a=replace(default_team()[0],runtime='acp')
            ws=WorkspaceManager(root/'workspaces').create('test', [a])
            ws=WorkspaceManager(root/'workspaces').load(ws.id)
            registry=RuntimeRegistry([RuntimeRegistration('acp',lambda **kw: ACPSession(**kw,command=[sys.executable,str(script)]))])
            async with TeamSessions(ws,registry=registry) as team:
                events=[]
                result=await team.prompt(a.id,'first',events.append)
                self.assertTrue(result.success); self.assertEqual(result.output,'hello')
                pid=team.snapshot()[0]['pid']
                self.assertTrue((await team.prompt(a.id,'second')).success)
                self.assertEqual(team.snapshot()[0]['pid'],pid)
                self.assertEqual(team.snapshot()[0]['turns'],2)
                self.assertEqual(events[0]['runtime'],'acp')
            self.assertIsNone(team.snapshot()[0]['pid'])

    async def test_timeout_closes_child(self):
        with tempfile.TemporaryDirectory() as tmp:
            script=Path(tmp)/'mock.py'
            script.write_text(MOCK.replace("  print(json.dumps({'jsonrpc':'2.0','method'", "  import time; time.sleep(10)\n  print(json.dumps({'jsonrpc':'2.0','method'"))
            s=ACPSession(tmp,'deepseek','deepseek-flash',command=[sys.executable,str(script)])
            await s.start()
            self.assertFalse((await s.prompt('hello',timeout=.05)).success)
            self.assertIsNone(s.pid)
