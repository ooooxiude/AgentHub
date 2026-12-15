# AgentHub 项目系统学习与面试指南（Stage 13 理论与离线实现版）

> 学习目标：面向 AI Agent / Harness / 后端开发实习面试，讲清楚本项目是什么、如何实现、为什么设计以及实际边界。所有内容按完整大章节学习，不要求背源码。**本指南是新整理的替代版**：从此前讨论找回 L01—L14 大标题；L01 沿用已有八个小节。未找到原始 AgentHub 学习 Markdown 的完整副本，其他小节按实际项目的技术文档重建，不能声称逐字保留原目录。
>
> 证据边界：Stage 12 的历史记录为原项目提供的 Pi/DeepSeek 与 Managed ACP 测试证据。Stage 13 新增 Claude Code 和 Codex 原生 CLI 适配原型，使用合成 CLI 输出做离线协作测试；真实两种 CLI、认证、供应商模型和实际费用均未验证。后续学习可讲设计与代码结构，但不可把理论链路说成实测。ACP 保留为可选协议，不是主业务第四个角色。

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

AgentHub 是一个以 Python Host 为控制平面、以独立 Agent Runtime 为执行平面的消息驱动式多 Agent 协作平台。系统通过消息委托、异步任务调度、文件产物传递以及 Harness 生命周期治理，组织多个 Agent 完成复杂任务。Stage 13 选择 Claude Code 承担 Architect（架构设计），Pi + DeepSeek 承担 Developer（开发实现），Codex 承担 Reviewer（静态审核）。默认运行配置仍保留已验证的三 Pi 基线；新增混合团队是实验性 opt-in。

多 Agent 不等于多模型。Agent 是逻辑执行者，Model 是推理引擎，Runtime 是驱动模型和工具的框架。三个 Pi 实例也构成多 Agent；分别配置不同模型则是同一框架下多模型协作。Stage 13 的差异是新增两个原生 Agent CLI 适配路径，而不是把 Claude 和 GPT API 配置包装成异构框架。角色与运行时在原理上并非强绑定，当前映射是为了明确分工并降低开发复杂度。

## L01.2 整体架构与组件职责（★★★★★）

前端静态 Web Workspace 通过 FastAPI 创建任务、查询状态和发送停止请求，WebSocket 负责事件推送。RunService 管理运行生命周期，Scheduler 从 SQLite 中领取符合条件的任务，MessageBus 保存 Agent 间的持久化消息，TeamSessions 管理每个 Agent 的执行槽和 Runtime。ToolBridge 负责 Host 控制的协作操作，Artifact Registry 负责不可变文本产物，Completion Validator 负责交付条件核对。

```mermaid
flowchart TD
    UI[Web Workspace] <-->|HTTP / WebSocket| API[FastAPI]
    API --> H[RunService / Scheduler]
    H <--> M[MessageBus / SQLite]
    H --> T[TeamSessions / RuntimeRegistry]
    T --> A[Claude Code - Architect]
    T --> D[Pi - Developer]
    T --> R[Codex - Reviewer]
    T -. optional .-> ACP[ACP Runtime]
    A --> V[Host JSON action adapter]
    R --> V
    V --> B[ToolBridge]
    D --> B
    B --> M
    B --> F[Artifact CAS / ACL]
    H --> C[Completion Validator]
```

控制平面负责谁执行、何时执行、允许哪些 Host 操作及状态如何提交；执行平面负责 Agent 推理与任务处理。将两者解耦后，新增 Runtime 主要扩展适配器，而不是重写消息总线与调度器。注意外部 CLI 的原生工具不等于 Pi 原生工具，不能声称所有框架已有同级审批能力。

## L01.3 技术选型及设计取舍（★★★★☆）

| 技术 | 项目用途 |
|---|---|
| Python / asyncio | I/O 密集型异步调度、子进程管理 |
| FastAPI / WebSocket | HTTP 请求与持久化事件推送 |
| SQLite | 本地任务、消息、事务、预算及状态 |
| Pi / JSONL RPC | 主要开发执行 Runtime、可复用会话 |
| Claude Code CLI / Codex exec | 新增的原生 Agent 非交互适配（未实联） |
| ACP | 未来接入符合协议的其他 Agent |
| TypeScript Extension | Pi 协作工具桥接、原生工具审批 |
| Git Worktree / SHA-256 | 可选工作目录隔离、Artifact 内容摘要 |

