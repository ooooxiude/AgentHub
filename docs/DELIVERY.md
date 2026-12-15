# Final delivery / interview notes

## 实际验证证据与范围

- Stage 07.10.7.2 在用户 Windows 环境通过 110 项自动化测试（含 16 项后续移除的旧版专用测试）；真实 DeepSeek 三 Agent 协作与通知测试在前期版本通过。
- 用户提供的真实开发界面记录显示四个 Task 完成、38 次工具调用、3 次交接；该 Run 未配置验收契约，交付物与模型测试报告尚需人工核对。不宣称任意任务成功率为 100%。
- Stage 08.1/08.2 精简源码保留 94 项测试；Stage 08.3 增加 4 项本地模型配置测试。真实 Adworks Claude/GPT/DeepSeek 尚未联调，不能将配置测试描述为异构模型运行成功。
- 前期真实 Pi 测试还覆盖审批期间停止、断线重连、幂等重放及审批独立计时。故障隔离、完成契约等具有自动化测试证据，部分真实场景尚未复验。

## 简历参考表述

AgentHub｜基于 Pi Harness 的多 Agent 自主协作平台：设计 Python/FastAPI 消息驱动调度宿主，通过独立 Pi RPC 进程实现角色化会话复用及动态任务委托；使用 SQLite 事务、Request ID 幂等与 Attempt fencing 管理任务生命周期；实现 RBAC、人工审批、执行预算、故障隔离与 WebSocket 持久化事件重放；支持按角色配置模型及中转 provider，使用 DeepSeek 完成真实协作与开发场景验证。

## 面试参考表述

架构与模型解耦：Architect、Developer、Reviewer 通过 Pi 的 provider/model 配置独立选型，预留 Adworks 的 Claude/GPT/DeepSeek 接入。稳定性实验使用 DeepSeek Flash 作为统一基线，避免不同模型行为干扰宿主调度验证。真实异构模型端到端测试通过后，才描述 Claude/GPT 实际协作结果。

## 发布与范围

不再扩展 Single Agent、DAG、结构化 Handoff 或文件管理。保留核心自动化测试与已有真实联调脚本。公开发布前确认上游许可证和本地敏感配置，不上传 WorkDatabase、.env 或 Pi 认证文件。见 PUBLISH.md。
