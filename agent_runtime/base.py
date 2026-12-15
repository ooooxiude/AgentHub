from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional


@dataclass
class AgentRequest:
    task_id: str
    prompt: str
    workspace: Path
    provider: str
    model: str
    timeout: float = 120


@dataclass
class AgentResult:
    task_id: str
    success: bool
    output: str = ""
    error: str = ""
    usage: dict = field(default_factory=dict)


class BaseAgentRuntime(ABC):

    @abstractmethod
    async def execute(
        self,
        request: AgentRequest,
        on_event: Optional[Callable[[dict], None]] = None
    ) -> AgentResult:
        pass