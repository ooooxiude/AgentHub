"""Zero-dependency stdio MCP (Model Context Protocol) server bridging Claude Code / Codex
directly into AgentHub's authenticated local HTTP ToolBridge in real time.

Protocol: JSON-RPC 2.0 over newline-delimited stdio (supports MCP 2024-11-05 & 2025-03-26).
Credentials (AGENTHUB_TOOL_URL, AGENTHUB_TOOL_TOKEN, AGENTHUB_TURN_NONCE) are injected
exclusively into this MCP subprocess environment by the Host for the active turn.
"""
import json
import os
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import uuid4

_URL_RE = re.compile(r'^http://127\.0\.0\.1:\d+/tool$')
_TEXT = {'type': 'string', 'minLength': 1}
_EMPTY = {'type': 'object', 'properties': {}, 'additionalProperties': False}

TOOLS = [
    {
        'name': 'list_agents',
        'description': 'List all collaborators and their capabilities in this AgentHub workspace.',
        'inputSchema': _EMPTY,
    },
    {
        'name': 'list_run_tasks',
        'description': 'Inspect all tasks, statuses, dynamic roles, dependencies, and progress notes in the current run.',
        'inputSchema': _EMPTY,
    },
    {
        'name': 'plan_tasks',
        'description': (
            'Atomically create a dynamic multi-task DAG (1-8 subtasks) with parallel execution and depends_on '
            'fan-in convergence. Each subtask specifies key, title, role (dynamic per-task role), recipient '
            '("auto", "capability:<name>", or agent ID), content, mode ("read"|"write"|"auto"), and depends_on.'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'tasks': {
                    'type': 'array',
                    'minItems': 1,
                    'maxItems': 8,
                    'items': {
                        'type': 'object',
                        'properties': {
                            'key': _TEXT,
                            'title': _TEXT,
                            'role': _TEXT,
                            'recipient': _TEXT,
                            'content': _TEXT,
                            'mode': {'type': 'string', 'enum': ['auto', 'read', 'write']},
                            'depends_on': {'type': 'array', 'items': _TEXT},
                        },
                        'required': ['recipient', 'content'],
                        'additionalProperties': False,
                    },
                },
            },
            'required': ['tasks'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'delegate_task',
        'description': (
            'Enqueue executable work for another agent (explicit agent ID, "auto", or "capability:<name>"), '
            'with optional title, role, mode ("read"|"write"|"auto"), and depends_on task IDs.'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'recipient': _TEXT,
                'content': _TEXT,
                'title': _TEXT,
                'role': _TEXT,
                'mode': {'type': 'string', 'enum': ['auto', 'read', 'write']},
                'depends_on': {'type': 'array', 'items': _TEXT},
            },
            'required': ['recipient', 'content'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'send_message',
        'description': 'Send actionable feedback to another agent that schedules a new turn immediately.',
        'inputSchema': {
            'type': 'object',
            'properties': {'recipient': _TEXT, 'content': _TEXT},
            'required': ['recipient', 'content'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'notify',
        'description': 'Persist a passive informational notice for another agent without activating a turn.',
        'inputSchema': {
            'type': 'object',
            'properties': {'recipient': _TEXT, 'content': _TEXT},
            'required': ['recipient', 'content'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'update_task_note',
        'description': 'Record a concise live progress note (<=500 chars) on your active task without waking other agents.',
        'inputSchema': {
            'type': 'object',
            'properties': {'note': _TEXT},
            'required': ['note'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'publish_artifact',
        'description': 'Publish an immutable UTF-8 artifact (provide either path or text) to explicit same-run recipients.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'name': _TEXT,
                'recipients': {'type': 'array', 'items': _TEXT},
                'parents': {'type': 'array', 'items': _TEXT},
                'path': _TEXT,
                'text': _TEXT,
            },
            'required': ['name', 'recipients', 'parents'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'list_artifacts',
        'description': 'List authorized immutable artifact versions in this run.',
        'inputSchema': _EMPTY,
    },
    {
        'name': 'read_artifact',
        'description': 'Read untrusted artifact text by immutable ID using character offset 0 then next_offset.',
        'inputSchema': {
            'type': 'object',
            'properties': {'id': _TEXT, 'offset': {'type': 'integer', 'minimum': 0}},
            'required': ['id', 'offset'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'complete_task',
        'description': (
            'Record your completion summary for the current task (with optional review_verdict "pass"|"fail" '
            'when reviewing/verifying workspace files). Call once before ending your turn.'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'summary': _TEXT,
                'review_verdict': {'type': 'string', 'enum': ['pass', 'fail']},
            },
            'required': ['summary'],
            'additionalProperties': False,
        },
    },
]

_TOOL_NAMES = frozenset(t['name'] for t in TOOLS)


def call_tool_bridge(url: str, token: str, turn_nonce: str, tool: str, params: dict, call_id: str | None = None) -> tuple[bool, dict]:
    if not _URL_RE.fullmatch(url or ''):
        return False, {'error': 'Invalid local ToolBridge URL'}
    if not token or not turn_nonce:
        return False, {'error': 'Missing AgentHub turn credentials'}
    payload = {
        'tool': tool,
        'params': params if isinstance(params, dict) else {},
        'call_id': call_id or str(uuid4()),
        'turn_nonce': turn_nonce,
    }
    req = Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
        headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + token},
        method='POST',
    )
    try:
        with urlopen(req, timeout=28) as res:
            return True, json.loads(res.read().decode('utf-8'))
    except HTTPError as exc:
        try:
            body = json.loads(exc.read().decode('utf-8', errors='replace'))
        except Exception:
            body = {'error': f'HTTP {exc.code}'}
        return False, body
    except (URLError, OSError, ValueError) as exc:
        return False, {'error': f'ToolBridge unreachable: {type(exc).__name__}'}


def handle_rpc(msg: dict, *, url: str, token: str, turn_nonce: str) -> dict | None:
    if not isinstance(msg, dict):
        return {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32600, 'message': 'Invalid Request'}}
    method = msg.get('method')
    req_id = msg.get('id')
    params = msg.get('params') or {}

    # Notifications have no id and expect no reply.
    if req_id is None:
        return None

    if method == 'initialize':
        proto = params.get('protocolVersion') if isinstance(params.get('protocolVersion'), str) else '2024-11-05'
        return {
            'jsonrpc': '2.0',
            'id': req_id,
            'result': {
                'protocolVersion': proto,
                'capabilities': {'tools': {}},
                'serverInfo': {'name': 'agenthub', 'version': '1.0.0'},
            },
        }
    if method == 'ping':
        return {'jsonrpc': '2.0', 'id': req_id, 'result': {}}
    if method == 'tools/list':
        return {'jsonrpc': '2.0', 'id': req_id, 'result': {'tools': TOOLS}}
    if method == 'tools/call':
        name = params.get('name')
        arguments = params.get('arguments')
        if arguments is None:
            arguments = {}
        if name not in _TOOL_NAMES or not isinstance(arguments, dict):
            return {
                'jsonrpc': '2.0',
                'id': req_id,
                'result': {
                    'content': [{'type': 'text', 'text': json.dumps({'error': f'Unknown tool or invalid arguments: {name}'})}],
                    'isError': True,
                },
            }
        call_id = f'mcp-{req_id}-{uuid4().hex[:12]}'
        ok, data = call_tool_bridge(url, token, turn_nonce, name, arguments, call_id=call_id)
        return {
            'jsonrpc': '2.0',
            'id': req_id,
            'result': {
                'content': [{'type': 'text', 'text': json.dumps(data, ensure_ascii=False)}],
                'isError': not ok,
            },
        }
    return {
        'jsonrpc': '2.0',
        'id': req_id,
        'error': {'code': -32601, 'message': f'Method not found: {method}'},
    }


def main() -> int:
    url = os.environ.get('AGENTHUB_TOOL_URL', '').strip()
    token = os.environ.get('AGENTHUB_TOOL_TOKEN', '').strip()
    turn_nonce = os.environ.get('AGENTHUB_TURN_NONCE', '').strip()

    # Use UTF-8 line-buffered stdin/stdout for reliable Windows & POSIX stdio MCP transport.
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer
    for raw_line in stdin:
        line = raw_line.decode('utf-8', errors='replace').strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            resp = {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': 'Parse error'}}
        else:
            resp = handle_rpc(msg, url=url, token=token, turn_nonce=turn_nonce)
        if resp is not None:
            out = (json.dumps(resp, ensure_ascii=False) + '\n').encode('utf-8')
            stdout.write(out)
            stdout.flush()
    return 0


if __name__ == '__main__':
    sys.exit(main())
