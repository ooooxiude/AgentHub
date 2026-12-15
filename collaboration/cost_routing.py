"""Opt-in, host-configured model routing and durable estimated spend admission.
Prices are USD per million tokens, never inferred from model names. No secrets.
Logical recipient and Runtime are fixed: routing cannot grant extra privileges.
"""
import json
import os
from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING


class RoutingDenied(ValueError):
    pass


def money(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        raise ValueError('Invalid monetary value')
    try:
        n = Decimal(str(value))
        if not n.is_finite() or not 0 <= n <= 1000000:
            raise ValueError('Invalid monetary value')
        return int((n * 1000000).to_integral_value(rounding=ROUND_CEILING))
    except ArithmeticError as exc:
        raise ValueError('Invalid monetary value') from exc


def integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError('Invalid integer limit')
    return value


@dataclass(frozen=True)
class ModelProfile:
    provider: str
    model: str
    runtime: str
    capabilities: tuple[str, ...]
    tier: int
    context_window: int
    output_tokens: int
    input_price: int  # micro-USD per million tokens
    output_price: int
    cache_read_price: int
    cache_write_price: int
    max_concurrency: int

    @classmethod
    def parse(cls, row):
        def name(key):
            v = row[key]
            if not isinstance(v, str) or not v.strip() or len(v)>256:
                raise ValueError('Invalid profile identifier')
            return v
        caps = row['capabilities']
        if not isinstance(caps,list) or not caps or not all(isinstance(x,str) and 0<len(x)<=64 for x in caps):
            raise ValueError('Invalid capabilities')
        context = integer(row['context_window'], 1024, 10000000)
        output = integer(row['output_tokens'], 1, context-1)
        return cls(name('provider'),name('model'),name('runtime'),tuple(caps),integer(row['tier'],1,10),context,output,
                   money(row['input_price']),money(row['output_price']),money(row.get('cache_read_price',row['input_price'])),
                   money(row.get('cache_write_price',row['input_price'])),integer(row.get('max_concurrency',1),1,64))

    @property
    def key(self):
        return json.dumps([self.runtime,self.provider,self.model],separators=(',',':'))

    def estimate(self, input_tokens):
        return (input_tokens*max(self.input_price,self.cache_read_price,self.cache_write_price)+self.output_tokens*self.output_price+999999)//1000000

    def actual(self, usage):
        # Pi reports uncached input, cacheRead/cacheWrite separately. Managed
        # ACP adapter normalizes API totals to the same mutually exclusive fields.
        if not isinstance(usage,dict) or not all(type(usage.get(k)) is int and 0<=usage[k]<=10**12 for k in ('input','output')):
            return None
        counts = [usage.get(k,0) for k in ('input','output','cacheRead','cacheWrite')]
        if any(type(x) is not int or not 0<=x<=10**12 for x in counts): return None
        return (sum(a*b for a,b in zip(counts,(self.input_price,self.output_price,self.cache_read_price,self.cache_write_price)))+999999)//1000000


class CapabilityRegistry:
    def __init__(self, agents):
        if not isinstance(agents,dict): raise ValueError('agents must be an object')
        self.agents = {}
        for aid, cfg in agents.items():
            caps = cfg['capabilities']; models = cfg['models']
            if not isinstance(caps,list) or not caps or not all(isinstance(x,str) and 0<len(x)<=64 for x in caps): raise ValueError('Invalid agent capabilities')
            if not isinstance(models,list) or not models or not all(isinstance(x,str) for x in models): raise ValueError('Invalid agent models')
            self.agents[aid] = (frozenset(caps),frozenset(models),integer(cfg.get('min_tier',1),1,10))


class CostRouter:
    def __init__(self, config):
        self.profiles = tuple(ModelProfile.parse(p) for p in config['profiles'])
        if not self.profiles or len({p.key for p in self.profiles}) != len(self.profiles): raise ValueError('Duplicate/empty model profiles')
        self.registry = CapabilityRegistry(config['agents'])
        self.run_limit = money(config['run_budget_usd'])
        self.task_limit = money(config['task_budget_usd'])
        if not 0 < self.task_limit <= self.run_limit: raise ValueError('Invalid budget limits')
        self.deepseek_only = config.get('deepseek_only',True)
        if type(self.deepseek_only) is not bool: raise ValueError('Invalid DeepSeek policy')
        self.overhead = integer(config.get('input_overhead_tokens',4096),0,1000000)
        self.escalate_next_run = config.get('escalate_next_run',False)
        if type(self.escalate_next_run) is not bool: raise ValueError('Invalid escalation setting')

    @classmethod
    def from_env(cls):
        path = os.getenv('AGENTHUB_COST_ROUTING_CONFIG','').strip()
        if not path: return None
        with open(path,encoding='utf-8') as f: return cls(json.load(f))

    def candidates(self, agent, prompt, previous_tier=0, required_capability=None):
        entry = self.registry.agents.get(agent.id)
        if not entry: raise RoutingDenied('Agent not registered for cost routing')
        caps, models, tier = entry
        if required_capability is not None and required_capability not in caps:
            raise RoutingDenied('Agent lacks required capability')
        # Conservative byte-based heuristic; not an exact tokenizer. Hidden
        # prompts, tool outputs and multi-round calls can exceed this estimate.
        estimate = len(prompt.encode('utf-8')) + self.overhead
        out = []
        for p in self.profiles:
            if p.runtime != agent.runtime or p.provider != agent.provider or p.model not in models: continue
            if self.deepseek_only and p.provider != 'deepseek': continue
            if not caps <= set(p.capabilities) or p.tier < max(tier,previous_tier+1 if previous_tier else 1): continue
            if estimate+p.output_tokens > p.context_window: continue
            cost = p.estimate(estimate)
            if cost <= self.task_limit: out.append((p,cost,estimate))
        if not out: raise RoutingDenied('No eligible model satisfies capabilities, context, tier and task budget')
        return sorted(out,key=lambda x:(x[1],x[0].tier,x[0].key))


class CostLedger:
    """Reservation and settlement use the existing ledger's IMMEDIATE transactions."""
    def __init__(self, store, router):
        self.store,self.router = store,router
        with store._write() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS cost_decisions (
                task_id TEXT NOT NULL, attempt INTEGER NOT NULL, run_id TEXT NOT NULL,
                workspace_id TEXT NOT NULL, agent_id TEXT NOT NULL, profile TEXT NOT NULL,
                tier INTEGER NOT NULL, estimate INTEGER NOT NULL, actual INTEGER,
                state TEXT NOT NULL CHECK(state IN ('reserved','settled','unknown')),
                PRIMARY KEY(task_id,attempt))''')
            db.execute('CREATE INDEX IF NOT EXISTS cost_run ON cost_decisions(run_id,state)')
            db.execute('''CREATE TABLE IF NOT EXISTS capability_routes (
                message_id TEXT PRIMARY KEY REFERENCES messages(id), capability TEXT NOT NULL)''')

    def delegate_capability(self, delivery, call_id, capability, content, workspace, max_messages):
        # Atomic selection + enqueue + binding; duplicate tool requests retain
        # their original recipient even if queue load changes in the meantime.
        if not isinstance(capability,str) or not 0<len(capability)<=64:
            raise RoutingDenied('Invalid capability selector')
        with self.store._write() as db:
            row=db.execute('SELECT t.status,t.attempt,m.* FROM tasks t JOIN messages m ON m.id=t.message_id WHERE t.id=?',(delivery.task_id,)).fetchone()
            if not row or (row['status'],row['attempt'],row['run_id'],row['workspace_id'],row['recipient'],row['id']) != ('running',delivery.attempt,delivery.run_id,workspace.id,delivery.recipient,delivery.message_id) or self.store._stopping(db,delivery.run_id):
                raise RoutingDenied('Inactive delegation')
            key='active:'+delivery.task_id+':'+call_id
            old=db.execute('SELECT m.recipient,m.content,c.capability FROM messages m LEFT JOIN capability_routes c ON c.message_id=m.id WHERE m.run_id=? AND m.request_id=?',(delivery.run_id,key)).fetchone()
            if old:
                if old['capability']!=capability or old['content']!=content: raise RoutingDenied('Capability request reused with different payload')
                recipient=old['recipient']
            else:
                if db.execute('SELECT count(*) FROM messages WHERE run_id=?',(delivery.run_id,)).fetchone()[0]>=max_messages:
                    raise RoutingDenied('Run message budget exhausted')
                choices=[]
                for agent in workspace.agents:
                    if agent.id==delivery.recipient: continue
                    try: p,cost,_=self.router.candidates(agent,content+agent.system_prompt,required_capability=capability)[0]
                    except RoutingDenied: continue
                    load=db.execute("SELECT COUNT(*) FROM tasks t JOIN messages m ON m.id=t.message_id WHERE m.workspace_id=? AND m.recipient=? AND t.status IN ('queued','running')",(workspace.id,agent.id)).fetchone()[0]
                    choices.append((load>0,cost,load,agent.id))
                if not choices: raise RoutingDenied('No eligible collaborator for capability')
                recipient=min(choices)[-1]
            result=self.store._enqueue(db,delivery.run_id,workspace.id,key,delivery.recipient,recipient,content,delivery.message_id)
            if result['created']:
                db.execute('INSERT INTO capability_routes VALUES(?,?)',(result['message_id'],capability))
                self.store._event(db,delivery.run_id,'agent_routed',{'message_id':result['message_id'],'task_id':result['task_id'],'capability':capability,'recipient':recipient,'reason':'idle_first_then_estimated_cost'})
            return {'run_id':delivery.run_id,**result,'recipient':recipient}


    def reserve(self, delivery, agent, prompt):
        with self.store._write() as db:
            row = db.execute('SELECT t.status,t.attempt,m.run_id,m.workspace_id,m.recipient FROM tasks t JOIN messages m ON m.id=t.message_id WHERE t.id=?',(delivery.task_id,)).fetchone()
            if not row or tuple(row) != ('running',delivery.attempt,delivery.run_id,delivery.workspace_id,agent.id) or self.store._stopping(db,delivery.run_id):
                raise RoutingDenied('Inactive execution attempt')
            if db.execute('SELECT 1 FROM cost_decisions WHERE task_id=? AND attempt=?',(delivery.task_id,delivery.attempt)).fetchone():
                raise RoutingDenied('Attempt already has a routing decision; no replay')
            # Escalate only on a NEW explicitly submitted run after a failed
            # prior run, never replay a failed side-effecting attempt.
            prior = 0
            if self.router.escalate_next_run:
                # Only identical user-submitted task content in a new run. A
                # failed delegation elsewhere is not evidence about this task.
                failure = db.execute("""SELECT t.status,c.tier FROM cost_decisions c
                    JOIN tasks t ON t.id=c.task_id JOIN messages m ON m.id=t.message_id
                    JOIN runs r ON r.id=c.run_id WHERE c.workspace_id=? AND c.agent_id=?
                    AND c.run_id<>? AND m.sender IS NULL AND m.content=?
                    AND EXISTS(SELECT 1 FROM events e WHERE e.run_id=c.run_id AND e.kind='run_settled')
                    ORDER BY r.created_at DESC,t.created_at DESC LIMIT 1""",
                    (delivery.workspace_id,agent.id,delivery.run_id,delivery.content)).fetchone()
                if delivery.sender is None and failure and failure['status']=='failed':
                    prior=failure['tier']
            selected = db.execute('SELECT capability FROM capability_routes WHERE message_id=?',(delivery.message_id,)).fetchone()
            candidates = self.router.candidates(agent,prompt,prior,selected[0] if selected else None)
            # A process crash may leave a reservation without trustworthy usage.
            if db.execute("SELECT 1 FROM cost_decisions c WHERE run_id=? AND (state='unknown' OR (state='reserved' AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.id=c.task_id AND t.attempt=c.attempt AND t.status='running')))",(delivery.run_id,)).fetchone():
                raise RoutingDenied('Previous usage unknown; cannot safely admit more work')
            spent = db.execute('SELECT COALESCE(SUM(COALESCE(actual,estimate)),0) FROM cost_decisions WHERE run_id=?',(delivery.run_id,)).fetchone()[0]
            for p,cost,tokens in candidates:
                busy = db.execute("SELECT COUNT(*) FROM cost_decisions c JOIN tasks t ON t.id=c.task_id WHERE c.profile=? AND c.state='reserved' AND t.status='running' AND t.attempt=c.attempt",(p.key,)).fetchone()[0]
                if busy>=p.max_concurrency or spent+cost>self.router.run_limit: continue
                db.execute('INSERT INTO cost_decisions VALUES(?,?,?,?,?,?,?,?,NULL,?)',(delivery.task_id,delivery.attempt,delivery.run_id,delivery.workspace_id,agent.id,p.key,p.tier,cost,'reserved'))
                self.store._event(db,delivery.run_id,'model_routed',{'task_id':delivery.task_id,'attempt':delivery.attempt,'agent_id':agent.id,'provider':p.provider,'model':p.model,'runtime':p.runtime,'tier':p.tier,'estimated_input_tokens':tokens,'estimated_output_tokens':p.output_tokens,'prices_microusd_per_million_tokens':{'input':p.input_price,'output':p.output_price,'cacheRead':p.cache_read_price,'cacheWrite':p.cache_write_price},'estimated_cost_microusd':cost,'run_reserved_before_microusd':spent,'active_model_turns':busy,'reason':'next_run_escalation' if prior else 'lowest_cost_eligible'})
                return p
            raise RoutingDenied('Run budget or model concurrency exhausted')

    def finish(self, delivery, profile, usage):
        actual=profile.actual(usage)
        with self.store._write() as db:
            changed=db.execute("UPDATE cost_decisions SET actual=?,state=? WHERE task_id=? AND attempt=? AND profile=? AND state='reserved'",(actual,'settled' if actual is not None else 'unknown',delivery.task_id,delivery.attempt,profile.key)).rowcount
            if changed:
                self.store._event(db,delivery.run_id,'model_usage',{'task_id':delivery.task_id,'attempt':delivery.attempt,'agent_id':delivery.recipient,'actual_cost_microusd':actual,'usage':{k:usage[k] for k in ('input','output','cacheRead','cacheWrite') if k in usage} if actual is not None else None,'state':'settled' if actual is not None else 'unknown','task_budget_exceeded':actual>self.router.task_limit if actual is not None else None,'run_budget_exceeded':db.execute('SELECT COALESCE(SUM(COALESCE(actual,estimate)),0) FROM cost_decisions WHERE run_id=?',(delivery.run_id,)).fetchone()[0]>self.router.run_limit})
            return bool(changed)
