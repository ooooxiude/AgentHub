# Stage 13 — Claude Code / Pi / Codex 异构 Runtime 扩展（实验性）

> 状态：新增代码 + 本地合成输出测试；**未安装/启动真实 Claude Code 或 Codex CLI，未请求任何付费模型，未验证真实跨 Runtime 协作、输出质量、成本或吞吐量。** 不是 Stage 12 的历史测试结果，也不是正式生产集成。

## 1. 选型与角色

| 角色 | Runtime | Provider | 模型 | 能力边界 |
|---|---|---|---|---|
| Architect | claude-code | anthropic | 用户填写真实 ID | 单轮规划、文本 Artifact、任务委托 |
| Developer | pi | deepseek | deepseek-flash（旧基线） | Pi 原生文件工具、协作工具、现有审批 |
| Reviewer | codex | openai | 用户填写真实 ID | 仅根据已授权文本快照进行静态审核、生成报告，不能提交正式 review_verdict |
| 可选扩展 | acp / acp-managed | 由原有配置决定 | 不变 | 原有 standalone ACP 和 DeepSeek 受控 ACP 保留，不是本方案的第四个角色 |

Agent 是具有角色、上下文和执行职责的实体，Model 是推理引擎，Runtime 是执行框架。三个 Pi 实例可构成多 Agent，不必有三种 Runtime；在 Pi 中配置 Claude/GPT 也不能等同于接入 Claude Code/Codex。ACP 接入的是其他实现协议的 Agent，而非仅仅更换模型 API。

AgentHub 将各 Agent 的启动、会话适配与 Host 调度完全解耦，采用轻量 headless CLI 适配路径，屏蔽不同 Runtime 的命令与输出协议差异。

