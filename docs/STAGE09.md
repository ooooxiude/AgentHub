# Stage 09：异构 Agent Runtime（基础实现）

## 已实现
- `agent_runtime/registry.py`：独立于模型的 Runtime 注册表，拒绝未知及重复注册；桥接能力显式声明。
- `AgentConfig.runtime`：默认 `pi`，历史 workspace.json 缺少此字段时仍可加载。
- `TeamSessions`：按 Agent 的 runtime 创建 session，保留每 Agent 的锁、会话复用、显式 reset 和失败隔离。
- `agent_runtime/acp_session.py`：ACP v1 JSON-RPC stdio 最小客户端，initialize、session/new、session/prompt、文本流、关闭及超时清理；拒绝客户端文件/终端方法和权限请求。
- `ToolBridge.make_team`：只接受已声明支持现有治理桥接的 Runtime；ACP 暂不允许进入自动调度，避免绕过 Pi 工具审批和完成协议。

## 架构设计要点
- 独立 Runtime 注册表与能力声明校验，避免调度代码依赖特定执行协议。
- 按注册信息路由至对应 Session 适配器，并保持逻辑 Agent 会话隔离与复用。

## 本地测试
```powershell
python -m unittest tests.test_runtime_registry -v
python -m unittest discover -s tests -v
```
本次环境 101 项 unittest 通过（其中新增 3 项）；ACP 使用本地模拟子进程，不消耗 Token。未运行真实 DeepSeek API 或真实 ACP 服务。原有 live 脚本不是本次 unittest 的真实模型验收。

## 可选 ACP 配置
`AGENTHUB_ACP_COMMAND_JSON` 是由可信本地操作者配置的 JSON argv 数组；不接受模型或 workspace 提供的可执行命令。真实 ACP 服务的模型由该服务自身配置，provider/model 字段仅是 AgentHub 元数据，不代表已强制远端使用该模型。仅使用已明确配置为 DeepSeek 的可信服务；不要直接启用其他付费模型。没有配置时拒绝启动。

独立会话验证示例（需要已安装并配置为 DeepSeek 的 ACP 服务）：
```python
from dataclasses import replace
from collaboration.agent_config import default_team
from collaboration.workspace import WorkspaceManager
from collaboration.team_sessions import TeamSessions

async def demo():
    agent = replace(default_team()[0], runtime='acp')
    ws = WorkspaceManager().create('ACP test', [agent])
    async with TeamSessions(ws) as team:
        result = await team.prompt(agent.id, '只回复 hello，不使用工具')
        print(result.success, result.output)
```
默认团队继续使用 Pi + DeepSeek Flash，无需 ACP 服务。

## 尚未完成的验收
1. 真实 DeepSeek ACP 服务的协议互操作和模型配置核验。
2. ACP 的 AgentHub 协作工具接入、权限审批、预算事件映射和 completion 验证（建议通过受控 MCP 工具桥接及能力检查）。当前 fail-closed，不能宣称 ACP 与 Pi 已完成真实跨 Runtime 协作。
3. 其他原生 CLI adapter、完整统一事件协议、ACP 工具事件与 usage 映射、协议级 cancel；当前取消通过终止子进程处理，不能保证外部副作用回滚或进程树全部清理。
4. ACP 不是 OS 沙箱；只能运行可信本地服务。其自带工具权限由服务自身决定。

## 面试记忆点
**问：为什么要做 Runtime Adapter？** 答：模型与执行引擎是两个不同维度，注册表根据 Agent 配置选择对应的 Session 实现，上层通过 start、prompt、close 接口执行，避免调度代码依赖特定协议。

**问：Pi RPC 和 ACP 有什么区别？** 答：Pi RPC 是 Pi 的原生进程通信接口；ACP 是 Agent Client Protocol，通过 JSON-RPC 约定初始化、会话建立和交互等方法。两者的消息格式不同，因此通过独立适配器封装。当前 ACP 仅支持基础会话交互。

**问：如何保证并发会话不串线？** 答：每个逻辑 Agent 拥有独立 Session 槽位和 asyncio.Lock，单个会话串行执行，不同 Agent 可并行。协议层检查请求 ID 与会话 ID，异常后关闭并要求显式 reset，避免自动重放有副作用的任务。

**问：为什么 ACP 暂时不允许进入自动调度？** 答：原先的工具审批和任务完成机制绑定 Pi 扩展，ACP 尚未实现等价的受控工具桥。注册表明确标注桥接支持能力并拒绝不满足约束的 Runtime，避免为了兼容性牺牲执行治理。

## 简历（当前可如实描述）
设计可插拔 Agent Runtime 注册与会话适配机制，封装 Pi RPC 与 ACP JSON-RPC 基础会话接口，实现会话路由、复用及异常清理。

## 后续约束
Stage 10–12 继续增量开发；真实模型实验仅使用 DeepSeek，默认 Flash，必要时 Pro；成本感知能力注册与模型路由完整实现，其他模型仅作为扩展配置或 mock，不伪造跨模型实验数据。