项目通过独立 Runtime Adapter 和工作空间解耦不同 Agent 引擎，采用轻量 CLI 适配以控制工程规模与部署复杂度。

## L01.4 多 Agent 角色与协作模式（★★★★★）

Architect 负责设计和委托；Developer 负责读取设计、修改代码、发布产物并请求审核；Reviewer 根据授权代码快照产生静态意见。Stage 13 外部角色仅处理文本和结构化动作提议，真正的代码文件操作仍由 Pi 执行。消息驱动使任务链在执行中动态产生，而非事先构造固定 DAG。子任务只有在因果父任务成功后才能被领取；系统不是通用 DAG 依赖求解器。通知只作为上下文，不激活 Agent。

## L01.5 多 Agent 任务完整执行链路（★★★★★）

用户提交 Run，Host 持久化根消息与 Task，Scheduler 原子领取 Architect。Claude Code 非交互执行生成 JSON 设计、委托提议；Host 校验后发布 design.md 文本 Artifact，再创建 Developer Task。Pi 通过协作工具读取授权设计、生成 solution.py、发布文件快照并委托 Reviewer。Host 向 Codex 注入授权快照，Codex 返回静态审核结果及 review.md 文本提议，Host 完成存储和状态提交。最后 Completion Validator 检查参与角色、指定物理文件等条件，WebSocket 展示事件。此为 Stage 13 设计及离线 fixture 链路，不是已跑通的真实模型实验。

Workspace 是工作空间，Run 是一次用户任务，Task 是分配给单个 Agent 的工作，Attempt 是一次具体执行尝试。逻辑 Agent 和 Runtime 配置保存在 Workspace 中；既有 Workspace 不会自动随默认配置变化。

## L01.6 多 Agent 通信与文件传递（★★★★★）

Pi 通过 TypeScript Extension 调用 ToolBridge；Claude Code / Codex 原型只返回 JSON 动作提议，由 Host 执行经过身份和 Attempt 校验的消息与 Artifact 操作。外部 CLI 不持有桥接 token；它不是实时 function calling 或完整 MCP 接入。文件产物以 SHA-256 内容摘要和不可变 UUID 版本表示，消息传递引用，消费者按 ACL 读取授权快照。项目还可用 Git Worktree 隔离 Agent 文件，但默认共享目录，集成需显式进行。

## L01.7 Harness 与多 Agent 执行治理（★★★★★）

Harness 是包围 Agent 的确定性工程控制。项目在 Host 层实现任务事务、执行时间预算、审批、幂等、Attempt Fencing、停止屏障、失败隔离以及交付检查。Pi 的原生读写与终端工具通过审批扩展受控；外部 CLI 原型仅有 Host 协作动作治理，不能获得同等原生工具安全保证。静态 Codex Reviewer 不能提交正式通过声明，也不声称运行测试。

## L01.8 项目核心技术亮点与设计边界（★★★★★）

重点介绍消息驱动协作、统一 Runtime 接口、SQLite 原子一致性、Artifact 文件传递、成本路由及 Harness。Stage 12 成本路由在已支持的 Pi/Managed ACP 路径使用，Stage 13 混合 CLI 不与 Stage 12 cost ledger 同时启用（真实用量未归一化）。真实 Claude Code / Codex 尚未联调；不能报告节省比例或真实端到端成功率。目标是本地单用户工程，不是分布式多租户生产平台。

### L01 面试问答

**Q1：介绍项目。** AgentHub 是一个基于 Python Host 和 Pi Harness 的消息驱动多 Agent 协作平台，使用持久化消息总线和异步调度器组织角色分工，结合 Artifact、SQLite 事务、权限审批、执行预算、Attempt Fencing 和交付验证治理任务。进一步设计并编写 Claude Code / Codex 原生 CLI Adapter 原型，保留 ACP 供后续扩展。新增两种 Runtime 仅完成离线模拟交接，未开展付费真实联调。

**Q2：为什么需要多 Agent？** 单 Agent 承担规划、编码、验证全部职责。多 Agent 可独立配置角色和上下文，按需委托任务与共享成果，更适合可拆分复杂工作。但额外通信和模型调用可能提高成本，因此不强制所有工作使用多 Agent。

**Q3：多 Agent、多模型、异构 Agent 有何区别？** 多 Agent 指多个逻辑执行实体；多模型指使用不同推理引擎；异构 Agent 指执行框架不同。三个 Pi + 不同模型属于前两者，不等于 Claude Code/Codex 原生接入。

