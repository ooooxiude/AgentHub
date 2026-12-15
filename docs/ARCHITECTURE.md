# AgentHub Architecture

## 主链路

`POST /api/workspaces/{wid}/runs` → `RunService` → 持久化提交 → `AgentScheduler`（DAG 依赖 + 并发领取 + 写互斥）→ `TeamSessions` / `RuntimeRegistry` → 异构 Runtime（Claude Code stdio MCP + stream-json / Codex stdio MCP + JSONL / Pi JSONL RPC）→ `ToolBridge`（身份认证 + `turn_nonce` + 审批/预算）→ `PersistentMessageBus` / `Artifact CAS` → Task 结算 → `Completion Validator` → WebSocket 游标重放。

| 组件 | 路径 | 职责 |
|---|---|---|
| 工作空间 | `collaboration/workspace.py` | UUID、独立文件目录、不可变 Agent 配置快照 |
| 运行生命周期 | `collaboration/run_service.py` | 每空间活动 Run、启动、停止、人工恢复 |
| 并发 DAG 调度 | `collaboration/scheduler.py` | 原子领取、多依赖 DAG 解锁、并发上限、共享目录写互斥、故障隔离、结算 |
| 消息总线 | `collaboration/message_bus.py` | `plan_tasks`、动态委托（`auto`/`capability:`）、反馈、被动通知、进度备注、消息预算 |
| 存储引擎 | `collaboration/store.py` | SQLite WAL 事务、`task_dependencies`/`task_meta`、事件序号、幂等、Attempt Fencing |
| 会话与 Runtime | `collaboration/team_sessions.py` / `agent_runtime/native_cli.py` / `agent_runtime/pi_session.py` | 逻辑 Agent 串行 slot、Pi RPC 进程复用、Claude `--resume` 与 Codex `exec resume` 跨轮会话复用 |
| 实时 MCP / 工具桥 | `collaboration/tool_bridge.py` / `agent_runtime/mcp_bridge.py` / `extensions/agenthub-tools.ts` | 本地 HTTP 认证桥、轮次 `turn_nonce`、零依赖 stdio MCP Server（11 个协作工具）、Pi Extension |
| 流式工具事件 | `agent_runtime/tool_events.py` | 将 Pi RPC、Claude `stream-json`、Codex JSONL 归一化为有界 `tool_execution_start/end` |
| 安全与审批 | `collaboration/approval.py` | RBAC、Workspace/Strict 模式、一次性参数绑定审批、Run 级 unittest 授权 |
| 执行预算 | `collaboration/execution_budget.py` | 活跃时间、审批暂停、单工具超时与硬墙钟预算 |
| 交付验收 | `collaboration/completion.py` | 必要 Agent、物理文件 SHA-256、正式评审声明及动态池多评审者校验 |
| 接口与诊断 | `collaboration/progress_api.py` / `collaboration/preflight.py` | HTTP / WebSocket 游标重放、环境自检 `/api/preflight`、零构建静态工作台 |
| 模型配置 | `collaboration/model_profile.py` | `dynamic-pool`（平等全能三引擎）、`native-cli`、`deepseek` 等 Profile 选择 |

## 数据模型与一致性

层次模型：`Workspace → Run → Task → Attempt`。
- `messages` 记录发送者、接收者与因果 `parent_message_id`；
- `task_dependencies` 与 `task_meta` 维护多依赖 DAG 边、动态每任务角色（`assigned_role`）、读写模式（`mode`）与实时备注（`progress_note`）；
- `events` 按自增 `seq` 持久化任务、消息、审批、预算与归一化 `tool_event`，供 WebSocket 断线游标重放；
- 提交使用 Request ID 去重；领取、结束、停止均采用 `BEGIN IMMEDIATE` 写事务与状态条件（Attempt Fencing）阻断旧执行代次提交。

## 核心设计取舍

- **运行时动态 DAG + 写互斥**：Coordinator 根据需求复杂度决定单人直出或通过 `plan_tasks` 原子创建动态多依赖 DAG（支持 `depends_on` 扇入汇合与 `recipient="auto"` 负载均衡）；`mode="read"` 并行推进，`mode="write"` 在共享目录自动串行防覆盖，开启 Git Worktree 后支持多分支并行写。
- **统一实时协议与异构 Runtime 适配**：通过 `RuntimeRegistry` + 零依赖 stdio `mcp_bridge.py` 让 Claude Code、Codex 与 Pi 共享同一套 Host 认证 `ToolBridge`、实时流式工具事件和跨轮会话复用，同时保留非工作区隔离 JSON 提议模式与可选 ACP 协议扩展。详见 [Stage 13 说明](STAGE13.md)。
- **运行结束与业务交付分离**：无验收契约的 `succeeded` 仅代表任务执行完成；配置验收契约后由 `Completion Validator` 核对参与 Agent、物理文件 SHA-256 及未被篡改的 `review_verdict="pass"`。
- **保守故障隔离与诚实边界**：可能产生外部副作用的失败进入人工核查而非盲目重放；本地单用户 localhost 部署与 RBAC/只读守卫不是操作系统级硬沙箱；Stage 12 微美元成本账本目前覆盖 Pi/Managed ACP，外部 CLI 用量归一化尚待接入。
