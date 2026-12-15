# Stage 10.1 — 并发文件治理与受控成果集成

基线：Stage 10（113 项测试通过）。使用 Python 标准库 OS 文件锁实现工作区互斥生命周期治理。

## 已实现与边界

- IntegrationManager：持久化 SQLite 变更集、文件/目录范围保留、大小写保守冲突检测、Agent 独占范围、取消/终态释放；标签由操作者提供，不是 Scheduler 自动绑定的 task_id/attempt。
- 在存在活跃保留计划时，原有审批层的 write/edit 只允许所属 Agent 写入 reserved 范围；queued 范围禁止写入。read、RBAC、原有审批规则保持不变。无计划时兼容 Stage 10。Shell 不是安全沙箱，人工 Git 操作也不受此路径检查保护。
- Changeset：只收集已经提交的、干净的工作区；记录 merge-base、固定 commit SHA、修改文件列表；改名按删除和新增处理；不会自动提交未跟踪文件或秘密。
- Integration Queue：SQLite 持久化，按 enqueue 顺序 FIFO，操作者一次 apply 一条；检测源分支变化及集成分支新增重叠路径，保守拒绝。
- Merge Validator：Git 三方合并 `--no-ff --no-commit`，暂存 diff whitespace 检查及路径范围验证通过后才 commit；失败且 HEAD 未变时 abort，保留源分支。没有自动运行项目测试，不把 diff check 称为语义测试；应用代码测试须另行人工执行。
- 维护锁：RunService 首次创建 workspace runtime 时获取，成功关闭会话及 bridge 后释放；两个维护 CLI 共用非阻塞 OS 文件锁。未接入该锁的直接 Python 调用、外部 Git 或孤立子进程不受保护，仍须关闭 Host 和 Agent 并人工确认。不要删除 maintenance.lock。
- 恢复：Git 与 SQLite 不是原子事务；先写 applying，再执行 Git。异常中断阻止新 RunService runtime 和集成操作；recover 仅在干净 HEAD 未变或恰好匹配预期 merge parents 时标记失败/合并，不自动重放、reset 或删除源分支。

## Windows PowerShell 验收

覆盖更新后执行（无需 API Key）：

```powershell
python -m unittest tests.test_integration -v
python -m unittest discover -s tests -v
python -m scripts.manage_integration --help
```

预期 10 项专项、123 项全量通过。建议使用新建的测试 Workspace。以下示例假设已经按照 STAGE10.md 创建 Git 仓库、初始提交、Worktree；所有维护命令要求 Host 和 Agent 已停止，`$wid` 为实际 UUID。不要对生产仓库试验。

```powershell
python -m scripts.manage_integration $wid reserve --agent developer --label feature-a --path feature.txt --host-stopped
```

记录返回 JSON 的 id 为 `$cid`。可启动 Host，令 Developer 在其工作区创建 feature.txt；其他 Agent 的写入在存在计划时会被拒绝。关闭 Host 及 Agent 后进入 Developer Worktree，人工检查文件，不要使用 git add .：

```powershell
$worker = "WorkDatabase/workspaces/$wid/worktrees/developer"
Set-Content -Path "$worker/feature.txt" -Value "feature"
git -C $worker add -- feature.txt
git -C $worker commit -m "feature a"
python -m scripts.manage_integration $wid enqueue --id $cid --host-stopped
python -m scripts.manage_integration $wid status --host-stopped
python -m scripts.manage_integration $wid apply --host-stopped
```

检查 status 为 merged，集成目录包含 feature.txt。运行项目实际测试（人工），确认后可按 Stage 10 的 sync 命令同步其他 Agent。所有未完成保留/队列项取消或处理前，旧的 worktree 维护命令禁止修改，以避免绕过集成计划。取消：`python -m scripts.manage_integration $wid cancel --id $cid --host-stopped`。

若出现 applying，先确认没有运行中的进程、检查 git status/log 与源分支。若存在明确属于此次的未提交合并，在人工确认后可 git merge --abort；如果 HEAD 不符合预期请保留现场。`python -m scripts.manage_integration $wid recover --id $cid --host-stopped` 只做日志对账，不会自动重放。源 SHA 已变化、范围重叠时，保留代码，人工取消并重新规划，不自动重试。

## 面试记忆点

**Q：如何在并行 Agent 中避免修改冲突？** A：在 Git Worktree 物理目录隔离基础上，我引入持久化范围保留，根据文件或目录前缀进行冲突检测，审批层根据 Agent 身份检查写入是否落在保留范围内。提交后再以 Git Diff 验证实际变化，形成执行前与集成前双重约束。当前范围为人工预分配，未绑定任务 attempt。

**Q：如何保证提交成果没有在等待期间被替换？** A：将源 commit SHA、merge-base 与路径集合写入 SQLite 队列，集成时重新核对源 HEAD 与集成分支的变化，拒绝过期或重叠成果，并按入队顺序串行处理。

**Q：为什么合并不直接 commit？** A：先使用 Git --no-commit 生成暂存合并结果，再检查 diff 与文件范围，只有通过检查才提交。若冲突或验证失败且集成 HEAD 未移动，执行 merge abort，保留源分支。当前验证是确定性结构检查，不是完整代码测试。

**Q：Git 和 SQLite 无法放在同一事务里怎么办？** A：先持久化 applying 日志，再执行 Git。中断后通过持久化屏障禁止自动重试，由操作者检查 HEAD 与预期父提交后进行状态对账，避免重复合并和盲目回滚。

**Q：asyncio.Lock 为什么不够？** A：它只约束同一事件循环中的协程，不能阻止独立 CLI 进程同时维护工作区。因此本项目通过 Windows msvcrt 或 POSIX flock 实现跨进程互斥，Host runtime 生命周期与维护操作共用锁。外部 Git、非受控进程不在保证范围内。

## 后续范围

尚未实现 Scheduler 自动任务级范围声明/绑定 Attempt、自动 commit、运行中集成、自动执行项目测试及业务语义回滚。Stage 11 继续完善跨 Agent Artifact 与上下文传递；Stage 12 完整开发能力注册、成本估计、路由与升级，真实模型实验只使用 DeepSeek（默认 Flash）。
