# AgentHub

多 Agent 动态编排与自主协作平台（本地单用户工程）。通过独立异构 Agent 进程（Claude Code / Codex / Pi）、持久化消息总线与 Python Host 并发调度器，实现动态任务拆解、多依赖 DAG 并行执行与结果汇合。

## 核心能力

- 动态多 Agent 池（`dynamic-pool`）：`Claude Code`、`Codex`、`Pi` 均为平等全能工程 Agent，不写死固定角色；提交给「自动编排 (Auto)」后由本轮 Coordinator 按任务动态分配子任务角色（`assigned_role`）与空闲 Agent。
- 动态 DAG 并发调度：`plan_tasks` 支持多前驱依赖 `depends_on` 扇出/扇入与结果自动汇聚；`delegate_task` / `send_message` 支持 `auto` 与 `capability:<name>` 动态路由，`notify` 仅保存被动上下文；默认 3 Agent 并行并对共享目录显式写任务自动互斥。
- SQLite 事务、原子领取、Request ID 幂等、Attempt fencing、停止屏障和保守故障恢复。
- Workspace / Strict 权限模式、Allow/Ask/Deny、人工审批、Run 级 unittest 授权与可选 Git Worktree 隔离。
- 独立审批计时、执行预算、失败分支隔离、显式验收契约和审查声明/文件摘要校验。
- WebSocket 游标重放、实时协作泳道（含动态角色标签与 DAG 依赖连线）、工具审计、历史记录管理与环境自检面板。

## 架构

```mermaid
flowchart TD
    UI[Workspace UI] <-->|HTTP / WebSocket| API[FastAPI]
    API --> RS[RunService]
    RS --> SC[AgentScheduler / Parallel DAG]
    SC <--> MB[PersistentMessageBus]
    MB <--> DB[(SQLite + Task DAG)]
    SC --> TS[TeamSessions / RuntimeRegistry]
    TS --> C[Claude Code CLI]
    TS --> X[Codex CLI]
    TS --> P[Pi RPC]
    C --> TB[ToolBridge / Host Policy]
    X --> TB
    P --> TB
    TB --> MB
    TB --> AP[Policy / Approval]
    TB --> EB[Execution Budget]
    AP --> DB
    SC --> CV[Completion Validator]
    CV --> FS[Shared Workspace / Worktrees]
    RS --> DB
```

详细设计与边界见 [架构说明](docs/ARCHITECTURE.md)，中转配置见 [Adworks 接入](docs/ADWORKS.md)，验证与面试表述见 [交付记录](docs/DELIVERY.md)。

## 启动（Windows）

已使用 Windows、Python 3.13.5、Node.js 24.19.0、Pi 1.2.0 进行前期真实联调。当前 Pi CLI 路径按该版本本地安装布局解析（`~/.pi/agent/install/releases/1.2.0/.../dist/cli.js`）；其他安装方式须适配 `agent_runtime/pi_runtime.py`。Python 依赖版本见 `requirements.txt`；已有验证环境可直接复用。新环境可执行 `python -m pip install -r requirements.txt`，但不同平台兼容性需复验。

1. 确认 `node --version`、`pi --version`，在 Pi 中完成模型认证，并检查 `pi --list-models`。
2. 可选：`Copy-Item .env.example .env`（已有 `.env` 不覆盖）。默认三角色均为 `deepseek/deepseek-flash`。
3. 执行 `python run_agenthub_progress.py`，打开 <http://127.0.0.1:8001/>。无需 npm build。
4. 新建 Workspace，选择 Workspace Mode，提交任务。运行数据位于 `WorkDatabase/`，不可上传。

## 模型与引擎配置

| Agent ID | 引擎 Runtime | 说明 |
| --- | --- | --- |
| `claude` | Claude Code CLI | 全能工程 Agent，动态承担 Coordinator 或子任务角色 |
| `codex` | Codex CLI | 全能工程 Agent，支持官网登录或 API Key，动态承担任意子任务 |
| `pi` | Pi RPC | 全能工程 Agent，原生工具与审批桥接，动态承担任意子任务 |

