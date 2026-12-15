# AgentHub architecture

## 主链路

`POST /api/workspaces/{wid}/runs` -> RunService -> 持久化提交 -> AgentScheduler -> 原子领取 -> TeamSessions -> Pi RPC -> ToolBridge -> 工具授权或消息持久化 -> Task 结算 -> Run 验收 -> WebSocket 事件重放。

| 组件 | 路径 | 职责 |
|---|---|---|
| 工作空间 | collaboration/workspace.py | UUID、独立文件目录、不可变 Agent 配置快照 |
| 运行生命周期 | collaboration/run_service.py | 每空间活动 Run、启动、停止、人工恢复 |
| 调度 | collaboration/scheduler.py | 领取、并发控制、因果约束、故障隔离、结算 |
| 消息总线 | collaboration/message_bus.py | 委托、反馈、通知、消息预算 |
| 存储 | collaboration/store.py | SQLite 事务、事件序号、幂等、Attempt 屏障 |
| 会话 | collaboration/team_sessions.py / agent_runtime/pi_session.py | 按 Agent 启动与复用 Pi 进程，JSONL RPC |
| 工具桥 | collaboration/tool_bridge.py / extensions/agenthub-tools.ts | 本地 HTTP、调用身份、当前轮次 nonce、协作工具 |
| 安全 | collaboration/approval.py | RBAC、模式、授权审计、单次及 Run 级测试授权 |
| 时间 | collaboration/execution_budget.py | 有效时间、审批等待、工具和墙钟预算 |
| 验收 | collaboration/completion.py | 必要 Agent、文件、Reviewer 声明及摘要 |
| 接口 | collaboration/progress_api.py | HTTP / WebSocket 游标重放、静态工作台 |
| 模型配置 | collaboration/model_profile.py | 新建 Workspace 选择基线或可配置 relay provider |

## 数据模型与一致性

Workspace -> Run -> Task -> Attempt；Messages 记录发送者、接收者与 parent_message_id；Events 按序号增量读取。`workspaces`、`agents`、`runs`、`messages`、`tasks`、`execution_attempts`、`events` 是主要持久化实体，`run_controls`、`run_history` 及审批/权限相关表保存控制记录。数据库 schema 以源码为准。提交使用 Request ID 去重；领取、结束、停止使用事务和状态条件限制旧执行代次。逻辑删除保留幂等记录及审计数据。

## 核心设计取舍

- 不是固定 DAG：模型发起委托，Host 按实际消息因果关系领取。默认串行降低共享文件竞争；有并发能力不代表任意任务都可安全并行。
- 运行与交付分离：没有验收契约的 succeeded 仅代表执行结束；文件存在及声明不是独立测试真实性证明。
- 故障隔离是保守的：无不确定副作用的失败隔离分支及故障 Agent；可能存在副作用时要求核查，禁止盲目重放。不会自动回滚已执行外部操作。
- 本地单用户、单宿主：localhost 约束不是完整认证系统；文件路径规则与 RBAC 不是 OS 沙箱。外部子进程可能残留。停止屏障防止旧调用提交，但不能撤销已发生的副作用。
- WebSocket 仅负责观察；运行由宿主管理。重连通过持久化 seq 补发，不依赖浏览器一直在线。Pi 内存上下文不支持跨宿主重启完整恢复。

## Stage 13 实验性异构运行时扩展

保留原有 Pi/Managed ACP 设计。新增 Claude Code 与 Codex 原生非交互 CLI Adapter，作为显式 `native-cli` profile 的 Architect 和 Reviewer，Developer 仍为 Pi。新适配器通过 Host 解析 JSON 动作提议并进入原有 ToolBridge/MessageBus/Artifact，采用每轮新 CLI 进程，不承诺外部 Agent 的原生工具、持久会话和成本治理与 Pi 同等。外部 Reviewer 仅静态文本审查，不能提交正式审核证明。真实供应商联调未执行。见 [Stage 13](STAGE13.md)。
