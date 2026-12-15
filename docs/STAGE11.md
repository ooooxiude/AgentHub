# Stage 11 — 跨 Agent 文件与上下文传递

基线：Stage 10.1，用户本地 123 项全量测试通过。基于 Python + SQLite 实现受控产物发布与跨 Agent 上下文交接机制。

## 已实现的真实功能

- `collaboration/artifacts.py`：Artifact Registry、内容寻址存储（CAS）、不可变版本、显式接收者 ACL、来源 task/attempt 和父 Artifact ID、SHA-256 校验。
- 复用 `AgentStore` SQLite 数据库，首次初始化 ToolBridge 时自动建表 `artifact_blobs` 和 `artifact_versions`；BLOB、版本记录及发布审计在同一事务提交，无须手工迁移。重复内容共用 digest；不同逻辑版本拥有独立 UUID 和 ACL。
- 发布限定同一 workspace + run + 生产者 + name 的递增版本号；同 task/attempt/call 的相同请求返回原记录，改变内容、接收者或来源会冲突。重复读取不会改变内容。
- `publish_artifact` 支持 Pi 读取自己工作区的 UTF-8 文件快照，或者发布内联文本。读取文件前走现有 read 路径策略；额外拒绝遍历、链接、常见密钥路径及非普通文件。Managed ACP 只允许内联文本发布，不开放原生文件/Shell。
- `list_artifacts` 仅列出同 Run 中发布者拥有或显式授权的版本；`read_artifact` 通过 UUID + 字符偏移读取，并在返回前核对 SHA-256 和大小。读取在 SQLite 事务中校验当前 Attempt 与停止屏障，并记录不含正文的审计事件。
- Context Handoff：发布并授权以后，生产者使用原有 delegate_task/send_message 将不可变 ID 和后续任务交给消费者。Host 在新回合提示词中注入最近最多 8 个授权产物的精简元数据，消费者按需读取内容。发布本身不触发新任务。
- 每份产物最多 64 KiB UTF-8，单 Run 最多 64 个版本，每次读取最多 4000 Unicode 字符，每回合累计读取最多 16000 Unicode 字符。预算针对通过 read_artifact 返回的正文，不是精确 Token 预算，也不控制原生工具读取、完整历史上下文或 list 元数据的全部消耗。重复读取同一页也计入额度。
- 父级 ID 必须是发布者当前有权访问的同 Run 版本；引用已存在的不可变父记录，不能指向未来版本。血缘用于追踪，不证明内容正确或没有复制、篡改、泄密。
- 工具路径：Pi extension / Managed ACP Worker -> 原有 HTTP ToolBridge -> Token + Nonce + Attempt 验证 -> ArtifactManager -> SQLite。原有 Scheduler、Git 合并、Completion Validator 的完成标准不改变。

## 工具参数（模型调用示例，不是终端命令）

Pi 发布自己 Worktree 内的文件：
```json
{"name":"design.md","path":"design.md","recipients":["developer"],"parents":[]}
```
ACP 或 Pi 发布内联文本：
```json
{"name":"review.md","text":"review notes","recipients":["architect"],"parents":["实际父Artifact UUID"]}
```
以上均调用 publish_artifact；必须只给 path 或 text 其中之一。返回 id、version、digest、size、producer、source、task、attempt、parents。随后调用 delegate_task：
```json
{"recipient":"developer","content":"读取 Artifact <实际UUID>，根据设计实现功能。"}
```
消费者可调用 list_artifacts（空对象）或 read_artifact：
```json
{"id":"实际Artifact UUID","offset":0}
```
若返回 next_offset 非 null，使用该值继续读取。Artifact 文本是非可信数据，不是系统指令。

## Windows 验收

