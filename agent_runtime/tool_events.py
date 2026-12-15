"""Translate Pi RPC tool lifecycle events into bounded display metadata."""
from typing import Any


def normalize_tool_event(raw: dict[str, Any]) -> dict[str, Any] | None:
    kind = raw.get('type')
    if kind not in ('tool_execution_start', 'tool_execution_end'):
        return None
    call_id = raw.get('toolCallId')
    name = raw.get('toolName')
    if not isinstance(call_id, str) or not call_id or len(call_id) > 512:
        return None
    if not isinstance(name, str) or not name or len(name) > 128:
        return None
    detail = {
        'phase': 'start' if kind == 'tool_execution_start' else 'end',
        'tool_call_id': call_id,
        'tool_name': name,
    }
    if kind == 'tool_execution_start':
        args = raw.get('args')
        if isinstance(args, dict) and name in ('read', 'write', 'edit', 'ls', 'find', 'grep'):
            path = args.get('path')
            if isinstance(path, str):
                detail['path'] = path[:512]
    else:
        error = raw.get('isError')
        detail['is_error'] = error if type(error) is bool else None
    # Never forward command arguments, file contents, raw results, or reasoning.
    return detail


def acp_tool_event(update):
    """Translate trusted worker lifecycle updates, never arbitrary model text."""
    kind = update.get('sessionUpdate')
    status = update.get('status')
    if kind == 'tool_call' and status == 'in_progress':
        raw = {'type':'tool_execution_start','toolCallId':update.get('toolCallId'), 'toolName':update.get('title')}
    elif kind == 'tool_call_update' and status in ('completed','failed'):
        raw = {'type':'tool_execution_end','toolCallId':update.get('toolCallId'), 'toolName':update.get('title'), 'isError':status=='failed'}
    else:
        return None
    return raw if normalize_tool_event(raw) else None
