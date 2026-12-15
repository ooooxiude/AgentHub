"""Offline, operator-confirmed changeset integration; no model or shell execution.
Caller must hold MaintenanceLock for every operation. Git and SQLite are not
one transaction: an applying row is a durable recovery barrier, never replayed.
"""
import json
import sqlite3
from pathlib import PurePosixPath
from uuid import uuid4
from contextlib import contextmanager
from .worktree import WorktreeManager, WorktreeError


def canonical_path(value):
    if not isinstance(value, str) or not value or '\\' in value or ':' in value or '\x00' in value:
        raise ValueError('Use a repository-relative POSIX path')
    parts = value.split('/')
    if any(p in ('', '.', '..') or p.endswith((' ', '.')) or p.casefold() == '.git' for p in parts):
        raise ValueError('Invalid scope path')
    return PurePosixPath(value).as_posix()


def overlaps(a, b):
    a, b = a.casefold(), b.casefold()
    return a == b or a.startswith(b + '/') or b.startswith(a + '/')


def within(path, scope):
    # Exact case for authorization, case-insensitive for conflict detection.
    return path == scope or path.startswith(scope + '/')


class IntegrationManager:
    def __init__(self, workspace):
        self.workspace = workspace
        self.git = WorktreeManager(workspace)
        self.path = workspace.directory / 'integration.sqlite3'
        self.git._safe(self.path)
        with self.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS changesets (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL, agent TEXT NOT NULL, label TEXT NOT NULL, scope TEXT NOT NULL, state TEXT NOT NULL, base TEXT, tip TEXT, paths TEXT, before_head TEXT, after_head TEXT, error TEXT, queued_order INTEGER)')

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def rows(self):
        with self.db() as db:
            return [dict(r) for r in db.execute('SELECT * FROM changesets ORDER BY seq')]

    def _update(self, cid, **values):
        with self.db() as db:
            db.execute('UPDATE changesets SET ' + ','.join(k+'=?' for k in values) + ' WHERE id=?', (*values.values(), cid))

    def _get(self, cid):
        for r in self.rows():
            if r['id'] == cid:
                return r
        raise ValueError('Unknown changeset')

    def _barrier(self):
        if any(r['state'] == 'applying' for r in self.rows()):
            raise WorktreeError('Interrupted integration; inspect Git and resolve journal explicitly')

    def reserve(self, agent, label, paths):
        self._barrier()
        self.git.agent_path(agent)
        if not self.git.enabled():
            raise WorktreeError('Enable worktrees first')
        if not label.strip() or not paths:
            raise ValueError('Label and at least one scope required')
        scope = sorted(set(canonical_path(p) for p in paths))
        for row in self.rows():
            if row['state'] not in ('reserved', 'queued'):
                continue
            if row['agent'] == agent or any(overlaps(a,b) for a in scope for b in json.loads(row['scope'])):
                raise WorktreeError('Scope or agent conflicts with ' + row['id'])
        cid = str(uuid4())
        with self.db() as db:
            db.execute('INSERT INTO changesets(id,agent,label,scope,state) VALUES(?,?,?,?,?)', (cid,agent,label,json.dumps(scope),'reserved'))
        return self._get(cid)

    def allows_write(self, agent, path):
        self._barrier()
        active = [r for r in self.rows() if r['state'] in ('reserved','queued')]
        if not active:
            return True  # preserve Stage 10 behavior when no integration plan exists
        return any(r['agent']==agent and r['state']=='reserved' and any(within(path,s) for s in json.loads(r['scope'])) for r in active)

    def _changed(self, base, tip):
        # Disable rename detection: both removed and added names are checked.
        out = self.git._git('diff','--name-only','--no-renames','-z',base,tip).stdout
        return [canonical_path(p) for p in out.split('\0') if p]

    def enqueue(self, cid):
        self._barrier()
        row = self._get(cid)
        if row['state'] != 'reserved':
            raise WorktreeError('Only reserved changesets can be queued')
        cwd = self.git.agent_path(row['agent'])
        self.git._clean(cwd)
        self.git._clean(self.git.root)
        head = self.git._base()
        tip = self.git._git('rev-parse','HEAD',cwd=cwd).stdout.strip()
        base = self.git._git('merge-base',head,tip).stdout.strip()
        paths = self._changed(base,tip)
        if not paths or any(not any(within(p,s) for s in json.loads(row['scope'])) for p in paths):
            raise WorktreeError('Empty or out-of-scope changeset')
        with self.db() as db:
            db.execute('UPDATE changesets SET state=?,base=?,tip=?,paths=?,queued_order=(SELECT COALESCE(MAX(queued_order),0)+1 FROM changesets) WHERE id=?', ('queued',base,tip,json.dumps(paths),cid))
        return self._get(cid)

    def apply_next(self):
        self._barrier()
        row = min((r for r in self.rows() if r['state']=='queued'), key=lambda r:r['queued_order'], default=None)
        if row is None:
            return None
        cid = row['id']
        cwd = self.git.agent_path(row['agent'])
        self.git._clean(cwd)
        self.git._clean(self.git.root)
        before = self.git._base()
        tip = self.git._git('rev-parse','HEAD',cwd=cwd).stdout.strip()
        if tip != row['tip']:
            raise WorktreeError('Queued source changed; cancel and reserve again')
        if self.git._git('merge-base','--is-ancestor',tip,before,check=False).returncode == 0:
            raise WorktreeError('Source already integrated; cancel or reconcile manually')
        # Detect overlap with changes landed since the source's common ancestor.
        current = self._changed(row['base'],before)
        if any(overlaps(a,b) for a in current for b in json.loads(row['paths'])):
            raise WorktreeError('Integration has overlapping changes; inspect and requeue')
        self._update(cid,state='applying',before_head=before)
        try:
            self.git._git('merge','--no-ff','--no-commit',tip)
            self.git._git('diff','--cached','--check')
            staged = self.git._git('diff','--cached','--name-only','--no-renames','-z').stdout.split('\0')
            if any(not any(within(canonical_path(p),s) for s in json.loads(row['scope'])) for p in staged if p):
                raise WorktreeError('Merged result exceeds scope')
            self.git._git('commit','--no-edit')
            after = self.git._base()
            self.git._clean(self.git.root)
            self._update(cid,state='merged',after_head=after)
        except Exception as exc:
            # Abort only a pending merge and only if HEAD has not moved.
            # Otherwise retain applying state: a commit may have succeeded.
            if self.git._base() == before:
                if self.git._git('rev-parse','--verify','MERGE_HEAD',check=False).returncode == 0:
                    self.git._git('merge','--abort')
                self.git._clean(self.git.root)
                self._update(cid,state='failed',error=str(exc)[:1000])
            raise
        return self._get(cid)

    def cancel(self,cid):
        self._barrier()
        row=self._get(cid)
        if row['state'] not in ('reserved','queued'):
            raise WorktreeError('Only reserved or queued changesets may be cancelled')
        self._update(cid,state='cancelled')
        return self._get(cid)

    def recover(self,cid):
        """Explicit reconciliation after operator has inspected repository.
        Only recognize unchanged clean HEAD or exact expected merge parents.
        Never execute git reset, replay, or auto-abort unknown operations.
        """
        row=self._get(cid)
        if row['state']!='applying':
            raise WorktreeError('No interrupted integration for this ID')
        self.git._clean(self.git.root)
        head=self.git._base()
        if head==row['before_head']:
            self._update(cid,state='failed',error='Operator reconciled unchanged HEAD')
        elif self.git._git('show','-s','--format=%P',head).stdout.strip().split()==[row['before_head'],row['tip']]:
            self._update(cid,state='merged',after_head=head)
        else:
            raise WorktreeError('Unexpected HEAD; manual investigation required')
        return self._get(cid)
