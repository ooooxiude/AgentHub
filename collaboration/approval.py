"""Durable one-use approval gate. Not an OS sandbox."""
import json
import re
import sqlite3
import time
from pathlib import Path
from uuid import uuid4
from .store import _json, ConflictError

SCHEMA = '''CREATE TABLE IF NOT EXISTS approvals (
 id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, run_id TEXT NOT NULL REFERENCES runs(id),
 task_id TEXT NOT NULL, attempt INTEGER NOT NULL, agent_id TEXT NOT NULL,
 tool_call_id TEXT NOT NULL, tool_name TEXT NOT NULL, arguments TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('pending','approved','denied','expired','consumed','invalidated')),
 created_at REAL NOT NULL, expires_at REAL NOT NULL, decided_at REAL,
 UNIQUE(task_id,attempt,tool_call_id), FOREIGN KEY(task_id,attempt) REFERENCES execution_attempts(task_id,attempt));
 CREATE INDEX IF NOT EXISTS approvals_run_status ON approvals(run_id,status);'''

MODES = ('strict', 'workspace')
MODE_SCHEMA = "CREATE TABLE IF NOT EXISTS permission_modes(workspace_id TEXT PRIMARY KEY, mode TEXT NOT NULL CHECK(mode IN ('strict','workspace')))"
AUDIT_SCHEMA = "CREATE TABLE IF NOT EXISTS policy_decisions(task_id TEXT NOT NULL, attempt INTEGER NOT NULL, tool_call_id TEXT NOT NULL, PRIMARY KEY(task_id,attempt,tool_call_id))"

# Only canonical unittest invocations qualify. No paths, shell syntax, or extra args.
_TEST_COMMAND = re.compile(r"(?:python(?:3)?|py -3) -m unittest(?: discover)?(?: -v)?", re.ASCII)

def reusable_test(tool, args):
    return tool in ('bash','powershell') and isinstance(args,dict) and 'command' in args and set(args) <= {'command','timeout'} and ('timeout' not in args or (type(args['timeout']) in (int,float) and 0 < args['timeout'] <= 60)) and isinstance(args['command'],str) and _TEST_COMMAND.fullmatch(args['command']) is not None

