# AgentHub 项目系统学习与面试指南（完整架构与实测版）

> 学习目标：面向 AI Agent 全栈 / Harness / 后端开发实习面试，讲清楚本项目是什么、如何实现、为什么设计以及真实工程边界。所有内容按 L01—L14 完整大章节组织，可直接用于简历撰写与技术深挖准备。
>
> 证据边界：项目已完成完整离线自动化测试套件与本地三引擎（Claude Code 2.1.x + Codex 0.177.x + Pi 1.2.0）真实端到端联调，验证了动态多 Agent 池（`dynamic-pool`）、零依赖 stdio MCP 实时工具桥接、三引擎流式工具事件归一化、跨轮会话复用（`--resume` / `exec resume`）与带单测执行的正式验收契约。同时需诚实说明边界：单机单用户本地架构、外部 CLI 暂未纳入 Stage 12 微美元成本账本、外部原生工具并非 OS 级硬沙箱。ACP 保留为可选标准协议扩展入口。

## 学习安排

★★★★★：必须掌握、可应对追问；★★★★☆：理解原理及项目用途；★★★☆☆：给出定义即可。每章先读正文，再背末尾问答及记忆清单；不要求逐行源码或背具体字段。

| 章节 | 重点 | 优先级 |
|---|---|---|
| L01 项目整体架构 | 项目定位、三个角色、Host 和 Runtime | ★★★★★ |
| L02 FastAPI 与异步后端 | HTTP、WebSocket、asyncio、RunService | ★★★★☆ |
| L03 Agent Runtime 核心机制 | Agent Loop、Session、Pi RPC | ★★★★★ |
| L04 异构 Runtime 与通信协议 | Claude Code、Pi、Codex、Adapter、ACP | ★★★★★ |
| L05 多 Agent 消息驱动协作 | 委托、因果关系、消息总线 | ★★★★★ |
| L06 多 Agent 并发任务调度 | 原子领取、会话锁、并发限制 | ★★★★★ |
| L07 SQLite 与任务一致性 | 事务、幂等、Attempt Fencing | ★★★★★ |
| L08 Harness 安全与资源治理 | ToolBridge、审批、预算、能力边界 | ★★★★★ |
| L09 Git Worktree 与并发文件治理 | 独立目录、分支、显式集成 | ★★★★☆ |
| L10 Artifact 与上下文工程 | CAS、ACL、版本、跨 Runtime 快照 | ★★★★★ |
| L11 成本感知动态调度 | 能力匹配、Profile、预算结算及边界 | ★★★★★ |
| L12 生命周期治理与可靠性 | 停止、超时、失败隔离、保守恢复 | ★★★★★ |
| L13 可观测性与结果交付 | Event Replay、Completion Validator | ★★★★★ |
| L14 系统评估与综合面试 | Mock 与真实测试、项目介绍 | ★★★★★ |

---

# L01 项目整体架构

## L01.1 项目定位与核心功能（★★★★★）

AgentHub 是一个以 Python Host 为控制平面、以独立异构 Agent Runtime 为执行平面的动态多 Agent 自主协作平台。系统通过持久化消息总线、运行时多依赖 DAG 并发调度、零依赖 stdio MCP 实时工具桥接、流式工具事件归一化、跨轮会话复用及 Harness 生命周期治理，组织多个平等全能 Agent 协同完成复杂工程任务。在默认推荐的 `dynamic-pool` 模式下，Claude Code（`claude`）、Codex（`codex`）与 Pi（`pi`）均为通用工程 Agent，由动态 Coordinator 按需求实时拆分子任务并赋予每任务临时角色（`assigned_role`），同时保留三 Pi 基线（`deepseek`）与固定角色（`native-cli`）兼容模式。

多 Agent 不等于多模型。Agent 是带独立执行槽位与上下文的逻辑执行者，Model 是推理引擎，Runtime 是驱动模型循环、原生工具与协议交互的执行框架。三个 Pi 实例构成多 Agent，配置不同模型属于同框架多模型；而 AgentHub 通过独立 Runtime Adapter + 统一 stdio MCP / RPC 协议，将 Claude Code、Codex 与 Pi 三种异构原生框架纳入同一个控制平面。

## L01.2 整体架构与组件职责（★★★★★）

前端静态 Web Workspace 通过 FastAPI 创建任务、查询状态和发送停止请求，WebSocket 负责事件推送。RunService 管理运行生命周期，Scheduler 从 SQLite 中领取符合条件的任务，MessageBus 保存 Agent 间的持久化消息，TeamSessions 管理每个 Agent 的执行槽和 Runtime。ToolBridge 负责 Host 控制的协作操作，Artifact Registry 负责不可变文本产物，Completion Validator 负责交付条件核对。

```mermaid
flowchart TD
    UI[Web Workspace] <-->|HTTP / WebSocket| API[FastAPI]
    API --> H[RunService / Parallel DAG Scheduler]
    H <--> M[MessageBus / SQLite + Task DAG]
    H --> T[TeamSessions / RuntimeRegistry]
    T --> A[Claude Code CLI --stream-json --resume]
    T --> R[Codex CLI exec --json / resume]
    T --> D[Pi JSONL RPC]
    T -. optional .-> ACP[ACP Runtime]
    A <-->|stdio MCP| M1[mcp_bridge.py]
    R <-->|stdio MCP| M2[mcp_bridge.py]
    M1 --> B[ToolBridge]
    M2 --> B
    D -->|Extension| B
    B --> M
    B --> F[Artifact CAS / ACL]
    H --> C[Completion Validator]
```

控制平面负责谁执行、何时执行、DAG 依赖解锁、写互斥保护、权限校验与状态提交；执行平面负责 Agent 推理、原生文件/终端工具执行与实时协作工具调用。将两者解耦后，新增异构 Runtime 只需扩展 Adapter 与事件归一化器，无需改动调度器与持久化消息总线。同时诚实区分权限边界：Pi 原生工具走 TypeScript Extension 预执行审批钩子，Claude Code 走 `--allowedTools`/`--disallowedTools`，Codex 走沙箱与 Host 只读事件拦截。

## L01.3 技术选型及设计取舍（★★★★☆）

