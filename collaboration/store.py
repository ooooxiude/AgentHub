"""Single-host durable orchestration ledger. No model calls or execution here."""
from contextlib import contextmanager
from dataclasses import asdict
import json
from .completion import normalize_contract, evaluate
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

DEFAULT_DB = Path(__file__).resolve().parents[1] / 'WorkDatabase' / 'agenthub.sqlite3'
SCHEMA = '''
CREATE TABLE IF NOT EXISTS workspaces (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, directory TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS agents (
 workspace_id TEXT NOT NULL REFERENCES workspaces(id), id TEXT NOT NULL,
 config TEXT NOT NULL, PRIMARY KEY(workspace_id,id));
CREATE TABLE IF NOT EXISTS runs (
 id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL REFERENCES workspaces(id),
 request_id TEXT NOT NULL, payload TEXT NOT NULL, created_at REAL NOT NULL,
 UNIQUE(workspace_id,request_id), UNIQUE(id,workspace_id));
CREATE TABLE IF NOT EXISTS messages (
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
 sender TEXT, recipient TEXT NOT NULL, request_id TEXT NOT NULL,
 content TEXT NOT NULL, parent_message_id TEXT, created_at REAL NOT NULL,
 UNIQUE(run_id,request_id), UNIQUE(id,run_id),
 FOREIGN KEY(run_id,workspace_id) REFERENCES runs(id,workspace_id),
 FOREIGN KEY(workspace_id,sender) REFERENCES agents(workspace_id,id),
 FOREIGN KEY(workspace_id,recipient) REFERENCES agents(workspace_id,id),
 FOREIGN KEY(parent_message_id,run_id) REFERENCES messages(id,run_id));
CREATE TABLE IF NOT EXISTS tasks (
 id TEXT PRIMARY KEY, message_id TEXT NOT NULL UNIQUE REFERENCES messages(id),
 status TEXT NOT NULL CHECK(status IN ('queued','running','succeeded','failed','interrupted','cancelled')),
 attempt INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS execution_attempts (
 task_id TEXT NOT NULL REFERENCES tasks(id), attempt INTEGER NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('running','succeeded','failed','interrupted','cancelled')),
 started_at REAL NOT NULL, ended_at REAL, result TEXT,
 PRIMARY KEY(task_id,attempt));
CREATE TABLE IF NOT EXISTS events (
 seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL REFERENCES runs(id),
 kind TEXT NOT NULL, payload TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS run_controls (
 run_id TEXT PRIMARY KEY REFERENCES runs(id), reason TEXT NOT NULL, requested_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS run_history (
 run_id TEXT PRIMARY KEY REFERENCES runs(id), title TEXT, deleted_at REAL);
CREATE TABLE IF NOT EXISTS task_dependencies (
 task_id TEXT NOT NULL REFERENCES tasks(id),
 depends_on_task_id TEXT NOT NULL REFERENCES tasks(id),
 PRIMARY KEY(task_id, depends_on_task_id));
CREATE TABLE IF NOT EXISTS task_meta (
 task_id TEXT PRIMARY KEY REFERENCES tasks(id),
 title TEXT,
 mode TEXT NOT NULL DEFAULT 'auto' CHECK(mode IN ('auto','read','write')),
 capability TEXT,
 progress_note TEXT,
 assigned_role TEXT);
CREATE INDEX IF NOT EXISTS events_run_seq ON events(run_id,seq);
CREATE INDEX IF NOT EXISTS tasks_status_created ON tasks(status,created_at);
CREATE INDEX IF NOT EXISTS messages_recipient ON messages(workspace_id,recipient);
CREATE INDEX IF NOT EXISTS task_deps_upstream ON task_dependencies(depends_on_task_id);
'''

DEFAULT_ROLE_CAPABILITIES = {
    'architect': frozenset({'planning', 'design', 'architecture', 'coordination', 'analysis', 'summary', 'read', 'general', 'any'}),
    'developer': frozenset({'coding', 'implementation', 'debugging', 'testing', 'refactor', 'write', 'general', 'any'}),
    'reviewer': frozenset({'review', 'verification', 'testing', 'audit', 'qa', 'analysis', 'read', 'general', 'any'}),
    'worker': frozenset({'planning', 'design', 'architecture', 'coordination', 'coding', 'implementation', 'debugging', 'testing', 'refactor', 'review', 'verification', 'audit', 'qa', 'analysis', 'summary', 'read', 'write', 'general', 'any'}),
}

class ConflictError(ValueError):
    pass

