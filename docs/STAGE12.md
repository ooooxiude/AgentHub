# Stage 12 — 能力与成本感知的多 Agent 动态调度

## 1. 目标与真实实现边界

Stage 12 在 Stage 11 的 ToolBridge、TeamSessions、Scheduler 与 SQLite 之上增加可选路由策略。关闭配置时维持旧行为，开启时 Host 为每次执行选择模型并创建新会话（包括同一模型），只保留持久化任务、通知和 Artifact 引用，不自动迁移原有进程内历史。保留 Agent ID、角色、Runtime、provider、RBAC、审批、Artifact ACL 和 Attempt 屏障。模型只从该 Agent 已注册的 provider/runtime/模型白名单选择，不跨 provider 自动切换；不同 provider 可配置给不同逻辑 Agent。Managed ACP 仅支持 DeepSeek 及受控通信。默认所有真实实验只使用 DeepSeek，其他模型只做配置/模拟验证。

## 2. 能力与负载路由

`CapabilityRegistry` 注册 Agent 的能力标签、允许的模型与最低 tier。`ModelProfile` 注册 Runtime、provider、模型 ID、能力标签、tier、上下文容量、输出估计、每百万 Token 单价和并发限制。能力和 tier 是 Host 声明，不是自动推断或经过实测的模型排名。`list_agents` 在启用路由时提供能力标签。原有 `delegate_task` 支持 `recipient: capability:communication` 等选择器；只有 delegate_task 支持该语法，send_message/notify/Artifact ACL 仍使用实际 Agent ID。Host 排除自己，筛选候选，优先空闲 Agent，其次估计成本、负载、ID；选择与入队在同一 SQLite 事务内完成，重复 call ID 返回原任务。入队并不预留执行预算，实际领取时重新检查。选择结果通过 `agent_routed` 记录。能力标签不授予权限；受控 ACP 仍不能执行原生文件/终端工具或证明代码审查。

## 3. 成本计算与调度

所有价格单位 USD / 1,000,000 tokens，金额转换为整数 micro-USD（1 USD=1,000,000 micro-USD），向上取整。输入估计=完整 Host prompt UTF-8 字节数+配置的 overhead；输出估计=profile.output_tokens。缓存价格在未知道命中率时使用输入类最高单价估计。能力、provider、Runtime、模型允许列表、tier、上下文窗口和任务预算是硬筛选条件，之后按估计成本排序，结合并发限制及 Run 剩余额度选模型。输出估计并不强制改变 Pi 实际生成上限，Managed ACP 仍固定每轮最多 2048 输出 tokens、最多 8 次模型请求。实际多轮输入、工具返回、隐藏 prompt 和输出可能超过估计，因此这里是**预算准入，不是供应商侧硬消费上限**。

`CostLedger.reserve` 使用 BEGIN IMMEDIATE 原子校验 active Attempt、stop barrier、Run 已预留/实际成本、同模型活跃执行数量，再按 (task_id, attempt) 插入唯一决策并发出 `model_routed`。`finish` 按同一主键结算一次；Pi 聚合 assistant message_end 的 usage，Managed ACP 聚合各轮 prompt/completion/cache hit。实际金额是用配置单价乘报告 token 数得出的估算，不是发票。缺失/不完整用量标为 unknown，保留估计占用，拒绝同 Run 后续新准入；正在执行的其他任务不因此自动取消。崩溃遗留未结算记录也保守阻止同 Run 后续准入。不自动补账或重放任务。`model_usage` 记录超预算标记，但不能撤销已产生费用。价格变化后应重启 Host 并使用准确单价。

## 4. 渐进升级

默认关闭 `escalate_next_run`。启用后，仅在同 Workspace、同 Agent、完全相同的用户根任务内容且最近一次相关任务 failed、已有 run_settled 时，对新提交的 Run 提高最低 tier。由用户显式新提交，不自动重试有副作用的任务、不自动重放工具；没有高 tier 候选就拒绝。并不意味着代码已通过验证或知道上次失败原因。

## 5. 使用与验收（Windows CMD）

先运行不调用 API 的专项及全量测试：

```bat
python -m unittest tests.test_cost_routing -v
python -m unittest discover -s tests -v
```

