"""Host-owned runtime registry. Never resolve executable paths from agent output."""
from dataclasses import dataclass
from typing import Callable, Protocol


class AgentSession(Protocol):
    @property
    def pid(self): ...
    async def start(self): ...
    async def prompt(self, message, timeout=120, on_event=None): ...
    async def close(self): ...


@dataclass(frozen=True)
class RuntimeRegistration:
    name: str
    factory: Callable[..., AgentSession]
    bridge_supported: bool = False
    capabilities: tuple[str, ...] = ()


class RuntimeRegistry:
    def __init__(self, registrations):
        self._entries = {}
        for item in registrations:
            if item.name in self._entries or not callable(item.factory):
                raise ValueError('Invalid or duplicate runtime: ' + item.name)
            self._entries[item.name] = item

    def require(self, name, *, bridge=False):
        if name not in self._entries:
            raise ValueError('Unknown runtime: ' + name)
        entry = self._entries[name]
        if bridge and not entry.bridge_supported:
            raise ValueError('Runtime does not support the AgentHub policy bridge: ' + name)
        return entry

    def create(self, name, *, bridge=False, **kwargs):
        return self.require(name, bridge=bridge).factory(**kwargs)


def default_registry():
    from .pi_session import PiSession
    from .acp_session import ACPSession
    from .managed_acp import ManagedACPSession
    from .native_cli import ClaudeCodeSession, CodexSession
    return RuntimeRegistry([RuntimeRegistration('pi', PiSession, True, ('collaboration','native_tools','approval_gate','artifact_files','artifact_text')), 
                            RuntimeRegistration('acp', ACPSession, False, ('text_session',)),
                            RuntimeRegistration('acp-managed', ManagedACPSession, True, ('collaboration','communication_only','artifact_text')),
                            RuntimeRegistration('claude-code', ClaudeCodeSession, True, ('collaboration','artifact_text','native_cli_experimental')),
                            RuntimeRegistration('codex', CodexSession, True, ('collaboration','artifact_text','native_cli_experimental'))])