| 技术 | 项目用途 |
|---|---|
| Python / asyncio | I/O 密集型异步调度、子进程管理 |
| FastAPI / WebSocket | HTTP 请求与持久化事件推送 |
| SQLite | 本地任务、消息、事务、预算及状态 |
| Pi / JSONL RPC | 全能执行 Runtime、长生命周期会话与预执行工具审批 |
| Claude Code CLI / Codex exec | 异构原生 Agent 适配（stdio MCP 实时工具 + 流式事件 + 跨轮会话复用，已实测） |
| stdio MCP Server (`mcp_bridge.py`) | 零依赖 JSON-RPC 2.0 桥接层，把外部 CLI 实时接入认证 `ToolBridge` |
| ACP | 未来接入符合协议的其他 Agent |
| TypeScript Extension | Pi 协作工具桥接、原生工具审批 |
| Git Worktree / SHA-256 | 可选工作目录隔离、Artifact 内容摘要 |

项目通过独立 Runtime Adapter 和工作空间解耦不同 Agent 引擎，采用轻量 CLI 适配以控制工程规模与部署复杂度。

## L01.4 多 Agent 角色与协作模式（★★★★★）

在 `dynamic-pool` 模式下，取消了“Architect 只能规划、Developer 只能写代码、Reviewer 只能评审”的固定角色孤岛，三个引擎均为平等全能的 `worker`。向「自动编排 (Auto)」提交需求后，Host 选取空闲 Agent 作为本轮 Coordinator；Coordinator 按复杂度动态决定单人直出，或通过 `plan_tasks` 原子创建 1–8 个带 `depends_on` 依赖边的子任务，为每个子任务临时赋予最合适的 `assigned_role`（如 Core Developer、Test Author、Code Reviewer、Release Lead），并通过 `recipient="auto"` 实现空闲优先负载均衡。通知（`notify`）仅作为被动上下文，不激活 Agent。

## L01.5 多 Agent 任务完整执行链路（★★★★★）

以已实测跑通的三引擎协作链路为例：用户提交 Run，Host 持久化根消息与 Task，Scheduler 原子领取 Coordinator（Claude Code）。Claude Code 通过本地 stdio `mcp_bridge.py` 轮中实时调用 `plan_tasks` 创建 `core → qa → rev → final` 依赖链并调用 `complete_task`；Scheduler 自动解锁无前驱的 `core` 任务交给 Codex，Codex 直接在工作区编写代码、通过 MCP 实时上报 `update_task_note` 并发布不可变 Artifact；随后解锁 `qa` 任务交给 Pi 编写单元测试；再解锁只读评审任务交给 Codex（自动通过 `exec resume <thread_id>` 复用上下文），Codex 实跑 `python -m unittest -v` 全部通过并提交 `review_verdict="pass"`；最后解锁汇合任务交给 Claude Code（自动通过 `--resume <session_id>` 复用上下文）产出最终总结。全程三引擎共产生 76 条实时流式 `tool_event` 写入 SQLite 并通过 WebSocket 推送前端，`Completion Validator` 验证全部参与 Agent、物理文件 SHA-256 与评审声明一致后标记 `status=succeeded`、`acceptance=passed`。

Workspace 是工作空间，Run 是一次用户任务，Task 是分配给单个 Agent 的工作，Attempt 是一次具体执行尝试。逻辑 Agent 和 Runtime 配置保存在 Workspace 中；既有 Workspace 不会自动随默认配置变化。

## L01.6 多 Agent 通信与文件传递（★★★★★）

三种异构引擎全部实现了**轮中实时**调用 Host 认证 `ToolBridge`：Pi 通过 TypeScript Extension，Claude Code 与 Codex 通过 Host 按轮次动态注入的零依赖 stdio MCP Server（`agent_runtime/mcp_bridge.py`，仅接收本地回环 URL、Bearer Token 与随 Attempt 轮换的 `turn_nonce`）。同时在非工作区模式下保留批式 JSON 提议兼容路径。文件产物以 SHA-256 内容摘要和不可变 UUID 版本保存于 Artifact CAS，通过 ACL 控制授权读取；多 Agent 在共享目录下由 Scheduler 自动执行 `mode="write"` 串行写互斥，开启 Git Worktree 后支持多分支并行写与受控合并。

## L01.7 Harness 与多 Agent 执行治理（★★★★★）

Harness 是包围 Agent 的确定性工程控制。项目在 Host 层实现任务事务、多依赖 DAG 与写互斥、执行时间预算、审批、幂等、Attempt Fencing、停止屏障、失败隔离以及交付检查。Pi 的原生读写与终端工具通过审批扩展受控；Claude Code 通过 `--allowedTools`/`--disallowedTools` 区分读写轮次权限；Codex 通过沙箱与 Host 事件流 `file_change` 只读守卫约束写权限；三者具备统一的 Host 协作治理与实时 `tool_event` 审计，同时诚实界定它们均非 OS 级硬沙箱。

## L01.8 项目核心技术亮点与设计边界（★★★★★）

核心亮点包括：运行时动态 DAG 并发编排 + 共享目录写互斥、零依赖 stdio MCP 实时异构工具桥接、三引擎统一流式工具事件归一化、Claude `--resume` / Codex `exec resume` 跨轮会话复用、SQLite 事务与 Attempt Fencing、Artifact CAS/ACL、正式 SHA-256 验收契约及 Stage 12 成本路由（Pi/Managed ACP 路径）。真实边界同样清晰：本地单用户单宿主工程；外部 CLI 用量/订阅口径尚未接入 Stage 12 微美元硬账本（二者互斥）；外部原生工具不具备 OS 级强沙箱。

### L01 面试问答

**Q1：介绍项目。** AgentHub 是一个以 Python Host 为控制平面、接入 Claude Code / Codex / Pi 三种异构原生引擎的动态多 Agent 协作平台。系统通过运行时多依赖 DAG 并发调度、零依赖 stdio MCP 实时工具桥接、流式工具事件归一化、跨轮会话复用，以及 SQLite 原子领取、幂等、Attempt Fencing、权限审批、执行预算和 SHA-256 验收契约治理完整任务生命周期，并已在本地完成全套离线回归和真实三引擎端到端实测。

**Q2：为什么需要多 Agent？** 单 Agent 同时承担规划、编码、测试与独立评审易出现上下文膨胀和视角盲区。多 Agent 池通过独立上下文槽位、按任务动态赋予临时角色、并行推进独立分支并在独立视角下完成测试与评审，适合可拆解的复杂工程任务；简单任务则允许 Coordinator 直接单人完成，避免不必要的编排开销。

**Q3：多 Agent、多模型、异构 Agent 有何区别？** 多 Agent 指多个逻辑执行实体；多模型指使用不同推理引擎；异构 Agent 指执行框架不同。三个 Pi + 不同模型属于前两者；AgentHub 接入原生 Claude Code、Codex 与 Pi 并通过统一 MCP / RPC 协议治理才是真正的异构多 Agent。

