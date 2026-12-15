"""Explicit operator-managed Git worktrees. Not a security sandbox.

Maintenance commands require the host to be stopped. No automatic commit,
merge, deletion, or replay occurs in the execution path.
"""
import subprocess
from pathlib import Path


class WorktreeError(RuntimeError):
    pass


class WorktreeManager:
    def __init__(self, workspace):
        self.workspace = workspace
        self.root = workspace.files
        self.directory = workspace.directory / 'worktrees'
        self.marker = workspace.directory / 'worktree-mode'

    @staticmethod
    def _safe(path):
        if path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction()):
            raise WorktreeError('Unexpected linked path: ' + str(path))
        return path

    def _git(self, *args, cwd=None, check=True):
        try:
            result = subprocess.run(['git', '-C', str(cwd or self.root), *args],
                                    capture_output=True, text=True, encoding='utf-8',
                                    errors='replace', timeout=60, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise WorktreeError('Git unavailable or timed out; inspect repository before retrying') from exc
        if check and result.returncode:
            raise WorktreeError('Git command failed: ' + result.stderr.strip()[:2000])
        return result

    def enabled(self):
        self._safe(self.marker)
        if not self.marker.exists():
            return False
        if not self.marker.is_file() or self.marker.read_text(encoding='utf-8') != '1\n':
            raise WorktreeError('Invalid worktree mode marker')
        return True

    def _path(self, agent_id):
        self.workspace.agent(agent_id)
        self._safe(self.directory)
        return self._safe(self.directory / agent_id)

    def branch(self, agent_id):
        self.workspace.agent(agent_id)
        return f'agenthub/{self.workspace.id}/{agent_id}'

    def _base(self):
        self._safe(self.root)
        top = self._git('rev-parse', '--show-toplevel').stdout.strip()
        if Path(top).resolve() != self.root.resolve():
            raise WorktreeError('Workspace files must be its own Git repository')
        self._git('symbolic-ref', '--quiet', 'HEAD')
        return self._git('rev-parse', '--verify', 'HEAD^{commit}').stdout.strip()

    def _clean(self, cwd):
        if self._git('status', '--porcelain=v1', '--untracked-files=all', cwd=cwd).stdout:
            raise WorktreeError('Working tree is dirty; preserve or commit changes explicitly')
        for name in ('MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'rebase-merge', 'rebase-apply', 'sequencer'):
            path = Path(self._git('rev-parse', '--git-path', name, cwd=cwd).stdout.strip())
            if (path if path.is_absolute() else cwd / path).exists():
                raise WorktreeError('Git operation already in progress')

    def _registered(self, agent_id):
        path = self._path(agent_id)
        # Porcelain -z avoids quoting paths containing spaces or non-ASCII characters.
        output = self._git('worktree', 'list', '--porcelain', '-z').stdout
        expected = 'branch refs/heads/' + self.branch(agent_id)
        for record in output.split('\x00\x00'):
            fields = record.split('\x00')
            if fields and fields[0].startswith('worktree ') and Path(fields[0][9:]).resolve() == path.resolve():
                if expected not in fields or not path.is_dir() or any(x.startswith('prunable') for x in fields):
                    raise WorktreeError('Unexpected worktree registration; operator recovery required')
                return True
        return False

    def agent_path(self, agent_id):
        self.workspace.agent(agent_id)
        if not self.enabled():
            return self.root
        self._base()
        if not self._registered(agent_id):
            raise WorktreeError('Agent worktree missing; operator recovery required')
        return self._path(agent_id)

    def enable(self):
        """Pin one base commit for all new branches; leave partial state visible."""
        base = self._base()
        self._clean(self.root)
        self._safe(self.directory).mkdir(exist_ok=True)
        # Mark before creating anything: an interrupted setup must not fall back
        # to shared-directory execution.
        if not self.enabled():
            with self.marker.open('x', encoding='utf-8') as f:
                f.write('1\n')
        for agent in self.workspace.agents:
            aid = agent.id
            if self._registered(aid):
                continue
            path = self._path(aid)
            if path.exists():
                raise WorktreeError('Unregistered worktree directory; inspect manually')
            branch = self.branch(aid)
            exists = self._git('show-ref', '--verify', '--quiet', 'refs/heads/' + branch, check=False)
            if exists.returncode not in (0, 1):
                raise WorktreeError('Cannot inspect branch')
            self._git('worktree', 'add', *(['-b', branch, str(path), base] if exists.returncode else [str(path), branch]))
        return self.status()

    def status(self):
        self._base()
        result = []
        for agent in self.workspace.agents:
            aid = agent.id
            registered = self._registered(aid)
            path = self._path(aid)
            result.append({'agent_id': aid, 'path': str(path), 'branch': self.branch(aid),
                           'registered': registered,
                           'dirty': bool(self._git('status', '--porcelain=v1', '--untracked-files=all', cwd=path).stdout) if registered else None})
        return result

    def merge(self, agent_id):
        """Explicit operator merge; abort conflicts, never force or reset files."""
        if not self.enabled():
            raise WorktreeError('Worktree mode not enabled')
        source = self.agent_path(agent_id)
        self._clean(source)
        self._clean(self.root)
        before = self._base()
        branch = self.branch(agent_id)
        result = self._git('merge', '--no-ff', '--no-edit', branch, check=False)
        if result.returncode:
            pending = self._git('rev-parse', '--verify', 'MERGE_HEAD', check=False)
            if pending.returncode == 0:
                self._git('merge', '--abort')
            raise WorktreeError('Merge failed; inspect conflict and repository state: ' + result.stderr.strip()[:1000])
        return {'before': before, 'after': self._base(), 'branch': branch}

    def sync(self, agent_id):
        """Fast-forward a clean worker to the integration commit; never discard divergence."""
        if not self.enabled():
            raise WorktreeError('Worktree mode not enabled')
        path = self.agent_path(agent_id)
        self._clean(path)
        self._clean(self.root)
        target = self._base()
        before = self._git('rev-parse', 'HEAD', cwd=path).stdout.strip()
        if self._git('merge-base', '--is-ancestor', before, target, check=False).returncode:
            raise WorktreeError('Worker diverged; inspect and merge its branch first')
        self._git('merge', '--ff-only', target, cwd=path)
        return {'before': before, 'after': target}

    def remove(self, agent_id):
        """Preserve branch and refuse dirty/unmerged work. Never force removal."""
        if not self.enabled():
            raise WorktreeError('Worktree mode not enabled')
        path = self.agent_path(agent_id)
        self._clean(path)
        if self._git('merge-base', '--is-ancestor', self.branch(agent_id), 'HEAD', check=False).returncode:
            raise WorktreeError('Branch is not merged into integration HEAD')
        self._git('worktree', 'remove', str(path))

    def disable(self):
        """Return to shared mode only after every managed worktree is removed."""
        if not self.enabled():
            return
        self._base()
        if any(self._registered(a.id) or self._path(a.id).exists() for a in self.workspace.agents):
            raise WorktreeError('Remove all managed worktrees before disabling')
        self.marker.unlink()