class ApprovalManager:
    def __init__(self, store, workspace, timeout=60):
        if not 0 < timeout <= 180: raise ValueError('Invalid approval timeout')
        self.store, self.workspace, self.timeout = store, workspace, timeout
        with store._connection() as db:
            db.executescript(SCHEMA)
            db.execute(MODE_SCHEMA)
            db.execute(AUDIT_SCHEMA)
            db.execute('CREATE TABLE IF NOT EXISTS run_test_grants(run_id TEXT PRIMARY KEY REFERENCES runs(id), workspace_id TEXT NOT NULL, approval_id TEXT NOT NULL REFERENCES approvals(id), created_at REAL NOT NULL)')

    def mode(self, default='strict'):
        with self.store._connection() as db:
            row=db.execute('SELECT mode FROM permission_modes WHERE workspace_id=?',(self.workspace.id,)).fetchone()
            return row[0] if row else default

    def set_mode(self, mode):
        if mode not in MODES: raise ValueError('Unknown permission mode')
        with self.store._write() as db:
            db.execute('INSERT INTO permission_modes VALUES(?,?) ON CONFLICT(workspace_id) DO UPDATE SET mode=excluded.mode',(self.workspace.id,mode))
        return mode

    def policy(self, tool, args, role='developer', mode='strict', agent_id=None):
        if tool in ('list_agents','list_run_tasks','plan_tasks','update_task_note','delegate_task','send_message','notify','complete_task','publish_artifact','list_artifacts','read_artifact'):
            return 'allow'
        if tool in ('bash','powershell'):
            return 'ask' if isinstance(args.get('command'),str) and args['command'].strip() else 'deny'
        if tool not in ('read','write','edit'): return 'deny'
        raw = args.get('path')
        if not isinstance(raw,str) or not raw.strip(): return 'deny'
        try:
            root = (self.workspace.agent_files(agent_id) if agent_id is not None else self.workspace.files).resolve()
            path = (root / raw).resolve()
            if path == root or not path.is_relative_to(root): return 'deny'
            if any(p.lower() in ('.git','.ssh','.pi','auth.json','credentials.json') or p.lower().startswith('.env') for p in path.relative_to(root).parts): return 'deny'
            # Pi expands ~ and some path aliases; reject ambiguous spellings.
            if raw.startswith(('~','@')) or '\x00' in raw or ':' in raw and not Path(raw).is_absolute(): return 'deny'
            if any(':' in part or part.endswith((' ','.')) for part in path.relative_to(root).parts): return 'deny'
        except (OSError, ValueError, RuntimeError): return 'deny'
        if tool == 'read': return 'allow'
        rel=path.relative_to(root)
        # Scope plan is optional; while active, only the owning agent can write.
        # It is frozen during RunService lifetime by the maintenance lease.
        if agent_id is not None and (self.workspace.directory / 'integration.sqlite3').exists():
            from .integration import IntegrationManager
            try:
                if not IntegrationManager(self.workspace).allows_write(agent_id, rel.as_posix()): return 'deny'
            except (OSError, ValueError, RuntimeError, sqlite3.Error): return 'deny'
        name=rel.name.lower()
        # Role restrictions apply to legacy fixed roles; dynamic 'worker' agents can edit workspace files.
        if role == 'architect' and path.suffix.lower() not in ('.md','.txt','.rst'): return 'deny'
        if role == 'reviewer' and not (name.startswith('test_') or name.endswith(('_test.py','.test.js','.test.ts','.spec.js','.spec.ts')) or rel.parts[0].lower() == 'tests' or name in ('review.md','test_report.json')): return 'deny'
        if role not in ('architect','developer','reviewer','worker'): return 'ask'
        # Executable project configuration and hidden paths still require approval.
        risky = any(part.startswith('.') for part in rel.parts) or name in ('package.json','package-lock.json','pyproject.toml','setup.py','setup.cfg','requirements.txt','dockerfile','makefile','compose.yaml','docker-compose.yml') or path.suffix.lower() in ('.sh','.bat','.cmd','.ps1','.exe','.dll')
        return 'ask' if mode == 'strict' or risky else 'allow' 

    def _active(self, db, d):
        row = db.execute('SELECT t.status,t.attempt,m.workspace_id,m.run_id,m.recipient FROM tasks t JOIN messages m ON m.id=t.message_id WHERE t.id=?',(d.task_id,)).fetchone()
        if not row or tuple(row) != ('running',d.attempt,self.workspace.id,d.run_id,d.recipient): raise PermissionError('Inactive attempt')

    def _change(self, db, row, status):
        db.execute('UPDATE approvals SET status=?,decided_at=? WHERE id=?',(status,time.time(),row['id']))
        self.store._event(db,row['run_id'],'approval_'+status,{'approval_id':row['id'],'task_id':row['task_id'],'agent_id':row['agent_id'],'tool_name':row['tool_name'],'attempt':row['attempt'],'tool_call_id':row['tool_call_id']})

    def _expire(self, db, row):
        if row['status'] in ('pending','approved') and row['expires_at'] <= time.time():
            self._change(db,row,'expired'); return 'expired'
        return row['status']

    def gate(self, d, call_id, tool, args):
        """Poll with identical arguments. An approved permit is consumed once."""
        encoded = _json(args)
        with self.store._write() as db:
            self._active(db,d)
            mode_row=db.execute('SELECT mode FROM permission_modes WHERE workspace_id=?',(self.workspace.id,)).fetchone()
            mode=mode_row[0] if mode_row else 'strict'
            role=self.workspace.agent(d.recipient).role
            policy=self.policy(tool,args,role,mode,agent_id=d.recipient)
            row = db.execute('SELECT * FROM approvals WHERE task_id=? AND attempt=? AND tool_call_id=?',(d.task_id,d.attempt,call_id)).fetchone()
            if row is None:
                grant = policy == 'ask' and mode == 'workspace' and reusable_test(tool,args) and db.execute('SELECT 1 FROM run_test_grants WHERE run_id=? AND workspace_id=?',(d.run_id,self.workspace.id)).fetchone() is not None
                if grant: policy='allow'
                inserted=db.execute('INSERT OR IGNORE INTO policy_decisions VALUES(?,?,?)',(d.task_id,d.attempt,call_id)).rowcount
                if not inserted: return {'decision':'deny'}
                # No raw command, file contents or credentials in the automatic audit event.
                self.store._event(db,d.run_id,'policy_decision',{'task_id':d.task_id,'attempt':d.attempt,'agent_id':d.recipient,'tool_call_id':call_id,'tool_name':tool,'decision':policy,'mode':mode,'role':role,**({'authorization':'run_test_grant'} if grant else {})})
                if policy != 'ask': return {'decision':policy}
                aid, now = str(uuid4()), time.time()
                db.execute('INSERT INTO approvals VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',(aid,self.workspace.id,d.run_id,d.task_id,d.attempt,d.recipient,call_id,tool,encoded,'pending',now,now+self.timeout,None))
                self.store._event(db,d.run_id,'approval_requested',{'approval_id':aid,'task_id':d.task_id,'agent_id':d.recipient,'tool_name':tool,'arguments':args,'attempt':d.attempt,'tool_call_id':call_id})
                return {'decision':'pending','approval_id':aid,'expires_at':now+self.timeout}
            if row['tool_name'] != tool or row['arguments'] != encoded: raise ConflictError('Approval arguments changed')
            if policy != 'ask': return {'decision':'deny'}
            status = self._expire(db,row)
            if status == 'approved':
                self._change(db,row,'consumed'); return {'decision':'allow','approval_id':row['id']}
            return {'decision':'pending','approval_id':row['id'],'expires_at':row['expires_at']} if status=='pending' else {'decision':'deny','approval_id':row['id']}

    def decide(self, approval_id, allow, allow_run_tests=False):
        if type(allow) is not bool or type(allow_run_tests) is not bool or (allow_run_tests and not allow): raise ValueError('Invalid approval decision')
        with self.store._write() as db:
            row = db.execute('SELECT a.*,t.status AS task_status,t.attempt AS current_attempt FROM approvals a JOIN tasks t ON t.id=a.task_id WHERE a.id=? AND a.workspace_id=?',(approval_id,self.workspace.id)).fetchone()
            if not row: raise KeyError('Unknown approval')
            status=self._expire(db,row)
            if status != 'pending': return False
            if row['task_status']!='running' or row['attempt']!=row['current_attempt']:
                self._change(db,row,'invalidated'); return False
            if allow_run_tests:
                mode=db.execute('SELECT mode FROM permission_modes WHERE workspace_id=?',(self.workspace.id,)).fetchone()
                if not mode or mode[0]!='workspace' or not reusable_test(row['tool_name'],json.loads(row['arguments'])):
                    raise ValueError('Run test authorization is not available for this tool or mode')
                inserted=db.execute('INSERT OR IGNORE INTO run_test_grants VALUES(?,?,?,?)',(row['run_id'],self.workspace.id,row['id'],time.time())).rowcount
                if inserted: self.store._event(db,row['run_id'],'run_test_granted',{'approval_id':row['id'],'agent_id':row['agent_id'],'task_id':row['task_id'],'attempt':row['attempt'],'scope':'canonical_unittest','risk':'arbitrary_code_execution'})
            self._change(db,row,'approved' if allow else 'denied'); return True

    def pending(self, run_id):
        with self.store._write() as db:
            rows=db.execute('SELECT a.*,t.status AS task_status,t.attempt AS current_attempt FROM approvals a JOIN tasks t ON t.id=a.task_id WHERE a.workspace_id=? AND a.run_id=? AND a.status IN (\'pending\',\'approved\')',(self.workspace.id,run_id)).fetchall()
            result=[]
            for row in rows:
                if row['task_status']!='running' or row['attempt']!=row['current_attempt']:
                    self._change(db,row,'invalidated'); continue
                if self._expire(db,row)=='pending': result.append({**dict(row),'arguments':json.loads(row['arguments']),'can_allow_run_tests':reusable_test(row['tool_name'],json.loads(row['arguments'])) and db.execute("SELECT 1 FROM permission_modes WHERE workspace_id=? AND mode='workspace'",(self.workspace.id,)).fetchone() is not None})
            return result

    def invalidate(self,d):
        with self.store._write() as db:
            for row in db.execute('SELECT * FROM approvals WHERE workspace_id=? AND task_id=? AND attempt=? AND status IN (\'pending\',\'approved\')',(self.workspace.id,d.task_id,d.attempt)).fetchall(): self._change(db,row,'invalidated')