**Q4：整体架构？** FastAPI 接入，RunService 管理生命周期，Scheduler 与 MessageBus 负责运行时 DAG 依赖调度与写互斥，RuntimeRegistry 与 TeamSessions 统一执行接口和跨轮会话，stdio `mcp_bridge.py` / Pi Extension 接入认证 ToolBridge，SQLite 持久化状态与流式 `tool_event`，WebSocket 和 Completion Validator 负责可观测与正式交付。

**Q5：为什么不用静态写死的固定 DAG？** 静态写死 DAG 无法应对开放需求。AgentHub 采用“运行时动态 DAG”：由 Coordinator 在执行期按实际复杂度调用 `plan_tasks` 原子声明 1–8 个子任务与 `depends_on` 边（支持扇出并行和扇入汇合），既保持动态灵活性，又拥有确定性的依赖解锁、环检测与级联失败隔离。

**Q6：为什么保留 ACP？** Pi RPC 和 Claude/Codex CLI 各自依赖对应生态，ACP 是面向客户端与 Agent 的标准协议，保留为后续接入其他兼容 Agent 的标准扩展口，但不强绑定主协作链路。

**Q7：多个 Agent 如何交换文件？** 一方面可在共享工作区（写互斥）或 Git Worktree（独立分支）直接读写物理文件；另一方面通过 Artifact CAS（SHA-256 内容寻址 + 不可变 UUID 版本 + ACL）安全传递版本化快照，三引擎均可在轮中实时调用 `publish_artifact` / `read_artifact`。

**Q8：真实接入验证情况？** 已完成离线全量单元测试回归以及真实本地三引擎（Claude Code 2.1.x + Codex 0.177.x + Pi 1.2.0）端到端联调：6/6 DAG 任务成功、76 条实时 `tool_event` 落库、Claude `--resume` 与 Codex `exec resume` 均完成 2 轮会话复用，Codex 实跑 9 个单元测试通过并满足 `require_review=true` 正式验收契约。

**核心记忆：** 控制/执行平面、平等全能三引擎、运行时动态 DAG + 写互斥、stdio MCP 实时桥接、流式工具事件、跨轮会话复用、Harness 治理与诚实边界。

---

# L02 FastAPI 与异步后端

## L02.1 HTTP / ASGI / WebSocket（★★★★☆）

FastAPI 处理创建 Workspace/Run、状态查询、审批和停止等请求，Uvicorn 作为 ASGI 服务提供异步 HTTP/WS 接入。普通操作适合短 HTTP 请求，长任务由后端生命周期服务管理，执行事件通过 WebSocket 推送。项目是本地单用户服务，默认 localhost，并未实现完整多租户认证或微服务服务发现。

## L02.2 asyncio 与阻塞 I/O（★★★★★）

asyncio 是 Python 基于事件循环的协程并发机制，等待模型、管道和网络时可处理其他协程。SQLite 操作和部分文件工作是同步阻塞调用，项目通过 asyncio.to_thread 转移到线程池，避免阻塞事件循环。协程并发不等于 CPU 多核并行，实际 Agent 可由独立 OS 子进程运行。

## L02.3 RunService 与 API 解耦（★★★★☆）

RunService 统一管理 Workspace 的活动 Run、TeamSessions、Bridge 与 Scheduler 的生命周期，并处理显式停止、恢复、关闭。浏览器断开连接并不等于取消 Agent；后端持有运行状态。现有数据库与维护锁保护运行所有权，避免重复宿主接管；不宣称多节点高可用。

### 面试问答

**Q：为什么使用 FastAPI？** 便于构建 Python 异步 HTTP 和 WebSocket 接口，直接接入 asyncio 编排逻辑，减少独立服务部署开销。

**Q：asyncio 是多线程吗？** 不是。协程在 await 时让出事件循环；阻塞数据库操作用线程池处理，独立 Agent 进程则由操作系统调度。

**Q：关闭浏览器会停止 Run 吗？** 不会由连接关闭直接触发，Run 由服务端管理，客户端可重连查询；用户明确停止才进入生命周期治理。

**核心记忆：** ASGI、协程 vs 线程/进程、to_thread、后台 Run 所有权。

---

# L03 Agent Runtime 核心机制

## L03.1 Agent Loop（★★★★★）

Agent Loop 指模型根据上下文决定回复或调用工具，Runtime 执行工具并将结果加入上下文，再次调用模型直至结束。Pi、Claude Code 与 Codex 自身均内置完整的 Agent Loop 与文件/终端工具；Host 不重复造模型循环轮子，而是通过 Pi JSONL RPC 或零依赖 stdio MCP Server（`mcp_bridge.py`）把三者的工具调用统一接入 Host 的协作状态机与实时流式事件总线。

## L03.2 Session 与上下文（★★★★★）

TeamSessions 为每个逻辑 Agent 保存独立 slot 和锁。Pi 的成功轮次复用同一长生命周期 RPC 进程；工作区模式下，Claude Code 自动捕获并保存 `session_id`，同 Workspace 后续轮次通过 `--resume <session_id>` 延续真实上下文；Codex 自动捕获并保存 `thread_id`，后续轮次通过 `exec resume <thread_id>` 延续上下文（`TeamSessions.snapshot()` 统一暴露 `remote_session_id`）。若某轮失败，立即关闭并清空远端会话 ID，触发保守失败隔离，避免脏上下文污染后续任务；启用 Stage 12 成本路由时每次使用新会话。

## L03.3 JSONL RPC 与子进程（★★★★★）

JSONL 每行一个 JSON，适合长连接上逐行解析结构化消息。Pi RPC 使用 stdin 发送命令、stdout 返回响应及执行事件、stderr 排空日志；必须区分请求被接受和模型执行真正结束。子进程异常、超时或协议失败后关闭会话，不自动重放有副作用的任务。

### 面试问答

**Q：Agent Loop 与直接 API 有何区别？** Agent Loop 将模型决策、工具调用、结果反馈组织成多轮执行，直接 API 调用只是一部分。

**Q：为什么一个 Agent 需要一个 Session？** 独立上下文与串行 slot 避免并发写入同一会话造成串线，同时让不同 Agent 并发推进。

**Q：为什么 RPC 使用 JSONL？** 每行是一条完整结构化消息，可以流式读取响应和事件，不必等进程退出解析整个文件。

**Q：外部 CLI 如何实现跨轮会话复用？** Claude Code 在 `stream-json` 初始化事件中返回 `session_id`，Host 缓存在对应逻辑 Agent slot 中，同 Workspace 后续轮次自动拼接 `--resume <session_id>`；Codex 在 `thread.started` 事件中返回 `thread_id`，后续轮次切换为 `codex exec resume --json <thread_id> -`。任一轮失败立即清空 `remote_session_id`，保证不会基于损坏上下文继续执行。

