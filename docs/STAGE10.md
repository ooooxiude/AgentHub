# Stage 10 — Git Worktree 工作空间隔离（基础版）

## 1. 实现范围
以 Stage 09.1 为底座，采用显式解析基准提交、独立分支创建及异常处理的 Git Worktree 隔离方案。当前 Workspace `files/` 是集成仓库，`worktrees/<agent_id>` 是同一仓库的独立检出，分支 `agenthub/<workspace_uuid>/<agent_id>`。默认仍使用共享目录，不自动修改旧工作空间。显式启用后，TeamSessions 按 Agent 路由 cwd；审批策略使用该 Agent 的目录；review attestation 从 Reviewer 自己的目录采集，最终 Completion Validator 仍验证 `files/`，不会把未合并工作区作为最终交付。ACP-managed 仍仅支持通信工具。

## 2. 本地安装与测试（Windows PowerShell）
将增量包中的 AgentHub 目录覆盖到已通过 Stage 09.1 验收的 AgentHub，保留 `.env` 和运行数据。Git 需可从 PATH 执行（建议 Git 2.40+）。

```powershell
Set-Location 'C:\path\to\AgentHub'
git --version
python -m unittest tests.test_worktree -v
python -m unittest discover -s tests -v
```
预期 7 项专项及 113 项全量通过；Git 缺失时专项会跳过，不能算验收通过。本阶段无需 API，真实模型调用仍统一 DeepSeek，默认 Flash。

## 3. 操作员手动验收
建议新建专用 Workspace，不使用有业务数据的旧 Workspace。通过 UI 创建后关闭 Host 和全部 Agent 进程；确认无未结算任务（如存在须先按原恢复流程处理）。`--host-stopped` 是人工确认，不是进程检测或跨进程锁。维护过程中不要启动其他 Host 或 Git 操作。只在可信本地 Git 仓库运行；Git 配置、hooks、filters 与外部程序可能执行代码。不要将真实密钥放进仓库。

```powershell
# 查看 workspace ID（选自己新建的测试 workspace）
Get-ChildItem .\WorkDatabase\workspaces -Directory
$wid = '替换为测试workspace的UUID'
$repo = Join-Path (Resolve-Path .\WorkDatabase\workspaces) "$wid\files"
# 仅对新建的空 files 目录初始化，不要对现有仓库重复 init。
git -C $repo init -b integration
git -C $repo config user.name 'AgentHub Test'
git -C $repo config user.email 'test@example.invalid'
Set-Content -Path (Join-Path $repo 'base.txt') -Value 'base'
git -C $repo add -- base.txt
git -C $repo commit -m 'Initial test base'
python -m scripts.manage_worktrees $wid enable --host-stopped
python -m scripts.manage_worktrees $wid status
$dev = Join-Path (Split-Path $repo) 'worktrees\developer'
$review = Join-Path (Split-Path $repo) 'worktrees\reviewer'
Set-Content -Path (Join-Path $dev 'feature.txt') -Value 'developer output'
Test-Path (Join-Path $review 'feature.txt') # False
# 检查 diff、确认文件范围后，只提交明确文件
 git -C $dev status --short
 git -C $dev add -- feature.txt
 git -C $dev diff --cached
 git -C $dev commit -m 'Developer output'
python -m scripts.manage_worktrees $wid merge --agent developer --host-stopped
python -m scripts.manage_worktrees $wid sync --agent reviewer --host-stopped
Get-Content (Join-Path $review 'feature.txt')
```
在新开工作空间启用后可启动 UI，提交只涉及单个 Agent 的本地编码任务，验证文件落在相应 worktree；需要跨 Agent 交付时暂时使用人工停机合并和同步流程。当前不是全自动交付模式。不要承诺模型执行后自动满足集成目录的验收合同。

可选清理（确认各分支已合并，文件干净，并停止所有进程）：
```powershell
python -m scripts.manage_worktrees $wid remove --agent architect --host-stopped
python -m scripts.manage_worktrees $wid remove --agent developer --host-stopped
python -m scripts.manage_worktrees $wid remove --agent reviewer --host-stopped
python -m scripts.manage_worktrees $wid disable --host-stopped
```
保留分支，不强制删除。如果出现冲突或异常，使用 `git worktree list`、`git status` 查看状态；不使用 `reset --hard` 或 `git clean -fd` 自动恢复。部分创建失败会保持 marker，使缺失工作目录拒绝调度；处理问题后可重新 enable，现存正确 worktree 不会被覆盖。重新挂载保留的分支不会自动同步到集成分支，需显式 sync。已启用后禁止运行中修改工作空间模式或切换分支；Git Worktree 不是 OS 沙箱，批准的 Shell 可访问其他文件。

## 4. 面试学习
### 4.1 Git Worktree 与 Git clone
Worktree 共享 Git 对象库与 refs，各自有独立 checkout 和 index。每个 Agent 使用不同分支及 cwd，常规文件操作不会直接覆盖其他 Agent 的未提交工作。同一分支默认不能同时被多个 worktree 检出。

**问：为什么不用多个 clone？** 答：Worktree 能复用同一个 Git 对象库，减少重复存储，并通过不同分支管理独立的工作目录；相比共享 cwd，能显著减少并发覆盖。但分支合并冲突仍需处理，而且不能替代进程级安全隔离。

### 4.2 Session 路由与权限
`Workspace.agent_files()` 在共享模式返回原目录，隔离模式验证 Git 登记和对应分支，缺失时拒绝启动；TeamSessions 在创建子进程时传入独立 cwd。审批仍绑定任务 attempt 与角色，并校验 Agent 自身目录下的目标路径。

**问：如何保证隔离后原有审批机制不失效？** 答：执行目录和权限检查根目录必须一致，不能继续用共享目录校验相对路径。Host 根据任务的真实接收者获取其工作目录，不信任模型声明的 Agent ID；原有工具审批和任务身份校验保持不变。

### 4.3 合并与异常恢复
合并只由操作员显式触发，要求集成目录和源工作区干净；失败且存在 MERGE_HEAD 时使用 merge --abort，保留源分支。同步使用 --ff-only，拒绝覆盖分叉历史。清理仅允许已合并且干净的工作树，保留 Git 分支。

**问：并行写同一个文件怎么办？** 答：Worktree 避免两个 Agent 直接写同一物理文件，但不同分支仍可能修改同一代码行，产生合并冲突。当前实现依靠 Git 三方合并，发生冲突时中止合并并保留源分支，避免直接覆盖或丢失成果。

### 4.4 实现边界
当前支持显式启用、路由、路径审批、人工合并/同步、保守清理；不包含自动按文件粒度分配所有权、跨 Agent 自动产物传递、自动合并与调度原子提交、合并后自动测试、跨进程维护锁或 OS 沙箱。Stage 11 将重点解决 Artifact Handoff 与上下文传递；需要另行设计在线合并与审查流程，不能将当前人工流程宣称为完全自动化。未在本轮实际调用 DeepSeek，未做真实 Windows 运行验证。
