# Stage 08.1 — Clean source distribution

基线：Stage 07.10.7.2。此目录仅包含新版 8001 多 Agent 工作台及其核心测试；不包含旧 DAG、Single Agent、原 React 构建产物、运行数据、密钥和本地配置。不要将本压缩包直接覆盖旧目录来期待删除旧文件。建议解压到独立目录，保留旧目录作为备份。

## 迁移（Windows）

1. 结束原服务，确认没有活动 Run 或需要核查的执行；不要从仍在运行的数据库复制文件。
2. 解压到新的 AgentHub-clean 目录。首次启动可使用已有 Python 环境；Node.js 和 Pi 1.2.0 必须已安装，认证仍使用原来的 Pi 本地配置（无需复制到源码目录）。
3. 若要保留工作空间及历史记录，在原服务完全停止后将旧目录的整个 WorkDatabase 复制到新目录（包括 SQLite 的 WAL/SHM，如存在）；可另行备份旧 .env，并仅复制必要配置到新目录的 .env。运行数据不是发布内容。历史绝对路径仍指向旧目录，旧 Pi 内存上下文不能恢复；迁移后验证历史和实际文件。不要删除旧目录直至确认数据正常。
4. 在新目录执行 `python -m unittest discover -s tests -p "test_*.py" -v`，预期 94 项核心测试（16 项纯旧模块测试退出，保留 2 项共用 RPC 与工具事件测试）。
5. 执行 `python run_agenthub_progress.py`，浏览器打开 http://127.0.0.1:8001/ 。不需要 npm build。若需新 Python 环境，requirements.txt 列出本次回归使用的直接依赖版本；在 Windows 重新安装的兼容性未验证。
6. 运行 `python -m tests.test_scheduler_live` 与 `python -m tests.test_notifications_live`，再验证原有历史或一次正常任务。仅真实 Pi 环境可执行。

## 来源与限制

AgentHub 源自用户提供的 NexusFlow/AgentHub 基线及后续阶段补丁。NexusFlow README 声明 MIT，但提供的原始压缩包未包含根级 LICENSE 文件；发布前须核实上游版权声明和完整许可，不在此自行补造版权。前端 marked 的许可证原样保留。

本阶段未删除用户本地任何文件，未调整调度、权限、安全边界、数据库结构或前端业务行为。仅修正测试夹具清理、入口及 API 文档字符串，并整理最小源码目录。完整发布安全审计与正式 README 留到后续阶段。未执行真实 Pi、Windows 新环境安装或用户本地数据迁移验证。
