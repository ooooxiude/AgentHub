"""Run-scoped immutable UTF-8 artifacts. SQLite stores metadata and CAS blobs atomically.
Host-owned storage; not a filesystem sandbox or a secret detector.
"""
import hashlib
import json
from uuid import uuid4
from .completion import normalize_contract

MAX_BYTES = 64 * 1024
MAX_VERSIONS = 64
PAGE_CHARS = 4000
TURN_CHARS = 16000
TOOLS = ('publish_artifact', 'list_artifacts', 'read_artifact')

class ArtifactManager:
    def __init__(self, store, workspace):
        self.store, self.workspace = store, workspace
        with store._write() as db:
            db.execute('CREATE TABLE IF NOT EXISTS artifact_blobs (digest TEXT PRIMARY KEY, data BLOB NOT NULL)')
            db.execute('''CREATE TABLE IF NOT EXISTS artifact_versions (
                id TEXT PRIMARY KEY, workspace TEXT NOT NULL, run TEXT NOT NULL,
                producer TEXT NOT NULL, task TEXT NOT NULL, attempt INTEGER NOT NULL,
                call TEXT NOT NULL, name TEXT NOT NULL, version INTEGER NOT NULL,
                digest TEXT NOT NULL REFERENCES artifact_blobs(digest), size INTEGER NOT NULL,
                recipients TEXT NOT NULL, parents TEXT NOT NULL, source TEXT NOT NULL,
                UNIQUE(task,attempt,call), UNIQUE(workspace,run,producer,name,version))''')

    def _active(self, db, d):
        row = db.execute('SELECT t.status,t.attempt,m.workspace_id,m.run_id,m.recipient FROM tasks t JOIN messages m ON m.id=t.message_id WHERE t.id=?',(d.task_id,)).fetchone()
        if not row or tuple(row)!=('running',d.attempt,self.workspace.id,d.run_id,d.recipient) or d.workspace_id!=self.workspace.id or self.store._stopping(db,d.run_id):
            raise PermissionError('Inactive artifact attempt')

    @staticmethod
    def _meta(row):
        return {k:row[k] for k in ('id','producer','task','attempt','name','version','digest','size','source')} | {'parents':json.loads(row['parents'])}

    def _authorized(self, db, d, aid):
        if not isinstance(aid,str) or len(aid)>64: raise ValueError('Invalid artifact ID')
        row=db.execute('SELECT * FROM artifact_versions WHERE id=? AND workspace=? AND run=?',(aid,self.workspace.id,d.run_id)).fetchone()
        if not row or (row['producer']!=d.recipient and d.recipient not in json.loads(row['recipients'])):
            raise PermissionError('Artifact not authorized')
        return row

    def _file(self, d, name):
        normalize_contract({'required_artifacts':[name]})
        if any(p.lower() in ('.pi','id_rsa','id_ed25519','secrets.json') or p.lower().endswith(('.pem','.key','.pfx','.p12')) for p in name.split('/')):
            raise ValueError('Sensitive path')
        root=self.workspace.agent_files(d.recipient)
        p=root
        if p.is_symlink() or (hasattr(p,'is_junction') and p.is_junction()): raise ValueError('Linked artifact root')
        for part in name.split('/'):
            p=p/part
            if p.is_symlink() or (hasattr(p,'is_junction') and p.is_junction()): raise ValueError('Linked artifact path')
        if not p.is_file() or not p.resolve().is_relative_to(root.resolve()): raise ValueError('Not a workspace file')
        with p.open('rb') as f: data=f.read(MAX_BYTES+1)
        return data

    def publish(self,d,call,params):
        if set(params) not in ({'name','recipients','parents','text'},{'name','recipients','parents','path'}): raise ValueError('Invalid publication fields')
        name=params['name']; recipients=params['recipients']; parents=params['parents']
        if not isinstance(name,str) or len(name)>120: raise ValueError('Invalid artifact name')
        normalize_contract({'required_artifacts':[name]})
        if not isinstance(recipients,list) or not 1<=len(recipients)<=8 or any(not isinstance(x,str) for x in recipients): raise ValueError('Invalid recipients')
        if not isinstance(parents,list) or len(parents)>8 or any(not isinstance(x,str) for x in parents): raise ValueError('Invalid parents')
        recipients=sorted(set(recipients)); parents=sorted(set(parents))
        for a in recipients: self.workspace.agent(a)
        if 'path' in params:
            if self.workspace.agent(d.recipient).runtime!='pi': raise PermissionError('File publishing requires Pi')
            source=params['path']; data=self._file(d,source)
        else:
            source='inline'; value=params['text']
            if not isinstance(value,str): raise ValueError('Expected text')
            data=value.encode('utf-8')
        if not 0<len(data)<=MAX_BYTES: raise ValueError('Artifact size limit')
        data.decode('utf-8'); digest=hashlib.sha256(data).hexdigest()
        with self.store._write() as db:
            self._active(db,d)
            for parent in parents: self._authorized(db,d,parent)
            old=db.execute('SELECT * FROM artifact_versions WHERE task=? AND attempt=? AND call=?',(d.task_id,d.attempt,call)).fetchone()
            rec=json.dumps(recipients); par=json.dumps(parents)
            if old:
                if (old['name'],old['digest'],old['recipients'],old['parents'],old['source'])!=(name,digest,rec,par,source): raise ValueError('Publication arguments changed')
                return self._meta(old)
            if db.execute('SELECT count(*) FROM artifact_versions WHERE workspace=? AND run=?',(self.workspace.id,d.run_id)).fetchone()[0]>=MAX_VERSIONS: raise ValueError('Run artifact limit')
            version=db.execute('SELECT coalesce(max(version),0)+1 FROM artifact_versions WHERE workspace=? AND run=? AND producer=? AND name=?',(self.workspace.id,d.run_id,d.recipient,name)).fetchone()[0]
            aid=str(uuid4())
            db.execute('INSERT OR IGNORE INTO artifact_blobs VALUES(?,?)',(digest,data))
            db.execute('INSERT INTO artifact_versions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(aid,self.workspace.id,d.run_id,d.recipient,d.task_id,d.attempt,call,name,version,digest,len(data),rec,par,source))
            self.store._event(db,d.run_id,'artifact_published',{'id':aid,'producer':d.recipient,'version':version,'digest':digest,'size':len(data)})
            return self._meta(db.execute('SELECT * FROM artifact_versions WHERE id=?',(aid,)).fetchone())

    def list(self,d):
        with self.store._write() as db:
            self._active(db,d)
            rows=db.execute('SELECT * FROM artifact_versions WHERE workspace=? AND run=? ORDER BY rowid DESC',(self.workspace.id,d.run_id)).fetchall()
            return [self._meta(r) for r in rows if r['producer']==d.recipient or d.recipient in json.loads(r['recipients'])]

    def read(self,d,aid,offset,limit):
        if type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=PAGE_CHARS: raise ValueError('Invalid artifact page')
        with self.store._write() as db:
            self._active(db,d); row=self._authorized(db,d,aid)
            blob=db.execute('SELECT data FROM artifact_blobs WHERE digest=?',(row['digest'],)).fetchone()
            if not blob or len(blob[0])!=row['size'] or hashlib.sha256(blob[0]).hexdigest()!=row['digest']: raise ValueError('Artifact integrity failure')
            text=blob[0].decode('utf-8')
            if offset>len(text): raise ValueError('Invalid offset')
            page=text[offset:offset+limit]; end=offset+len(page)
            self.store._event(db,d.run_id,'artifact_read',{'id':aid,'agent':d.recipient,'task':d.task_id,'attempt':d.attempt,'offset':offset,'chars':len(page)})
            return {'artifact':self._meta(row),'text':page,'next_offset':end if end<len(text) else None,'untrusted':True}
