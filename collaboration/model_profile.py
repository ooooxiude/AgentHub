"""Optional local model profile. No credentials in workspace metadata."""
import os
from dataclasses import replace
from urllib.parse import urlsplit
from .agent_config import default_team

ROLES = {'architect': ('claude', 'relay-claude'),
         'developer': ('gpt', 'relay-gpt'),
         'reviewer': ('deepseek', 'relay-deepseek')}
RELAY_KEYS = {provider: f'AGENTHUB_{family.upper()}_API_KEY'
              for family, provider in ROLES.values()}


def relay_config(env=None):
    env = os.environ if env is None else env
    providers = {}
    for family, provider in ROLES.values():
        prefix = f'AGENTHUB_{family.upper()}_'
        def required(field):
            value = env.get(prefix + field, '').strip()
            if not value or value.startswith('YOUR_'):
                raise ValueError(f'Missing local configuration: {prefix + field}')
            return value
        required('API_KEY')
        url = required('BASE_URL')
        parsed = urlsplit(url)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError(f'{prefix}BASE_URL must be an HTTPS API base URL without credentials/query/fragment')
        model = required('MODEL')
        api = env.get(prefix + 'API', 'openai-completions').strip()
        if api not in {'openai-completions', 'openai-responses', 'anthropic-messages'}:
            raise ValueError(f'Unsupported API protocol: {prefix}API')
        try:
            context = int(env.get(prefix + 'CONTEXT_WINDOW', '32000'))
            output = int(env.get(prefix + 'MAX_TOKENS', '4096'))
            if not 0 < output < context:
                raise ValueError
        except ValueError:
            raise ValueError(f'Invalid token limits: {prefix}') from None
        providers[provider] = {'baseUrl': url.rstrip('/'), 'api': api,
                               'apiKey': '$' + RELAY_KEYS[provider],
                               'models': [{'id': model, 'name': model, 'reasoning': False,
                                           'input': ['text'], 'contextWindow': context,
                                           'maxTokens': output,
                                           'cost': {'input': 0, 'output': 0, 'cacheRead': 0, 'cacheWrite': 0}}]}
    return providers


def configured_team(env=None):
    env = os.environ if env is None else env
    profile = env.get('AGENTHUB_MODEL_PROFILE', 'deepseek').strip().lower()
    team = default_team()
    if profile == 'deepseek':
        runtime = env.get('AGENTHUB_REVIEWER_RUNTIME', 'pi')
        if runtime not in ('pi','acp-managed'):
            raise ValueError('Unsupported reviewer runtime')
        return tuple(replace(a,runtime=runtime, model=env.get('AGENTHUB_MANAGED_ACP_MODEL', a.model), system_prompt='仅执行消息协作与任务交接，不读取或修改文件，不声称已审查代码或运行测试。') if a.role=='reviewer' and runtime=='acp-managed' else a for a in team)
    if profile == 'dynamic-pool':
        if env.get('AGENTHUB_ENABLE_NATIVE_CLI') != '1':
            raise ValueError('Dynamic native pool requires AGENTHUB_ENABLE_NATIVE_CLI=1')
        claude_model = env.get('AGENTHUB_CLAUDE_CODE_MODEL', '').strip() or 'default'
        codex_model = env.get('AGENTHUB_CODEX_MODEL', '').strip() or 'default'
        pi_model = env.get('AGENTHUB_PI_MODEL', '').strip() or 'deepseek-flash'
        from .agent_config import AgentConfig
        pool_prompt = (
            'You are a general-purpose engineering agent in the AgentHub dynamic multi-agent pool '
            '(Claude Code, Codex, Pi). Roles are NOT fixed: adapt to the role assigned per task, '
            'or act as Coordinator when receiving a user goal by dynamically splitting work into subtasks '
            'with clear per-task roles and depends_on fan-in convergence.'
        )
        return (
            AgentConfig('claude', 'Claude Code', 'worker', 'anthropic', claude_model, pool_prompt, runtime='claude-code'),
            AgentConfig('codex', 'Codex', 'worker', 'openai', codex_model, pool_prompt, runtime='codex'),
            AgentConfig('pi', 'Pi', 'worker', 'deepseek', pi_model, pool_prompt, runtime='pi'),
        )
    if profile == 'native-cli':
        if env.get('AGENTHUB_ENABLE_NATIVE_CLI') != '1':
            raise ValueError('Native CLI profile requires explicit paid-use opt-in')
        claude_model = env.get('AGENTHUB_CLAUDE_CODE_MODEL', '').strip() or 'default'
        codex_model = env.get('AGENTHUB_CODEX_MODEL', '').strip() or 'default'
        ws_mode = env.get('AGENTHUB_NATIVE_CLI_WORKSPACE') == '1'
        a, d, r = team
        arch_prompt = (
            'Inspect the workspace files, analyze requirements, and dynamically orchestrate work via plan_tasks (parallel subtasks with depends_on fan-in) or handoffs; publish concise design artifacts and synthesize final verified results.'
            if ws_mode else
            'Design from supplied task and authorized text. Publish design and delegate or plan tasks for collaborators.'
        )
        rev_prompt = (
            'Inspect workspace files and artifacts independently (read-only), verify correctness and edge cases, publish review findings, and provide review_verdict pass/fail only when evidence supports it.'
            if ws_mode else
            'Static review of authorized artifact text only; publish findings; no test or review-pass claims.'
        )
        return (
            replace(a, runtime='claude-code', provider='anthropic', model=claude_model, system_prompt=arch_prompt),
            d,
            replace(r, runtime='codex', provider='openai', model=codex_model, system_prompt=rev_prompt),
        )
    if profile != 'relay':
        raise ValueError('AGENTHUB_MODEL_PROFILE must be deepseek, relay, native-cli or dynamic-pool')
    providers = relay_config(env)
    return tuple(replace(a, provider=ROLES[a.id][1],
                         model=providers[ROLES[a.id][1]]['models'][0]['id']) for a in team)
