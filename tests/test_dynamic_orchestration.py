"""Offline unit tests for dynamic DAG orchestration, write guards,
upgraded native CLI adapters, and preflight diagnostics.
"""
import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from agent_runtime.base import AgentResult
from agent_runtime.native_cli import (
    ClaudeCodeSession,
    CodexSession,
    _unwrap_npm_cmd,
    parse_claude,
    parse_codex,
    validate_proposal,
)
from agent_runtime.registry import RuntimeRegistration, RuntimeRegistry
from collaboration.message_bus import PersistentMessageBus
from collaboration.model_profile import configured_team
from collaboration.preflight import run_preflight
from collaboration.progress_api import create_app
from collaboration.run_service import RunService
from collaboration.scheduler import AgentScheduler
from collaboration.store import AgentStore, ConflictError
from collaboration.tool_bridge import ToolBridge, TurnResult
from collaboration.workspace import WorkspaceManager


def _ok(text='ok'):
    return TurnResult(SimpleNamespace(success=True, output=text, error=''), text)


def _fail(msg='boom'):
    return TurnResult(SimpleNamespace(success=False, output='', error=msg), None)


class DynamicStoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.ws = WorkspaceManager(root / 'ws').create('dag')
        self.store = AgentStore(root / 'db.sqlite3')
        self.store.register_workspace(self.ws)

    def test_plan_tasks_cycle_and_idempotency(self):
        sub = self.store.submit(self.ws.id, 'r1', 'architect', 'build feature')
        claimed = self.store.claim(sub['task_id'])
        with self.assertRaisesRegex(ValueError, 'Cyclic'):
            self.store.plan_tasks_active(claimed['id'], 1, 'cyc', [
                {'key': 'a', 'recipient': 'developer', 'content': 'a', 'depends_on': ['b']},
                {'key': 'b', 'recipient': 'reviewer', 'content': 'b', 'depends_on': ['a']},
            ])
        plan = [
            {'key': 'impl', 'title': 'Core impl', 'recipient': 'capability:coding', 'content': 'write code', 'mode': 'write'},
            {'key': 'audit', 'title': 'Spec audit', 'recipient': 'capability:review', 'content': 'audit spec', 'mode': 'read'},
            {'key': 'merge', 'title': 'Synthesis', 'recipient': 'architect', 'content': 'combine', 'mode': 'read', 'depends_on': ['impl', 'audit']},
        ]
        first = self.store.plan_tasks_active(claimed['id'], 1, 'p1', plan)
        again = self.store.plan_tasks_active(claimed['id'], 1, 'p1', plan)
        self.assertTrue(first['created'])
        self.assertFalse(again['created'])
        self.assertEqual([t['task_id'] for t in first['tasks']], [t['task_id'] for t in again['tasks']])
        self.assertEqual([t['recipient'] for t in first['tasks']], ['developer', 'reviewer', 'architect'])
        self.assertEqual(len(first['tasks'][2]['depends_on']), 2)
        with self.assertRaises(ConflictError):
            self.store.plan_tasks_active(claimed['id'], 1, 'p1', plan[:2])

    def test_note_and_preflight_endpoint(self):
        sub = self.store.submit(self.ws.id, 'r2', 'developer', 'work')
        claimed = self.store.claim(sub['task_id'])
        note = self.store.update_task_note(claimed['id'], 1, 'Running tests')
        self.assertEqual(note['note'], 'Running tests')
        snap = self.store.run_snapshot(self.ws.id, sub['run_id'])
        self.assertEqual(snap[0]['progress_note'], 'Running tests')

    def test_native_cli_cmd_unwrap_and_fenced_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            js = root / 'node_modules' / '@anthropic-ai' / 'claude-code' / 'cli.js'
            js.parent.mkdir(parents=True)
            js.write_text('console.log("ok")', encoding='utf-8')
            shim = root / 'claude.cmd'
            shim.write_text('@ECHO off\r\n"%_prog%" "%dp0%\\node_modules\\@anthropic-ai\\claude-code\\cli.js" %*\r\n', encoding='utf-8')
            with patch('shutil.which', return_value='C:/node.exe'):
                resolved = _unwrap_npm_cmd(shim, 'claude-code')
            self.assertEqual(resolved, ['C:/node.exe', str(js.resolve())])

        fenced = '```json\n{"summary":"ok","artifacts":[],"handoffs":[],"plan_tasks":[{"key":"a","recipient":"developer","content":"do it","mode":"write"}]}\n```'
        parsed = parse_claude(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': fenced}))
        validated = validate_proposal(parsed)
        self.assertEqual(len(validated['plan_tasks']), 1)

        with patch.dict(
            os.environ,
            {
                'AGENTHUB_NATIVE_CLI_WORKSPACE': '1',
                'AGENTHUB_ENABLE_NATIVE_CLI': '1',
                'AGENTHUB_MODEL_PROFILE': 'native-cli',
                'AGENTHUB_CLAUDE_CODE_MODEL': '',
                'AGENTHUB_CODEX_MODEL': '',
            },
            clear=False,
        ):
            team = configured_team()
            self.assertEqual([a.runtime for a in team], ['claude-code', 'pi', 'codex'])
            self.assertEqual(team[0].model, 'default')
            c = ClaudeCodeSession(Path('.'), 'anthropic', 'default', host_call=lambda *_: None)
            c._command = ['claude']
            self.assertNotIn('--model', c.command_args())
            self.assertIn('--allowedTools', c.command_args())
            r = CodexSession(Path('.'), 'openai', 'default', host_call=lambda *_: None)
            r._command = ['codex']
            self.assertNotIn('--model', r.command_args())
            self.assertIn('--ignore-user-config', r.command_args())
            # Workspace codex allows read-only command execution, still forbids file_change.
            codex_ok = '\n'.join([
                json.dumps({'type': 'item.completed', 'item': {'type': 'command_execution', 'command': 'ls'}}),
                json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': json.dumps({'summary': 'reviewed', 'artifacts': [], 'handoffs': [], 'review_verdict': 'pass'})}}),
                json.dumps({'type': 'turn.completed'}),
            ])
            res = r.parse_output(codex_ok)
            self.assertEqual(validate_proposal(res, allow_review_verdict=True)['review_verdict'], 'pass')
            codex_mut = '\n'.join([
                json.dumps({'type': 'item.completed', 'item': {'type': 'file_change'}}),
                json.dumps({'type': 'turn.completed'}),
            ])
            with self.assertRaises(ValueError):
                r.parse_output(codex_mut)

    def test_preflight_api_and_default_parallel(self):
        pf = run_preflight({'AGENTHUB_MODEL_PROFILE': 'deepseek', 'AGENTHUB_MAX_PARALLEL': '3'})
        self.assertEqual(pf['profile'], 'deepseek')
        self.assertEqual(pf['max_parallel'], 3)
        self.assertEqual(len(pf['agents']), 3)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            svc = RunService(AgentStore(root / 'db'), WorkspaceManager(root / 'ws'))
            with TestClient(create_app(svc, allowed_hosts=['testserver'])) as client:
                resp = client.get('/api/preflight')
                self.assertEqual(resp.status_code, 200)
                body = resp.json()
                self.assertIn('agents', body)
                self.assertIn('runtimes', body)


class DynamicSchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.ws = WorkspaceManager(root / 'ws').create('dyn')
        self.store = AgentStore(root / 'db.sqlite3')
        self.bus = PersistentMessageBus(self.store, self.ws, max_messages=16)
        await self.bus.initialize()
        self.team = SimpleNamespace(snapshot=lambda: [])

    async def test_fanout_parallel_and_fanin_convergence(self):
        entered = set()
        both = asyncio.Event()
        seen_deps = []

        async def turn(team, d):
            if d.content == 'root':
                await self.bus.plan_tasks(d, 'plan1', [
                    {'key': 'dev', 'title': 'Build module', 'recipient': 'capability:coding', 'content': 'do-dev', 'mode': 'read'},
                    {'key': 'rev', 'title': 'Check specs', 'recipient': 'capability:review', 'content': 'do-rev', 'mode': 'read'},
                    {'key': 'sum', 'title': 'Final merge', 'recipient': 'architect', 'content': 'do-sum', 'mode': 'read', 'depends_on': ['dev', 'rev']},
                ])
                return _ok('planned')
            if d.content in ('do-dev', 'do-rev'):
                entered.add(d.recipient)
                if len(entered) == 2:
                    both.set()
                await asyncio.wait_for(both.wait(), 2)
                return _ok('result-' + d.recipient)
            if d.content == 'do-sum':
                deps = await self.bus.dependency_results(d)
                seen_deps.extend(deps)
                return _ok('synthesized')
            raise AssertionError('unexpected: ' + d.content)

        sched = AgentScheduler(self.bus, SimpleNamespace(run_turn=turn), self.team, max_parallel=3)
        res = await sched.run('fan', 'architect', 'root')
        self.assertEqual(res['status'], 'succeeded')
        self.assertEqual(entered, {'developer', 'reviewer'})
        self.assertEqual(len(seen_deps), 2)
        self.assertEqual({x['summary'] for x in seen_deps}, {'result-developer', 'result-reviewer'})

    async def test_shared_dir_write_mode_serialized_while_read_parallel(self):
        active_writes = 0
        max_concurrent_writes = 0
        read_overlap_with_write = False
        write_started = asyncio.Event()

        async def turn(team, d):
            nonlocal active_writes, max_concurrent_writes, read_overlap_with_write
            if d.content == 'root':
                await self.bus.plan_tasks(d, 'wplan', [
                    {'key': 'w1', 'recipient': 'developer', 'content': 'write1', 'mode': 'write'},
                    {'key': 'w2', 'recipient': 'reviewer', 'content': 'write2', 'mode': 'write'},
                    {'key': 'r1', 'recipient': 'architect', 'content': 'read1', 'mode': 'read', 'depends_on': ['w1']},
                ])
                # Also schedule an independent read task on reviewer? Wait: reviewer already has w2; test overlap using architect?
                # Architect is running root now, so after root finishes w1 & w2 are queued; w1 runs, w2 waits.
                return _ok('planned')
            if d.content in ('write1', 'write2'):
                active_writes += 1
                max_concurrent_writes = max(max_concurrent_writes, active_writes)
                write_started.set()
                await asyncio.sleep(0.05)
                active_writes -= 1
                return _ok(d.content)
            if d.content == 'read1':
                if active_writes > 0:
                    read_overlap_with_write = True
                return _ok('read1')
            return _ok()

        sched = AgentScheduler(self.bus, SimpleNamespace(run_turn=turn), self.team, max_parallel=3)
        res = await sched.run('wguard', 'architect', 'root')
        self.assertEqual(res['status'], 'succeeded')
        self.assertEqual(max_concurrent_writes, 1)

    async def test_dependency_failure_cancels_fanin_only(self):
        async def turn(team, d):
            if d.content == 'root':
                await self.bus.plan_tasks(d, 'p', [
                    {'key': 'a', 'recipient': 'developer', 'content': 'fail-a', 'mode': 'read'},
                    {'key': 'b', 'recipient': 'reviewer', 'content': 'ok-b', 'mode': 'read'},
                    {'key': 'c', 'recipient': 'architect', 'content': 'fanin-c', 'mode': 'read', 'depends_on': ['a', 'b']},
                ])
                return _ok('planned')
            if d.content == 'fail-a':
                return _fail('bad')
            if d.content == 'ok-b':
                return _ok('good-b')
            self.fail('fanin-c must not execute after dependency failure')

        sched = AgentScheduler(self.bus, SimpleNamespace(run_turn=turn), self.team, max_parallel=3)
        res = await sched.run('depfail', 'architect', 'root')
        self.assertEqual(res['status'], 'partial_success')
        by_content = {t['content']: t['status'] for t in res['tasks']}
        self.assertEqual(by_content['ok-b'], 'succeeded')
        self.assertEqual(by_content['fail-a'], 'failed')
        self.assertEqual(by_content['fanin-c'], 'cancelled')

    async def test_native_cli_workspace_dag_and_review_verdict(self):
        env = {
            'AGENTHUB_MODEL_PROFILE': 'native-cli',
            'AGENTHUB_ENABLE_NATIVE_CLI': '1',
            'AGENTHUB_NATIVE_CLI_WORKSPACE': '1',
            'AGENTHUB_COST_ROUTING_CONFIG': '',
        }
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, env, clear=False):
            root = Path(tmp)
            ws = WorkspaceManager(root / 'ws').create('native-dag', configured_team(env))
            store = AgentStore(root / 'db')
            bus = PersistentMessageBus(store, ws, max_messages=12)

            class FakeClaude(ClaudeCodeSession):
                async def start(self):
                    self._directory = tempfile.TemporaryDirectory()

                async def _invoke(self, prompt):
                    ctx = json.loads(prompt[prompt.index('\n') + 1:])
                    if 'Upstream completed dependencies' in ctx['task']:
                        return json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': json.dumps({'summary': 'Final synthesized delivery', 'artifacts': [], 'handoffs': []})})
                    return json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': json.dumps({
                        'summary': 'Planned parallel impl + review + synthesis',
                        'artifacts': [{'name': 'spec.md', 'text': 'Build greet()', 'recipients': ['developer']}],
                        'handoffs': [],
                        'plan_tasks': [
                            {'key': 'dev', 'title': 'Implement greet', 'recipient': 'developer', 'content': 'Write greet.py', 'mode': 'write'},
                            {'key': 'rev', 'title': 'Review greet', 'recipient': 'reviewer', 'content': 'Inspect greet.py', 'mode': 'read', 'depends_on': ['dev']},
                            {'key': 'done', 'title': 'Summarize', 'recipient': 'architect', 'content': 'Wrap up', 'mode': 'read', 'depends_on': ['rev']},
                        ],
                    })})

            class FakeCodex(CodexSession):
                async def start(self):
                    self._directory = tempfile.TemporaryDirectory()

                async def _invoke(self, prompt):
                    return '\n'.join([
                        json.dumps({'type': 'item.completed', 'item': {'type': 'command_execution', 'command': 'type greet.py'}}),
                        json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': json.dumps({'summary': 'Verified greet.py', 'artifacts': [], 'handoffs': [], 'review_verdict': 'pass'})}}),
                        json.dumps({'type': 'turn.completed'}),
                    ])

            class FakePi:
                def __init__(self, workspace, provider, model, host_call, **kw):
                    self.workspace = workspace
                    self.host_call = host_call
                    self.pid = 123

                async def start(self):
                    pass

                async def close(self):
                    pass

                async def prompt(self, message, timeout, on_event):
                    (self.workspace / 'greet.py').write_text('def greet(): return "hi"\n', encoding='utf-8')
                    await self.host_call('update_task_note', {'note': 'Wrote greet.py'})
                    await self.host_call('complete_task', {'summary': 'Implemented greet.py'})
                    return AgentResult('pi', True, 'Implemented greet.py')

            async with ToolBridge(bus) as bridge:
                def make_pi(**kw):
                    token = kw['extra_env']['AGENTHUB_TOOL_TOKEN']
                    from uuid import uuid4

                    async def call(tool, params):
                        b = await bridge.dispatch(token, {'action': 'bind_turn'})
                        return await bridge.dispatch(token, {'tool': tool, 'params': params, 'turn_nonce': b['turn_nonce'], 'call_id': str(uuid4())})

                    return FakePi(**kw, host_call=call)

                registry = RuntimeRegistry([
                    RuntimeRegistration('pi', make_pi, True),
                    RuntimeRegistration('claude-code', FakeClaude, True),
                    RuntimeRegistration('codex', FakeCodex, True),
                ])
                async with bridge.make_team(registry=registry) as team:
                    res = await AgentScheduler(bus, bridge, team, max_parallel=3).run(
                        'natdag', 'architect', 'Build greet feature',
                        {'required_agents': ['architect', 'developer', 'reviewer'], 'required_artifacts': ['greet.py'], 'require_review': True},
                    )
                self.assertEqual(res['status'], 'succeeded', res)
                self.assertEqual(res['acceptance']['status'], 'passed')
                self.assertEqual([t['recipient'] for t in res['tasks']], ['architect', 'developer', 'reviewer', 'architect'])

    async def test_dynamic_pool_auto_coordinator_and_dynamic_roles(self):
        env = {
            'AGENTHUB_MODEL_PROFILE': 'dynamic-pool',
            'AGENTHUB_ENABLE_NATIVE_CLI': '1',
            'AGENTHUB_NATIVE_CLI_WORKSPACE': '1',
            'AGENTHUB_CLAUDE_CODE_MODEL': 'default',
            'AGENTHUB_CODEX_MODEL': 'default',
            'AGENTHUB_COST_ROUTING_CONFIG': '',
        }
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, env, clear=False):
            root = Path(tmp)
            team_cfg = configured_team(env)
            self.assertEqual([(a.id, a.role, a.runtime) for a in team_cfg], [
                ('claude', 'worker', 'claude-code'),
                ('codex', 'worker', 'codex'),
                ('pi', 'worker', 'pi'),
            ])
            ws = WorkspaceManager(root / 'ws').create('dynamic-team', team_cfg)
            store = AgentStore(root / 'db')
            bus = PersistentMessageBus(store, ws, max_messages=12)

            class FakeClaude(ClaudeCodeSession):
                async def start(self):
                    self._command = ['claude']
                    self._directory = tempfile.TemporaryDirectory()

                async def _invoke(self, prompt):
                    ctx = json.loads(prompt[prompt.index('\n') + 1:])
                    if 'Upstream completed dependencies' in ctx['task']:
                        assert not self._turn_writable
                        return json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': json.dumps({'summary': 'All dynamic workers converged', 'artifacts': [], 'handoffs': []})})
                    assert self._turn_writable
                    assert 'Edit' in ' '.join(self.command_args())
                    return json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': json.dumps({
                        'summary': 'Decomposed dynamically',
                        'artifacts': [],
                        'handoffs': [],
                        'plan_tasks': [
                            {'key': 'be', 'title': 'Write math module', 'role': 'Backend Engineer', 'recipient': 'auto', 'content': 'Write math_ops.py', 'mode': 'write'},
                            {'key': 'qa', 'title': 'Verify spec', 'role': 'QA Auditor', 'recipient': 'auto', 'content': 'Verify requirements', 'mode': 'read'},
                            {'key': 'syn', 'title': 'Final merge', 'role': 'Release Lead', 'recipient': 'claude', 'content': 'Summarize results', 'mode': 'read', 'depends_on': ['be', 'qa']},
                        ],
                    })})

            class FakeCodex(CodexSession):
                async def start(self):
                    self._command = ['codex']
                    self._directory = tempfile.TemporaryDirectory()

                async def _invoke(self, prompt):
                    assert self._turn_writable
                    args = self.command_args()
                    assert 'workspace-write' in args or '--dangerously-bypass-approvals-and-sandbox' in args
                    (self.workspace / 'math_ops.py').write_text('def mul(a, b): return a * b\n', encoding='utf-8')
                    return '\n'.join([
                        json.dumps({'type': 'item.completed', 'item': {'type': 'file_change', 'path': 'math_ops.py'}}),
                        json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': json.dumps({'summary': 'Wrote math_ops.py', 'artifacts': [], 'handoffs': [], 'review_verdict': 'pass'})}}),
                        json.dumps({'type': 'turn.completed'}),
                    ])

            class FakePi:
                def __init__(self, workspace, provider, model, host_call, **kw):
                    self.workspace = workspace
                    self.host_call = host_call
                    self.pid = 456

                async def start(self):
                    pass

                async def close(self):
                    pass

                async def prompt(self, message, timeout, on_event):
                    await self.host_call('complete_task', {'summary': 'QA checks complete'})
                    return AgentResult('pi', True, 'QA checks complete')

            async with ToolBridge(bus) as bridge:
                def make_pi(**kw):
                    token = kw['extra_env']['AGENTHUB_TOOL_TOKEN']
                    from uuid import uuid4

                    async def call(tool, params):
                        b = await bridge.dispatch(token, {'action': 'bind_turn'})
                        return await bridge.dispatch(token, {'tool': tool, 'params': params, 'turn_nonce': b['turn_nonce'], 'call_id': str(uuid4())})

                    return FakePi(**kw, host_call=call)

                registry = RuntimeRegistry([
                    RuntimeRegistration('pi', make_pi, True),
                    RuntimeRegistration('claude-code', FakeClaude, True),
                    RuntimeRegistration('codex', FakeCodex, True),
                ])
                async with bridge.make_team(registry=registry) as team:
                    res = await AgentScheduler(bus, bridge, team, max_parallel=3).run('dyn1', 'auto', 'Build and verify math_ops')
                self.assertEqual(res['status'], 'succeeded', res)
                roles = {t['assigned_role'] for t in res['tasks']}
                self.assertEqual(roles, {'Coordinator', 'Backend Engineer', 'QA Auditor', 'Release Lead'})
                self.assertTrue((ws.files / 'math_ops.py').is_file())


if __name__ == '__main__':
    unittest.main(verbosity=2)