**Q4：整体架构？** FastAPI 接入，RunService 管理生命周期，Scheduler 与 MessageBus 协调任务，RuntimeRegistry 与 TeamSessions 统一执行接口，ToolBridge/Artifact 管理协作，SQLite 持久化状态，WebSocket 和 Completion Validator 负责观察与交付。

**Q5：为什么不用固定 DAG？** 自主 Agent 的下一步任务依赖当前结果，预定义全部节点可能限制灵活性。项目在运行时生成委托消息和 Task，并通过父任务成功条件保证因果顺序；不把动态消息链声称为通用 DAG 引擎。

**Q6：为什么保留 ACP？** Pi RPC 已满足 Pi Agent 调用，但属于框架专用接口。ACP 是客户端与 Agent 的标准通信协议，未来兼容其他 Agent 时可选择 ACP，无需让所有框架都使用同一协议。ACP 不负责模型路由或多 Agent 调度。

**Q7：多个 Agent 如何交换文件？** 发布内容快照到 Artifact CAS，使用不可变 UUID 版本和 ACL 控制读取，通过消息传递引用。Pi 可发布文件快照，新增外部 CLI 原型由 Host 注入有限授权文本并保存返回的文本产物，不直接访问共享文件目录。

**Q8：真实接入验证情况？** Pi/DeepSeek 与 Managed ACP 有既有测试记录；Claude Code 与 Codex 新增适配代码通过合成输出测试与 Host 交接验证。由于成本没有真实模型/CLI 联调，不宣称真实完成三个框架协作或成本优化结果。

**核心记忆：** 控制/执行平面、三角色与框架、动态委托、Runtime Adapter、Artifact、Harness、真实与离线边界。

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

Agent Loop 指模型根据上下文决定回复或调用工具，Runtime 执行工具并将结果加入上下文，再次调用模型直至结束。Pi 提供该循环及文件/终端工具；Host 并不直接实现每次模型工具调用，而是通过 Pi RPC 接收事件和自定义 Extension 执行协作操作。Claude Code / Codex 自身也是 Agent 框架，但当前适配原型有意限制为文本角色，不等于接入全部原生能力。

## L03.2 Session 与上下文（★★★★★）

TeamSessions 为每个逻辑 Agent 保存独立 slot 和锁。Pi 的成功轮次可复用同一进程内会话，首次 Prompt 注入角色，失败会关闭 Session。启用 Stage 12 成本路由时每次使用新会话，重新注入持久化任务与产物信息。Stage 13 CLI 每轮新进程，无历史恢复，每轮重新注入角色。逻辑 Session ID 并不保证供应商内部历史可恢复。

## L03.3 JSONL RPC 与子进程（★★★★★）

JSONL 每行一个 JSON，适合长连接上逐行解析结构化消息。Pi RPC 使用 stdin 发送命令、stdout 返回响应及执行事件、stderr 排空日志；必须区分请求被接受和模型执行真正结束。子进程异常、超时或协议失败后关闭会话，不自动重放有副作用的任务。

### 面试问答

**Q：Agent Loop 与直接 API 有何区别？** Agent Loop 将模型决策、工具调用、结果反馈组织成多轮执行，直接 API 调用只是一部分。

**Q：为什么一个 Agent 需要一个 Session？** 独立上下文与串行 slot 避免并发写入同一会话造成串线，同时让不同 Agent 并发推进。

**Q：为什么 RPC 使用 JSONL？** 每行是一条完整结构化消息，可以流式读取响应和事件，不必等进程退出解析整个文件。

**Q：为什么外部 CLI 不复用会话？** 初期采用单轮非交互接口，降低协议复杂度；历史仅通过持久化消息和 Artifact 显式传入，避免声称已支持外部 resume。

**核心记忆：** Agent Loop、独立 Session、stdin/stdout/stderr、请求接受不等于完成。

---

# L04 异构 Runtime 与通信协议

## L04.1 Runtime Adapter / Registry（★★★★★）

Adapter 将各 Agent 的启动、Prompt、结果和关闭封装为统一接口；Registry 保存受信任的 Runtime 工厂与能力声明。调度器只认识逻辑 Agent 和统一 Session 接口，不需要依赖 Claude JSON、Pi RPC 或 Codex JSONL 的具体格式。注册能力是 Host 的声明，不代表实际功能已联调或具有权限。

