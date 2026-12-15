import asyncio
import json
import shutil
import logging
from pathlib import Path
from typing import Callable, Optional

from .base import (
    BaseAgentRuntime,
    AgentRequest,
    AgentResult,
)


class PiRuntime(BaseAgentRuntime):

    def __init__(self, command=None):
        if command is not None:
            self.command = command
            return

        node_path = shutil.which("node")

        if node_path is None:
            raise FileNotFoundError("未找到 Node.js")

        pi_cli = (
            Path.home()
            / ".pi"
            / "agent"
            / "install"
            / "releases"
            / "1.2.0"
            / "node_modules"
            / "@earendil-works"
            / "pi-coding-agent"
            / "dist"
            / "cli.js"
        )

        if not pi_cli.is_file():
            raise FileNotFoundError(
                f"未找到 Pi CLI: {pi_cli}"
            )

        self.command = [
            node_path,
            str(pi_cli)
        ]

    async def execute(
        self,
        request: AgentRequest,
        on_event: Optional[Callable[[dict], None]] = None
    ) -> AgentResult:

        process = None
        stderr_task = None
        last_message = {}
        usage = {}

        try:
            request.workspace.mkdir(
                parents=True,
                exist_ok=True
            )

            process = await asyncio.create_subprocess_exec(
                *self.command,
                "--mode", "rpc",
                "--no-session",
                "--provider", request.provider,
                "--model", request.model,
                cwd=str(request.workspace.resolve()),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=8 * 1024 * 1024
            )

            # 持续消费 stderr，避免管道阻塞
            stderr_task = asyncio.create_task(
                self._drain_stderr(process)
            )

            async def run():
                nonlocal last_message, usage

                command = {
                    "id": request.task_id,
                    "type": "prompt",
                    "message": request.prompt
                }

                process.stdin.write(
                    json.dumps(
                        command,
                        ensure_ascii=False
                    ).encode("utf-8") + b"\n"
                )

                await process.stdin.drain()

                accepted = False
                settled = False
                aborted = False

                while not (accepted and settled):

                    line = await process.stdout.readline()

                    if not line:
                        raise RuntimeError(
                            "Pi 在任务完成前退出"
                        )

                    event = json.loads(line.decode("utf-8"))
                    event_type = event.get("type")

                    if on_event:
                        on_event(event)

                    if (
                        event_type == "response"
                        and event.get("id") == request.task_id
                    ):
                        if not event.get("success"):
                            raise RuntimeError(
                                event.get("error", "Prompt failed")
                            )

                        accepted = True

                        disposition = event.get(
                            "data", {}
                        ).get("disposition")

                        if disposition == "handled":
                            raise RuntimeError(
                                "Prompt 未启动模型执行"
                            )

                    elif event_type == "message_end":
                        message = event.get("message", {})

                        if message.get("role") == "assistant":
                            last_message = message

                            for key, value in message.get(
                                "usage", {}
                            ).items():
                                if isinstance(value, (int, float)):
                                    usage[key] = (
                                        usage.get(key, 0) + value
                                    )

                    elif event_type == "agent_settled":
                        settled = True
                        aborted = event.get("aborted", False)

                if aborted:
                    raise RuntimeError("Pi 任务已取消")

                if last_message.get("stopReason") in (
                    "error", "aborted"
                ):
                    raise RuntimeError(
                        last_message.get(
                            "errorMessage", "模型执行失败"
                        )
                    )

                output = "\n".join(
                    block.get("text", "")
                    for block in last_message.get("content", [])
                    if block.get("type") == "text"
                )

                if not output.strip():
                    raise RuntimeError("Pi 未返回有效文本结果")

                return AgentResult(
                    task_id=request.task_id,
                    success=True,
                    output=output,
                    usage=usage
                )

            return await asyncio.wait_for(
                run(),
                timeout=request.timeout
            )

        except asyncio.TimeoutError:
            return AgentResult(
                task_id=request.task_id,
                success=False,
                error="Pi 执行超时"
            )

        except Exception as exc:
            logging.exception(
                "[PiRuntime] Agent 执行异常"
            )

            return AgentResult(
                task_id=request.task_id,
                success=False,
                error=f"{type(exc).__name__}: {exc!r}",
            )

        finally:
            if process:
                if process.stdin:
                    process.stdin.close()

                try:
                    await asyncio.wait_for(
                        process.wait(),
                        timeout=5
                    )
                except asyncio.TimeoutError:
                    if process.returncode is None:
                        process.kill()
                    await process.wait()

            if stderr_task:
                await stderr_task

    @staticmethod
    async def _drain_stderr(process):
        while await process.stderr.read(4096):
            pass