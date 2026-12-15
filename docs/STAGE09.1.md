# Stage 09.1：受控 ACP 协作工具桥接

## 目标与范围
保留 Stage 09 的 Pi 和独立 ACP 接入，新增 `acp-managed`：由 AgentHub 自带的 Python ACP Worker 执行 DeepSeek Chat Completions 工具循环。其会话通过 ACP v1 子集通信，工具经现有 HTTP ToolBridge 交给主机执行。不直接信任第三方 ACP 自带工具，不是通用 ACP/MCP 桥或 OS 沙箱，不是 Claude Code/Codex 接入。

## 关键实现
- `agent_runtime/managed_acp.py`：固定 host-owned worker 路径，不从模型或工作区加载任意命令；仅接受 deepseek provider。
- `agent_runtime/managed_acp_worker.py`：独立 ACP 子进程、JSON-RPC、DeepSeek 工具调用循环，最多 8 轮模型请求，每轮输出上限 2048 tokens；模型选择来自持久化 AgentConfig。HTTP 禁止重定向及环境代理。允许 list_agents、delegate_task、send_message、notify、complete_task，不暴露文件、shell、外部 MCP server、approval gate 或 review_verdict。不能声称文件审查或测试通过。模型回包不直接执行代码。
- `registry.py`：三类 Runtime 和能力元数据，普通 acp 继续 fail-closed；能力元数据为 Stage 12 的调度基础，并非成本调度已实现。
- `acp_session.py` / `tool_events.py`：受控工具事件映射至原有 Pi 事件格式，供预算与持久化事件记录复用；纯文本增量仍为 runtime_text_delta。未实现通用事件/usage 映射。
- `tool_bridge.py`：再次校验受控 Worker 的工具白名单与禁止 review attestation；沿用 bearer token、turn nonce、task attempt、执行预算、消息幂等与完成提案，不能凭借模型输出直接完成任务。工具失败不自动重试。
- `model_profile.py`：默认全 Pi；仅新建 workspace 可选择 communication-only reviewer，正常代码审查请继续使用 Pi。

## 零费用测试
```powershell
python -m unittest tests.test_managed_acp -v
python -m unittest discover -s tests -v
```
本次环境 106 项通过（新增 5 项）。跨 Runtime 测试中 Pi 由 stub 替代，ACP 是真实子进程，模型 HTTP 响应由 fixture 替代；真实的 JSON-RPC、HTTP ToolBridge、SQLite、消息调度及任务回传均被执行。不是实际模型能力评估。

## 可选真实 DeepSeek 联合验收
保留原有 Pi + DeepSeek 配置。给本地 `.env` 增加：
```dotenv
DEEPSEEK_API_KEY=你的本地密钥
AGENTHUB_MANAGED_ACP_BASE_URL=https://api.deepseek.com
AGENTHUB_MANAGED_ACP_MODEL=你的DeepSeek服务实际模型ID
```
若使用其他 DeepSeek API 服务商，填写其实际 HTTPS OpenAI-compatible API base URL（不含 /chat/completions）和对应模型 ID；确保是 DeepSeek 且支持 function calling。默认 Pi 模型 alias 不保证可直接用于 HTTP API。不要把密钥提交到 Git。脚本使用临时数据库和 workspace，不修改现有数据。
```powershell
python -m tests.test_managed_acp_live --live
```
该命令会真实消费 DeepSeek Token；当前未运行。预期任务路径 architect(Pi) -> reviewer(managed ACP) -> architect(Pi)，最终三任务 succeeded 且 ACP_RELAY_OK 回传；失败如实记录，不自动重跑。正常项目启动不需要此配置；若专门在 Web 中测试通信任务，设置 AGENTHUB_REVIEWER_RUNTIME=acp-managed 后新建 workspace，旧 workspace 不变。代码项目保持 pi。

## 面试记忆点
**问：如何把不同 Runtime 接入统一调度？** 答：通过 Runtime Registry 声明协议和治理能力，TeamSessions 创建对应适配器，ACP 客户端通过 JSON-RPC 管理独立会话。受控 ACP Worker 与 Pi 共用主机的 ToolBridge，因此上层无需重写消息总线和调度器。

**问：如何防止新 Runtime 绕过权限？** 答：普通外部 ACP 不具备桥接能力时拒绝进入调度；内置 ACP Worker 只暴露消息工具，主机再校验 token、nonce、attempt 和工具白名单，不允许执行 shell、文件或提交代码审查证明。受控 Worker 不等同于对任意程序的安全沙箱。

**问：如何实现工具事件标准化？** 答：把受控 ACP 的 tool_call 和 tool_call_update 转换为统一的 tool_execution_start/end，保留 call ID、名称及错误标志，原有预算监控和事件存储继续复用。暂未实现所有 ACP 通知与 Token usage 的统一映射。

**问：为什么不直接使用昂贵模型？** 答：Runtime 是执行协议和工具循环，不等同于模型。Pi 与受控 ACP 可使用同一 DeepSeek 系列，先用协议和故障测试证明架构功能，真实模型测试只使用 DeepSeek，避免虚构其他模型的运行结果。

## 简历边界
可描述：构建可插拔 Runtime 注册与会话适配机制，统一 Pi RPC 与受控 ACP 的协作工具桥接、事件映射及持久化任务调度。暂不可描述为已完成第三方 ACP/Codex/Claude 原生工具治理或真实跨模型评测。

## 后续约束
Stage 10 Git Worktree、Stage 11 Artifact、Stage 12 能力与成本感知调度均保留。Stage 12 完整实现能力注册、成本计算、路由、失败升级；实验仍统一使用 DeepSeek（优先 Flash）。本阶段不引入付费其他模型。当前 ACP 仅消息协作，不具备通用文件/终端审批桥，真实模型联合验收待本地执行。
