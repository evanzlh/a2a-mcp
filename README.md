# a2a-mcp

用一条命令把一个支持 [Agent Client Protocol](https://agentclientprotocol.com/) 的 Agent 暴露为 Streamable HTTP MCP 服务。客户端只需连接服务地址。多台设备可以各自运行独立实例，由客户端选择委派对象。

```text
客户端 Agent  ── MCP /mcp ──►  a2a-mcp  ── ACP stdio ──►  Agent
```

**从 0.x 升级**　1.0 保留项目名称，移除了 A2A 服务接入和专用执行适配器。部署前请核对[迁移说明](docs/acp.md)，尤其是 Codex、Claude Code、Pi 的可执行文件和 `--yolo` 的含义。

## 快速开始

在提供方设备准备 Python 3.11+、uv、Node.js 和 npm，完成 [Codex CLI](https://github.com/openai/codex) 登录。以下命令在项目根目录执行。已安装 [codex-acp](https://github.com/agentclientprotocol/codex-acp) 时可跳过第一行。

```bash
npm install -g @agentclientprotocol/codex-acp
uv tool install .
a2a-mcp codex --port 8011 --cwd ./ --description "只读审查本项目" --acp-mode read-only
```

在调用方的 MCP 设置里填入 `http://127.0.0.1:8011/mcp`。这是同机示例。跨设备使用[SSH 反向隧道或 HTTPS](docs/operations.md#远程接入)。客户端配置示例见 [Antigravity CLI、Codex 和 Pi](docs/clients.md)。

没有模型账号也能在源码目录验证整个调用流程。示例在临时目录启动独立 ACP 进程和真实 MCP 服务，完成两轮委派并下载明信片。

```bash
uv run --locked python examples/smoke.py
```

## 用一个 TOML 文件启动 Worker

经常使用同一个 Worker 时，可以把启动参数、公开指南和系统提示词一起保存在 `worker.toml`。

```toml
[agent]
type = "codex"
cwd = "."
system_prompt = "只读审查指定的变更，说明触发条件并标注文件位置。"

[card]
name = "Code Reviewer"
description = "检查代码变更中的行为回归。"
instructions = "请提供提交、分支或文件路径，并说明预期行为。"

[server]
port = 8011
```

```bash
a2a-mcp --config worker.toml
# 临时改用其他端口
a2a-mcp --config worker.toml --port 8012
```

命令行显式参数优先。TOML 中的相对路径以配置文件所在目录为准。也可以直接使用仓库中的[完整示例](examples/worker.toml)，或用 `instructions_file` 和 `system_prompt_file` 引用 Markdown。详见[配置说明和字段表](docs/configuration.md)。

## 选择 Agent

每个预设只负责启动一个 ACP 程序。请在提供方安装对应程序并配置账号，启动时会检查可执行文件。首次委派才会发起协议握手。

| 命令 | 实际启动 | 准备工作 |
| --- | --- | --- |
| `a2a-mcp codex` | `codex-acp` | 安装 Codex 及 [ACP 程序](https://github.com/agentclientprotocol/codex-acp) |
| `a2a-mcp claude` | `claude-agent-acp` | 安装 [Claude Agent ACP](https://github.com/agentclientprotocol/claude-agent-acp) |
| `a2a-mcp antigravity` | `agy acp` | 安装并登录 Antigravity CLI |
| `a2a-mcp pi` | `pi-acp` | 安装 [pi-acp](https://github.com/svkozak/pi-acp) 并配置 Pi |
| `a2a-mcp omp` | `omp acp` | 配置 omp 模型 |
| `a2a-mcp dsh` | `dsh --profile acp` | 安装 dsh 或使用 `uv tool install '.[dsh]'`，设置模型凭据 |
| `a2a-mcp codebuddy` | `codebuddy --acp` | 配置 CodeBuddy CLI |
| `a2a-mcp openclaw` | `openclaw acp` | 启动并配置 [OpenClaw Gateway](https://docs.openclaw.ai/cli/acp) |

其他 ACP 程序直接使用 `--acp COMMAND`。分隔符 `--` 后面的参数逐个交给所选程序，预设参数会排在前面。例如以下两种方式都能启动 Antigravity。

```bash
a2a-mcp antigravity --port 8012 -- --disable-telemetry
a2a-mcp --acp agy --port 8012 -- acp --disable-telemetry
```

## 能力发现和委派

```bash
a2a-mcp codex --port 8011 --name Reviewer \
  --description "检查代码变更并提出测试建议" \
  --instructions examples/AGENT.md --system-prompt examples/WORKER.md
```

`get_agent_card` 和 `send_message` 的工具描述包含名称与能力摘要。客户端如采用延迟加载，可仅预加载 `get_agent_card`。完整 Markdown 在调用该工具后才返回。只在 `--instructions` 中放置允许调用方读取的内容。

`--system-prompt FILE` 给 Worker 提供执行指令。桥接器优先通过 ACP 追加到原有指令，Worker 未声明支持时会发出警告，并将指令作为每轮用户消息的一部分。加上 `--system-prompt-strict` 可禁止回退。实际方式见 `get_task` 的 [`system_prompt_delivery` 字段](docs/operations.md#worker-系统提示词)。

委派时请说明目标、相关背景、约束和预期结果，保留用户要求的范围。服务端会提醒 Worker 按需调查，信息查询默认只读，避免额外改动和交付物。这些提示不会改变 [Worker 的实际权限](docs/operations.md#权限模式)。

| 工具 | 用途 |
| --- | --- |
| `get_agent_card()` | 获取名称、说明、任务时限 `limits` 和可选的委派指南 |
| `send_message(message, context_id?, request_id?, timeout_seconds?)` | 异步提交，立即取得 `task_id` 和 `context_id`。可以单独指定本轮的执行时限 |
| `get_task(task_id, wait_seconds=0)` | 查看最新进度或等待终态，单次等待上限 300 秒 |
| `cancel_task(task_id)` | 请求取消任务，检查返回状态 |
| `prepare_upload(filename, size?)` | 启用文件交换时额外提供。此时 `send_message` 也接受 `files` 和 `accept_files` |

```text
send_message(message="排查过去一小时的现场日志", request_id="logs-1", timeout_seconds=4500)
get_task(task_id="<返回的任务 ID>", wait_seconds=30)
send_message(message="整理根因和复现步骤", context_id="<原会话 ID>", request_id="logs-2")
```

**任务时限和轮询等待相互独立。** 默认每轮最多执行 30 分钟，客户端可在提交时指定正数秒，默认上限为 2 小时。上例为首次排查留出 75 分钟，每次查询最多等待 30 秒。首轮完成后的追问使用服务端默认时限。`send_message` 的工具描述和输入参数会显示当前配置。

- `working` 表示尚未完成。继续用同一任务 ID 查询即可。等待超时不会取消任务。`message` 可包含工具类别、状态和次数。
- 交互式任务建议每次等 10–30 秒，便于处理用户补充和汇报进度。无人值守任务可以等待更久，单次最多 300 秒。需要即时快照时用 `wait_seconds=0`。
- 长任务可通过 `progress.text` 读取 [Worker 最新汇报](docs/operations.md#任务进度)或正在执行的计划步骤，`progress.updated_at` 为 UTC 更新时间。进度变化不会提前结束长轮询。没有汇报或计划时会省略 `progress`。
- `elapsed_seconds` 表示已执行秒数，`timeout_seconds` 表示本轮实际时限。到期自动取消，`cancel_reason` 为 `timeout`。客户端主动取消为 `client_request`，Agent 自行取消为 `agent`。
- `completed`、`failed` 和 `canceled` 为终态。通过 `message` 取得答复。若有 `permission_denied` 或 `file_warnings`，请核查实际交付物。
- 同一次提交重试使用相同的 `request_id` 和参数。每次追问都产生新任务，只需传回 `context_id`。会话可恢复的条件和保留期限见[运行说明](docs/operations.md)。
- 默认拒绝发给桥接器的工具审批请求。`--yolo` 对所有调用方自动选择单次允许，保留 Agent 原生沙箱。请仅向可信客户端开放。

## 双向文件

启动服务时开启文件交换，客户端沿用原来的 MCP 地址。可以直接对客户端 Agent 说“把当前目录的 `sales.csv` 交给远端助手分析，生成 `report.xlsx` 后下载到当前目录。”

```bash
a2a-mcp codex --port 8011 --enable-files
```

默认每个文件最多 500MB，每个实例的托管存储上限为 2GB，分别可用 `--max-file-size` 和 `--storage-limit` 调整。共享目录模式下，已上传文件和暂存的输入副本都会占用配额。

启用后，`get_agent_card` 的工具描述会标明支持文件收发，`send_message` 会说明何时传引用和请求文件产物。上传和下载的具体步骤随工具结果返回。客户端 Agent 需要有本地文件读写和 HTTP 请求权限，服务端 Agent 需要能访问文件地址或[共享目录](docs/operations.md#共享目录)。

一次完整的文件交换包含以下步骤。

1. 调用 `prepare_upload(filename="sales.csv")`。
2. 客户端按返回的 `instructions` 将原始字节用 HTTP PUT 发送到 `upload_url`，确认响应为 201。可使用 `curl -f --upload-file sales.csv "$UPLOAD_URL"`。
3. 将返回的 `file` 对象放进 `send_message` 的 `files` 数组。需要取回产物时设置 `accept_files=true`，没有输入文件时也可单独设置。
4. 如果任务仍在执行，用 `get_task` 等待。最终结果包含 `files` 时，`instructions` 会提示客户端用 HTTP GET 下载到用户指定的位置。也可直接转交引用给有权访问该地址的 Agent。

```json
{
  "message": "分析销售数据并生成报告",
  "files": [{"name": "sales.csv", "ref": "https://agent.example.com/files/<download-token>"}],
  "accept_files": true,
  "request_id": "sales-report-01"
}
```

跨设备时，不要把本地回环地址发给其他机器。请阅读[部署与文件交换说明](docs/operations.md)，了解 `--public-url`、独立凭证、共享目录和访问边界。

## 开发与验证

```bash
uv run --locked pytest -q
uv run --locked --extra dsh pytest -q tests/test_dsh.py
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
uv build
```

更多实测范围和可选 CLI 集成测试见[验收记录](docs/acp-validation.md)。