## L04.2 Claude Code — Architect（★★★★★）

Claude Code 是独立的 Anthropic Agent 框架，不等于 Claude 模型。原型通过官方 CLI 非交互模式 `claude -p --output-format json` 执行规划任务，将授权上下文从 stdin 提供给进程，解析成功的 JSON result。输出采用设计产物和任务委托提议；Host 验证 JSON 后调用协作桥。关闭内置工具、限制 MCP，每轮独立执行，模型 ID 由本地配置提供。不是 Agent SDK streaming Session，也没有真实 CLI 运行证据。

## L04.3 Pi — Developer（★★★★★）

Pi 是项目已有的主要 Runtime。通过 JSONL RPC 启动独立会话，使用 DeepSeek 模型执行开发任务。TypeScript Extension 注册委托、消息、完成、Artifact 等协作工具，并在 Pi 原生工具执行前经过 Host 审批。Pi 可真实修改工作区文件，具有比当前外部 CLI 原型更完整的治理路径。

## L04.4 Codex — Reviewer（★★★★★）

Codex 是 OpenAI 的独立 Agent 框架，不是 GPT 模型别名。原型调用 `codex exec --json --ephemeral --sandbox read-only`，解析 JSONL 中的 agent_message 和 turn.completed，错误或缺少结束事件则失败。由 Host 提供授权代码快照，Codex 返回静态审核意见；没有执行测试和正式 Reviewer pass 的权限。不使用 App Server，不宣称完整原生工具控制。只读不是禁止读取所有机器数据，必须使用可信、隔离环境进行真实联调。

## L04.5 ACP 与三类协议（★★★★☆）

ACP（Agent Client Protocol）规范客户端与兼容 Agent 的会话交互。Pi RPC 是专用协议；Claude/Codex CLI 具有各自输出协议。JSONL 是消息分帧格式，JSON-RPC 是请求响应协议规范，两者不是同一概念。ACP 不会自动将任意 Agent 变为团队成员，也不负责模型成本路由；项目仍需注册能力、接入工具、明确权限边界。当前保留 standalone ACP 与 Managed ACP，不强制加入三角色团队。

## L04.6 异构 Runtime 适配设计边界（★★★★☆）

AgentHub 将 Pi RPC、Claude Code CLI、Codex CLI 和 ACP 拆分为独立 Session Adapter，并结合工作空间与目录隔离机制统一由 Python Host 编排。采用轻量非交互 CLI 方案控制工程规模，避免引入臃肿的桌面端或重型 App Server 依赖。

### 面试问答

**Q1：Adapter 有什么价值？** 屏蔽不同 Runtime 的协议差异，通过统一接口让调度和生命周期逻辑复用。

**Q2：你怎么接入 Claude Code？** 使用原生 CLI 非交互 JSON 接口执行设计任务，解析结构化产物与委托提议，Host 校验后持久化。代码为原型，真实联调未开展。

**Q3：你怎么接入 Codex？** 使用 codex exec 的 JSONL 输出，识别最终消息和正常完成事件，将授权快照交给它进行静态评审；Host 执行返回的合法文本提议，不伪造正式测试结果。

**Q4：不同模型就是不同 Agent 吗？** 不是。多个 Pi 实例可以用不同模型，但它们仍使用同一 Runtime。调用原生 Claude Code、Codex 与 Pi 才是不同框架的运行时接入。

**Q5：为什么 Pi 有 RPC 还保留 ACP？** Pi RPC 只解决与 Pi 的通信，ACP 是未来兼容其他 Agent 的标准化接入选择，并非多 Agent 运行必需。

**Q6：这些 Agent 能使用同一套 ToolBridge 吗？** Host 协作动作可复用，但调用路径不同：Pi 实时工具桥接，外部 CLI 只返回批式 JSON 提议。外部原生工具审批和实时流式工具事件尚未完成。

**Q7：为什么选择 CLI 而非 SDK 或 App Server？** 原生非交互 CLI 接入更轻，适合原型和实习项目；持久会话、细粒度交互、完整工具审批以及用量统计需要继续接入专用 SDK/App Server 或 MCP。

**核心记忆：** 原生 CLI 不是 API 别名；Registry / Adapter；Pi JSONL RPC、Claude JSON、Codex JSONL、ACP JSON-RPC；外部仅静态文本协作，未真实验证。