**核心记忆：** Agent Loop、独立 Session、stdin/stdout/stderr、请求接受不等于完成。

---

# L04 异构 Runtime 与通信协议

## L04.1 Runtime Adapter / Registry（★★★★★）

Adapter 将各 Agent 的启动、Prompt、结果和关闭封装为统一接口；Registry 保存受信任的 Runtime 工厂与能力声明。调度器只认识逻辑 Agent 和统一 Session 接口，不需要依赖 Claude JSON、Pi RPC 或 Codex JSONL 的具体格式。注册能力是 Host 的声明，不代表实际功能已联调或具有权限。

## L04.2 Claude Code — 实时 MCP + `stream-json` + `--resume`（★★★★★）

Claude Code 是 Anthropic 的原生 Agent 框架，不等于普通 Claude API。在工作区模式（`AGENTHUB_NATIVE_CLI_WORKSPACE=1`）下，Host 为当前轮次动态生成临时 MCP 配置文件，通过 `--strict-mcp-config --mcp-config <file>` 注入本地 stdio `mcp_bridge.py`（同时开启 `ENABLE_TOOL_SEARCH=false` 并将 `ToolSearch`、`mcp__agenthub__*` 加入 `--allowedTools`），以 `-p --output-format stream-json --verbose` 逐行流式读取事件，把 `tool_use` / `tool_result` 实时归一化为 `tool_event`，捕获 `session_id` 供后续 `--resume` 复用；只读轮次通过 `--disallowedTools Bash,Edit,Write,NotebookEdit` 限制写工具。非工作区模式下仍保留无工具隔离 JSON 提议降级路径。

## L04.3 Pi — JSONL RPC + TypeScript Extension（★★★★★）

Pi 通过长生命周期 JSONL RPC 子进程运行，默认连接 DeepSeek（也可按 Profile 切换其他模型）。TypeScript Extension 注册全部 11 个协作与产物工具，并在 Pi 原生文件/终端工具执行前通过 `__approval_gate` 接受 Host 预执行审批。

## L04.4 Codex — 实时 MCP + `exec --json` + `exec resume`（★★★★★）

Codex 是 OpenAI 的原生 Agent 框架，不等于 GPT 模型别名。在工作区模式下，Host 通过内联 `-c mcp_servers.agenthub.*` 将本地 stdio `mcp_bridge.py` 注入 `codex exec --json --ignore-user-config --skip-git-repo-check`（屏蔽用户桌面全局插件与干扰 MCP），逐行读取 JSONL 中的 `thread.started`、`item.started`/`item.completed`（`command_execution` / `file_change` / `mcp_tool_call`）和 `turn.completed`，实时发射 `tool_event` 并捕获 `thread_id` 供后续 `codex exec resume --json` 复用。POSIX 下按轮次切换 `--sandbox workspace-write` / `read-only`；Windows 下在 Host 事件流层对只读轮次的 `file_change` 做硬拒绝。Codex 可直接编写代码、运行 `python -m unittest -v` 并提交正式 `review_verdict="pass"`。

## L04.5 ACP 与三类协议（★★★★☆）

ACP（Agent Client Protocol）规范客户端与兼容 Agent 的会话交互；MCP（Model Context Protocol）是标准化的工具提供方协议。AgentHub 的巧妙之处在于：**对上用统一的 Python Runtime Adapter 屏蔽 Pi JSONL RPC / Claude `stream-json` / Codex JSONL / ACP 协议差异，对下用自研零依赖 stdio MCP Server（`mcp_bridge.py`）把不同外部 CLI 的实时工具调用汇聚回同一套带 `turn_nonce` 校验的本地 HTTP `ToolBridge`**。

## L04.6 异构 Runtime 适配设计边界（★★★★☆）

AgentHub 通过独立 Session Adapter + 零依赖 stdio MCP + 统一流式事件归一化，在不引入重型桌面端或私有 App Server 依赖的前提下，实现了三种异构引擎的实时协作、流式可观测与跨轮会话复用。Windows 平台自动解包 npm `.cmd` 包装器并继承系统代理，避免 shell 拼接风险。

### 面试问答

**Q1：Adapter 有什么价值？** 屏蔽不同 Runtime 的命令、流式协议和会话复用机制，通过统一接口让调度、DAG 依赖、预算和生命周期逻辑完全复用。

**Q2：你怎么把 Claude Code 接入实时协作？** 通过 `--strict-mcp-config --mcp-config` 注入按轮次隔离凭证的本地 stdio `mcp_bridge.py`，以 `--output-format stream-json --verbose` 逐行流式解析工具事件写入 SQLite/WebSocket，并利用 `session_id` + `--resume` 实现同 Workspace 跨轮上下文复用。同时解决了 Claude Code 2.1.x 延迟加载 MCP 工具导致 `--permission-mode dontAsk` 跳过工具的问题（显式放行 `ToolSearch` 与 `ENABLE_TOOL_SEARCH=false`）。

**Q3：你怎么把 Codex 接入实时协作？** 通过 `-c mcp_servers.agenthub.*` 注入 stdio `mcp_bridge.py`，配合 `--ignore-user-config` 屏蔽桌面端插件阻塞，逐行消费 `exec --json` JSONL 归一化工具事件，并用 `thread_id` + `exec resume --json` 实现跨轮复用；同时针对 Windows 下 `--ignore-user-config` 与 `--trust`/内置沙箱冲突的问题做了平台适配与 Host 层 `file_change` 只读守卫。

**Q4：不同模型就是不同 Agent 吗？** 不是。多个 Pi 实例可以用不同模型，但它们仍使用同一 Runtime。调用原生 Claude Code、Codex 与 Pi 并通过 MCP/RPC 统一编排才是异构框架接入。

**Q5：为什么 Pi 有 RPC 还保留 ACP？** Pi RPC 只解决与 Pi 的通信，ACP 是未来兼容其他 Agent 的标准化接入选择，并非主链必需。

**Q6：三种异构引擎能复用同一套 ToolBridge 吗？** 可以。Pi 通过 TypeScript Extension、Claude Code 与 Codex 通过零依赖 stdio `mcp_bridge.py` 全部实时调用同一个本地认证 HTTP `ToolBridge`，共享 Bearer Token、轮次 `turn_nonce`、Attempt Fencing、幂等去重、Artifact ACL 与实时流式 `tool_event` 落库。