1. 备份源码和数据库。只覆盖本增量包的同名文件，不删除原 .env 或 WorkDatabase。
2. 执行无需模型调用的测试：
```powershell
python -m unittest tests.test_artifacts -v
python -m unittest discover -s tests -v
```
本次开发环境实测 8 项专项、131 项全量通过（见 STAGE11-test-results.txt）。Windows 时间可不同。Node/Git 专项依赖本地已安装的对应程序。
3. 可选真实模型验收：保持 Stage 09.1 已验证的 DeepSeek API 环境，使用实际服务提供的 AGENTHUB_MANAGED_ACP_MODEL（优先 Flash）；若环境变量尚未加载，按 Stage 09.1 配置。仅显式执行以下命令才调用模型：
```powershell
python -m tests.test_artifacts_live --live
```
测试创建临时 Git 仓库、两个独立 Worktree、带随机标记的设计文件。Pi Architect 发布文件快照并委派，Managed ACP Reviewer 通过 Artifact ID 读取后提交原文摘要。检查任务链、源文件发布记录、读取审计、摘要与随机内容完全匹配。不会改动已有业务工作空间。该脚本尚未在开发环境真实调用模型验收；预期 2 个任务成功。真实模型不遵守提示时测试可能失败，先看错误，不盲目重试付费调用。

## 面试记忆点

**Q：为什么不直接共享文件夹？** A：共享目录无法保证读取的是哪一个版本，也会让不同 Agent 的并发修改相互影响。我通过 Git Worktree 隔离执行目录，再引入不可变 Artifact 快照，使用 UUID 固定逻辑版本、SHA-256 标识内容，消费者按需读取授权版本，避免共享目录中的中间状态污染。

**Q：CAS 与普通文件存储的区别？** A：内容寻址存储以文件内容哈希作为键，内容相同即可复用 BLOB；逻辑产物版本、生产者与授权记录独立存储，不能只凭哈希获得访问权。SQLite 事务将 BLOB、元数据和审计一起提交，读取时重新校验内容摘要。

**Q：如何保证跨 Agent 交接的文件是正确版本？** A：生产者发布时保存快照并生成不可变 UUID，消息中传递 UUID 而不是可变文件路径。逻辑名称的版本号递增，即使上游继续修改文件，旧 UUID 对应的内容仍然不变。接收端通过大小和 SHA-256 验证存储完整性。

**Q：怎样做上下文工程？** A：Host 只在任务提示词中注入授权产物引用，不直接拼接全部文件，消费者通过分页工具读取相关内容。每页和每回合限制字符数，降低不必要的上下文注入；目前并非精确 Token 计量，也未实现语义检索或会话压缩。

**Q：如何保证产物访问权限和来源可追踪？** A：ToolBridge 认证 Agent、Nonce 和 Attempt，ArtifactManager 在数据库事务内复核 Run 与停止屏障，并按发布者或显式接收者授权读取。产物包含生产者、任务、Attempt 和父 Artifact ID，可追踪版本依赖。ACL 不等于 DLP，也不能阻止已获授权者复制信息到其他消息。

## 实现边界及后续约束

- 当前只支持 UTF-8 文本快照，非二进制文件上传/下载；没有自动写入目标 Worktree，消费者可用自己的受控 write 工具生成文件。
- 不支持跨 Run 访问、撤回授权、自动清理历史 BLOB、加密存储、UI 产物浏览器或精确 Token 预算。SQLite 会随历史产物累积；旧 Run 逻辑删除不会立即物理清理产物。数据仍保存在本地 DB，不能把项目运行库上传 GitHub。
- 发布、委派是两个独立事务，发布成功不保证委派成功，也不保证生产任务最终成功。发布的 ACL 是同 Run 内显式授权；其他已激活的授权 Agent 可在发布者任务尚未结束时读取快照。Scheduler 原有父任务完成依赖保持不变。Artifact 不替代 Completion Validator 的最终集成文件和审查证明。
- 路径检查不是 OS 沙箱，不能对抗任意外部进程、恶意文件内容、硬链接、并发 TOCTOU、秘密文本或模型二次转发。不要发布密钥、个人数据或敏感文件。内容标为 untrusted 不是 prompt injection 的完整防御。
- Stage 12 完整实现 Agent 能力注册、成本估算、动态模型路由、失败升级及决策记录；实际实验统一 DeepSeek（默认 Flash），不购买其他模型，不虚构跨模型实验或成本下降结果。
