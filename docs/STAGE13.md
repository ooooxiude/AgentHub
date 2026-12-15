# Stage 13 — 异构 Runtime 实时 MCP 协作、流式工具事件与会话复用

> 状态：已完成实现、离线自动化回归及真实三引擎端到端联调（Claude Code 2.1.x + Codex 0.177.x + Pi 1.2.0）。三者共同接入 Host 统一 `ToolBridge`、多依赖 DAG 并发调度、实时流式工具事件与跨轮会话复用。

## 1. 架构升级与能力矩阵

AgentHub 现提供 `dynamic-pool` 动态多 Agent 池（默认平等全能三引擎，取消固定三角色分工），同时保留 `native-cli` 与 `deepseek`（三 Pi）Profile：

| Agent ID | Runtime | Provider | 实时协作接入 | 流式工具事件 | 跨轮会话复用 | 读写与评审能力 |
|---|---|---|---|---|---|---|
| `claude` | `claude-code` | `anthropic` | 本地 stdio MCP (`agent_runtime/mcp_bridge.py`) | `stream-json --verbose` 逐行归一化 | `--resume <session_id>` | 全能工作区读写 / DAG 编排 / 正式 `review_verdict` |
| `codex` | `codex` | `openai` | 内联 `-c mcp_servers.agenthub.*` stdio MCP | `exec --json` JSONL 逐行归一化 | `exec resume <thread_id>` | 全能工作区读写 / 实跑单测 / 正式 `review_verdict` |
| `pi` | `pi` | `deepseek` | TypeScript Extension (`extensions/agenthub-tools.ts`) | Pi JSONL RPC 实时事件 | 长生命周期 RPC 子进程 | 原生工具预执行审批 / 工作区读写 / 正式 `review_verdict` |
| 可选扩展 | `acp` / `acp-managed` | 按配置 | ACP 协议适配 | `acp_tool_event` 归一化 | ACP Session | 保留为标准协议扩展入口 |

核心概念区分：
- **Agent** 是带独立执行槽位（slot）、上下文和任务的逻辑执行者；
- **Model** 是底层推理引擎；
- **Runtime** 是驱动模型循环、原生工具与协议交互的执行框架。

