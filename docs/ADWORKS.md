# Adworks 三模型接入

控制台：https://www.adworks.com.cn/dashboard 。此地址是用户指定的控制台，不是已核实的 API Base URL。当前无法读取该站账户内的接口文档；不得猜测端点、模型 ID、协议或价格。

## 本地设置

在控制台创建三个有相应模型权限的 API Key（若平台支持分别限制模型，建议启用），从其接口文档/接入示例复制实际 API Base URL 和模型 ID。不要把真实 Key 发到聊天、写入 README、命令行参数或提交到 Git。第三方中转站会接收模型请求内容；不要传输敏感项目数据。

PowerShell，在 AgentHub-clean 下：

```powershell
# 若已有 .env，直接编辑，不要覆盖
if (!(Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
```

保留原时间预算设置，按控制台填写三组变量（以下为空值模板）：

```dotenv
AGENTHUB_MODEL_PROFILE=relay
AGENTHUB_CLAUDE_BASE_URL=
AGENTHUB_CLAUDE_MODEL=
AGENTHUB_CLAUDE_API_KEY=
AGENTHUB_CLAUDE_API=openai-completions
AGENTHUB_GPT_BASE_URL=
AGENTHUB_GPT_MODEL=
AGENTHUB_GPT_API_KEY=
AGENTHUB_GPT_API=openai-completions
AGENTHUB_DEEPSEEK_BASE_URL=
AGENTHUB_DEEPSEEK_MODEL=
AGENTHUB_DEEPSEEK_API_KEY=
AGENTHUB_DEEPSEEK_API=openai-completions
```

如果控制台明确说明支持 OpenAI Chat Completions，才选 `openai-completions`；Responses 选择 `openai-responses`；Anthropic Messages 选择 `anthropic-messages`。具体 Base URL 按 Pi 对该协议的要求填写，不要直接填控制台 URL 或盲目追加 `/v1`。按实际模型能力调整各组 `CONTEXT_WINDOW` / `MAX_TOKENS`；模板默认 32000/4096 是保守配置示例，不是厂商规格。自定义模型暂设置 reasoning=false、text-only，成本字段为 0 占位（不是免费）。

```powershell
python scripts/configure_relay.py
python scripts/configure_relay.py --apply
python -m tests.test_scheduler_live --relay
```

第一条仅校验本地配置，不发请求；第二条显式合并到 Pi 本地 `models.json`，保留其他 provider，覆盖三个保留名称 `relay-claude`、`relay-gpt`、`relay-deepseek`，建议先备份已有文件。新条目只写环境变量引用，不写明文 Key。Python Host 从 `.env` 加载后将当前角色 Key 传给子进程，并剔除另两组 relay Key；这不是安全沙箱，不能阻止已获授权的代码访问机器上其他凭据。若本地 Pi 已有这三个 provider 的认证缓存，检查是否覆盖环境变量认证。直接从另一个终端运行 Pi 时 `.env` 不会自动加载。

第三条是已有调度 smoke test 的可选 relay 模式，需真实 API 可用且支持工具调用，输出各 Agent 的 provider/model/PID；本次未在真实 Adworks 环境运行。测试成功后重新启动 `python run_agenthub_progress.py`，创建新的 Workspace，检查左侧模型名称并执行真实开发任务。已存在的 Workspace 保留旧 provider/model。不要在有活跃任务时修改配置或覆盖 Pi provider。

## 回退

停止服务，设 `AGENTHUB_MODEL_PROFILE=deepseek`，重启并新建 Workspace。原 DeepSeek 基线认证仍使用 Pi 自身配置。旧 relay 空间不自动切换；需要保留相应 provider 与有效密钥才能再次使用。

## 参考

Pi 上游模型配置：https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/models.md 。具体 Pi 1.2.0 安装版和 Adworks 工具调用兼容性仍需本机验证。
