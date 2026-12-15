import asyncio
import json
import unittest
from types import SimpleNamespace

from agent_runtime.pi_session import PiSession
from agent_runtime.tool_events import (
    claude_stream_tool_events,
    codex_stream_tool_events,
    normalize_tool_event,
)

START = {'type': 'tool_execution_start', 'toolCallId': 'call-1', 'toolName': 'write',
         'args': {'path': 'example.txt', 'content': 'PRIVATE'}}
END = {'type': 'tool_execution_end', 'toolCallId': 'call-1', 'toolName': 'write',
       'isError': False, 'result': {'content': 'PRIVATE'}}


class ToolTests(unittest.IsolatedAsyncioTestCase):
    def test_normalization(self):
        self.assertEqual(normalize_tool_event(START), {'phase': 'start', 'tool_call_id': 'call-1', 'tool_name': 'write', 'path': 'example.txt'})
        self.assertEqual(normalize_tool_event(END)['is_error'], False)
        self.assertIsNone(normalize_tool_event({'type': 'message_update'}))
        self.assertIsNone(normalize_tool_event({'type': 'tool_execution_end'}))
        self.assertNotIn('PRIVATE', json.dumps(normalize_tool_event(END)))
        command = {**START, 'toolName': 'bash', 'args': {'command': 'PRIVATE'}}
        self.assertNotIn('PRIVATE', json.dumps(normalize_tool_event(command)))

    async def test_rpc_async_and_sync_callbacks(self):
        class Stdin:
            def write(self, value):
                pass
            async def drain(self):
                pass
        for asynchronous in (True, False):
            stream = asyncio.StreamReader()
            for event in [START, END, {'type': 'response', 'id': 'id', 'success': True},
                          {'type': 'message_end', 'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': 'ok'}]}},
                          {'type': 'agent_settled'}]:
                stream.feed_data(json.dumps(event).encode() + b'\n')
            stream.feed_eof()
            session = object.__new__(PiSession)
            session._process = SimpleNamespace(stdin=Stdin(), stdout=stream)
            events = []
            async def callback(event):
                await asyncio.sleep(0)
                events.append(event['type'])
            result = await session._run_prompt('id', 'goal', callback if asynchronous else lambda e: events.append(e['type']))
            self.assertTrue(result.success)
            self.assertEqual(events[:2], ['tool_execution_start', 'tool_execution_end'])
            self.assertEqual(events[-1], 'agent_settled')

    def test_claude_and_codex_stream_tool_events(self):
        seen = {}
        claude_start = claude_stream_tool_events({
            'type': 'assistant',
            'message': {
                'content': [
                    {'type': 'tool_use', 'id': 'tu-1', 'name': 'Edit', 'input': {'file_path': 'app.py', 'new_string': 'SECRET'}},
                    {'type': 'tool_use', 'id': 'tu-2', 'name': 'mcp__agenthub__plan_tasks', 'input': {'tasks': []}},
                ]
            },
        }, seen)
        self.assertEqual([e['toolName'] for e in claude_start], ['edit', 'plan_tasks'])
        self.assertEqual(normalize_tool_event(claude_start[0]), {
            'phase': 'start', 'tool_call_id': 'tu-1', 'tool_name': 'edit', 'path': 'app.py',
        })
        self.assertNotIn('SECRET', json.dumps(claude_start))
        claude_end = claude_stream_tool_events({
            'type': 'user',
            'message': {
                'content': [
                    {'type': 'tool_result', 'tool_use_id': 'tu-1', 'is_error': False, 'content': 'SECRET'},
                    {'type': 'tool_result', 'tool_use_id': 'tu-2', 'is_error': True, 'content': 'err'},
                ]
            },
        }, seen)
        self.assertEqual([(e['toolName'], e['isError']) for e in claude_end], [('edit', False), ('plan_tasks', True)])

        codex_start = codex_stream_tool_events({
            'type': 'item.started',
            'item': {'id': 'c1', 'type': 'file_change', 'changes': [{'path': 'main.py'}]},
        })
        self.assertEqual(normalize_tool_event(codex_start[0]), {
            'phase': 'start', 'tool_call_id': 'c1', 'tool_name': 'edit', 'path': 'main.py',
        })
        codex_mcp = codex_stream_tool_events({
            'type': 'item.completed',
            'item': {'id': 'c2', 'type': 'mcp_tool_call', 'tool': 'complete_task', 'status': 'completed'},
        })
        self.assertEqual(normalize_tool_event(codex_mcp[0]), {
            'phase': 'end', 'tool_call_id': 'c2', 'tool_name': 'complete_task', 'is_error': False,
        })
        codex_cmd_fail = codex_stream_tool_events({
            'type': 'item.completed',
            'item': {'id': 'c3', 'type': 'command_execution', 'exit_code': 2},
        })
        self.assertEqual(normalize_tool_event(codex_cmd_fail[0])['is_error'], True)

if __name__ == '__main__':
    unittest.main()