供应商 CLI 文档：[Claude Code CLI](https://code.claude.com/docs/en/cli-reference)、[Codex CLI](https://developers.openai.com/codex/cli/reference)。

## 2. 实时 MCP + 流式工具 + 会话复用链路

```mermaid
flowchart TD
    U[FastAPI / RunService] --> S[AgentScheduler / Parallel DAG]
    S <--> B[SQLite / PersistentMessageBus]
    S --> T[TeamSessions / RuntimeRegistry]
    T --> C[Claude Code CLI --stream-json --resume]
    T --> X[Codex CLI exec --json / resume]
    T --> P[Pi JSONL RPC]
    C <-->|stdio JSON-RPC 2.0| M1[mcp_bridge.py]
    X <-->|stdio JSON-RPC 2.0| M2[mcp_bridge.py]
    M1 -->|HTTP + Bearer Token + turn_nonce| H[ToolBridge]
    M2 -->|HTTP + Bearer Token + turn_nonce| H
    P -->|TypeScript Extension| H
    C -.->|line-by-line tool_event| E[tool_events.py -> SQLite / WS]
    X -.->|line-by-line tool_event| E
    P -.->|RPC tool_event| E
    H --> B
    H --> F[Artifact CAS / ACL]
    S --> V[Completion Validator]
```

关键模块实现：
- `agent_runtime/mcp_bridge.py`：零外部依赖的 Python 标准库 stdio MCP 服务器（JSON-RPC 2.0，兼容 MCP `2024-11-05` 与 `2025-03-26`），暴露全部 11 个协作与产物工具（`list_agents`、`list_run_tasks`、`plan_tasks`、`delegate_task`、`send_message`、`notify`、`update_task_note`、`publish_artifact`、`list_artifacts`、`read_artifact`、`complete_task`）。Host 仅向当前轮次 MCP 子进程环境注入 `AGENTHUB_TOOL_URL`、`AGENTHUB_TOOL_TOKEN` 与随 Attempt 轮换的 `AGENTHUB_TURN_NONCE`，实时透传至本地认证 `ToolBridge`，过期轮次自动拒绝。
- `agent_runtime/tool_events.py`：新增 `claude_stream_tool_events` 与 `codex_stream_tool_events`，将 Claude Code 的 `assistant tool_use` / `user tool_result` 与 Codex 的 `item.started` / `item.completed`（`command_execution`、`file_change`、`mcp_tool_call`）统一归一化为 `tool_execution_start` / `tool_execution_end`，只保留有界元数据（工具名、文件路径、失败标记），不泄露命令参数、文件内容或推理文本。
- `agent_runtime/native_cli.py`：
  - **实时流式执行（`_invoke_stream` / `_run_mcp_streaming_turn`）**：在 `AGENTHUB_NATIVE_CLI_WORKSPACE=1` 工作区模式下，逐行读取 stdout 并将归一化工具事件实时推送至 `TurnBudget`、SQLite `events` 表和 WebSocket 前端 `TOOL ACTIVITY` 面板。
  - **跨轮会话复用**：自动捕获 Claude Code `session_id` 与 Codex `thread_id` 并保存在逻辑 Agent slot 中（`TeamSessions.snapshot()` 暴露 `remote_session_id`），同 Workspace 后续轮次分别通过 `--resume <session_id>` 与 `exec resume <thread_id>` 延续真实上下文；若发生异常/失败则自动清空并触发保守失败隔离，不盲目重放。
  - **双模式兼容**：未开启 `AGENTHUB_NATIVE_CLI_WORKSPACE=1` 时，自动回落为只读隔离临时目录的批式结构化 JSON 提议模式，保持向后兼容。
- `collaboration/completion.py`：适配 `dynamic-pool` 多全能 Agent 场景，在 `require_review=true` 下校验最近有效评审声明、评审者后续无失败记录且全部 `required_artifacts` SHA-256 摘要未在评审后被篡改。

## 3. 安全与工程边界

- **显式开关与凭据隔离**：`AGENTHUB_ENABLE_NATIVE_CLI=1` 为显式 opt-in 开关；Host 仅传递对应引擎所需认证变量与代理配置，不在不同供应商进程间混传密钥。
- **平台沙箱与只读守卫差异**：
  - Pi 原生文件/终端工具具备 TypeScript Extension 预执行审批钩子；
  - Claude Code 通过 `--allowedTools` / `--disallowedTools` 区分读写轮次权限；
  - Codex 在 POSIX 下按轮次切换 `--sandbox workspace-write` / `read-only`；在 Windows 下因 `--ignore-user-config` 与内置沙箱冲突阻断子进程创建，工作区模式通过 Host 事件流层 `file_change` 拦截确保只读轮次不篡改文件。
  - 两者均属于工程级护栏而非操作系统级强沙箱，请勿在不可信仓库或含高危凭据目录中运行。
- **成本账本边界**：Stage 12 成本路由账本（`cost_routing.py`）目前仅覆盖 Pi / Managed ACP 路径；Claude Code / Codex 原生 CLI 存在订阅制与多轮内部工具调用，尚未纳入统一微美元（micro-USD）硬账本，二者配置互斥。
- **子进程回收边界**：POSIX 尝试按进程组清理；Windows 终止直接子进程，复杂孙进程隔离需结合 Windows Job Object 进一步加固。

## 4. 验证记录

### 4.1 离线自动化回归

涵盖 `mcp_bridge.py` 真实 stdio 子进程与过期 `turn_nonce` 拒绝、Claude/Codex 流式工具事件归一化、Mock CLI 子进程完整两轮 MCP + 流式事件 + `--resume` / `exec resume` 校验、多依赖 DAG 并发与写互斥、以及全部既有 Harness 回归测试。

```powershell
python -m unittest discover -s tests -p "test_*.py" -v
```

### 4.2 真实三引擎端到端实测（2026-12-15）

在 Windows 本地环境（Claude Code 2.1.x + Codex 0.177.x + Pi 1.2.0）通过 `dynamic-pool`（`AGENTHUB_MAX_PARALLEL=3`、`AGENTHUB_NATIVE_CLI_WORKSPACE=1`）执行带 `require_review=true` 正式验收契约的三引擎协作任务：
- **Run 结果**：`status = succeeded`（6/6 Tasks 成功，耗时 202.6s），`acceptance.status = passed`（3 个引擎均参与、`stats_util.py` 与 `test_stats.py` 实体文件与 SHA-256 校验通过、Codex 在只读评审轮实跑 `python -m unittest -v` 9/9 通过并提交 `review_verdict="pass"`）。
- **实时 MCP 协作**：Claude Code 实时调用 `plan_tasks` / `read_artifact` / `complete_task`；Codex 实时调用 `list_agents` / `list_run_tasks` / `update_task_note` / `publish_artifact` / `read_artifact` / `send_message` / `complete_task`。
- **实时流式工具事件**：SQLite `events` 表共实时持久化 **76 条**归一化 `tool_event`（Claude Code 10 条、Codex 42 条、Pi 24 条）。
- **跨轮会话复用**：Claude Code（`turns=2`，`--resume`）与 Codex（`turns=2`，`exec resume`）均在第二轮成功复用首轮 `remote_session_id` 并完成最终汇合与评审。

## 5. 面试精准表述

**可以明确讲出的工程成果：**
- 基于统一 Runtime Adapter + 自研零依赖 stdio MCP Server（`mcp_bridge.py`），把 Claude Code、Codex 与 Pi 三种异构引擎统一接入 Host 认证 `ToolBridge`（Bearer Token + 轮次 `turn_nonce` + Attempt Fencing）；
- 实现了三引擎统一的实时流式工具事件归一化（Claude `stream-json`、Codex JSONL、Pi RPC → SQLite/WebSocket `tool_event`），并落地 Claude `--resume` / Codex `exec resume` 跨轮会话复用；
- 已在本地完成全套离线自动化测试及真实三引擎端到端联调（6/6 DAG 任务成功、76 条实时工具事件落库、双引擎 2 轮会话复用、含真实单测执行的正式 `review_verdict="pass"` 验收通过）。

**需要诚实说明的边界：**
- 本地单用户单宿主架构（SQLite + localhost），不是分布式多租户云平台；
- 外部 CLI 尚未接入 Stage 12 的微美元成本账本（与 Pi 成本路由互斥），且外部原生工具缺乏 OS 级硬沙箱。
