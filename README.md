# AgentHub

多 Agent 动态编排与自主协作平台（本地单用户工程）。通过独立异构 Agent 进程（**Claude Code** / **Codex** / **Pi**）、持久化消息总线与 Python Host 并发调度器，实现动态任务拆解、每任务动态角色分配、多依赖 DAG 并行执行与结果自动汇合。

## 核心能力

- **动态多 Agent 池（`dynamic-pool`）**：`Claude Code`、`Codex`、`Pi` 均为平等全能的工程 Agent，不再写死固定角色。向「自动编排 (Auto)」提交需求后，由本轮 Coordinator 根据任务复杂度动态决定单人完成，或拆分为多子任务并临时赋予最合适的角色（如后端实现、测试工程、文档撰写、代码审查）。
- **多依赖 DAG 并行调度与扇入汇合**：通过 `plan_tasks` 在单事务内原子创建 1–8 个子任务与 `depends_on` 依赖边，默认开启 3 Agent 并发（`AGENTHUB_MAX_PARALLEL=3`）；前驱全部成功后自动解锁下游任务并汇聚上游结果注入上下文。
- **共享目录写互斥与可选 Worktree 隔离**：`mode="read"` 任务默认并发执行；`mode="write"` 任务在共享工作区下自动串行写防冲突，开启 Git Worktree 后支持多 Agent 并行写并受控合并。
- **动态路由与实时进展**：支持 `recipient="auto"` 与 `capability:<name>` 空闲优先负载均衡、`update_task_note` 实时进展上报与 `list_run_tasks` 任务板查询。
- **事务一致性与执行治理**：SQLite 事务、原子领取、Request ID 幂等、Attempt fencing、停止屏障、失败分支与依赖级联隔离、执行预算及保守故障恢复。
- **权限与可视化工作台**：Workspace / Strict 权限模式、人工审批与 Run 级 unittest 授权；WebSocket 游标重放、实时协作泳道（含动态角色标签与绿色虚线 DAG 依赖边）、工具审计、历史记录管理与环境自检面板。

## 系统架构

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

## 动态多 Agent 引擎配置

| Agent ID | 引擎 Runtime | 默认能力与认证方式 |
| --- | --- | --- |
| `claude` | Claude Code CLI | 全能工程 Agent；支持官方账号登录（`~/.claude`）或 `ANTHROPIC_API_KEY` + `ANTHROPIC_BASE_URL` |
| `codex` | Codex CLI | 全能工程 Agent；支持官方账号登录（`~/.codex`）或 `OPENAI_API_KEY` + `OPENAI_BASE_URL` |
| `pi` | Pi RPC | 全能工程 Agent；原生文件/工具审批桥接，复用本地 Pi 认证（`~/.pi/agent/auth.json`） |

## 快速启动（Windows）

环境要求：Python 3.11+、Node.js 20+、Pi CLI 1.2.0、Claude Code CLI、Codex CLI。

```powershell
# 1. 安装 Python 依赖与原生 Agent CLI
python -m pip install -r requirements.txt
npm install -g @anthropic-ai/claude-code @openai/codex

# 2. 生成本地 .env（默认启用 dynamic-pool 与 3 Agent 并行）
python scripts/setup_native_cli.py --mode dynamic-pool

# 3. 完成认证（各 CLI 支持官方账号登录或填入 .env 密钥），然后运行环境自检
python scripts/doctor.py --smoke

# 4. 启动本地服务（无需前端构建）
python run_agenthub_progress.py
```

打开 <http://127.0.0.1:8001/>，点击 **＋ 新建工作空间**，保持默认 **「自动编排 · 动态分工 (Auto)」** 与 **Workspace Mode** 即可提交任务。详细配置说明见 [动态多 Agent 池配置指南](docs/NATIVE_CLI_SETUP.md)。

## 自动化测试

```powershell
python -m unittest discover -s tests -p "test_*.py" -v
```

## 安全与发布边界

- 服务仅绑定 `127.0.0.1:8001`，面向本地单用户使用；权限策略与 Run 级测试授权不是操作系统级沙箱，请勿在不可信仓库或含敏感凭据的目录中授予不必要权限。
- 密钥与运行数据仅保存在 `.gitignore` 忽略的 `.env`、`WorkDatabase/` 及各 CLI 本地认证目录；提交推送前可执行 `python scripts/check_publish.py` 进行密钥与敏感路径检查。

## 文档索引

- [动态多 Agent 池配置指南](docs/NATIVE_CLI_SETUP.md)
- [架构说明](docs/ARCHITECTURE.md)
- [产品需求及验收矩阵](docs/prd/AgentHub-PRD.md)
- [技术专题文档](docs/technical/README.md)
- [数据库 ER 图](docs/assets/database-er.svg)
- [安全政策](SECURITY.md) · [贡献规范](CONTRIBUTING.md) · [第三方声明](THIRD_PARTY_NOTICES.md)
