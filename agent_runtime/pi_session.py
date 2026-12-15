import asyncio
import os
import json
import inspect
import logging
import uuid
from pathlib import Path

from .base import AgentResult
from .pi_runtime import PiRuntime
from collaboration.model_profile import RELAY_KEYS


class PiSession:
    def __init__(self, workspace: Path, provider: str, model: str, command=None, extensions=(), extra_env=None):
        self.workspace = Path(workspace).resolve()
        self.provider = provider
        self.model = model
        self.command = PiRuntime(command=command).command
        self.extensions = tuple(str(Path(p).resolve()) for p in extensions)
        self.extra_env = dict(extra_env or {})
        self._process = None
        self._stderr_task = None
        self._lock = asyncio.Lock()
        self._closed = False

    async def __aenter__(self):
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc, tb):
        await self.close()

    async def start(self):
        async with self._lock:
            if self._closed:
                raise RuntimeError('Session 已关闭')
            if self._process is not None:
                if self._process.returncode is not None:
                    raise RuntimeError('Pi 进程已退出，请创建新 Session')
                return
            self.workspace.mkdir(parents=True, exist_ok=True)
            env = {**os.environ, **self.extra_env}
            # Do not pass the other relay credentials to this Pi process.
            for provider, key in RELAY_KEYS.items():
                if provider != self.provider:
                    env.pop(key, None)
            # Stage 13: the DeepSeek developer does not need native CLI authentication.
            # This only filters inherited environment variables; it is not a filesystem sandbox.
            if self.provider == 'deepseek' and env.get('AGENTHUB_ENABLE_NATIVE_CLI') == '1':
                for key in ('ANTHROPIC_API_KEY','ANTHROPIC_BASE_URL','CLAUDE_CONFIG_DIR',
                            'OPENAI_API_KEY','CODEX_API_KEY','CODEX_HOME'):
                    env.pop(key, None)
            if self.provider in RELAY_KEYS and not env.get(RELAY_KEYS[self.provider], "").strip():
                raise ValueError("Missing local relay credential: " + RELAY_KEYS[self.provider])
            self._process = await asyncio.create_subprocess_exec(
                *self.command, '--mode', 'rpc', '--no-session',
                '--provider', self.provider, '--model', self.model,
                *(arg for path in self.extensions for arg in ('-e', path)),
                env=env,
                cwd=str(self.workspace), stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                limit=8 * 1024 * 1024,
            )
            self._stderr_task = asyncio.create_task(self._drain_stderr())

    @property
    def pid(self):
        return self._process.pid if self._process else None

    async def _drain_stderr(self):
        while chunk := await self._process.stderr.read(4096):
            logging.debug('[PiSession] stderr: %s', chunk.decode('utf-8', errors='replace'))

    async def prompt(self, message, timeout=120, on_event=None):
        task_id = str(uuid.uuid4())
        async with self._lock:
            if self._closed or self._process is None or self._process.returncode is not None:
                return AgentResult(task_id, False, error='Session 未启动或已关闭')
            try:
                return await asyncio.wait_for(
                    self._run_prompt(task_id, message, on_event), timeout=timeout
                )
            except asyncio.CancelledError:
                await self._close_unlocked()
                raise
            except Exception as exc:
                await self._close_unlocked()
                return AgentResult(task_id, False, error=f'{type(exc).__name__}: {exc!r}')

    async def _run_prompt(self, task_id, message, on_event):
        process = self._process
        command = {'id': task_id, 'type': 'prompt', 'message': message}
        process.stdin.write(json.dumps(command, ensure_ascii=False).encode('utf-8') + b'\n')
        await process.stdin.drain()
        accepted = settled = False
        last_message = {}
        usage = {}
        usage_complete = True
        while not (accepted and settled):
            line = await process.stdout.readline()
            if not line:
                raise RuntimeError('Pi 在任务完成前退出')
            event = json.loads(line.decode('utf-8'))
            if on_event:
                callback_result = on_event(event)
                if inspect.isawaitable(callback_result):
                    await callback_result
            kind = event.get('type')
            if kind == 'response' and event.get('id') == task_id:
                if not event.get('success'):
                    raise RuntimeError(event.get('error') or 'Prompt failed')
                if (event.get('data') or {}).get('disposition') == 'handled':
                    raise RuntimeError('Prompt 未启动模型执行')
                accepted = True
            elif kind == 'message_end':
                msg = event.get('message') or {}
                if msg.get('role') == 'assistant':
                    last_message = msg
                    current = msg.get('usage') or {}
                    if not all(type(current.get(k)) is int and current[k]>=0 for k in ('input','output')):
                        usage_complete = False
                    for key in ('input','output','cacheRead','cacheWrite'):
                        value = current.get(key,0)
                        if type(value) is int and value>=0:
                            usage[key] = usage.get(key,0) + value
                        else:
                            usage_complete = False
            elif kind == 'agent_settled':
                if event.get('aborted'):
                    raise RuntimeError('Pi 任务已取消')
                settled = True
        if last_message.get('stopReason') in ('error', 'aborted'):
            raise RuntimeError(last_message.get('errorMessage') or '模型执行失败')
        output = '\n'.join(b.get('text', '') for b in last_message.get('content', []) if b.get('type') == 'text')
        if not output.strip():
            raise RuntimeError('Pi 未返回有效文本结果')
        return AgentResult(task_id, True, output=output, usage=usage if usage_complete else {})

    async def close(self):
        async with self._lock:
            await self._close_unlocked()

    async def _close_unlocked(self):
        self._closed = True
        process = self._process
        if process is None:
            return
        if process.stdin:
            process.stdin.close()
        # Drain stdout during shutdown to avoid waiting on a full pipe.
        drain = asyncio.create_task(self._drain_stdout(process))
        try:
            try:
                await asyncio.wait_for(process.wait(), timeout=5)
            except asyncio.TimeoutError:
                if process.returncode is None:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                await process.wait()
        finally:
            for task in (drain, self._stderr_task):
                if task is not None:
                    task.cancel()
            await asyncio.gather(*(t for t in (drain, self._stderr_task) if t is not None), return_exceptions=True)
            self._process = None

    @staticmethod
    async def _drain_stdout(process):
        while await process.stdout.read(4096):
            pass
