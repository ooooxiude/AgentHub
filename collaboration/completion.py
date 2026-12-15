"""Explicit, bounded acceptance checks. Presence/participation are not proof of correctness."""
from pathlib import Path, PurePosixPath
import hashlib


def normalize_contract(value):
    if value is None: return None
    if not isinstance(value,dict) or set(value)-{'required_agents','required_artifacts','require_review'}:
        raise ValueError('Invalid completion contract')
    out={}
    for key in ('required_agents','required_artifacts'):
        items=value.get(key,[])
        if not isinstance(items,list) or len(items)>32 or any(not isinstance(x,str) or not x.strip() or len(x)>240 for x in items):
            raise ValueError('Invalid '+key)
        out[key]=sorted(set(items))
    for path in out['required_artifacts']:
        p=PurePosixPath(path)
        if any(part.endswith((' ','.')) or part.split('.')[0].upper() in {'CON','PRN','AUX','NUL',*(f'COM{i}' for i in range(1,10)),*(f'LPT{i}' for i in range(1,10))} or part.lower() in {'.env','.git','.ssh','auth.json','credentials.json'} or part.lower().startswith('.env.') for part in path.split('/')): raise ValueError('Invalid or sensitive artifact path')
        if p.is_absolute() or '\\' in path or ':' in path or '\x00' in path or any(x in ('','.','..') for x in path.split('/')):
            raise ValueError('Artifact must be a relative workspace file path')
    review=value.get('require_review',False)
    if type(review) is not bool: raise ValueError('require_review must be boolean')
    if review: out['require_review']=True
    if not any(out.values()): raise ValueError('Completion contract must specify at least one condition')
    return out


def artifact_evidence(root, relative):
    """Bounded observation of a regular workspace file; never follows symlinks deliberately.
    Not a sandbox and not a concurrent filesystem integrity guarantee.
    """
    try:
        p=Path(root)
        if p.is_symlink() or (hasattr(p,'is_junction') and p.is_junction()): return None
        for part in relative.split('/'):
            p=p/part
            if p.is_symlink() or (hasattr(p,'is_junction') and p.is_junction()): return None
        if not p.is_file() or not p.resolve().is_relative_to(Path(root).resolve()): return None
        if not 0 < p.stat().st_size <= 16*1024*1024: return None
        with p.open('rb') as f: data=f.read(16*1024*1024+1)
        if not 0 < len(data) <= 16*1024*1024: return None
        return {'bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()}
    except (OSError, ValueError, RuntimeError): return None


def evaluate(contract, tasks, root, reviewers=()):
    if contract is None:
        return {'status':'unverified','checks':[], 'scope':'No explicit acceptance contract'}
    checks=[]
    for agent in contract['required_agents']:
        # Most recent turn must succeed; this is participation, not quality.
        turns=[t for t in tasks if t['recipient']==agent]
        checks.append({'kind':'agent_execution','target':agent,'passed':bool(turns and turns[-1]['status']=='succeeded')})
    artifacts={}
    for path in contract['required_artifacts']:
        evidence=artifact_evidence(root,path)
        artifacts[path]=evidence
        checks.append({'kind':'artifact_presence','target':path,'passed':evidence is not None,'evidence':evidence})
    if contract.get('require_review'):
        # Check the latest review attestation; a later unsuccessful reviewer turn
        # invalidates the earlier attestation, and changed files invalidate a pass.
        turns=[t for t in tasks if t['recipient'] in reviewers]
        if len(set(reviewers)) > 1:
            reviewed=[t for t in turns if isinstance((t['result'] or {}).get('review'), dict)]
            last=reviewed[-1] if reviewed else (turns[-1] if turns else None)
            later_fail=bool(last and any(t['recipient']==last['recipient'] and t['status']!='succeeded' for t in turns[turns.index(last)+1:]))
        else:
            last=turns[-1] if turns else None
            later_fail=False
        attestation=(last['result'] or {}).get('review') if last else None
        passed=bool(last and not later_fail and last['status']=='succeeded' and attestation and attestation.get('verdict')=='pass' and attestation.get('artifacts')==artifacts and all(artifacts.values()))
        checks.append({'kind':'review_attestation','target':last['recipient'] if last else 'reviewer','passed':passed,'evidence':attestation})
    return {'status':'passed' if all(c['passed'] for c in checks) else 'incomplete','checks':checks,
            'scope':'Agent execution, file presence and reviewer attestation only; semantic quality and file provenance not independently verified'}