**Q7：为什么自研零依赖 stdio MCP 而不是引入重型 MCP SDK？** `mcp_bridge.py` 仅约 280 行 Python 标准库代码（JSON-RPC 2.0 over stdio），零第三方依赖、启动毫秒级、凭证仅限单轮子进程环境变量注入，彻底避免依赖冲突与跨轮凭据泄露。

**核心记忆：** 异构原生 Runtime；Adapter + Registry；零依赖 stdio MCP (`mcp_bridge.py`)；`stream-json` / Codex JSONL / Pi RPC 统一流式 `tool_event`；`--resume` / `exec resume` 跨轮复用。

---

# L05 多 Agent 消息驱动协作

## L05.1 持久化消息总线（★★★★★）

消息总线以 SQLite 为权威 Inbox，消息记录发送者、接收者、Run、Request ID 和因果父消息等。delegate_task / send_message 创建可执行工作，notify 仅持久化通知，不会触发模型推理。消息与任务的创建在事务中完成，降低重复消息、丢失任务以及状态不一致的风险。

## L05.2 动态委托与因果顺序（★★★★★）

Agent 完成当前工作后通过委托创建后续任务，Scheduler 只领取父任务成功的子任务。这样允许在运行时根据需要形成设计—实现—审核—修复链，而不是预先构建全部节点。Agent 不应轮询其他 Agent 或等待未满足的依赖；由 Host 调度后续任务。

## L05.3 跨 Runtime 统一消息与运行时 DAG（★★★★★）

工作区模式下，Pi 通过 Extension、Claude Code 与 Codex 通过 stdio MCP 全部**轮中实时**调用 `plan_tasks` / `delegate_task` / `send_message` / `update_task_note` / `complete_task`（非工作区隔离模式下保留批式 JSON 提议降级路径）。所有调用最终都进入同一套 SQLite 写事务、环检测（Cycle Detection）、`turn_nonce` + Attempt 校验与消息预算限制，不因 Runtime 协议不同而改写核心调度逻辑。

### 面试问答

**Q：为什么不让多个 Agent 直接互发 HTTP？** 将协作交给 Host 和持久化总线可集中管理身份、因果关系、幂等和失败状态，减少对短暂连接的依赖。

**Q：send_message 和 notify 的区别？** 前者创建执行任务，后者仅保存信息，避免每条通知都触发昂贵模型调用。

**Q：如何避免先审核后实现？** 因果父任务成功后才领取子任务；Developer 完成产物并委托 Reviewer，不让 Reviewer 主动等待或轮询。

**Q：任务委托如何跨 Runtime？** Host 将不同接口输出归一化为业务委托动作并经同一 SQLite 消息事务入队，不要求三种 Runtime 使用相同协议。

**核心记忆：** Inbox、动态委托、父任务成功、notify 不激活、消息预算。

---

# L06 多 Agent 并发任务调度

## L06.1 Scheduler 与原子领取（★★★★★）

Scheduler 遍历符合条件的 Agent，基于 SQLite 写事务检查 Task 为 queued、Run 未停止、逻辑 Agent 未被占用，再更新为 running 并创建 Attempt。多项检查和状态更新在同一事务完成，避免两个执行者同时获得同一任务。原子领取是解决竞争条件，不是简单等于防止死锁。

## L06.2 协程并发、会话串行与写互斥（★★★★★）

Scheduler 使用 asyncio Task 并发驱动多个独立 Agent，通过 `AGENTHUB_MAX_PARALLEL`（`dynamic-pool` 默认 3）控制并发上限；同一 Agent 由 slot 锁串行保护。为了在共享工作区并发下避免覆盖冲突，Scheduler 在领取阶段内置**写互斥保护**：多个 `mode="read"` 任务可同时并行执行，而 `mode="write"` 任务在共享目录模式下同一时刻只允许一个写者领取；开启 Git Worktree 隔离后则允许多个 `write` 任务在各自独立分支并行执行。

## L06.3 任务失败与调度回收（★★★★☆）

调度器等待 FIRST_COMPLETED，根据数据库真实状态与 `task_dependencies` 依赖边继续解锁下游任务；遇到未由本调度器拥有的 running Attempt，不直接抢占，进入恢复流程。上游依赖失败时仅级联取消下游扇入任务并隔离异常 Agent，独立有效分支继续推进；所有 Task 终态后计算 Run 状态与验收契约。

### 面试问答

**Q：如何实现并行？** asyncio 并发管理多个独立 Agent 进程，以 `max_parallel` 限制活跃任务；每个 Agent 独立锁保护会话，并结合 `task_dependencies` 解锁无前驱分支。

**Q：为什么原子领取？** 防止多个执行者检查时都看见 queued，在 SQLite 写事务内原子检查队列状态、依赖全部成功、写锁及并发槽位并更新为 running，确保逻辑执行权唯一。

**Q：共享目录下多个 Agent 并行写文件怎么防冲突？** 通过任务级 `mode="read"|"write"` 元数据在共享目录下强制串行化写任务（只读任务继续并发）；若需多 Agent 同时写代码，可开启 Git Worktree 独立目录与分支再显式合并。

**Q：旧 running Task 能直接重新执行吗？** 不能，可能已有文件或消息副作用，先判断所有权、停止及恢复条件。

**核心记忆：** queued→running、SQLite 事务、slot 锁、max_parallel、FIRST_COMPLETED。

---

# L07 SQLite 与任务一致性

## L07.1 SQLite / 事务 / WAL（★★★★★）

SQLite 是嵌入式数据库，本地部署无需独立服务。事务将消息、任务状态、Attempt 和事件等关联更新作为原子操作。WAL 可让读事务和写事务较好并发，但通常仍只有一个写者；BEGIN IMMEDIATE 提前获得写事务，适用于短时间内的状态检查与更新。SQLite 不适合直接宣称跨机器高并发共享调度。

## L07.2 幂等与 Request ID（★★★★★）

网络超时不等于事务未提交，重复请求可能产生重复消息。项目用 Run/request、Task/Attempt/tool call 等唯一键识别重复业务请求，相同请求返回已有结果，参数冲突拒绝。幂等不是模型执行 exactly-once，外部副作用可能已发生。

## L07.3 Attempt Fencing（★★★★★）

每次领取生成新 Attempt，所有受控状态提交必须匹配当前 running 任务和 Attempt。旧进程即便在停止或恢复后返回，也不能覆盖新状态。数据库屏障可保护 Host 持久化操作，不自动撤销已发生的文件写入或外部请求。

### 面试问答

**Q：为什么 SQLite 而非 MySQL？** 当前本地单用户，SQLite 支持事务和唯一约束，降低部署成本；多宿主可考虑服务数据库与分布式协调。

