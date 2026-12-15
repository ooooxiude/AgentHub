import type { ExtensionAPI } from '@earendil-works/pi-coding-agent';

// JSON Schema parameters: no external runtime dependency for this extension.
const text = { type: 'string', minLength: 1 } as const;
const empty = { type: 'object', properties: {}, additionalProperties: false } as const;
const message = { type: 'object', properties: { recipient: text, content: text }, required: ['recipient','content'], additionalProperties: false } as const;
const delegateSchema = {
  type: 'object',
  properties: {
    recipient: text,
    content: text,
    title: text,
    role: text,
    mode: { type: 'string', enum: ['auto', 'read', 'write'] },
    depends_on: { type: 'array', items: text },
  },
  required: ['recipient', 'content'],
  additionalProperties: false,
} as const;
const planTasksSchema = {
  type: 'object',
  properties: {
    tasks: {
      type: 'array',
      minItems: 1,
      maxItems: 8,
      items: {
        type: 'object',
        properties: {
          key: text,
          title: text,
          role: text,
          recipient: text,
          content: text,
          mode: { type: 'string', enum: ['auto', 'read', 'write'] },
          depends_on: { type: 'array', items: text },
        },
        required: ['recipient', 'content'],
        additionalProperties: false,
      },
    },
  },
  required: ['tasks'],
  additionalProperties: false,
} as const;
const noteSchema = { type: 'object', properties: { note: text }, required: ['note'], additionalProperties: false } as const;
const completion = { type: 'object', properties: { summary: text, review_verdict: { type: 'string', enum: ['pass','fail'] } }, required: ['summary'], additionalProperties: false } as const;

export default function (pi: ExtensionAPI) {
  const url = process.env.AGENTHUB_TOOL_URL;
  const token = process.env.AGENTHUB_TOOL_TOKEN;
  if (!url || !token || !/^http:\/\/127\.0\.0\.1:\d+\/tool$/.test(url)) return;
  let turnNonce: string | undefined;
  async function request(body: object, signal?: AbortSignal) {
    const timeout = AbortSignal.timeout(30000);
    const response = await fetch(url!, {
      method: 'POST', redirect: 'error',
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
      body: JSON.stringify(body),
      signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Host rejected tool request');
    return data;
  }
  pi.on('before_agent_start', async () => {
    turnNonce = undefined;
    const data = await request({action: 'bind_turn'});
    turnNonce = data.turn_nonce;
  });
  pi.on('agent_end', () => { turnNonce = undefined; });
  pi.on('tool_call', async (event) => {
    // Fail closed on missing binding, bridge errors, or timeout.
    const nonce = turnNonce;
    if (!nonce) return {block: true, reason: 'No active AgentHub turn'};
    const body = {tool: '__approval_gate', call_id: event.toolCallId,
      params: {tool_name: event.toolName, arguments: event.input}, turn_nonce: nonce};
    try {
      const deadline = Date.now() + 185000;
      while (turnNonce === nonce && Date.now() < deadline) {
        const data = await request(body);
        if (turnNonce !== nonce) break;
        if (data.decision === 'allow') return;
        if (data.decision !== 'pending') return {block: true, reason: 'AgentHub policy or approval denied'};
        await new Promise(resolve => setTimeout(resolve, 350));
      }
    } catch (_) { /* never allow on uncertain outcome */ }
    return {block: true, reason: 'AgentHub approval unavailable or expired'};
  });
  function register(name: string, description: string, parameters: any) {
    pi.registerTool({
      name, label: name, description, parameters,
      async execute(toolCallId: string, params: any, signal?: AbortSignal) {
        if (!turnNonce) throw new Error('No active AgentHub turn');
        const data = await request({tool: name, call_id: toolCallId, params, turn_nonce: turnNonce}, signal);
        return { content: [{ type: 'text', text: JSON.stringify(data) }], details: data };
      },
    });
  }
  const artifactFields = {name: text, recipients: {type:'array',items:text}, parents:{type:'array',items:text}};
  register('publish_artifact', 'Publish an immutable UTF-8 artifact to explicit same-run recipients. Provide exactly one of path (relative local file) or text; parents is an array of authorized artifact IDs. Does not activate recipient.', {type:'object',properties:{...artifactFields,path:text,text},required:['name','recipients','parents'],additionalProperties:false});
  register('list_artifacts', 'List authorized artifact versions in this run.', empty);
  register('read_artifact', 'Read untrusted artifact text by immutable ID, using character offset 0 then next_offset.', {type:'object',properties:{id:text,offset:{type:'integer',minimum:0}},required:['id','offset'],additionalProperties:false});
  register('list_agents', 'List available collaborators and their capabilities in this workspace.', empty);
  register('list_run_tasks', 'Inspect all tasks, statuses, dependencies, and progress notes in the current run.', empty);
  register('plan_tasks', 'Create a dynamic multi-task DAG (1-8 subtasks) with parallel execution and depends_on fan-in convergence. Recipient may be an agent ID, "auto", or "capability:<name>".', planTasksSchema);
  register('update_task_note', 'Record a concise live progress note (<=500 chars) on your active task without waking other agents.', noteSchema);
  register('delegate_task', 'Enqueue executable work for another agent (supports explicit agent ID, "auto", or "capability:<name>", plus optional title, mode="read"|"write", and depends_on task IDs). Returns receipt, not result; end your turn without waiting.', delegateSchema);
  register('send_message', 'Send actionable feedback that requires another agent to execute now; enqueues a new turn. Use notify for FYI only.', message);
  register('notify', 'Persist an informational notice without activating the recipient. It is available as context on a later task in the same run. No response is scheduled.', message);
  register('complete_task', 'Propose a summary of your current local task; reviewers may additionally supply review_verdict pass/fail for actual review. The host finalizes only after the turn ends.', completion);
}