class DeletedRequestError(ConflictError):
    pass


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _required(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{name} must be nonempty')
    return value


class AgentStore:
    def __init__(self, path=DEFAULT_DB):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as db:
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if version not in (0, 1):
                raise RuntimeError(f'Unsupported schema version {version}')
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('BEGIN IMMEDIATE;\n' + SCHEMA + '\nPRAGMA user_version=1; COMMIT;')
            cols = {r[1] for r in db.execute('PRAGMA table_info(task_meta)').fetchall()}
            if 'assigned_role' not in cols:
                db.execute('ALTER TABLE task_meta ADD COLUMN assigned_role TEXT')

    @contextmanager
    def _connection(self):
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('PRAGMA busy_timeout=5000')
            yield db
        finally:
            db.close()

    @contextmanager
    def _write(self):
        with self._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise

    @staticmethod
    def _event(db, run_id, kind, payload):
        return db.execute('INSERT INTO events(run_id,kind,payload,created_at) VALUES(?,?,?,?)',
                          (run_id, kind, _json(payload), time.time())).lastrowid

    def register_workspace(self, workspace):
        """Register immutable configuration snapshot; JSON remains source of truth."""
        with self._write() as db:
            row = db.execute('SELECT * FROM workspaces WHERE id=?', (workspace.id,)).fetchone()
            values = (workspace.id, workspace.name, str(workspace.directory), workspace.created_at)
            configs = {a.id: _json(asdict(a)) for a in workspace.agents}
            if row:
                saved = dict(db.execute('SELECT id,config FROM agents WHERE workspace_id=?', (workspace.id,)).fetchall())
                if tuple(row) != values or saved != configs:
                    raise ConflictError('Workspace configuration differs from registered snapshot')
                return
            db.execute('INSERT INTO workspaces VALUES(?,?,?,?)', values)
            db.executemany('INSERT INTO agents VALUES(?,?,?)', [(workspace.id, k, v) for k,v in configs.items()])

    def submit(self, workspace_id, request_id, recipient, content, contract=None):
        """Atomic run + initial message + task + event; retries return same IDs."""
        _required(request_id, 'request_id'); _required(content, 'content')
        contract = normalize_contract(contract)
        payload = _json({'recipient': recipient, 'content': content, **({'contract':contract} if contract is not None else {})})
        with self._write() as db:
            row = db.execute('SELECT * FROM runs WHERE workspace_id=? AND request_id=?', (workspace_id,request_id)).fetchone()
            if row:
                if db.execute('SELECT 1 FROM run_history WHERE run_id=? AND deleted_at IS NOT NULL',(row['id'],)).fetchone():
                    raise DeletedRequestError('Request belongs to a deleted history record; it will not be replayed')
                if row['payload'] != payload:
                    raise ConflictError('request_id reused with different payload')
                task = db.execute('SELECT t.id,m.id FROM tasks t JOIN messages m ON m.id=t.message_id WHERE m.run_id=? AND m.sender IS NULL AND m.parent_message_id IS NULL', (row['id'],)).fetchone()
                return {'run_id':row['id'],'task_id':task[0],'message_id':task[1],'created':False}
            if contract:
                known = {r[0] for r in db.execute('SELECT id FROM agents WHERE workspace_id=?',(workspace_id,))}
                if set(contract['required_agents']) - known: raise ValueError('Unknown required agent')
                if contract.get('require_review') and not any(json.loads(r[0]).get('role') in ('reviewer','worker') for r in db.execute('SELECT config FROM agents WHERE workspace_id=?',(workspace_id,))): raise ValueError('No reviewer role in workspace')
            target_recipient = recipient
            initial_role = None
            if isinstance(recipient, str) and recipient.strip().lower() == 'auto':
                target_recipient, _, _ = self._resolve_recipient(db, workspace_id, None, 'auto', allow_self=True)
                initial_role = 'Coordinator'
            run_id = str(uuid4())
            db.execute('INSERT INTO runs VALUES(?,?,?,?,?)', (run_id,workspace_id,request_id,payload,time.time()))
            result = self._enqueue(db, run_id, workspace_id, 'initial', None, target_recipient, content, None)
            if initial_role is not None:
                db.execute("INSERT OR REPLACE INTO task_meta(task_id,title,mode,capability,progress_note,assigned_role) VALUES(?,NULL,'auto','coordinator',NULL,?)", (result['task_id'], initial_role))
            return {'run_id':run_id, 'recipient': target_recipient, **result}

    def _enqueue(self, db, run_id, workspace_id, request_id, sender, recipient, content, parent, activate=True):
        row = db.execute('SELECT m.*,t.id AS task_id FROM messages m LEFT JOIN tasks t ON t.message_id=m.id WHERE m.run_id=? AND m.request_id=?', (run_id,request_id)).fetchone()
        if row:
            if (row['sender'],row['recipient'],row['content'],row['parent_message_id'],row['task_id'] is not None) != (sender,recipient,content,parent,activate):
                raise ConflictError('message request_id reused with different payload')
            return {'message_id':row['id'],'task_id':row['task_id'],'created':False}
        if db.execute("SELECT 1 FROM events WHERE run_id=? AND kind='run_settled'",(run_id,)).fetchone():
            raise ConflictError('Run already settled')
        if self._stopping(db, run_id):
            raise ConflictError('Run stopped')
        mid, tid, now = str(uuid4()), str(uuid4()), time.time()
        db.execute('INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?)', (mid,run_id,workspace_id,sender,recipient,request_id,content,parent,now))
        if not activate:
            self._event(db,run_id,'notification_sent',{'message_id':mid,'sender':sender,'recipient':recipient,'parent_message_id':parent})
            return {'message_id':mid,'task_id':None,'created':True}
        db.execute('INSERT INTO tasks VALUES(?,?,?,?,?,?)', (tid,mid,'queued',0,now,now))
        self._event(db,run_id,'task_queued',{'task_id':tid,'message_id':mid,'sender':sender,'recipient':recipient,'parent_message_id':parent})
        return {'message_id':mid,'task_id':tid,'created':True}

    def delegate(self, run_id, request_id, sender, recipient, content, parent_message_id):
        """Storage primitive only. Caller must authenticate sender and authorize delegation."""
        for value,name in [(request_id,'request_id'),(sender,'sender'),(content,'content'),(parent_message_id,'parent_message_id')]:
            _required(value,name)
        with self._write() as db:
            row = db.execute('SELECT workspace_id,recipient FROM messages WHERE id=? AND run_id=?', (parent_message_id,run_id)).fetchone()
            if not row or row['recipient'] != sender:
                raise ValueError('Invalid parent message or sender')
            return self._enqueue(db,run_id,row['workspace_id'],'delegate:'+request_id,sender,recipient,content,parent_message_id)

    def _resolve_recipient(self, db, workspace_id, sender, selector, *, allow_self=False):
        """Resolve an explicit agent ID, 'auto', or 'capability:<cap>' to a workspace agent."""
        _required(selector, 'recipient')
        raw = selector.strip()
        rows = db.execute('SELECT id, config FROM agents WHERE workspace_id=? ORDER BY rowid', (workspace_id,)).fetchall()
        agents = [(r['id'], json.loads(r['config'])) for r in rows]
        by_id = {aid: cfg for aid, cfg in agents}
        if raw in by_id:
            if raw == sender and not allow_self:
                raise ValueError('Self delegation is not supported')
            return raw, None, None
        lowered = raw.lower()
        if lowered == 'auto':
            capability = 'general'
        elif lowered.startswith('capability:'):
            capability = lowered.split(':', 1)[1].strip()
            if not capability or len(capability) > 64:
                raise ValueError('Invalid capability selector')
        else:
            raise ValueError('Unknown recipient')
        choices = []
        for idx, (aid, cfg) in enumerate(agents):
            if aid == sender and not allow_self:
                continue
            role = str(cfg.get('role', '')).lower()
            caps = set(DEFAULT_ROLE_CAPABILITIES.get(role, frozenset({'general', 'any'})))
            caps.update({aid.lower(), role})
            if capability not in caps:
                continue
            load = db.execute(
                "SELECT COUNT(*) FROM tasks t JOIN messages m ON m.id=t.message_id "
                "WHERE m.workspace_id=? AND m.recipient=? AND t.status IN ('queued','running')",
                (workspace_id, aid),
            ).fetchone()[0]
            exact_role = 0 if (capability == role or capability == aid.lower()) else 1
            prefer_other = 0 if aid != sender else 1
            choices.append((prefer_other, load > 0, load, exact_role, idx, aid))
        if not choices:
            raise ValueError(f'No eligible agent for selector: {selector}')
        chosen = min(choices)[-1]
        return chosen, capability, 'idle_first_capability_match'

    def _validate_depends_on(self, db, run_id, depends_on):
        if depends_on is None:
            return []
        if not isinstance(depends_on, (list, tuple)) or len(depends_on) > 16:
            raise ValueError('Invalid depends_on list')
        cleaned = []
        for dep in depends_on:
            _required(dep, 'depends_on')
            if dep not in cleaned:
                row = db.execute(
                    'SELECT t.id FROM tasks t JOIN messages m ON m.id=t.message_id WHERE t.id=? AND m.run_id=?',
                    (dep, run_id),
                ).fetchone()
                if not row:
                    raise ValueError('Unknown dependency task in run: ' + dep)
                cleaned.append(dep)
        return cleaned

    def delegate_dynamic(self, task_id, attempt, request_id, recipient, content, max_messages=32, *, title=None, mode='auto', depends_on=(), role=None):
        """Dynamic delegation with capability/auto routing, concurrency mode, dynamic per-task role, and multi-task dependencies."""
        for value, name in [(request_id, 'request_id'), (recipient, 'recipient'), (content, 'content')]:
            _required(value, name)
        if mode not in ('auto', 'read', 'write'):
            raise ValueError('Invalid task mode')
        if title is not None:
            if not isinstance(title, str) or not 0 < len(title.strip()) <= 120:
                raise ValueError('Invalid task title')
            title = title.strip()
        if role is not None:
            if not isinstance(role, str) or not 0 < len(role.strip()) <= 64:
                raise ValueError('Invalid task role')
            role = role.strip()
        if type(attempt) is not int or attempt < 1 or type(max_messages) is not int or max_messages < 1:
            raise ValueError('Invalid attempt or budget')
        with self._write() as db:
            row = db.execute("SELECT t.status,t.attempt,m.* FROM tasks t JOIN messages m ON m.id=t.message_id WHERE t.id=?", (task_id,)).fetchone()
            if not row or row['status'] != 'running' or row['attempt'] != attempt:
                raise ConflictError('Inactive or stale execution attempt')
            if self._stopping(db, row['run_id']):
                raise ConflictError('Run stopped')
            deps = self._validate_depends_on(db, row['run_id'], depends_on)
            key = 'active:' + task_id + ':' + request_id
            old = db.execute(
                'SELECT m.id,m.recipient,m.content,t.id AS task_id,tm.title,tm.mode,tm.capability,tm.assigned_role '
                'FROM messages m LEFT JOIN tasks t ON t.message_id=m.id LEFT JOIN task_meta tm ON tm.task_id=t.id '
                'WHERE m.run_id=? AND m.request_id=?',
                (row['run_id'], key),
            ).fetchone()
            if old:
                old_deps = [r[0] for r in db.execute('SELECT depends_on_task_id FROM task_dependencies WHERE task_id=? ORDER BY depends_on_task_id', (old['task_id'],))]
                if old['content'] != content or old['title'] != title or (old['mode'] or 'auto') != mode or old['assigned_role'] != role or sorted(deps) != old_deps:
                    raise ConflictError('Dynamic delegation request_id reused with different payload')
                return {'run_id': row['run_id'], 'message_id': old['id'], 'task_id': old['task_id'], 'recipient': old['recipient'], 'created': False, 'depends_on': old_deps, 'mode': old['mode'] or 'auto', 'role': old['assigned_role']}
            if db.execute('SELECT count(*) FROM messages WHERE run_id=?', (row['run_id'],)).fetchone()[0] >= max_messages:
                raise ConflictError('Run message budget exhausted')
            chosen, capability, reason = self._resolve_recipient(db, row['workspace_id'], row['recipient'], recipient, allow_self=bool(deps))
            result = self._enqueue(db, row['run_id'], row['workspace_id'], key, row['recipient'], chosen, content, row['id'], activate=True)
            tid = result['task_id']
            db.execute('INSERT OR REPLACE INTO task_meta(task_id,title,mode,capability,progress_note,assigned_role) VALUES(?,?,?,?,NULL,?)', (tid, title, mode, capability, role))
            for dep in deps:
                db.execute('INSERT INTO task_dependencies(task_id,depends_on_task_id) VALUES(?,?)', (tid, dep))
            if capability is not None:
                self._event(db, row['run_id'], 'agent_routed', {'message_id': result['message_id'], 'task_id': tid, 'capability': capability, 'recipient': chosen, 'role': role, 'reason': reason})
            return {'run_id': row['run_id'], **result, 'recipient': chosen, 'depends_on': deps, 'mode': mode, 'role': role}

    def plan_tasks_active(self, task_id, attempt, request_id, items, max_messages=32):
        """Atomically create a multi-task DAG (fan-out / fan-in) within an active turn."""
        _required(request_id, 'request_id')
        if type(attempt) is not int or attempt < 1 or type(max_messages) is not int or max_messages < 1:
            raise ValueError('Invalid attempt or budget')
        if not isinstance(items, list) or not 1 <= len(items) <= 8:
            raise ValueError('plan_tasks requires 1 to 8 tasks')
        normalized = []
        keys = set()
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                raise ValueError('Each planned task must be an object')
            allowed = {'key', 'title', 'role', 'recipient', 'content', 'mode', 'depends_on'}
            if set(item) - allowed:
                raise ValueError('Unsupported fields in planned task')
            tkey = str(item.get('key', f't{idx+1}')).strip()
            if not tkey or len(tkey) > 64 or tkey in keys:
                raise ValueError('Invalid or duplicate planned task key')
            keys.add(tkey)
            recipient = _required(item.get('recipient'), 'recipient').strip()
            content = _required(item.get('content'), 'content').strip()
            if len(content) > 12000:
                raise ValueError('Planned task content too long')
            title = item.get('title')
            if title is not None:
                if not isinstance(title, str) or not 0 < len(title.strip()) <= 120:
                    raise ValueError('Invalid planned task title')
                title = title.strip()
            role = item.get('role')
            if role is not None:
                if not isinstance(role, str) or not 0 < len(role.strip()) <= 64:
                    raise ValueError('Invalid planned task role')
                role = role.strip()
            mode = item.get('mode', 'auto')
            if mode not in ('auto', 'read', 'write'):
                raise ValueError('Invalid planned task mode')
            deps = item.get('depends_on', [])
            if not isinstance(deps, list) or len(deps) > 16 or any(not isinstance(d, str) or not d.strip() for d in deps):
                raise ValueError('Invalid depends_on in planned task')
            normalized.append({'key': tkey, 'title': title, 'role': role, 'recipient': recipient, 'content': content, 'mode': mode, 'depends_on': list(dict.fromkeys(d.strip() for d in deps))})
        # Topological cycle check for intra-plan dependencies.
        indeg = {it['key']: 0 for it in normalized}
        edges = {it['key']: [] for it in normalized}
        for it in normalized:
            for d in it['depends_on']:
                if d == it['key']:
                    raise ValueError('Task cannot depend on itself')
                if d in keys:
                    edges[d].append(it['key'])
                    indeg[it['key']] += 1
        order = [k for k, v in indeg.items() if v == 0]
        visited = 0
        while order:
            cur = order.pop(0)
            visited += 1
            for nxt in edges[cur]:
                indeg[nxt] -= 1
                if indeg[nxt] == 0:
                    order.append(nxt)
        if visited != len(normalized):
            raise ValueError('Cyclic dependency in planned tasks')

        with self._write() as db:
            row = db.execute("SELECT t.status,t.attempt,m.* FROM tasks t JOIN messages m ON m.id=t.message_id WHERE t.id=?", (task_id,)).fetchone()
            if not row or row['status'] != 'running' or row['attempt'] != attempt:
                raise ConflictError('Inactive or stale execution attempt')
            if self._stopping(db, row['run_id']):
                raise ConflictError('Run stopped')
            # Validate external task_id references first.
            for it in normalized:
                for d in it['depends_on']:
                    if d not in keys:
                        exists = db.execute('SELECT 1 FROM tasks t JOIN messages m ON m.id=t.message_id WHERE t.id=? AND m.run_id=?', (d, row['run_id'])).fetchone()
                        if not exists:
                            raise ValueError('Unknown dependency key or task_id: ' + d)
            base_prefix = 'plan:' + task_id + ':' + request_id + ':'
            existing_rows = db.execute(
                'SELECT m.request_id,m.id AS message_id,m.recipient,m.content,t.id AS task_id,tm.title,tm.mode,tm.assigned_role '
                'FROM messages m JOIN tasks t ON t.message_id=m.id LEFT JOIN task_meta tm ON tm.task_id=t.id '
                'WHERE m.run_id=? AND m.request_id LIKE ? ORDER BY m.rowid',
                (row['run_id'], base_prefix + '%'),
            ).fetchall()
            if existing_rows:
                if len(existing_rows) != len(normalized):
                    raise ConflictError('plan_tasks request_id reused with different task count')
                out = []
                for ex, it in zip(existing_rows, normalized):
                    if ex['request_id'] != base_prefix + it['key'] or ex['content'] != it['content'] or ex['title'] != it['title'] or (ex['mode'] or 'auto') != it['mode'] or ex['assigned_role'] != it['role']:
                        raise ConflictError('plan_tasks request_id reused with different payload')
                    deps = [r[0] for r in db.execute('SELECT depends_on_task_id FROM task_dependencies WHERE task_id=? ORDER BY depends_on_task_id', (ex['task_id'],))]
                    out.append({'key': it['key'], 'task_id': ex['task_id'], 'message_id': ex['message_id'], 'recipient': ex['recipient'], 'title': ex['title'], 'role': ex['assigned_role'], 'mode': ex['mode'] or 'auto', 'depends_on': deps, 'created': False})
                return {'run_id': row['run_id'], 'created': False, 'tasks': out}
            current_msgs = db.execute('SELECT count(*) FROM messages WHERE run_id=?', (row['run_id'],)).fetchone()[0]
            if current_msgs + len(normalized) > max_messages:
                raise ConflictError('Run message budget exhausted')
            # Create tasks in topological order so intra-plan dependencies resolve cleanly.
            created_by_key = {}
            pending = list(normalized)
            ordered_items = []
            while pending:
                progressed = False
                for it in list(pending):
                    if all(d not in keys or d in created_by_key for d in it['depends_on']):
                        pending.remove(it)
                        ordered_items.append(it)
                        created_by_key[it['key']] = None
                        progressed = True
                if not progressed:
                    raise ValueError('Cyclic dependency in planned tasks')
            created_by_key.clear()
            out_by_key = {}
            for it in ordered_items:
                allow_self = bool(it['depends_on'])
                chosen, capability, reason = self._resolve_recipient(db, row['workspace_id'], row['recipient'], it['recipient'], allow_self=allow_self)
                res = self._enqueue(db, row['run_id'], row['workspace_id'], base_prefix + it['key'], row['recipient'], chosen, it['content'], row['id'], activate=True)
                tid = res['task_id']
                created_by_key[it['key']] = tid
                db.execute('INSERT OR REPLACE INTO task_meta(task_id,title,mode,capability,progress_note,assigned_role) VALUES(?,?,?,?,NULL,?)', (tid, it['title'], it['mode'], capability, it['role']))
                resolved_deps = [created_by_key[d] if d in created_by_key else d for d in it['depends_on']]
                for dep in resolved_deps:
                    db.execute('INSERT INTO task_dependencies(task_id,depends_on_task_id) VALUES(?,?)', (tid, dep))
                if capability is not None:
                    self._event(db, row['run_id'], 'agent_routed', {'message_id': res['message_id'], 'task_id': tid, 'capability': capability, 'recipient': chosen, 'role': it['role'], 'reason': reason})
                out_by_key[it['key']] = {'key': it['key'], 'task_id': tid, 'message_id': res['message_id'], 'recipient': chosen, 'title': it['title'], 'role': it['role'], 'mode': it['mode'], 'depends_on': resolved_deps, 'created': True}
            ordered_out = [out_by_key[it['key']] for it in normalized]
            self._event(db, row['run_id'], 'plan_created', {'parent_task_id': task_id, 'sender': row['recipient'], 'tasks': [{'task_id': x['task_id'], 'title': x['title'], 'role': x['role'], 'recipient': x['recipient'], 'mode': x['mode'], 'depends_on': x['depends_on']} for x in ordered_out]})
            return {'run_id': row['run_id'], 'created': True, 'tasks': ordered_out}

    def update_task_note(self, task_id, attempt, note):
        """Persist a short progress note for an active task."""
        _required(note, 'note')
        cleaned = note.strip()
        if len(cleaned) > 500:
            raise ValueError('Task progress note must be at most 500 characters')
        with self._write() as db:
            row = db.execute('SELECT t.status,t.attempt,m.run_id,m.recipient FROM tasks t JOIN messages m ON m.id=t.message_id WHERE t.id=?', (task_id,)).fetchone()
            if not row or row['status'] != 'running' or row['attempt'] != attempt or self._stopping(db, row['run_id']):
                raise ConflictError('Inactive or stale execution attempt')
            db.execute(
                "INSERT INTO task_meta(task_id,title,mode,capability,progress_note) VALUES(?,NULL,'auto',NULL,?) "
                "ON CONFLICT(task_id) DO UPDATE SET progress_note=excluded.progress_note",
                (task_id, cleaned),
            )
            self._event(db, row['run_id'], 'task_note', {'task_id': task_id, 'attempt': attempt, 'agent_id': row['recipient'], 'note': cleaned})
            return {'task_id': task_id, 'note': cleaned}

    def task_meta_info(self, task_id):
        with self._connection() as db:
            row = db.execute('SELECT title, mode, capability, progress_note, assigned_role FROM task_meta WHERE task_id=?', (task_id,)).fetchone()
            return dict(row) if row else {'title': None, 'mode': 'auto', 'capability': None, 'progress_note': None, 'assigned_role': None}

    def dependency_results(self, task_id):
        """Return upstream dependency outcomes for fan-in context injection."""
        with self._connection() as db:
            rows = db.execute(
                'SELECT dep.depends_on_task_id AS task_id, t.status, m.recipient, tm.title, tm.assigned_role, a.result '
                'FROM task_dependencies dep '
                'JOIN tasks t ON t.id=dep.depends_on_task_id '
                'JOIN messages m ON m.id=t.message_id '
                'LEFT JOIN task_meta tm ON tm.task_id=t.id '
                'LEFT JOIN execution_attempts a ON a.task_id=t.id AND a.attempt=t.attempt '
                'WHERE dep.task_id=? ORDER BY t.created_at, t.rowid',
                (task_id,),
            ).fetchall()
            out = []
            for r in rows:
                res = json.loads(r['result']) if r['result'] else {}
                out.append({
                    'task_id': r['task_id'],
                    'title': r['title'],
                    'role': r['assigned_role'],
                    'recipient': r['recipient'],
                    'status': r['status'],
                    'summary': (res.get('summary') or '')[:1500],
                    'output': (res.get('output') or '')[:2000],
                })
            return out

    def delegate_active(self, task_id, attempt, request_id, recipient, content, max_messages=32, activate=True):
        """Derive sender from the active task, never from model-supplied identity."""
        for value, name in [(request_id,'request_id'), (recipient,'recipient'), (content,'content')]:
            _required(value,name)
        if type(attempt) is not int or attempt < 1 or type(max_messages) is not int or max_messages < 1:
            raise ValueError('Invalid attempt or budget')
        with self._write() as db:
            row = db.execute("SELECT t.status,t.attempt,m.* FROM tasks t JOIN messages m ON m.id=t.message_id WHERE t.id=?", (task_id,)).fetchone()
            if not row or row['status'] != 'running' or row['attempt'] != attempt:
                raise ConflictError('Inactive or stale execution attempt')
            if self._stopping(db,row['run_id']): raise ConflictError('Run stopped')
            if recipient == row['recipient']:
                raise ValueError('Self delegation is not supported')
            if not db.execute('SELECT 1 FROM agents WHERE workspace_id=? AND id=?', (row['workspace_id'],recipient)).fetchone():
                raise ValueError('Unknown recipient')
            key = 'active:' + task_id + ':' + request_id
            existing = db.execute('SELECT 1 FROM messages WHERE run_id=? AND request_id=?', (row['run_id'],key)).fetchone()
            if not existing and db.execute('SELECT count(*) FROM messages WHERE run_id=?', (row['run_id'],)).fetchone()[0] >= max_messages:
                raise ConflictError('Run message budget exhausted')
            result = self._enqueue(db,row['run_id'],row['workspace_id'],key,row['recipient'],recipient,content,row['id'],activate=activate)
            return {'run_id':row['run_id'], **result}

    def notifications(self, workspace_id, run_id, recipient, limit=8):
        """Passive, same-run messages; no task or execution side effect."""
        if type(limit) is not int or not 1 <= limit <= 32:
            raise ValueError('Invalid notification limit')
        with self._connection() as db:
            rows = db.execute("""SELECT m.id,m.sender,m.content FROM messages m
                LEFT JOIN tasks t ON t.message_id=m.id
                WHERE m.workspace_id=? AND m.run_id=? AND m.recipient=? AND t.id IS NULL
                ORDER BY m.created_at DESC,m.rowid DESC LIMIT ?""",(workspace_id,run_id,recipient,limit)).fetchall()
            return [dict(r) for r in reversed(rows)]

    def inbox(self, workspace_id, recipient, limit=100):
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError('Invalid limit')
        with self._connection() as db:
            rows = db.execute("SELECT t.*,m.run_id,m.workspace_id,m.sender,m.recipient,m.content,m.parent_message_id FROM tasks t JOIN messages m ON m.id=t.message_id WHERE m.workspace_id=? AND m.recipient=? AND t.status='queued' ORDER BY t.created_at,t.rowid LIMIT ?", (workspace_id,recipient,limit)).fetchall()
            return [dict(r) for r in rows]

    def claim_next(self, workspace_id, recipient):
        with self._write() as db:
            row = db.execute("SELECT t.id FROM tasks t JOIN messages m ON m.id=t.message_id WHERE m.workspace_id=? AND m.recipient=? AND t.status='queued' ORDER BY t.created_at,t.rowid LIMIT 1", (workspace_id,recipient)).fetchone()
            return self._claim(db,row[0]) if row else None

    def claim(self, task_id):
        with self._write() as db:
            return self._claim(db,task_id)

    def _claim(self, db, task_id):
        row = db.execute('SELECT t.*,m.run_id,m.workspace_id,m.recipient,m.content,m.sender,m.parent_message_id FROM tasks t JOIN messages m ON m.id=t.message_id WHERE t.id=?', (task_id,)).fetchone()
        if not row or row['status'] != 'queued':
            return None
        if self._stopping(db,row['run_id']): return None
        busy = db.execute("SELECT 1 FROM tasks t JOIN messages m ON m.id=t.message_id WHERE t.status='running' AND m.workspace_id=? AND m.recipient=?", (row['workspace_id'],row['recipient'])).fetchone()
        if busy:
            return None
        attempt, now = row['attempt']+1,time.time()
        db.execute("UPDATE tasks SET status='running',attempt=?,updated_at=? WHERE id=? AND status='queued'", (attempt,now,task_id))
        db.execute('INSERT INTO execution_attempts VALUES(?,?,?,?,?,?)', (task_id,attempt,'running',now,None,None))
        self._event(db,row['run_id'],'task_started',{'task_id':task_id,'attempt':attempt})
        return {**dict(row),'status':'running','attempt':attempt,'updated_at':now}


    def finish(self, task_id, attempt, status, result=None, fence_uncertain=False, unexpected=False):
        if status not in ('succeeded','failed','interrupted','cancelled'):
            raise ValueError('Invalid terminal status')
        with self._write() as db:
            row = db.execute('SELECT m.run_id FROM tasks t JOIN messages m ON m.id=t.message_id WHERE t.id=?', (task_id,)).fetchone()
            if not row or self._stopping(db,row['run_id']): return False
            now = time.time()
            changed = db.execute("UPDATE tasks SET status=?,updated_at=? WHERE id=? AND status='running' AND attempt=?", (status,now,task_id,attempt)).rowcount
            if not changed:
                return False
            db.execute('UPDATE execution_attempts SET status=?,ended_at=?,result=? WHERE task_id=? AND attempt=?', (status,now,_json(result),task_id,attempt))
            self._event(db,row['run_id'],'task_'+status,{'task_id':task_id,'attempt':attempt,'result':result})
            if fence_uncertain and status!='succeeded' and (unexpected or self._risky_failed_attempt(db,row['run_id'],task_id,attempt)):
                self._request_stop(db,row['run_id'],'uncertain_execution_failure')
            return True

    def get_task(self, task_id):
        with self._connection() as db:
            row = db.execute('SELECT t.*,m.run_id,m.workspace_id,m.recipient,m.content,m.sender,m.parent_message_id FROM tasks t JOIN messages m ON m.id=t.message_id WHERE t.id=?', (task_id,)).fetchone()
            return dict(row) if row else None

    def events_after(self, run_id, last_seq=0, limit=500):
        if not isinstance(last_seq,int) or last_seq<0 or not isinstance(limit,int) or not 1<=limit<=1000:
            raise ValueError('Invalid event cursor or limit')
        with self._connection() as db:
            rows = db.execute('SELECT * FROM events WHERE run_id=? AND seq>? ORDER BY seq LIMIT ?', (run_id,last_seq,limit)).fetchall()
            return [{**dict(r),'payload':json.loads(r['payload'])} for r in rows]

    def claim_for_run(self, workspace_id, run_id, recipient, allow_write=True):
        """Claim FIFO within the selected run; respects parent causality, multi-task DAG deps, and write lock."""
        with self._write() as db:
            mode_clause = "" if allow_write else "AND COALESCE(tm.mode,'auto')<>'write' "
            row = db.execute(
                "SELECT t.id, COALESCE(tm.mode,'auto') AS mode, tm.title "
                "FROM tasks t JOIN messages m ON m.id=t.message_id "
                "LEFT JOIN task_meta tm ON tm.task_id=t.id "
                "WHERE m.workspace_id=? AND m.run_id=? AND m.recipient=? AND t.status='queued' "
                + mode_clause +
                "AND (m.parent_message_id IS NULL OR EXISTS (SELECT 1 FROM tasks parent WHERE parent.message_id=m.parent_message_id AND parent.status='succeeded')) "
                "AND NOT EXISTS (SELECT 1 FROM task_dependencies dep JOIN tasks req ON req.id=dep.depends_on_task_id WHERE dep.task_id=t.id AND req.status<>'succeeded') "
                "ORDER BY t.created_at,t.rowid LIMIT 1",
                (workspace_id, run_id, recipient),
            ).fetchone()
            if not row:
                return None
            claimed = self._claim(db, row['id'])
            if not claimed:
                return None
            claimed['mode'] = row['mode']
            claimed['title'] = row['title']
            return claimed

    def run_snapshot(self, workspace_id, run_id):
        with self._connection() as db:
            if not db.execute('SELECT 1 FROM runs WHERE id=? AND workspace_id=?',(run_id,workspace_id)).fetchone():
                raise ValueError('Unknown run in workspace')
            rows = db.execute(
                'SELECT t.*,m.recipient,m.sender,m.content,m.parent_message_id,a.result,'
                "tm.title,COALESCE(tm.mode,'auto') AS mode,tm.capability,tm.progress_note,tm.assigned_role "
                'FROM tasks t JOIN messages m ON m.id=t.message_id '
                'LEFT JOIN task_meta tm ON tm.task_id=t.id '
                'LEFT JOIN execution_attempts a ON a.task_id=t.id AND a.attempt=t.attempt '
                'WHERE m.run_id=? ORDER BY t.created_at,t.rowid',
                (run_id,),
            ).fetchall()
            dep_map = {}
            for dep in db.execute(
                'SELECT d.task_id, d.depends_on_task_id FROM task_dependencies d '
                'JOIN tasks t ON t.id=d.task_id JOIN messages m ON m.id=t.message_id '
                'WHERE m.run_id=? ORDER BY d.depends_on_task_id',
                (run_id,),
            ):
                dep_map.setdefault(dep['task_id'], []).append(dep['depends_on_task_id'])
            return [{**dict(r), 'depends_on': dep_map.get(r['id'], []), 'result': json.loads(r['result']) if r['result'] is not None else None} for r in rows]

    def settle_run(self, workspace_id, run_id, finalize_stopped=False):
        """Atomically derive terminal status and record one terminal event."""
        with self._write() as db:
            if not db.execute('SELECT 1 FROM runs WHERE id=? AND workspace_id=?',(run_id,workspace_id)).fetchone():
                raise ValueError('Unknown run in workspace')
            old = db.execute("SELECT payload FROM events WHERE run_id=? AND kind='run_settled' ORDER BY seq LIMIT 1",(run_id,)).fetchone()
            if old:
                return json.loads(old[0])
            counts = dict(db.execute('SELECT t.status,count(*) FROM tasks t JOIN messages m ON m.id=t.message_id WHERE m.run_id=? GROUP BY t.status',(run_id,)).fetchall())
            if counts.get('queued',0) or counts.get('running',0):
                return None
            status = 'succeeded' if counts and set(counts)=={'succeeded'} else 'failed'
            if self._stopping(db,run_id):
                if not finalize_stopped: return None
                reason=db.execute('SELECT reason FROM run_controls WHERE run_id=?',(run_id,)).fetchone()[0]
                status = 'interrupted' if counts.get('interrupted') or reason=='uncertain_execution_failure' else 'cancelled'
            result = {'run_id':run_id,'status':status,'counts':counts}
            if not self._stopping(db,run_id):
                meta=db.execute('SELECT r.payload,w.directory FROM runs r JOIN workspaces w ON w.id=r.workspace_id WHERE r.id=?',(run_id,)).fetchone()
                contract=json.loads(meta['payload']).get('contract')
                tasks=[{**dict(t),'result':json.loads(t['result']) if t['result'] else None} for t in db.execute('SELECT t.status,m.recipient,a.result FROM tasks t JOIN messages m ON m.id=t.message_id LEFT JOIN execution_attempts a ON a.task_id=t.id AND a.attempt=t.attempt WHERE m.run_id=? ORDER BY t.created_at,t.rowid',(run_id,))]
                reviewers={r['id'] for r in db.execute('SELECT id,config FROM agents WHERE workspace_id=?',(workspace_id,)) if json.loads(r['config']).get('role') in ('reviewer','worker')}
                acceptance=evaluate(contract,tasks,Path(meta['directory'])/'files',reviewers)
                result['acceptance']=acceptance
                if status=='succeeded' and acceptance['status']=='incomplete': result['status']='incomplete'
                elif status=='failed' and counts.get('succeeded'): result['status']='partial_success'
                elif counts.get('interrupted'): result['status']='interrupted'
            self._event(db,run_id,'run_settled',result)
            return result

    def completion_contract(self, workspace_id, run_id):
        with self._connection() as db:
            row=db.execute('SELECT payload FROM runs WHERE workspace_id=? AND id=?',(workspace_id,run_id)).fetchone()
            if not row: raise KeyError('Unknown run')
            return json.loads(row['payload']).get('contract')

    def isolate_failed_tasks(self, workspace_id, run_id):
        """Conservatively block descendants, DAG dependents, and recipients of unsuccessful turns.
        This is a causal safety rule, not a general business dependency solver.
        """
        with self._write() as db:
            rows=db.execute("SELECT t.id,t.status,m.id AS message_id,m.parent_message_id,m.recipient FROM tasks t JOIN messages m ON m.id=t.message_id WHERE m.workspace_id=? AND m.run_id=? ORDER BY t.created_at,t.rowid",(workspace_id,run_id)).fetchall()
            deps_by_task={}
            for dep in db.execute('SELECT d.task_id, d.depends_on_task_id FROM task_dependencies d JOIN tasks t ON t.id=d.task_id JOIN messages m ON m.id=t.message_id WHERE m.run_id=?', (run_id,)):
                deps_by_task.setdefault(dep['task_id'], []).append(dep['depends_on_task_id'])
            blocked_msgs={r['message_id'] for r in rows if r['status'] in ('failed','interrupted','cancelled')}
            blocked_tasks={r['id'] for r in rows if r['status'] in ('failed','interrupted','cancelled')}
            failed_agents={r['recipient'] for r in rows if r['status'] in ('failed','interrupted')}
            count=0
            while True:
                added=0
                for r in rows:
                    if r['status']!='queued' or r['id'] in blocked_tasks: continue
                    dep_blocked = any(d in blocked_tasks for d in deps_by_task.get(r['id'], ()))
                    if r['recipient'] in failed_agents or r['parent_message_id'] in blocked_msgs or dep_blocked:
                        db.execute("UPDATE tasks SET status='cancelled',updated_at=? WHERE id=? AND status='queued'",(time.time(),r['id']))
                        reason = 'dependency_failed' if dep_blocked else 'failure_isolation'
                        self._event(db,run_id,'task_cancelled',{'task_id':r['id'],'attempt':0,'reason':reason})
                        blocked_msgs.add(r['message_id']); blocked_tasks.add(r['id']); added+=1
                count+=added
                if not added: return count

    @staticmethod
    def _risky_failed_attempt(db, run_id, task_id, attempt):
        """Conservative evidence: authorization or observed mutation/shell call."""
        for row in db.execute("SELECT kind,payload FROM events WHERE run_id=? AND kind IN ('policy_decision','approval_consumed','tool_event')",(run_id,)):
            p=json.loads(row['payload'])
            if p.get('task_id')!=task_id or p.get('attempt')!=attempt: continue
            if p.get('tool_name') not in ('write','edit','bash','powershell'): continue
            if row['kind']=='approval_consumed' or (row['kind']=='policy_decision' and p.get('decision')=='allow') or row['kind']=='tool_event': return True
        return False

    def cancel_queued_run(self, workspace_id, run_id):
        with self._write() as db:
            rows = db.execute("SELECT t.id FROM tasks t JOIN messages m ON m.id=t.message_id WHERE m.workspace_id=? AND m.run_id=? AND t.status='queued'",(workspace_id,run_id)).fetchall()
            for row in rows:
                db.execute("UPDATE tasks SET status='cancelled',updated_at=? WHERE id=? AND status='queued'",(time.time(),row[0]))
                self._event(db,run_id,'task_cancelled',{'task_id':row[0],'attempt':0,'reason':'run stopped'})
            return len(rows)

    def record_tool_event(self, task_id, attempt, detail):
        """Persist only bounded, normalized tool metadata for an active attempt."""
        with self._write() as db:
            row = db.execute('SELECT t.status,t.attempt,m.run_id,m.recipient FROM tasks t JOIN messages m ON m.id=t.message_id WHERE t.id=?', (task_id,)).fetchone()
            if not row or row['status'] != 'running' or row['attempt'] != attempt:
                return False
            if self._stopping(db,row['run_id']): return False
            self._event(db, row['run_id'], 'tool_event', {**detail, 'task_id':task_id, 'attempt':attempt, 'agent_id':row['recipient']})
            return True

    def record_budget_event(self, task_id, attempt, detail):
        with self._write() as db:
            row = db.execute('SELECT t.status,t.attempt,m.run_id,m.recipient FROM tasks t JOIN messages m ON m.id=t.message_id WHERE t.id=?', (task_id,)).fetchone()
            if not row or row['status'] != 'running' or row['attempt'] != attempt or self._stopping(db,row['run_id']):
                return False
            self._event(db,row['run_id'],'execution_budget',{**detail,'task_id':task_id,'attempt':attempt,'agent_id':row['recipient']})
            return True

    def run_info(self, workspace_id, run_id):
        with self._connection() as db:
            row = db.execute('SELECT r.id,r.workspace_id,r.request_id,r.created_at,h.title FROM runs r LEFT JOIN run_history h ON h.run_id=r.id WHERE r.workspace_id=? AND r.id=? AND h.deleted_at IS NULL', (workspace_id,run_id)).fetchone()
            if not row: raise KeyError('Unknown run')
            terminal = db.execute("SELECT payload FROM events WHERE run_id=? AND kind='run_settled' ORDER BY seq LIMIT 1", (run_id,)).fetchone()
            return {**dict(row), 'terminal':json.loads(terminal[0]) if terminal else None, 'stop_requested':self._stopping(db,run_id)}

    def unresolved_runs(self, workspace_id):
        with self._connection() as db:
            return [r[0] for r in db.execute("SELECT r.id FROM runs r WHERE r.workspace_id=? AND NOT EXISTS (SELECT 1 FROM events e WHERE e.run_id=r.id AND e.kind='run_settled')", (workspace_id,))]

    def lookup_request(self, workspace_id, request_id):
        with self._connection() as db:
            row = db.execute('SELECT id FROM runs WHERE workspace_id=? AND request_id=?', (workspace_id,request_id)).fetchone()
            return row[0] if row else None

    @staticmethod
    def _stopping(db, run_id):
        return bool(db.execute('SELECT 1 FROM run_controls WHERE run_id=?',(run_id,)).fetchone())

    def request_stop(self, workspace_id, run_id, reason='user_stop'):
        """Durable fence, invalidate outstanding work in one transaction.
        Does not claim OS processes or external side effects have stopped.
        """
        with self._write() as db:
            if not db.execute('SELECT 1 FROM runs WHERE id=? AND workspace_id=?',(run_id,workspace_id)).fetchone(): raise KeyError('Unknown run')
            return self._request_stop(db,run_id,reason)

    def _request_stop(self, db, run_id, reason):
        if db.execute("SELECT 1 FROM events WHERE run_id=? AND kind='run_settled'",(run_id,)).fetchone(): return False
        if self._stopping(db,run_id): return False
        now=time.time()
        db.execute('INSERT INTO run_controls VALUES(?,?,?)',(run_id,reason,now))
        self._event(db,run_id,'stop_requested',{'reason':reason})
        rows=db.execute("SELECT t.id,t.status,t.attempt FROM tasks t JOIN messages m ON m.id=t.message_id WHERE m.run_id=? AND t.status IN ('queued','running')",(run_id,)).fetchall()
        for row in rows:
            status='interrupted' if row['status']=='running' else 'cancelled'
            db.execute('UPDATE tasks SET status=?,updated_at=? WHERE id=?',(status,now,row['id']))
            if row['status']=='running':
                db.execute('UPDATE execution_attempts SET status=?,ended_at=?,result=? WHERE task_id=? AND attempt=?',(status,now,_json({'error':'Execution fenced; inspect side effects'}),row['id'],row['attempt']))
            self._event(db,run_id,'task_'+status,{'task_id':row['id'],'attempt':row['attempt'],'reason':reason})
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='approvals'").fetchone():
            for row in db.execute("SELECT * FROM approvals WHERE run_id=? AND status IN ('pending','approved')",(run_id,)).fetchall():
                db.execute("UPDATE approvals SET status='invalidated',decided_at=? WHERE id=?",(now,row['id']))
                self._event(db,run_id,'approval_invalidated',{'approval_id':row['id'],'task_id':row['task_id'],'agent_id':row['agent_id'],'tool_name':row['tool_name']})
        return True

    def list_runs(self, workspace_id):
        with self._connection() as db:
            rows=db.execute("SELECT r.id,r.request_id,r.created_at,r.payload,h.title,(SELECT e.payload FROM events e WHERE e.run_id=r.id AND e.kind='run_settled' ORDER BY e.seq LIMIT 1) AS terminal FROM runs r LEFT JOIN run_history h ON h.run_id=r.id WHERE r.workspace_id=? AND h.deleted_at IS NULL ORDER BY r.created_at DESC",(workspace_id,)).fetchall()
            return [{**dict(r),'payload':json.loads(r['payload']),'terminal':json.loads(r['terminal']) if r['terminal'] else None} for r in rows]

    def manage_history(self, workspace_id, run_id, title=None, delete=False):
        """Logical removal preserves the ledger and original request identity."""
        if not delete:
            title = _required(title, 'title').strip()
            if len(title)>120: raise ValueError('Title must be at most 120 characters')
        with self._write() as db:
            row=db.execute('SELECT r.id,h.deleted_at FROM runs r LEFT JOIN run_history h ON h.run_id=r.id WHERE r.id=? AND r.workspace_id=?',(run_id,workspace_id)).fetchone()
            if not row: raise KeyError('Unknown run')
            if row['deleted_at'] is not None:
                if delete: return {'deleted':True}
                raise KeyError('Unknown run')
            if not db.execute("SELECT 1 FROM events WHERE run_id=? AND kind='run_settled'",(run_id,)).fetchone():
                raise ConflictError('Finish or recover this run before managing its history')
            if delete:
                db.execute('INSERT INTO run_history(run_id,deleted_at) VALUES(?,?) ON CONFLICT(run_id) DO UPDATE SET deleted_at=excluded.deleted_at',(run_id,time.time()))
                self._event(db,run_id,'history_deleted',{})
                return {'deleted':True}
            db.execute('INSERT INTO run_history(run_id,title) VALUES(?,?) ON CONFLICT(run_id) DO UPDATE SET title=excluded.title',(run_id,title))
            self._event(db,run_id,'history_renamed',{'title':title})
            return {'title':title}