**Q：WAL 有什么用？** 将写入先记录到日志并支持读写并发，改善读写冲突，但不意味着多写者无锁并行。

**Q：什么是幂等？** 同一逻辑请求重复提交不产生重复的持久化业务结果，依靠唯一键和事务保证。

**Q：Attempt Fencing 与锁的区别？** 锁主要防止同时获得执行权；Fencing 在结果提交时拒绝过期执行者，防止失效 Attempt 覆盖有效状态。

**核心记忆：** SQLite 单写者、BEGIN IMMEDIATE、Request ID、唯一键、Attempt、外部副作用边界。

---

# L08 Harness 安全与资源治理

## L08.1 ToolBridge 与身份（★★★★★）

ToolBridge 为每个逻辑 Agent 生成独立桥接 Bearer Token，绑定活动 Task、Attempt 与每轮轮换的 `turn_nonce`，拒绝错误身份、过期代次与已停止 Run。Pi 通过 Extension 传入该凭证；Claude Code 与 Codex 在工作区模式下由 Host 将凭证仅注入单轮短生命周期的 stdio `mcp_bridge.py` 子进程环境中（非工作区隔离模式不注入 token，由 Host 回调代提交）。无论哪类 Runtime，模型输出文本本身永远不是权限凭证。

## L08.2 RBAC、Allow / Ask / Deny 与跨引擎边界（★★★★★）

ApprovalManager 根据 Workspace/Strict 模式、路径、命令与角色决定允许、询问或拒绝；审批与具体 Attempt、tool call、参数绑定，具备过期与一次性消费约束，Run 级授权也仅限规范化 `unittest` 命令。需诚实区分权限深度：Pi 原生工具走预执行审批钩子；Claude Code 通过 `--allowedTools`/`--disallowedTools` 控制读写工具集；Codex 通过沙箱（POSIX）和 Host 事件流 `file_change` 只读拦截约束写操作，外部 CLI 均不宣称 OS 级强沙箱。

## L08.3 Execution Budget（★★★★★）

Host 使用单调时钟管理 active turn、hard wall、单工具超时和审批等待。合法审批期间可暂停活跃时间，但不能暂停硬墙钟限制，也不能靠模型事件伪造审批。三引擎的实时流式 `tool_execution_start/end` 均接入 `TurnBudget` 计时；超时后中止子进程并记录实际预算数据。时间预算不是美元硬上限。

### 面试问答

**Q：Harness 与 Agent 本身的区别？** Agent 负责自主推理和工具选择，Harness 在模型外用确定性逻辑约束权限、资源和状态。

**Q：如何证明消息来自指定 Agent？** Host 为受控 Session 生成凭证，并绑定活动任务与 Attempt nonce，模型不能仅靠自称角色获得授权。

**Q：审批如何防止重复使用？** 将审批绑定具体调用、参数、Attempt 和有效期，一次性消费，失效任务无法使用旧审批。

**Q：为什么区分 active 和 wall 时间？** 人工审批等待不应全计入模型活跃耗时，但任务整体仍必须有硬结束上限，防止无限等待。

**Q：外部 CLI 与 Pi 的安全控制有何差异？** Host 协作与产物层治理（Token、轮次 `turn_nonce`、Attempt Fencing、ACL、实时 `tool_event` 审计）三者完全一致；但在原生文件/终端工具层，Pi 具备预执行人工审批钩子，Claude Code 依赖 CLI 工具白名单，Codex 依赖沙箱与 Host 只读事件拦截，均非 OS 级硬沙箱。

**核心记忆：** token/nonce、RBAC、一次性审批、active/wall、非沙箱。

---

# L09 Git Worktree 与并发文件治理

## L09.1 Git Worktree（★★★★☆）

同一个 Git 仓库可以通过 Worktree 维护多个独立工作目录和分支，共享 Git 对象库。项目支持为 Agent 配置独立目录，减少多个 Agent 编辑同一物理文件的覆盖冲突；默认仍共享目录。隔离不等于自动合并，多个分支编辑相同逻辑仍可能冲突。

## L09.2 文件归属与显式集成（★★★★☆）

项目具有维护与集成操作机制，在安全的生命周期阶段配置范围和同步成果。合并要检查目标分支、文件所有权和工作区状态，不能让任意模型自行覆盖其他 Agent 的文件。Stage 13 外部 CLI 的临时目录是为了限制原型输入面，不是它们的完整 Worktree 开发支持。

### 面试问答

**Q：为什么不用共享目录就够了？** 共享目录简单，但并发修改同一文件易覆盖；Worktree 提供独立文件视图，使协作产物可在明确流程中集成。

**Q：Worktree 等同于 Docker 沙箱吗？** 不是，它是 Git 工作目录隔离，无法阻止 Agent 读取机器其他文件。

**Q：为什么还需要 Artifact？** Worktree 解决工作目录隔离，Artifact 解决跨 Agent 的稳定产物版本与受控交接。

**核心记忆：** Git 对象共享、独立目录/分支、显式集成、不等于沙箱。

---

# L10 Artifact 与上下文工程

## L10.1 CAS、不可变版本、ACL（★★★★★）

CAS 通过 SHA-256 标识内容，SQLite 分开保存内容 blob 和逻辑 Artifact 版本。发布时记录 Run、生产者、Task、Attempt、接收者、摘要和来源，版本使用 UUID。相同内容可复用 blob，逻辑版本仍独立；原文件修改不影响已经发布的快照。ACL 限制可读取版本的角色实例，不让模型通过猜测 ID 访问其他产物。

## L10.2 按需读取与跨 Runtime 共享（★★★★★）

三引擎均可在轮中按需调用 `list_artifacts` 与分页 `read_artifact`（Pi 走 Extension，Claude Code / Codex 走 stdio MCP），减少不必要的上下文注入；同时也能通过 `publish_artifact` 实时发布不可变版本给显式接收者。在非工作区严格隔离模式下，保留 Host 有界预取注入机制作为降级路径。

## L10.3 内容完整性与交付差别（★★★★☆）

读取时检查摘要和内容，发布版本不可变；引用相同摘要可确认观察的内容一致，但不能证明内容正确、无提示注入或没有秘密。文本快照存在与用户工作区要求的实际文件存在是两个条件，Completion Validator 的 required_artifacts 针对物理文件。

### 面试问答

**Q：为什么不用聊天消息传整个文件？** 会增加 Token、破坏格式或版本稳定性；Artifact 保存可引用版本，按授权读取所需内容。

**Q：SHA-256 和 UUID 分别做什么？** SHA-256 标识内容、用于完整性与去重；UUID 标识逻辑产物版本、来源和访问权限。