供应商 CLI 文档：[Claude Code CLI](https://code.claude.com/docs/en/cli-reference)、[Codex CLI](https://developers.openai.com/codex/cli/reference)。实际可用参数和事件格式需使用安装版本复验。

## 2. 实现链路

```mermaid
flowchart TD
    U[FastAPI / RunService] --> S[AgentScheduler]
    S <--> B[SQLite / PersistentMessageBus]
    S --> T[TeamSessions / RuntimeRegistry]
    T --> C[Claude Code CLI - Architect]
    T --> P[Pi RPC - Developer]
    T --> R[Codex exec - Reviewer]
    T -. future .-> A[ACP]
    C --> V[Host parses bounded action proposal]
    R --> V
    V --> H[ToolBridge - authenticated active attempt]
    P --> H
    H --> B
    H --> F[Artifact CAS / ACL]
    S --> X[Completion Validator]
```

- `agent_runtime/native_cli.py`：ClaudeCodeSession、CodexSession 适配统一 start/prompt/close 接口。CLI 每轮独立启动，Prompt 从 stdin 输入；Claude JSON 和 Codex JSONL 分别解析；退出码、结束事件、输出格式失败则任务失败，不自动重试。外部 CLI 不使用 AgentHub 的 Pi Extension，也不会收到 ToolBridge bearer token。
- `agent_runtime/registry.py`：注册两个 native Runtime；原 Pi / ACP 注册不变。
- `collaboration/model_profile.py`：新增显式 opt-in 的 `native-cli` profile；默认三 Pi 的 DeepSeek profile 不变，已有 workspace 元数据不自动迁移。
- `collaboration/team_sessions.py`：外部 CLI 每轮无持久会话，始终重新注入角色，仍受逻辑 Agent slot 锁约束。Pi 成功轮次继续复用会话。
- `collaboration/tool_bridge.py`：为两个受控 CLI 提供 Host 内部回调，将动作传入原有 active Attempt、nonce、Artifact ACL 和消息事务入口。限制为消息/文本产物操作，禁止 native CLI 提交 `review_verdict` 或调用 Pi 原生工具审批接口。

外部 Agent 每轮先由 Host 获取可访问的 Artifact 快照（最多 8 个、合计最多 12000 字符，超出标记 truncated）。CLI 输出严格 JSON：`summary`、`artifacts`、`handoffs`；Host 验证结构和接收者，先保存不可变文本产物，再委托任务并附对应 Artifact ID，最后提交局部完成。每轮最多两份文本产物、两个委托；已有 Run 消息预算继续限制总量。它是**批式结构化动作提议**，不是外部 CLI 的实时 function calling/MCP，也没有流式工具事件归一化。局部多动作不是一个大事务；若中途失败，已提交产物/消息保留，原因果隔离机制阻止失败父任务的子任务执行；不能自动重试。

Claude Code 使用 `claude -p --output-format json` 的单轮非交互模式，关闭内置工具并清空/限制 MCP；Codex 使用 `codex exec --json --ephemeral --sandbox read-only`，忽略用户配置，关闭 web search，若输出出现已知原生工具事件则拒绝成果。两者使用临时 cwd，stdin 输入，不拼接 shell 命令。Host 仅使用允许的环境变量传递相应认证信息，不把桥接 token、其他模型的 API key 注入外部 CLI。混合模式中的 DeepSeek Pi 进程也剔除常见 Claude/Codex 环境凭据。用户需使用官方登录或允许的 API 认证。本实现并非安全沙箱：Codex read-only 不是禁止任意读取，工具活动检查是事后拒绝而非执行前拦截；CLI 自身配置、系统规则、网络与底层权限仍须由用户验证。不要用不可信项目、真实密钥文件或高权限账户做首次联调。

## 3. 成本和安全边界

- `AGENTHUB_ENABLE_NATIVE_CLI=1` 与 `AGENTHUB_MODEL_PROFILE=native-cli` 为新建混合团队的显式开关，默认关闭。实验脚本还要求 `--live --accept-provider-charges`，不接受默认启动付费实验。
- 仅保留已验证的 Stage 12 Pi/Managed ACP 成本路由，不将外部 CLI 用量当作已结算。混合 CLI 与 Stage 12 cost ledger 同时启用时拒绝创建 Team。外部 CLI 可能内部进行多轮请求或使用订阅，当前不归一化 Token Usage、不估算实际费用、不承诺美元消费上限。
- Host TurnBudget、消息预算、Attempt Fencing、停止状态与交付契约仍在 Host 层工作。子进程退出和超时的清理：POSIX 尝试终止整个进程组；Windows 仅保证尝试终止直接子进程，子孙进程硬保证需要 Windows Job Object 等补充。真实客户端取消、协议版本兼容性尚未联调。
- Reviewer 为静态文本审查，不具备 Pi Reviewer 的原生测试/文件审查证明能力。不要使用 `require_review=true` 作为本实验的成功条件；若用户确实要求正式审查，现有 Completion Validator 会标记未满足条件，不应该降低验收要求。
- 目前只检查结构化输出、任务与文件存在、参与角色和快照流转，不证明代码正确、模型优越或工程收益。

## 4. 离线测试和可选真实实验

本交付仅运行合成输出/本地数据库测试及已有 mock 回归，无任何模型调用。2026-12-14 在交付环境运行 37 项相关离线测试通过（含 5 项新增测试）；不是全量回归。实际日志见 `STAGE13-test-results.txt`。此外不带显式付费标志运行实验入口时正常拒绝执行（exit=2）。`tests/test_native_cli.py` 的 FixtureClaude、FixtureCodex、FixturePi 明确为测试替身，不是供应商输出或真实实验。测试验证 Runtime 注册、默认关闭、协议失败拒绝和三角色消息/文件链路（真实 SQLite、ToolBridge、Artifact，模型替身）。

```bat
python -m unittest tests.test_native_cli -v
```

可选真实实验（用户明确同意费用之后才执行；本次不执行）：

```bat
set AGENTHUB_MODEL_PROFILE=native-cli
set AGENTHUB_ENABLE_NATIVE_CLI=1
set AGENTHUB_CLAUDE_CODE_MODEL=<实际可用模型ID>
set AGENTHUB_CODEX_MODEL=<实际可用模型ID>
set AGENTHUB_COST_ROUTING_CONFIG=
python -m tests.test_native_cli_live --live --accept-provider-charges
```

CMD 中 `<...>` 仅表示占位符，请替换后执行，不要直接复制占位符。若 .env 中设置了 cost routing，需要同时删除/清空该项。确保 Pi 及 DeepSeek 认证已配置；另行安装、认证官方 Claude Code、Codex CLI；Windows 如果只有 .cmd 包装器，使用实际 .exe 或受信任 Node + CLI JS 路径配置 `AGENTHUB_CLAUDE_CODE_ARGV_JSON` / `AGENTHUB_CODEX_ARGV_JSON`，不调用 shell。各安装版本需先核对 `--help`。实验在临时目录使用 Workspace Mode 放行普通 Pi 文件写入，仍禁止自动 shell 授权。最多三个任务，禁止重复委托和测试运行；费用仍不可精确保证。验证失败按失败报告，不应伪造 PASS 或把 mock 测试当真实调用。

如果需要从 Web UI 使用混合团队，配置上述 profile 后重启 `run_agenthub_progress.py`，新建 Workspace（旧 Workspace 不改变）。默认仍为低成本 Pi 基线；恢复时清除 native profile/开关。首次使用建议测试账号和隔离环境。

## 5. 面试表述

**可以说：** 设计并编写 Claude Code 与 Codex 原生 CLI 适配原型，通过统一 Runtime 接口与 Host 消息总线完成三角色任务委托及 Artifact 交接的离线模拟验证；真实供应商联调受成本约束未开展。

**不能说：** 三 Agent 已真实协作通过、跨模型成本下降 X%、Codex 已执行真实测试、已实现全量 SDK/App Server、全部 Runtime 具有统一工具审批和精确成本结算。

下一阶段优先级：真实 CLI 单轮协议 smoke test（需授权费用）→ 各平台进程清理 → 外部 Agent MCP 原生协作或专用 SDK/App Server → 受控原生工具与审核证明 → 外部 Runtime 用量归一化与成本路由。当前这些不是已完成的能力。
