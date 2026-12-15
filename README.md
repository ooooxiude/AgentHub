# AgentHub

多 Agent 动态编排与自主协作平台（本地单用户工程）。通过独立异构 Agent 引擎（**Claude Code** / **Codex** / **Pi**）、零依赖实时 stdio **MCP** 工具桥接、流式工具事件归一化、跨轮会话复用与 Python Host 并发 DAG 调度器，实现动态任务拆解、每任务动态角色分配、多依赖并行执行与结果自动汇合。

## 核心能力

- **动态多 Agent 池（`dynamic-pool`）**：`Claude Code`、`Codex`、`Pi` 均为平等全能的工程 Agent，不再写死固定角色。向「自动编排 (Auto)」提交需求后，由本轮 Coordinator 按任务复杂度动态决定单人直出，或拆分为多子任务并临时赋予最合适的角色（如后端开发、测试工程、代码审查、发布汇合）。
- **异构引擎实时 MCP 协作**：内置零依赖 Python stdio MCP Server（`agent_runtime/mcp_bridge.py`，JSON-RPC 2.0），将 Claude Code 与 Codex 轮中实时桥接至本地认证 `ToolBridge`（Bearer Token + 轮次 `turn_nonce` + Attempt Fencing），与 Pi Extension 共享全部 11 个协作与不可变产物工具。
- **全引擎实时流式工具事件**：逐行解析 Claude Code `stream-json`、Codex JSONL 与 Pi RPC 事件，归一化为有界 `tool_execution_start/end` 实时写入 SQLite 并通过 WebSocket 推送至前端 `TOOL ACTIVITY` 面板。
- **跨轮会话复用**：同 Workspace 内的多轮任务自动延续真实上下文——Claude Code 复用 `session_id`（`--resume`）、Codex 复用 `thread_id`（`exec resume`）、Pi 复用长生命周期 JSONL RPC 进程；异常失败自动重置隔离。
- **多依赖 DAG 并行调度与写互斥**：通过 `plan_tasks` 在单事务内原子创建 1–8 个子任务与 `depends_on` 依赖边，默认开启 3 Agent 并发（`AGENTHUB_MAX_PARALLEL=3`）；`mode="read"` 并行推进，`mode="write"` 在共享工作区自动串行写防冲突，开启 Git Worktree 后支持并行写并受控合并。
- **事务一致性、Harness 治理与可视化工作台**：SQLite WAL 事务、原子领取、Request ID 幂等、Attempt Fencing、停止屏障、失败隔离、执行预算、Workspace/Strict 审批、SHA-256 绑定正式验收契约；零构建静态前端支持 WebSocket 游标重放、动态角色标签、绿色虚线 DAG 依赖边与环境自检面板。

## 系统架构

```mermaid
flowchart TD
    UI[Workspace UI] <-->|HTTP / WebSocket| API[FastAPI]
    API --> RS[RunService]
    RS --> SC[AgentScheduler / Parallel DAG]
    SC <--> MB[PersistentMessageBus]
    MB <--> DB[(SQLite + Task DAG)]
    SC --> TS[TeamSessions / RuntimeRegistry]
    TS --> C[Claude Code CLI --stream-json --resume]
    TS --> X[Codex CLI exec --json / resume]
    TS --> P[Pi JSONL RPC]
    C <-->|stdio MCP| M1[mcp_bridge.py]
    X <-->|stdio MCP| M2[mcp_bridge.py]
    M1 --> TB[ToolBridge / Host Policy]
    M2 --> TB
    P -->|Extension| TB
    C -.->|stream tool_event| DB
    X -.->|stream tool_event| DB
    P -.->|RPC tool_event| DB
    TB --> MB
    TB --> AP[Policy / Approval]
    TB --> EB[Execution Budget]
    AP --> DB
    SC --> CV[Completion Validator]
    CV --> FS[Shared Workspace / Worktrees]
    RS --> DB
```

## 动态多 Agent 引擎配置

| Agent ID | 引擎 Runtime | 实时协议与会话复用 | 认证方式 |
| --- | --- | --- | --- |
| `claude` | Claude Code CLI | stdio MCP + `stream-json` + `--resume` | 官方登录（`~/.claude`）或 `ANTHROPIC_API_KEY` + `ANTHROPIC_BASE_URL` |
| `codex` | Codex CLI | stdio MCP + `exec --json` + `exec resume` | 官方登录（`~/.codex`）或 `OPENAI_API_KEY` + `OPENAI_BASE_URL` |
| `pi` | Pi RPC | TypeScript Extension + JSONL RPC 长会话 | 复用本地 Pi 认证（`~/.pi/agent/auth.json`） |

## 快速启动（Windows）

环境要求：Python 3.11+、Node.js 20+、Pi CLI 1.2.0、Claude Code CLI、Codex CLI。

```powershell
# 1. 安装 Python 依赖与原生 Agent CLI
python -m pip install -r requirements.txt
npm install -g @anthropic-ai/claude-code @openai/codex

# 2. 生成本地 .env（默认启用 dynamic-pool、工作区实时 MCP 与 3 Agent 并行）
python scripts/setup_native_cli.py --mode dynamic-pool

# 3. 完成认证（官方登录或填入 .env 密钥），然后运行环境自检
python scripts/doctor.py --smoke

# 4. 启动本地服务（无需前端构建）
python run_agenthub_progress.py
```

打开 <http://127.0.0.1:8001/>，点击 **＋ 新建工作空间**，保持默认 **「自动编排 · 动态分工 (Auto)」** 与 **Workspace Mode** 即可提交任务。详细配置说明见 [动态多 Agent 池配置指南](docs/NATIVE_CLI_SETUP.md)。

## 自动化测试与联调验证

```powershell
python -m unittest discover -s tests -p "test_*.py" -v
```

- 离线自动化回归覆盖 SQLite 事务与 Attempt Fencing、DAG 并发与写互斥、真实 stdio `mcp_bridge.py` 鉴权、Claude/Codex 流式工具事件归一化、跨轮 `--resume` / `exec resume`、审批预算、Artifact CAS/ACL、Worktree 集成及 WebSocket 游标重放。
- 已完成本地三引擎（Claude Code + Codex + Pi）端到端实测验证，覆盖实时 MCP 协作、实时流式工具事件持久化、双引擎跨轮会话复用及带单测执行的正式验收契约，详见 [Stage 13 说明](docs/STAGE13.md)。

## 安全与发布边界

- 服务仅绑定 `127.0.0.1:8001`，面向本地单用户使用；权限策略、Run 级测试授权与只读事件拦截均不是操作系统级强沙箱，请勿在不可信仓库或含敏感凭据的目录中运行。
- 密钥与运行数据仅保存在 `.gitignore` 忽略的 `.env`、`WorkDatabase/` 及各 CLI 本地认证目录；提交推送前可执行 `python scripts/check_publish.py` 进行密钥与敏感路径检查。

## 文档索引

- [动态多 Agent 池配置指南](docs/NATIVE_CLI_SETUP.md)
- [Stage 13 实时 MCP / 流式事件 / 会话复用说明](docs/STAGE13.md)
- [架构说明](docs/ARCHITECTURE.md)
- [项目系统学习与面试指南](docs/AgentHub_项目系统学习与面试指南.md)
- [产品需求及验收矩阵](docs/prd/AgentHub-PRD.md)
- [技术专题文档](docs/technical/README.md)
- [数据库 ER 图](docs/assets/database-er.svg)
- [安全政策](SECURITY.md) · [贡献规范](CONTRIBUTING.md) · [第三方声明](THIRD_PARTY_NOTICES.md)