**Q：如何跨 Runtime 传文件？** 工作区模式下三引擎共享受控文件目录（写互斥/Worktree），同时都能通过 MCP/Extension 实时调用 `publish_artifact` 与分页 `read_artifact` 交换带 SHA-256 与 ACL 的不可变快照；所有元数据与访问控制均经 SQLite 持久化校验。

**Q：摘要一致是不是证明代码正确？** 不是，只能说明观察的字节一致；代码质量还需要真正的测试或有效审核。

**核心记忆：** 内容寻址、不可变 UUID、ACL、分页/有界预取、文本快照 vs 实际文件。

---

# L11 成本感知动态调度

## L11.1 Capability 与 Model Profile（★★★★★）

Stage 12 由 Host 注册逻辑 Agent 能力标签、允许模型、最低 tier 与模型 Profile。委托可按 capability 而非固定 ID 请求，Host 根据匹配能力、负载和成本筛选接收者。能力标签不授予工具权限，也不代表实测模型排名；模型候选仍受 Agent 固定 Runtime/provider 和模型白名单限制。

## L11.2 预算预留与 Usage Settlement（★★★★★）

根据完整 Prompt 的 UTF-8 字节数和额外开销保守估计输入量，结合输出估计、缓存单价和模型单价换算整数 micro-USD。领取时使用 SQLite 写事务检查 Run 剩余预算、模型并发和 active Attempt，原子预留；结束后用报告的 Token Usage 结算。缺失 usage 标记 unknown 并保留预算占用，拒绝同 Run 后续新准入。估计不是 tokenizer，报告用量乘单价也不是供应商实际账单。

## L11.3 异构 CLI 的成本账本边界（★★★★★）

Stage 12 成本路由账本已完整覆盖 Pi / Managed ACP 路径；而 Claude Code 与 Codex 原生 CLI 存在官方订阅制、多轮内部子工具调用及不同缓存计费口径，目前暂未接入统一微美元硬账本（二者配置互斥）。面试时如实说明该边界，反而能体现对真实计费一致性的严谨态度。

### 面试问答

**Q：如何按能力调度？** 注册 Agent 与模型的能力，筛选符合条件的候选，在事务内根据负载和估计成本选择接收者，领取时再检查预算。

**Q：如何避免并发超预算？** 在同一写事务检查余额与并发并插入唯一预留记录，防止两次同时读取同一可用预算。

**Q：能保证实际消费不超预算吗？** 不能，实际多轮调用、工具返回和供应商计量可能超估计；预算只是准入与审计，不能撤销已发生费用。

**Q：Claude Code 和 Codex 也已接入成本路由吗？** 没有。外部原生 CLI usage 未真实验证，混合运行与 Stage 12 账本互斥；已实现的路由能力仍在 Pi/Managed ACP 基线中。

**核心记忆：** Capability、Profile、原子 reserve、settle/unknown、估计非硬上限、混合 CLI 未结算。

---

# L12 生命周期治理与可靠性

## L12.1 Run / Task / Attempt 状态机（★★★★★）

Run 是业务执行范围，Task 表示待处理任务，Attempt 区分执行代次。原子领取从 queued 进入 running，结束后进入 succeeded / failed / interrupted / cancelled 等终态，最终根据所有任务与验收契约派生 Run 状态。模型返回文本不直接更新数据库权威状态。

## L12.2 停止屏障与超时（★★★★★）

停止请求必须持久化，后续领取和受控提交均检查停止状态，避免进程重启后任务继续推进。取消 asyncio Task 或关闭进程只是执行层操作，还需数据库屏障。新 CLI 原型使用超时和子进程清理，POSIX 尝试终止进程组，Windows 仅直接子进程清理路径，完整子孙进程隔离需进一步验证。

## L12.3 故障隔离与保守恢复（★★★★★）

失败任务的因果子任务及失效接收者不应继续执行，独立有效分支可继续；未确认副作用的异常通过保守停止与显式恢复处理。重启后不自动重放旧模型任务，避免重复写文件、消息和付费请求。可由用户显式开启新 Run，但不声称任意状态无损恢复。

### 面试问答

**Q：任务失败后为什么不直接重试？** Agent 有副作用，失败可能发生在动作已经提交之后，盲目重试可能重复修改和收费。

**Q：停止屏障有什么意义？** 停止状态写入数据库，重启后仍阻止新领取和受控提交，比仅取消协程可靠。

**Q：失败一定要取消整个团队吗？** 不一定。根据因果关系隔离后继和异常 Agent，未受影响的独立分支可以继续；不确定副作用时保守停止。

**Q：外部 CLI 进程终止是否已经完整验证？** 未真实联调，尤其 Windows 的子孙进程治理需要补充，不能宣称操作系统级强隔离。

**核心记忆：** 状态机、持久化停止、fencing、因果隔离、显式恢复。

---

# L13 可观测性与结果交付

## L13.1 持久化事件、流式工具审计与 WebSocket（★★★★★）

任务、消息、预算、审批、产物以及三引擎统一的流式 `tool_event`（Pi RPC + Claude `stream-json` + Codex JSONL）全部按自增序号写入 SQLite `events` 表。前端通过 WebSocket 实时消费，断线重连携带 `last_seq` 补发持久化历史，并将实时动态角色标签、绿色虚线 DAG 依赖边与 `TOOL ACTIVITY` 面板同步呈现。

## L13.2 Completion Validator（★★★★★）

运行结束不等于业务交付成功。配置验收契约后，Host 确定性核对必要 Agent 参与、物理文件存在及 SHA-256 摘要、以及有效的 `review_verdict="pass"` 声明；若评审后任一物理文件发生修改，摘要失配会自动使旧声明失效。在 `dynamic-pool` 多全能 Agent 池下，校验器自动定位最近提交评审声明的评审者，确保其后续无失败记录且全部目标文件摘要一致。

## L13.3 完成的证据边界（★★★★☆）

参与、文件存在与摘要一致属于确定性工程校验，而非形式化语义正确性证明；结合 Codex/Pi 在评审轮实跑 `python -m unittest -v` 再提交绑定 SHA-256 的 `review_verdict="pass"`，可把静态意见升级为带测试实证的交付门禁。

### 面试问答

**Q：WebSocket 断线如何恢复？** 持久化事件带自增序号，重连提交最后消费位置 `last_seq`，按游标补发后续事件并刷新视图，不依赖浏览器内存。

**Q：Agent 说任务完成为什么还要验收？** 模型可能误报或漏改文件，系统需要确定性检查参与 Agent、物理文件 SHA-256 和评审声明。