---

# L05 多 Agent 消息驱动协作

## L05.1 持久化消息总线（★★★★★）

消息总线以 SQLite 为权威 Inbox，消息记录发送者、接收者、Run、Request ID 和因果父消息等。delegate_task / send_message 创建可执行工作，notify 仅持久化通知，不会触发模型推理。消息与任务的创建在事务中完成，降低重复消息、丢失任务以及状态不一致的风险。

## L05.2 动态委托与因果顺序（★★★★★）

Agent 完成当前工作后通过委托创建后续任务，Scheduler 只领取父任务成功的子任务。这样允许在运行时根据需要形成设计—实现—审核—修复链，而不是预先构建全部节点。Agent 不应轮询其他 Agent 或等待未满足的依赖；由 Host 调度后续任务。

## L05.3 跨 Runtime 统一消息（★★★★★）

Pi 协作工具实时提交消息。外部 CLI 原型返回 handoffs 后由 Host 提交。两条路径最后都进入同一个事务和 Attempt 校验，因此不会因为输出协议不同而改写核心调度逻辑。每个 Run 有消息预算，防止无意义的无限委托。外部动作提议不是已经执行的工具结果。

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

## L06.2 协程并发与会话串行（★★★★★）

Scheduler 使用 asyncio Task 执行多个独立 Agent，并设置最大并发数；同一 Agent 由 slot 锁串行执行。现有默认 max_parallel=1，支持提高并发但不是默认三 Agent 同时运行。因果链天然串行；独立任务才适合并行。并发增加可能提高费用与文件冲突风险。

## L06.3 任务失败与调度回收（★★★★☆）

调度器等待 FIRST_COMPLETED，根据数据库真实状态继续领取；遇到未由本调度器拥有的 running Attempt，不直接抢占，进入恢复流程。失败时隔离后继和失效接收者，不无条件重试；所有 Task 终态后计算 Run 状态。

### 面试问答

**Q：如何实现并行？** asyncio 并发管理多个独立 Agent 进程，以 max_parallel 限制活跃任务；每个 Agent 独立锁保护会话。

**Q：为什么原子领取？** 防止多个执行者检查时都看见 queued，事务内检查并更新 running，确保逻辑执行权唯一。

**Q：是不是默认三个 Agent 并行？** 不是，当前默认并发为 1，配置允许独立任务并发，且有因果依赖的任务依然需要等待。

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

ToolBridge 为 Pi Session 生成桥接 token，绑定活动 Task、Attempt 和 turn nonce，拒绝错误身份、过期代次、失效 Run。模型输出不是权限凭证。新外部 CLI 原型不获得 token，由 Host 内部回调代为提交已解析的协作动作；只允许消息和文本 Artifact 及局部完成。

## L08.2 RBAC、Allow / Ask / Deny（★★★★★）

RBAC 根据角色约束原生工具行为；ApprovalManager 根据 Workspace/Strict 模式、路径、命令与角色决定允许、询问或拒绝。审批与具体 Attempt、tool call、参数绑定，有过期和一次性消费约束，不能拿旧批准执行不同操作。Workspace mode 仍不会无条件放行 shell。外部 CLI 原生工具没有 Pi Extension 审批钩子；临时目录和只读模式不是安全沙箱。

## L08.3 Execution Budget（★★★★★）

Host 使用单调时钟管理 active turn、hard wall、工具执行和审批等待。合法审批期间可暂停部分活跃时间，但不能暂停硬墙钟限制，也不能靠模型事件假装审批。超时后中止，记录实际观察的时间预算。时间预算不是 token 或美元硬上限；外部 CLI 的底层工具计时尚未完整归一化。

### 面试问答

**Q：Harness 与 Agent 本身的区别？** Agent 负责自主推理和工具选择，Harness 在模型外用确定性逻辑约束权限、资源和状态。

**Q：如何证明消息来自指定 Agent？** Host 为受控 Session 生成凭证，并绑定活动任务与 Attempt nonce，模型不能仅靠自称角色获得授权。

**Q：审批如何防止重复使用？** 将审批绑定具体调用、参数、Attempt 和有效期，一次性消费，失效任务无法使用旧审批。

**Q：为什么区分 active 和 wall 时间？** 人工审批等待不应全计入模型活跃耗时，但任务整体仍必须有硬结束上限，防止无限等待。

