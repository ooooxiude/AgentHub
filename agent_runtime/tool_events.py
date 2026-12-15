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


_CLAUDE_TOOL_MAP = {
    'Read': 'read',
    'Write': 'write',
    'Edit': 'edit',
    'MultiEdit': 'edit',
    'Grep': 'grep',
    'Glob': 'find',
    'LS': 'ls',
    'Bash': 'bash',
}


def _normalize_native_tool_name(name: str) -> str:
    if not isinstance(name, str):
        return ''
    if name in _CLAUDE_TOOL_MAP:
        return _CLAUDE_TOOL_MAP[name]
    if name.startswith('mcp__agenthub__'):
        return name[len('mcp__agenthub__'):]
    if name.startswith('agenthub.'):
        return name[len('agenthub.'):]
    return name[:128]


def claude_stream_tool_events(event: dict[str, Any], seen_names: dict[str, str]) -> list[dict[str, Any]]:
    """Translate Claude Code stream-json assistant/user tool blocks into normalized tool_execution events."""
    out: list[dict[str, Any]] = []
    kind = event.get('type')
    msg = event.get('message')
    content = msg.get('content') if isinstance(msg, dict) else None
    if not isinstance(content, list):
        return out
    if kind == 'assistant':
        for block in content:
            if not isinstance(block, dict) or block.get('type') != 'tool_use':
                continue
            cid = block.get('id')
            raw_name = block.get('name')
            if not isinstance(cid, str) or not cid or not isinstance(raw_name, str) or not raw_name:
                continue
            norm = _normalize_native_tool_name(raw_name)
            seen_names[cid] = norm
            inp = block.get('input') if isinstance(block.get('input'), dict) else {}
            path = inp.get('file_path') or inp.get('path')
            args = {'path': path[:512]} if isinstance(path, str) and path else {}
            ev = {'type': 'tool_execution_start', 'toolCallId': cid, 'toolName': norm, 'args': args}
            if normalize_tool_event(ev):
                out.append(ev)
    elif kind == 'user':
        for block in content:
            if not isinstance(block, dict) or block.get('type') != 'tool_result':
                continue
            cid = block.get('tool_use_id')
            if not isinstance(cid, str) or not cid:
                continue
            norm = seen_names.get(cid, 'tool')
            ev = {'type': 'tool_execution_end', 'toolCallId': cid, 'toolName': norm, 'isError': bool(block.get('is_error', False))}
            if normalize_tool_event(ev):
                out.append(ev)
    return out


def codex_stream_tool_events(event: dict[str, Any]) -> list[dict[str, Any]]:
    """Translate Codex JSONL item.started/item.completed events into normalized tool_execution events."""
    kind = event.get('type')
    if kind not in ('item.started', 'item.completed'):
        return []
    item = event.get('item')
    if not isinstance(item, dict):
        return []
    itype = item.get('type')
    cid = item.get('id')
    if not isinstance(cid, str) or not cid:
        return []
    args: dict[str, Any] = {}
    if itype == 'command_execution':
        name = 'bash'
    elif itype == 'file_change':
        name = 'edit'
        changes = item.get('changes')
        if isinstance(changes, list) and changes and isinstance(changes[0], dict) and isinstance(changes[0].get('path'), str):
            args = {'path': changes[0]['path'][:512]}
        elif isinstance(item.get('path'), str):
            args = {'path': item['path'][:512]}
    elif itype == 'mcp_tool_call':
        raw_name = item.get('tool') or item.get('name') or 'mcp_tool'
        name = _normalize_native_tool_name(str(raw_name))
    else:
        return []
    if kind == 'item.started':
        ev = {'type': 'tool_execution_start', 'toolCallId': cid, 'toolName': name, 'args': args}
    else:
        failed = item.get('status') == 'failed' or bool(item.get('error')) or (isinstance(item.get('exit_code'), int) and item['exit_code'] != 0)
        ev = {'type': 'tool_execution_end', 'toolCallId': cid, 'toolName': name, 'isError': failed}
    return [ev] if normalize_tool_event(ev) else []