**Q：动态池下多个 Agent 都能评审，如何防止后续任务静默篡改已评审文件？** `complete_task` 提交 `review_verdict="pass"` 时 Host 会即时计算所有 `required_artifacts` 的 SHA-256 绑定在评审记录中；Run 结算时若任一文件被后续任务改动，摘要比对立即不匹配并判定 `incomplete`。

**核心记忆：** Event cursor、三引擎流式 `tool_event`、SHA-256 绑定 `review_verdict`、动态池验收门禁。

---

# L14 系统评估与综合面试

## L14.1 离线回归与真实三引擎实测（★★★★★）

- **离线自动化测试**：覆盖 SQLite 事务、Attempt Fencing、多依赖 DAG 与写互斥、真实 stdio `mcp_bridge.py` 进程与过期 `turn_nonce` 拦截、Claude/Codex 流式工具事件归一化、Mock CLI 两轮 MCP + `--resume`/`exec resume` 复用、审批预算、Artifact CAS/ACL、Worktree 集成、成本路由与 WebSocket 重放。
- **真实三引擎端到端联调（2026-12-15）**：在本地 Windows 环境使用真实 Claude Code 2.1.x + Codex 0.177.x + Pi 1.2.0 跑通 `dynamic-pool` 完整 DAG 任务：
  - 6/6 Tasks 全部 `succeeded`（耗时 202.6s），`acceptance.status = passed`（Codex 只读评审轮实跑 `python -m unittest -v` 9/9 通过并提交 SHA-256 绑定 `review_verdict="pass"`）；
  - SQLite 实时落库 76 条归一化 `tool_event`（Claude 10 条 / Codex 42 条 / Pi 24 条）；
  - Claude Code（`--resume`）与 Codex（`exec resume`）均完成 2 轮真实跨轮会话复用。

## L14.2 简历与三分钟介绍（★★★★★）

**三分钟项目介绍（可直接背）：** AgentHub 是我设计实现的动态多 Agent 编排与协作平台，以 Python FastAPI/asyncio 为控制平面、以 Claude Code / Codex / Pi 三种异构原生 Agent 引擎为执行平面。为了打破固定角色孤岛，我设计了基于运行时多依赖 DAG（`plan_tasks` + `depends_on`）的动态多 Agent 池：Coordinator 根据任务复杂度动态拆分子任务、赋予每任务临时角色并通过空闲优先策略负载均衡，配合共享目录写互斥与可选 Git Worktree 隔离防止并发覆盖。在底层异构接入上，我自研了零依赖 stdio MCP Server（`mcp_bridge.py`），把 Claude Code 和 Codex 轮中实时接入带 Bearer Token 和轮次 `turn_nonce` 的本地 `ToolBridge`，实现了三引擎统一的流式工具事件归一化（实时写入 SQLite 并通过 WebSocket 游标推送前端）以及 Claude `--resume` / Codex `exec resume` 跨轮会话复用。可靠性方面，基于 SQLite 写事务实现了原子领取、Request ID 幂等、Attempt Fencing、停止屏障、失败分支隔离、审批预算和 SHA-256 绑定交付验收，并完成了全量离线单元测试和真实三引擎端到端联调验证。

**简历要点（可直接复用）：**
- 设计并实现异构多 Agent 动态编排控制平面（Python / FastAPI / asyncio / SQLite WAL），支持运行时多依赖 DAG 拆解（`depends_on` 扇出/扇入）、每任务动态角色分配、共享目录写互斥与可选 Git Worktree 并行隔离；
- 自研零依赖 stdio MCP Server（JSON-RPC 2.0），将 Claude Code、Codex 与 Pi 统一接入带 Bearer Token + 轮次 `turn_nonce` 的本地 `ToolBridge`，落地三引擎实时流式工具事件归一化与 `--resume` / `exec resume` 跨轮会话复用；
- 构建确定性 Harness 治理体系（原子领取、Request ID 幂等、Attempt Fencing、停止屏障、失败隔离、一次性参数绑定审批、执行预算、Artifact CAS/ACL 与 SHA-256 验收契约），通过 160+ 离线单元测试及真实三引擎端到端联调（6/6 DAG 任务成功、76 条流式工具事件、正式单测验收通过）。

### 综合面试问答

**Q：项目最难的地方是什么？** 多 Agent 的难点不在调模型 API，而在确定性状态与并发治理：一是跨异构引擎的协议统一（用零依赖 stdio MCP + 流式事件归一化 + 会话复用抹平 Claude Code / Codex / Pi 差异，并踩坑解决了 Claude Code 2.x 延迟工具加载和 Windows Codex 沙箱冲突）；二是并发与异常场景下的状态一致性（Attempt Fencing 阻止过期进程提交、共享目录写互斥、停止屏障与 SHA-256 防篡改验收）。

**Q：真实联调踩过哪些印象深刻的坑？** 举两个真实案例：（1）Claude Code 2.1.x 默认把 MCP 工具当延迟加载（deferred tools），在 `--permission-mode dontAsk` 下因未放行 `ToolSearch` 导致模型跳过 MCP 工具，通过抓包 `stream-json` 定位后，注入 `ENABLE_TOOL_SEARCH=false` 并放行 `ToolSearch` 彻底解决；（2）Codex 0.177.x 在 Windows 下 `--ignore-user-config` 与 `--trust` 冲突且内置沙箱阻断 `CreateProcess`，导致只读评审轮连 MCP 与 `unittest` 都无法启动，通过平台参数适配 + Host 事件流层 `file_change` 硬拦截，兼顾了只读安全与 Windows 实跑验证。

**Q：下一步演进方向？** 第一，接入 Windows Job Object 强化子孙进程回收与容器级沙箱隔离；第二，把 Claude Code / Codex 的实际 Token/缓存用量归一化接入 Stage 12 成本账本，实现跨异构引擎的统一成本治理；第三，若扩展到多用户场景，将 SQLite 迁移为 PostgreSQL + 分布式队列。

**核心记忆：** 异构三引擎实测、零依赖 stdio MCP、流式 `tool_event`、跨轮复用、动态 DAG + 写互斥、Attempt Fencing、真实踩坑案例与诚实边界。

---

## 延伸阅读

本仓库 `docs/ARCHITECTURE.md`、`docs/STAGE09.md` 至 `docs/STAGE13.md`、`docs/NATIVE_CLI_SETUP.md`、`docs/technical/README.md`；以及供应商官方文档 <https://code.claude.com/docs/en/cli-reference>、<https://developers.openai.com/codex/cli/reference>。
