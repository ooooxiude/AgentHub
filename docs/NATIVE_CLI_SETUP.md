# AgentHub 动态多 Agent 池（Claude Code + Codex + Pi）配置指南

AgentHub 内置 **`dynamic-pool`** 动态多 Agent 编排模式，支持三种异构原生引擎（**Claude Code** / **Codex** / **Pi**）通过统一控制平面实时协作：

- **平等全能三引擎**：`claude`（Claude Code CLI）、`codex`（Codex CLI）、`pi`（Pi RPC）均为通用工程 Agent，均可规划、读写代码、执行测试与代码审查，不再受固定三角色限制。
- **实时 stdio MCP 工具桥接**：工作区模式（`AGENTHUB_NATIVE_CLI_WORKSPACE=1`）下，Host 自动为 Claude Code 与 Codex 注入零依赖本地 stdio MCP Server（`agent_runtime/mcp_bridge.py`），轮中实时调用 `plan_tasks`、`delegate_task`、`update_task_note`、`publish_artifact`、`read_artifact`、`complete_task` 等全部 11 个协作工具，并与当前 Attempt 的 `turn_nonce` 严格绑定。
- **全引擎实时流式工具事件**：逐行解析 Claude Code（`--output-format stream-json --verbose`）、Codex（`exec --json`）与 Pi RPC 输出，归一化为 `tool_execution_start/end` 实时写入 SQLite 并推送至前端 `TOOL ACTIVITY` 面板。
- **跨轮会话复用**：自动捕获并复用 Claude Code `session_id`（`--resume`）与 Codex `thread_id`（`exec resume`），同一 Workspace 内多轮任务保持真实上下文延续（失败自动重置隔离）。
- **多依赖 DAG 并行调度与写互斥**：默认 `AGENTHUB_MAX_PARALLEL=3`；`mode="read"` 并行执行，`mode="write"` 在共享工作区自动串行防冲突（开启 Git Worktree 后支持并行写）。
- **Windows 自动解包与代理适配**：自动解包 npm `.cmd` 包装器（兼容 Claude Code 2.x `bin/claude.exe` 与 Codex `bin/codex.js`），自动继承系统代理并直连本地回环地址。

---

## 第一步：安装 Claude Code 与 Codex CLI（Windows）

在 PowerShell 执行：

```powershell
npm install -g @anthropic-ai/claude-code @openai/codex
```

> 说明：Windows 上 `npm install -g` 会生成 `.cmd` 包装器（如 `%APPDATA%\npm\claude.cmd`）。`agent_runtime/native_cli.py` 会自动将其解包为受信任的 `.exe` 或 `[node.exe, cli.js]` 直接启动，**无需手写 `ARGV_JSON`，也不经过 shell**。

---

## 第二步：完成认证（官方登录或 API Key 任选其一）

Claude Code 和 Codex **既支持官方账号登录，也支持配置 API Key / 中转站**；Pi 复用本机已认证的 `~/.pi/agent/auth.json`（DeepSeek）。

### 方式 A：官方账号登录（无需填 Key）
1. 在终端运行 `claude`，按提示完成浏览器登录（凭据保存于 `~/.claude`）。
2. 在终端运行 `codex login`，按提示完成登录（凭据保存于 `~/.codex`）。

### 方式 B：API Key 或中转站（写入 `.env`，已加入 `.gitignore`）
在项目根目录 `.env` 中填入：

```dotenv
# Claude Code
ANTHROPIC_API_KEY=你的Anthropic或中转Key
# 如使用中转站，填入基础地址（不要额外加 /v1，Claude Code 会自动拼接 /v1/messages）：
# ANTHROPIC_BASE_URL=https://你的中转域名/sub2api
AGENTHUB_CLAUDE_CODE_MODEL=claude-sonnet-4-6

# Codex（若已用方式 A 官方登录，可留空）
# OPENAI_API_KEY=你的OpenAI或中转Key
# OPENAI_BASE_URL=https://你的中转域名/v1
AGENTHUB_CODEX_MODEL=default
```

---

## 第三步：一键生成 `.env` 并运行环境自检

```powershell
# 1. 生成/更新 dynamic-pool 配置（保留已有 Key 与代理配置）
python scripts/setup_native_cli.py --mode dynamic-pool

# 2. 检查 3 个 Agent 的可执行文件与认证是否全部就绪（含版本探测）
python scripts/doctor.py --smoke
```

看到 `ALL 3 AGENTS READY!` 后启动服务：

```powershell
python run_agenthub_progress.py
```

打开浏览器 <http://127.0.0.1:8001/>，点击 **＋ 新建工作空间**（已有旧 Workspace 保留原模型配置，新建才会应用 `dynamic-pool`）。左侧 `AGENT TEAM` 上方会实时显示 `3/3 Agent 就绪 · dynamic-pool · 并行 3`，保持默认 **「自动编排 · 动态分工 (Auto)」** 与 **Workspace Mode** 即可提交任务。

---

## 随时零成本切回全 Pi + DeepSeek

若希望零外部 CLI 费用体验动态 DAG 拆解与 3 Agent 并发，可执行：

```powershell
python scripts/setup_native_cli.py --mode deepseek
python scripts/doctor.py --smoke
python run_agenthub_progress.py
```

新建 Workspace 后，三个独立 Pi Agent 会基于 DeepSeek 运行完整动态协作流程。