配置默认关闭，不影响旧 workspace。需要启用时先停止 Host，把 `config/cost-routing.example.json` 复制为 `config/cost-routing.local.json`，按照本地实际 API 供应商填写精确模型 ID、实际上下文长度、input_price/output_price（美元/百万 token）、可选 cache_read_price/cache_write_price；模板中的 null 刻意无法启用，避免用假价格计费。若不使用 ACP，可以删除对应 profile 和允许模型；如需验证 Pro，增加同 provider/runtime 的实际 DeepSeek Pro profile，tier=2，填写单价并加入该 Agent 的 models 白名单。示例预算仅为配置值，不是报价。不要将 API key 写进此 JSON，继续使用已通过 Stage09.1 的本地 .env。

```bat
set AGENTHUB_COST_ROUTING_CONFIG=config\cost-routing.local.json
python -m tests.test_cost_routing_live --live
```

真实测试只接受 DeepSeek provider，需要保留 Pi architect + Managed ACP reviewer 的两组 profile、reviewer communication 能力以及 Stage09.1 的环境变量。它最多创建两个任务，使用真实 API，要求模型完成指定 capability 委派并提供完整 usage；若供应商缺少 usage、模型未按提示调用、预算过低或价格/ID 错误，测试可能失败，不能降低验收标准。此脚本没有在交付环境调用真实 API。通过后，可在同一个 CMD 环境中执行 `python run_agenthub_progress.py` 启用正常业务路由。关闭：`set AGENTHUB_COST_ROUTING_CONFIG=`（如果写入 .env 也要清空），重启 Host。

持久化审计：

```bat
python -m scripts.show_cost_decisions <run_id>
```

报告以 micro-USD 保存单条记录，显示已知成本及未结算估计；complete_usage=false 时不可将已知金额视为总费用。

## 6. 面试记忆点

**Q：如何实现能力感知调度？** A：通过 Host 注册逻辑 Agent 能力标签和模型 Profile，模型通过 capability 委派请求能力而不是固定 Agent ID，Host 筛选能力匹配的执行者，结合队列负载与成本选择实际接收者，在同一事务内持久化路由和任务。领取时再对允许模型、上下文和预算做准入检查，避免仅凭模型输出决定权限。

**Q：成本如何计算？** A：输入输出及缓存 Token 分别乘配置单价，按百万 Token 换算并向上取整成 micro-USD。执行前估计成本并原子预留，执行后使用模型报告的多轮 usage 结算。估计不是精确 tokenizer，不是硬消费上限，缺失 usage 标为 unknown。

**Q：并发任务如何避免同时超出预算？** A：通过 SQLite BEGIN IMMEDIATE 将读取 Run 剩余预算、模型并发计数和插入预留记录放入同一写事务，利用 task_id + attempt 唯一约束实现幂等。实际超过预留时记录超预算并阻止后续不满足准入条件的任务，不能撤回已经发生的请求。

**Q：为什么失败不直接换模型重跑？** A：Agent 任务可能已经修改文件、发送消息或产生其他外部副作用，自动重试会导致重复副作用。系统保留原有 Attempt 屏障，只有用户显式提交新的相同根任务且启用升级策略时才提高模型 tier，不隐式重放。

**Q：为什么成本路由开启后使用新 Session？** A：不同模型的上下文和历史用量难以比较，旧会话还可能包含未持久化状态，因此每轮创建新 Session，重新注入角色和任务及授权 Artifact 元数据。代价是丢失进程内历史、额外启动开销和潜在缓存损失，默认关闭以保留旧行为。

**Q：如何验证多模型调度但控制 API 费用？** A：通过 Mock Profile、真实 SQLite 和 HTTP ToolBridge 测试筛选、路由、负载、预算并发及升级；真实 smoke test 只使用 DeepSeek。不能把配置能力或模拟节省视为其他模型实测效果。

## 7. 简历（实现范围）

构建能力、成本与负载感知的多 Agent 调度机制，通过模型 Profile、SQLite 原子预算预留、Token 用量结算和显式失败升级实现动态任务分配与可审计模型路由。

限制：没有在线学习的成功率预测、自动跨 provider 迁移、硬美元消费上限、实时供应商价格抓取、精确 tokenizer、全自动副作用安全重试、成本可视化 UI 或实测跨模型节省比例。生产级价格/账单校准需要额外验证。
