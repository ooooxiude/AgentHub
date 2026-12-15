import asyncio
import json
import unittest
from types import SimpleNamespace

from agent_runtime.pi_session import PiSession
from agent_runtime.tool_events import normalize_tool_event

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

if __name__ == '__main__':
    unittest.main()