**Q：外部 CLI 是否和 Pi 一样安全？** 不一样。当前只复用 Host 协作动作的治理，未完成外部原生工具的统一预执行审批及系统级隔离。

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

## L10.2 按需读取与跨 Runtime 输入（★★★★★）

Pi 通过 read_artifact 分页读取文件快照，减少不必要上下文。外部 CLI 原型由 Host 枚举授权 Artifact，读取有限文本并标注截断，将其作为不可信数据注入 Prompt。Claude Code 可发布设计文本，Pi 发布代码文件快照，Codex 发布静态评审文本。外部原型目前是有界预取，而不是完全按需工具调用。

## L10.3 内容完整性与交付差别（★★★★☆）

读取时检查摘要和内容，发布版本不可变；引用相同摘要可确认观察的内容一致，但不能证明内容正确、无提示注入或没有秘密。文本快照存在与用户工作区要求的实际文件存在是两个条件，Completion Validator 的 required_artifacts 针对物理文件。

### 面试问答

**Q：为什么不用聊天消息传整个文件？** 会增加 Token、破坏格式或版本稳定性；Artifact 保存可引用版本，按授权读取所需内容。

**Q：SHA-256 和 UUID 分别做什么？** SHA-256 标识内容、用于完整性与去重；UUID 标识逻辑产物版本、来源和访问权限。

**Q：如何跨 Runtime 传文件？** Pi 发布代码快照，外部 CLI 由 Host 注入授权文本；外部返回文本可由 Host 发布成新 Artifact。所有传递经过 SQLite 和 ACL。

**Q：摘要一致是不是证明代码正确？** 不是，只能说明观察的字节一致；代码质量还需要真正的测试或有效审核。

**核心记忆：** 内容寻址、不可变 UUID、ACL、分页/有界预取、文本快照 vs 实际文件。

---

# L11 成本感知动态调度

## L11.1 Capability 与 Model Profile（★★★★★）

Stage 12 由 Host 注册逻辑 Agent 能力标签、允许模型、最低 tier 与模型 Profile。委托可按 capability 而非固定 ID 请求，Host 根据匹配能力、负载和成本筛选接收者。能力标签不授予工具权限，也不代表实测模型排名；模型候选仍受 Agent 固定 Runtime/provider 和模型白名单限制。

## L11.2 预算预留与 Usage Settlement（★★★★★）

根据完整 Prompt 的 UTF-8 字节数和额外开销保守估计输入量，结合输出估计、缓存单价和模型单价换算整数 micro-USD。领取时使用 SQLite 写事务检查 Run 剩余预算、模型并发和 active Attempt，原子预留；结束后用报告的 Token Usage 结算。缺失 usage 标记 unknown 并保留预算占用，拒绝同 Run 后续新准入。估计不是 tokenizer，报告用量乘单价也不是供应商实际账单。

## L11.3 Stage 13 的真实边界（★★★★★）

Stage 13 混合 CLI profile 暂不支持外部用量归一化，若同时启用 Stage 12 cost ledger 则拒绝创建混合 Team；不得把三个 Runtime 都说成已实现动态成本结算。默认使用已验证的低成本 Pi 基线，混合实验需要显式开启和同意可能费用，且任务数受限。未来需要对不同 CLI 的实际 usage、订阅额度、上下文和缓存口径进行校准，才能接入成本账本。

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

## L13.1 持久化事件与 WebSocket（★★★★★）

重要任务、消息、预算、审批和产物操作在 Host 中记录事件序号。前端通过 WebSocket 获取事件，断线后携带最后序号补发持久化历史，区分 UI 断开与 Run 结束。当前新增 CLI 原型不做完整流式原生工具事件归一化，但 Host 任务、委托、Artifact 等事件仍可观察。

## L13.2 Completion Validator（★★★★★）

运行成功表示任务执行结束，业务完成还需要验收契约，例如必要 Agent 已参与、要求文件实际存在、Reviewer 提出有效声明且摘要匹配。后续文件变化可使旧声明失效。当前 Codex Reviewer 原型只能生成静态意见，明确禁止正式 verdict；若用户要求 require_review，不能以文本报告冒充通过。

## L13.3 完成的证据边界（★★★★☆）

参与、文件存在、摘要一致与静态报告不是代码正确性证明。Pi 的已有正式审核路径与外部 CLI 原型应分别描述。真实的测试必须有实际执行输出；本地合成输出用于测试 Host 行为，不能用于证明供应商模型表现。