默认使用 `AGENTHUB_MODEL_PROFILE=dynamic-pool`（详见 [动态多 Agent 池配置指南](docs/NATIVE_CLI_SETUP.md)）；同时也支持 `deepseek` 全 Pi 基线与 `relay` 自定义中转配置（详见 [中转配置说明](docs/ADWORKS.md)）。模型与引擎配置在新建 Workspace 时固化。

## 测试

```powershell
python -m unittest discover -s tests -p "test_*.py" -v
python -m tests.test_scheduler_live
python -m tests.test_notifications_live
```

后两条需要真实 Pi 与可用模型账户，产生 API 费用，默认使用 DeepSeek 基线。中转联调另见配置指南。旧版历史测试数与精简版测试数不应混为一谈。

## 安全与发布

仅绑定 localhost；没有多用户认证或操作系统级沙箱。Shell、Python 代码和测试可产生任意副作用，Run 级测试授权不是沙箱。不要在不可信项目或带有敏感凭据的机器上授予不必要的权限。历史记录是逻辑删除，内存上下文不保证跨宿主重启恢复，文件摘要不能证明模型报告的测试真实性。

密钥仅保存在忽略的 `.env` 或 Pi 本地认证配置。提交前执行 `python scripts/check_publish.py`。详见 [发布说明](PUBLISH.md)。

本项目由 NexusFlow 初始工程演进而来，保留来源及第三方声明，见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。上游完整许可待核实，不擅自声明整个项目的许可证。

## 工程文档与交付索引

- [产品需求及验收矩阵](docs/prd/AgentHub-PRD.md)
- [15篇技术文档](docs/technical/README.md)
- [数据库 ER 图](docs/assets/database-er.svg)
- [安全政策](SECURITY.md) · [贡献规范](CONTRIBUTING.md) · [变更记录](CHANGELOG.md)

## Stage 09

See [Stage 09 runtime adapters](docs/STAGE09.md) for implementation and validation boundaries.

### Stage 09.1 — managed ACP collaboration
See [Stage 09.1](docs/STAGE09.1.md) for the optional DeepSeek-only communication runtime, zero-cost regression tests and explicitly opt-in live smoke test. Default workspaces remain Pi. Managed ACP cannot perform code review or file/shell operations.

## Stage 13+ — 动态多 Agent 池（Claude Code + Codex + Pi）与 DAG 编排

- **动态多 Agent 池（`dynamic-pool`）**：`Claude Code (claude)`、`Codex (codex)`、`Pi (pi)` 均为全能通用 Worker，不再写死固定角色；用户直接提交给「自动编排 (Auto)」，由本轮 Coordinator 根据任务复杂度动态决定单人完成还是用 `plan_tasks` 拆解多依赖 DAG，并为每个子任务临时分配 `role`、`mode`（`read`/`write`）和空闲 Agent（`auto` / 指定引擎）。
- **真实工作区读写与写互斥保护**：默认 `AGENTHUB_MAX_PARALLEL=3`；工作区模式下 `mode="write"` 任务开放 Claude Code（`Edit/Write/Bash`）与 Codex（`--sandbox workspace-write`）真实改代码，共享目录自动串行写防冲突，只读任务并发执行。
- **一键配置与环境自检**：执行 `python scripts/setup_native_cli.py --mode dynamic-pool`（或 `--mode deepseek`）与 `python scripts/doctor.py --smoke`，前端左侧同步显示 3 个 Agent 就绪状态，泳道图展示动态分配角色与绿色虚线 DAG 依赖连线。

详见 [动态多 Agent 池配置指南](docs/NATIVE_CLI_SETUP.md) · [Stage 13 设计边界](docs/STAGE13.md) · [项目系统学习与面试指南](docs/AgentHub_项目系统学习与面试指南.md)。真实实验默认禁用，不会作为 unittest 自动执行。
