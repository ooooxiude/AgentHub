"""Stable logical agent identity and model configuration (no credentials)."""
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class AgentConfig:
    id: str
    name: str
    role: str
    provider: str
    model: str
    system_prompt: str
    runtime: str = "pi"

    def __post_init__(self):
        if not isinstance(self.id, str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,47}', self.id):
            raise ValueError('Agent ID must be a lowercase identifier')
        if not isinstance(self.runtime, str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,47}', self.runtime):
            raise ValueError('Invalid runtime identifier')
        for key in ('name', 'role', 'provider', 'model', 'system_prompt'):
            value = getattr(self, key)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f'{key} must be a non-empty string')


def default_team() -> tuple[AgentConfig, ...]:
    """Development profile: independent agents, same inexpensive model."""
    return (
        AgentConfig('architect', 'Architect', 'architect', 'deepseek', 'deepseek-flash',
                    '分析需求，制定方案，按需委托其他 Agent，汇总可验证的结果。'),
        AgentConfig('developer', 'Developer', 'developer', 'deepseek', 'deepseek-flash',
                    '实现代码，运行必要测试，按需请求审查，并依据反馈修复问题。'),
        AgentConfig('reviewer', 'Reviewer', 'reviewer', 'deepseek', 'deepseek-flash',
                    '独立审查和测试，提供真实证据；发现问题时反馈给相关 Agent。'),
    )
