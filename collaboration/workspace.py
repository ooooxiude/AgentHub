"""Workspace metadata is separate from files exposed as the agent's cwd.

This is local metadata persistence, not a sandbox or a message scheduler.
"""
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import shutil
import time
from uuid import UUID, uuid4

from .agent_config import AgentConfig, default_team

DEFAULT_ROOT = Path(__file__).resolve().parents[1] / 'WorkDatabase' / 'workspaces'


def _canonical_id(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError('Invalid workspace ID')
    try:
        canonical = str(UUID(value))
    except ValueError as exc:
        raise ValueError('Invalid workspace ID') from exc
    if canonical != value:
        raise ValueError('Workspace ID must be a canonical UUID')
    return canonical


def _validate_team(agents):
    team = tuple(agents)
    if not 1 <= len(team) <= 8 or not all(isinstance(a, AgentConfig) for a in team):
        raise ValueError('Workspace requires 1–8 AgentConfig objects')
    if len({a.id for a in team}) != len(team):
        raise ValueError('Duplicate agent ID')
    return team


@dataclass(frozen=True)
class Workspace:
    id: str
    name: str
    directory: Path
    agents: tuple[AgentConfig, ...]
    created_at: float

    @property
    def files(self) -> Path:
        return self.directory / 'files'

    def agent_files(self, agent_id: str) -> Path:
        from .worktree import WorktreeManager
        return WorktreeManager(self).agent_path(agent_id)

    def agent(self, agent_id: str) -> AgentConfig:
        for agent in self.agents:
            if agent.id == agent_id:
                return agent
        raise KeyError(agent_id)

    def session_id(self, agent_id: str) -> str:
        self.agent(agent_id)
        return f'{self.id}:{agent_id}'

    def to_dict(self) -> dict:
        return {'version': 1, 'id': self.id, 'name': self.name,
                'created_at': self.created_at,
                'agents': [asdict(agent) for agent in self.agents]}


class WorkspaceManager:
    def __init__(self, root: Path = DEFAULT_ROOT, team_factory=default_team):
        self.team_factory = team_factory
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _directory(self, workspace_id: str) -> Path:
        directory = self.root / _canonical_id(workspace_id)
        if directory.is_symlink() or directory.resolve().parent != self.root:
            raise ValueError('Invalid workspace directory')
        return directory

    def create(self, name: str, agents=None) -> Workspace:
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 120:
            raise ValueError('Workspace name must contain 1–120 characters')
        team = _validate_team(self.team_factory() if agents is None else agents)
        workspace_id = str(uuid4())
        directory = self._directory(workspace_id)
        directory.mkdir(exist_ok=False)
        workspace = Workspace(workspace_id, name.strip(), directory, team, time.time())
        try:
            workspace.files.mkdir()
            temporary = directory / 'workspace.json.tmp'
            temporary.write_text(json.dumps(workspace.to_dict(), ensure_ascii=False, indent=2), encoding='utf-8')
            temporary.replace(directory / 'workspace.json')
        except Exception:
            shutil.rmtree(directory)
            raise
        return workspace

    def load(self, workspace_id: str) -> Workspace:
        directory = self._directory(workspace_id)
        metadata = directory / 'workspace.json'
        files = directory / 'files'
        if metadata.is_symlink() or files.is_symlink() or not files.is_dir():
            raise ValueError('Invalid workspace layout')
        data = json.loads(metadata.read_text(encoding='utf-8'))
        if data['version'] != 1 or data['id'] != workspace_id:
            raise ValueError('Invalid workspace metadata')
        team = _validate_team(AgentConfig(**a) for a in data['agents'])
        return Workspace(workspace_id, data['name'], directory, team, data['created_at'])

    def list(self) -> list[Workspace]:
        result = []
        for directory in self.root.iterdir():
            if directory.is_dir() and (directory / 'workspace.json').is_file():
                result.append(self.load(directory.name))
        return sorted(result, key=lambda workspace: workspace.created_at, reverse=True)
