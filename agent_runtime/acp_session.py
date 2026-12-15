"""Minimal ACP v1 stdio client for trusted, locally configured agents.

Standalone sessions only: ACP does not implement the Pi policy bridge. A local
ACP agent may have its own tools; this client is not a security sandbox.
"""
import asyncio
import inspect
import json
import os
from pathlib import Path
from uuid import uuid4
from .base import AgentResult
from collaboration.model_profile import RELAY_KEYS


class ACPSession:
    def __init__(self, workspace, provider, model, command=None):
        self.workspace = Path(workspace).resolve()
        self.provider, self.model = provider, model
        # Explicit host configuration; never shell=True or workspace metadata commands.
        if command is None:
            command = json.loads(os.getenv('AGENTHUB_ACP_COMMAND_JSON', '[]'))
        if not isinstance(command, (list, tuple)) or not command or not all(isinstance(x, str) and x for x in command):
            raise ValueError('Configure AGENTHUB_ACP_COMMAND_JSON as an argv array')
        self.command = tuple(command)
        self._process = None
        self._session = None
        self._stderr = None
        self._lock = asyncio.Lock()
        self._closed = False
        self._counter = 0

    @property
    def pid(self):
        return self._process.pid if self._process else None

    async def _send(self, frame):
        self._process.stdin.write(json.dumps(frame, ensure_ascii=False).encode() + b'\n')
        await self._process.stdin.drain()

    async def _call(self, method, params, callback=None):
        self._counter += 1
        rid = self._counter
        await self._send({'jsonrpc':'2.0','id':rid,'method':method,'params':params})
        while True:
            line = await self._process.stdout.readline()
            if not line:
                raise RuntimeError('ACP process exited before response')
            frame = json.loads(line)
            if frame.get('jsonrpc') != '2.0':
                raise RuntimeError('Invalid ACP frame')
            if 'method' in frame:
                if 'id' in frame:
                    # No client filesystem/terminal capabilities; deny all permission requests.
                    reply = {'jsonrpc':'2.0','id':frame['id']}
                    if frame['method'] == 'session/request_permission':
                        reply['result'] = {'outcome': {'outcome':'cancelled'}}
                    else:
                        reply['error'] = {'code':-32601,'message':'Client method unsupported'}
                    await self._send(reply)
                elif frame['method'] == 'session/update' and callback:
                    params = frame.get('params', {})
                    if params.get('sessionId') != self._session:
                        raise RuntimeError('Unexpected ACP session update')
                    await callback(params.get('update', {}))
                continue
            if frame.get('id') != rid:
                raise RuntimeError('Unexpected ACP response ID')
            if 'error' in frame or not isinstance(frame.get('result'), dict):
                raise RuntimeError('ACP request failed: ' + method)
            return frame['result']

    async def start(self):
        async with self._lock:
            if self._closed:
                raise RuntimeError('ACP session closed')
            if self._process:
                if self._process.returncode is not None:
                    raise RuntimeError('ACP process exited')
                return
            env = dict(os.environ)
            if getattr(self, 'managed', False):
                allowed = {'PATH','SYSTEMROOT','WINDIR','TEMP','TMP','HOME','USERPROFILE',
                           'SSL_CERT_FILE','SSL_CERT_DIR','DEEPSEEK_API_KEY','AGENTHUB_MANAGED_ACP_BASE_URL',
                           'PYTHONIOENCODING'}
                env = {k:v for k,v in env.items() if k.upper() in allowed}
                env.update(self.extra_env)
                env['PYTHONIOENCODING'] = 'utf-8'
            for provider, key in RELAY_KEYS.items():
                if provider != self.provider:
                    env.pop(key, None)
            self._process = await asyncio.create_subprocess_exec(*self.command, cwd=str(self.workspace), env=env,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                limit=8*1024*1024)
            self._stderr = asyncio.create_task(self._drain(self._process.stderr))
            try:
                async with asyncio.timeout(30):
                    init = await self._call('initialize', {'protocolVersion':1,'clientCapabilities':{}})
                    if init.get('protocolVersion') != 1:
                        raise RuntimeError('Unsupported ACP protocol version')
                    result = await self._call('session/new', {'cwd':str(self.workspace),'mcpServers':[]})
                    self._session = result.get('sessionId')
                    if not isinstance(self._session, str) or not self._session:
                        raise RuntimeError('ACP session ID missing')
            except BaseException:
                await self._close_unlocked()
                raise

    async def prompt(self, message, timeout=120, on_event=None):
        task = str(uuid4())
        async with self._lock:
            if self._closed or not self._session or self._process.returncode is not None:
                return AgentResult(task, False, error='ACP session unavailable')
            chunks = []
            async def update(value):
                if value.get('sessionUpdate') in ('tool_call', 'tool_call_update') and getattr(self, 'managed', False):
                    from .tool_events import acp_tool_event
                    event = acp_tool_event(value)
                    if event and on_event:
                        r = on_event(event)
                        if inspect.isawaitable(r): await r
                if value.get('sessionUpdate') == 'agent_message_chunk':
                    content = value.get('content', {})
                    if content.get('type') == 'text' and isinstance(content.get('text'), str):
                        chunks.append(content['text'])
                        if on_event:
                            r = on_event({'type':'runtime_text_delta','runtime':'acp','text':content['text']})
                            if inspect.isawaitable(r): await r
            try:
                async with asyncio.timeout(timeout):
                    result = await self._call('session/prompt', {'sessionId':self._session,
                        'prompt':[{'type':'text','text':message}]}, update)
                if result.get('stopReason') != 'end_turn':
                    await self._close_unlocked()
                    return AgentResult(task, False, error='ACP turn did not end normally')
                return AgentResult(task, True, output=''.join(chunks), usage=(result.get('_meta') or {}).get('agenthubUsage',{}) if getattr(self,'managed',False) else {})
            except asyncio.CancelledError:
                await self._close_unlocked()
                raise
            except Exception as exc:
                await self._close_unlocked()
                return AgentResult(task, False, error=type(exc).__name__)

    @staticmethod
    async def _drain(stream):
        while await stream.read(4096): pass

    async def _close_unlocked(self):
        self._closed = True
        p = self._process
        if p is None: return
        if p.stdin: p.stdin.close()
        drain = asyncio.create_task(self._drain(p.stdout))
        try:
            try: await asyncio.wait_for(p.wait(), 3)
            except TimeoutError:
                if p.returncode is None:
                    try: p.kill()
                    except ProcessLookupError: pass
                await p.wait()
        finally:
            for t in (drain, self._stderr):
                if t: t.cancel()
            await asyncio.gather(*(t for t in (drain,self._stderr) if t), return_exceptions=True)
            self._process = None
            self._session = None

    async def close(self):
        async with self._lock:
            await self._close_unlocked()
