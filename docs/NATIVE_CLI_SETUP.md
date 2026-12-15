# AgentHub 动态多 Agent 池（Claude Code + Codex + Pi）配置指南

AgentHub 内置 **`dynamic-pool`** 动态多 Agent 编排模式（不再写死固定三角色）：
- **平等全能三引擎**：**Claude Code (`claude`)**、**Codex (`codex`)**、**Pi (`pi`)** 全部是通用工程师（均可规划、读写代码、运行测试、审查代码），不再限制谁只能规划或只能审查。
- **动态 Coordinator + 每任务临时角色 (`assigned_role`)**：在页面直接提交给「**自动编排 · 动态分工 (Auto)**」，Host 自动选出本轮 Coordinator；Coordinator 按任务实际需求动态拆分 DAG 子任务（`plan_tasks` + `depends_on`），为每个子任务临时赋予最合适的角色（如“后端实现”、“测试验证”、“文档撰写”、“代码审查”），并通过 `recipient="auto"` 自动负载均衡到空闲 Agent。
- **可控并发 + 写互斥保护**：默认 `AGENTHUB_MAX_PARALLEL=3`；`mode="read"` 任务全只读并行，`mode="write"` 任务下 Claude Code 开启 `Edit/Write/Bash`、Codex 开启 `--sandbox workspace-write` 真实改代码，并在共享目录模式下自动串行写防冲突（开启 Git worktree 后支持并行写）。
- **Windows 自动解包与代理适配**：自动解包 npm `.cmd` 包装器（包括 Claude Code 2.x 的 `bin/claude.exe` 与 Codex 的 `bin/codex.js`），并在 Windows 下自动继承系统代理（同时通过 `NO_PROXY` 让本地回环、Sub2API 与 DeepSeek 直连）。

> 如仍需旧版固定三角色（Architect / Developer / Reviewer），可执行 `python scripts/setup_native_cli.py --mode native-cli` 或 `--mode deepseek`。

---

## 第一步：安装 Claude Code 与 Codex CLI（Windows）

在 PowerShell 执行：

```powershell
npm install -g @anthropic-ai/claude-code @openai/codex
```

> 说明：Windows 上 `npm install -g` 会生成 `.cmd` 包装器（如 `%APPDATA%\npm\claude.cmd`）。AgentHub 的 `agent_runtime/native_cli.py` 已内置自动解析逻辑，会安全解包为 `[node.exe, cli.js]` 直接启动，**无需手写 `ARGV_JSON`，也不经过 shell**。

---

## 第二步：完成认证（两种方式任选其一，不需要手忙脚乱）

Claude Code 和 Codex **既可以用官方账号登录，也可以配 API Key / 中转站**；Pi 继续直接复用本机已认证的 `~/.pi/agent/auth.json`（DeepSeek）。

### 方式 A：官方账号登录（最省事，无需填 Key）
1. 在终端运行 `claude`，按提示浏览器登录一次（凭据保存到 `~/.claude`）。
2. 在终端运行 `codex login`，按提示登录一次（凭据保存到 `~/.codex`）。
3. 无需填写任何 API Key。

### 方式 B：用 API Key 或兼容中转站（写入 `.env`，不要提交 Git）
在项目根目录 `.env` 中填入：

```dotenv
# Architect (Claude Code)
ANTHROPIC_API_KEY=你的Anthropic或中转Key
# 如用中转站，取消注释并填入中转 Base URL：
# ANTHROPIC_BASE_URL=https://你的中转域名

# Reviewer (Codex)
OPENAI_API_KEY=你的OpenAI或中转Key
# 如用中转站，取消注释并填入中转 Base URL：
# OPENAI_BASE_URL=https://你的中转域名/v1
```

> 如果想明确指定模型名（中转站常需要），在 `.env` 修改 `AGENTHUB_CLAUDE_CODE_MODEL` 和 `AGENTHUB_CODEX_MODEL`；默认填 `default` 会自动使用各自 CLI 的默认模型。

---

## 第三步：一键生成 `.env` 并运行环境自检

```powershell
# 1. 生成/更新 dynamic-pool 配置（保留你已填的 Key）
python scripts/setup_native_cli.py --mode dynamic-pool

# 2. 检查 3 个 Agent 的可执行文件与认证是否全部就绪（含版本探测）
python scripts/doctor.py --smoke
```

看到 `ALL 3 AGENTS READY!` 后启动服务：

```powershell
python run_agenthub_progress.py
```

打开浏览器 <http://127.0.0.1:8001/>，点击 **＋ 新建工作空间**（已有旧 Workspace 保留原模型配置，新建才会应用 `native-cli`）。左侧 `AGENT TEAM` 上方会实时显示 `3/3 Agent 就绪 · native-cli · 并行 3`。

---

## 随时零成本切回全 Pi + DeepSeek

如果暂时还没登录 Claude Code / Codex，想立刻体验新的 **动态 DAG 拆解 + 3 Agent 并行分工**，只需执行：

```powershell
python scripts/setup_native_cli.py --mode deepseek
python scripts/doctor.py --smoke
python run_agenthub_progress.py
```

新建 Workspace 后，三个独立 Pi Agent 会立刻基于你已配好的 DeepSeek 跑起完整动态分工。