### 面试问答

**Q：WebSocket 断线如何恢复？** 持久化事件带序号，重连提交最后消费位置，补发后续事件并更新状态，不依赖浏览器内存。

**Q：Agent 说任务完成为什么还要验收？** 模型可能误报，系统需要确定性检查参与 Agent、实际文件和审核证据等配置要求。

**Q：Codex 产生 review.md 就代表正式通过吗？** 不代表。当前它提供静态评审意见，禁止正式 review_verdict；需要真正受控审查/测试及绑定证据才能增强验收。

**核心记忆：** Event cursor、replay、业务验收、正式审核边界。

---

# L14 系统评估与综合面试

## L14.1 离线验证 vs 真实实验（★★★★★）

离线测试通过 mock / fixture 检查 Runtime 注册、JSON 解析、消息事务、Artifact ACL 和任务状态，能发现 Host 逻辑问题，不产生真实模型费用。真实实验需安装并认证官方 Agent CLI、验证事件协议和真实模型输出，并检查真实的跨 Runtime 协作。原项目历史 Pi 与 Managed ACP 的验证不能代替新 Claude Code / Codex 的验证。Stage 13 提供显式付费实验入口，但本次不执行。交付环境执行了 37 项相关离线回归（5 项新增、32 项既有），全部通过；不代表全量测试或真实供应商验证。

## L14.2 验收计划与可能追问（★★★★★）

未来若做低成本真实联调，可用一个三任务 smoke test：Claude Code 生成最小设计，Pi 写 solution.py 并发布，Codex 读快照并提供 review.md。仅检查真实退出与协议、任务成功、必要 Artifact 与读取事件。不设置 require_review=true，不声称独立测试或费用节省。后续再验证取消、进程清理、SDK/MCP、权限及 usage。

## L14.3 简历与三分钟介绍（★★★★★）

**项目简介（可直接背）：** AgentHub 是基于 Pi Harness 和 Python Host 的消息驱动多 Agent 自主协作平台。项目通过持久化消息总线和 asyncio 调度组织角色化任务，使用 Runtime Adapter 解耦 Agent 执行框架；通过 Artifact Registry、Git Worktree 实现可控产物交接，并以 SQLite 原子领取、幂等、Attempt Fencing、审批、执行预算和停止屏障治理任务生命周期。Stage 12 设计能力与成本感知路由。Stage 13 扩展了 Claude Code、Codex 原生 CLI 适配原型，已做离线 mock 交接测试，受成本限制尚未真实联调。ACP 为后续兼容 Agent 接入预留扩展。

**简历可用表述：** 基于 Runtime Adapter 与 Registry 实现 Pi RPC/Managed ACP 接入，并扩展 Claude Code、Codex 原生 CLI 适配原型；通过离线模拟验证跨 Runtime 任务委托与 Artifact 交接。不要删去“原型”“离线”后暗示已运行真实模型。

### 综合面试问答

**Q：项目最难的地方是什么？** 多 Agent 不是多个 API 调用，而是维护动态消息、任务执行权、工具权限和可靠交付；特别是取消、失败后防止旧 Attempt 提交以及跨 Agent 产物一致性。

**Q：为什么采用轻量原生 CLI 适配而不是重型 IDE/App Server？** AgentHub 的定位是本地 Host 自主协作与 Harness 编排，通过独立 Runtime Adapter 与目录隔离即可干净地接入多类 Agent 引擎，同时保持代码精简、易维护和易扩展。

**Q：如何验证效果？** 原有 Pi/Managed ACP 有历史验证；新 CLI 原型采用合成输出和真实 Host 数据层离线测试，真实供应商验证待开展，不能给出未经测量的性能或费用数字。

**Q：下一步优化什么？** 优先真实 CLI 兼容性和退出清理，再补外部 MCP/SDK 工具治理、正式审核证据与实际 usage 归一化，而不是继续堆新中间件。

**核心记忆：** 事实证据、mock 不是模型实测、边界、工程取舍、未来验证计划。

---

## 延伸阅读

本仓库 `docs/ARCHITECTURE.md`、`docs/STAGE09.md` 至 `docs/STAGE13.md`、`docs/NATIVE_CLI_SETUP.md`、`docs/technical/README.md`；以及供应商官方文档 <https://code.claude.com/docs/en/cli-reference>、<https://developers.openai.com/codex/cli/reference>。
