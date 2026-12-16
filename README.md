# a2a-mcp

一条命令把本地 Agent 或已有的 A2A 服务接到一个 MCP 地址。客户端只需要支持 Streamable HTTP 和普通 MCP Tools，就可以委派任务、等待结果、补充输入和取消任务。每个实例只连接一个 Agent，客户端自行管理多个 MCP 地址。

```text
MCP Client ─── /mcp ───► a2a-mcp ─── JSON-RPC ──► A2A Server ──► Agent
            /files/* ──►    │                         │
                         临时文件 ◄── HTTP 或共享目录 ──┘
```

## 实验分支 · 直连 ACP

本分支还可以直接启动支持 [Agent Client Protocol](https://agentclientprotocol.com/) 的进程。调用方继续填写同一个 MCP 地址。原有本地模式和 `--url` 仍然可用。

```bash
uv run --locked a2a-mcp --acp agy --name Antigravity --port 8012 -- acp
```

在提供方安装对应的 Agent 或 ACP 适配器。此命令会在首次委派时启动 `agy acp`。默认拒绝发给桥接器的审批请求，Agent 自身允许的操作仍可直接执行。参见[启动示例、会话与权限边界](docs/acp.md)和[八种 Agent 的对照测试](docs/acp-validation.md)。

## 直接启动本地 Agent

需要 Python 3.11+ 和 [uv](https://docs.astral.sh/uv/)。在本仓库根目录安装一次，随后在目标项目目录中任选一条命令。每条命令启动一个服务。

```bash
uv tool install .
```

```bash
a2a-mcp codex --port 8011
a2a-mcp claude --port 8010
a2a-mcp codebuddy --port 8014
```

把对应地址填入调用方，例如 CodeBuddy 的 `http://127.0.0.1:8014/mcp`。服务内置 `a2a-adapter`，只监听 MCP 端口。按 Ctrl+C 停止服务和托管的 Agent。对应的 Agent CLI 需要提前安装并登录。

**DeepSeek Harness** 使用可选的 `dsh` 依赖，包含 SDK 和运行时。需要它时，在仓库根目录用下面的安装命令替代基础安装。通过服务进程环境提供 `DEEPSEEK_API_KEY`。

```bash
uv tool install '.[dsh]'
a2a-mcp dsh --port 8013
```

调用方连接 `http://127.0.0.1:8013/mcp`。也可以直接在本仓库运行 `uv run --locked --extra dsh a2a-mcp dsh --port 8013 --cwd /path/to/project`。省略 `--cwd` 时使用当前工作目录。

其他入口包括 `pi`、`omp`、`openclaw` 和 `antigravity`。各 Agent 的参数、会话和权限说明见[本地模式](docs/operations.md#本地模式)。

### 免审批执行

默认沿用 Agent 自身的权限配置。要让工具调用免人工审批，在**运行 Agent 的机器上**启动服务时指定 `--yolo`，等价于 `--permission-mode yolo`。客户端继续使用原来的 MCP 地址。

```bash
a2a-mcp dsh --port 8013 --yolo
```

**这个开关对整个实例的所有调用方生效。** Codex 和 DSH 还会关闭自身的命令沙箱。仅在隔离环境中用低权限账户运行，限制 MCP 访问。切换模式时 DSH 会分别保存两套会话。各 Agent 支持情况及 CodeBuddy 的额外条件见[权限模式](docs/operations.md#权限模式)。

## 让远端 Agent 通过 SSH 调用本机

如果本机可以 SSH 登录远端机器，而远端无法主动连接本机，在本机运行以下命令。先通过环境变量设置独立的 `MCP_AUTH_TOKEN`，并确保 OpenSSH 能用已验证的主机密钥和 SSH 密钥或 ssh-agent 登录。

```bash
a2a-mcp codex --port 8011 --ssh-reverse user@server --ssh-remote-port 18011
```

| 使用位置 | MCP 地址 |
|---|---|
| 运行 Codex 的本机 | `http://127.0.0.1:8011/mcp` |
| 运行客户端的远端机器 | `http://127.0.0.1:18011/mcp` |

两端客户端都要配置 `Authorization: Bearer <令牌>`。省略 `--ssh-remote-port` 时两端都用 `8011`。看到 `SSH connected` 后即可连接，文件也走同一条隧道。断线后自动重连，退出时自动关闭。详见[SSH 反向隧道](docs/operations.md#ssh-反向隧道)。

## 一分钟验收

在项目根目录运行下面的命令。首次执行需要下载依赖。

```bash
uv run --locked python examples/smoke.py
```

脚本在随机回环端口启动一个 [a2a-adapter](https://github.com/hybroai/a2a-adapter) 示例 Agent 和一个独立的桥接进程。官方 MCP 客户端提交任务，回答 Agent 的追问，下载并核对文件。脚本退出时关闭两个进程并清理临时目录。无需模型账号。

```text
Which city?
postcard.txt — Greetings from Shanghai!
PASS: A2A -> MCP, multi-turn task and file download
```

## 接入已有 A2A 服务

假设 A2A Server 已在 `http://127.0.0.1:9011` 运行。尚无上游时，可以在另一个终端运行 `uv run --locked python examples/demo_agent.py`。

```bash
uv run --locked a2a-mcp --url http://127.0.0.1:9011
```

将 **`http://127.0.0.1:9000/mcp`** 填入客户端。使用 `mcpServers` 的客户端可以参考以下配置，具体字段由宿主决定。

```json
{
  "mcpServers": {
    "postcard": {
      "type": "http",
      "url": "http://127.0.0.1:9000/mcp"
    }
  }
}
```

已安装命令时可以直接运行 `a2a-mcp --url http://127.0.0.1:9011`。外部服务的生命周期由部署方管理。

## 让调用方了解 Agent 的能力

在仓库根目录运行以下示例。调用方看到的简短介绍是“审查代码变更，定位回归和测试遗漏”。需要委派建议和示例时，调用 `get_agent_card()` 即可读取 [examples/AGENT.md](examples/AGENT.md)。

```bash
a2a-mcp codex --port 8011 \
  --name "Code Reviewer" \
  --description "审查代码变更，定位回归和测试遗漏" \
  --instructions ./examples/AGENT.md
```

- `--description` 把能力摘要写入 `get_agent_card`、`send_message` 的工具描述和 MCP Server Instructions。具体加载时机由客户端决定。
- `--instructions` 指定给调用方阅读的 UTF-8 Markdown 文件。本地模式和 `--url` 模式都支持。桥接器在启动时读取一次，只有调用 `get_agent_card` 才会返回正文。文件内容不会自动加到委派任务的提示词中。
- 省略文件时，桥接器根据 Agent 名称、描述和上游提供的能力及示例生成 Markdown，省去重复的介绍。原始 A2A Agent Card 留在服务端。

Antigravity CLI 默认按需加载工具。希望模型一开始就能选对 Agent 时，可以只给无参数的 `get_agent_card` 设置 `eager: true`。预加载工具定义不会执行工具。参见 [Antigravity、Codex 和 Pi 的接入与实测](docs/clients.md)。

## 工具契约

| 工具 | 用途 |
|---|---|
| `get_agent_card()` | 按需读取 Markdown 能力说明。结构化结果包含 `name`、`description` 和可选的 `instructions` |
| `send_message(message, context_id?, task_id?, request_id?)` | 发起任务、继续会话或回答问题 |
| `get_task(task_id, wait_seconds=0)` | 查询任务或等待 0–300 秒，返回状态和完整结果 |
| `cancel_task(task_id)` | 请求上游取消，以返回的实际状态为准 |
| `prepare_upload(filename, size?)` | 开启文件交换后才会出现，返回单次上传地址及 FileRef |

开启文件交换后，`send_message` 增加 `files` 和 `accept_files`。普通文本调用无需传这两个参数。

### 一次多轮委派

以下每一行表示一次 MCP 工具调用。示例中的 `T1` 和 `C1` 要换成上游返回的 ID。

```text
send_message(message="postcard", request_id="op-1")
get_task(task_id="T1", wait_seconds=15)
# 若 status 为 input_required，就在原任务上回答
send_message(message="Shanghai", task_id="T1", request_id="op-2")
get_task(task_id="T1", wait_seconds=15)
# 完成后继续同一会话中的新任务
send_message(message="Hangzhou", context_id="C1", request_id="op-3")
```

- 省略两个 ID 即请求新会话。上游决定会话隔离和历史保留方式。
- `submitted`、`working` 表示仍在执行。再次调用 `get_task` 即可。等待超时或客户端停止等待不会自动取消远程任务。
- `input_required`、`auth_required` 会立即结束等待。根据上游指引处理授权，避免将长期密钥作为普通聊天内容发送。
- `completed`、`failed`、`canceled`、`rejected` 为终态。结果直接返回，可能包含 `message`、`artifacts`、`parts`、`files` 和 `file_warnings`。工具调用成功不代表远程任务成功，请检查 `status`。
- 本地 CLI 有时会把同一段回复同时写进 `message` 和一个纯文本产物。此时 MCP 文本只保留 `message`，程序可从 `structuredContent` 读取完整产物和 ID。外部 A2A 的产物始终保留。
- 上游直接返回 Message 时，工具返回 `completed` 和消息内容，不创建虚拟 `task_id`。
- 有副作用的操作建议使用唯一 `request_id`。只有重试同一次提交时才复用它。若返回 `submission_unknown`，先核实远程状态，避免重复执行。

## 双向文件

启动服务时开启文件交换，客户端沿用原来的 MCP 地址。可以直接对客户端 Agent 说“把当前目录的 `sales.csv` 交给远端助手分析，生成 `report.xlsx` 后下载到当前目录。”

```bash
a2a-mcp codex --port 8011 --enable-files
```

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
uv sync --locked
uv run ruff format --check .
uv run ruff check .
uv run mypy
uv run pytest -q
uv run --locked --extra dsh pytest -q tests/test_dsh.py
uv build
```

测试使用本地 HTTP 服务，覆盖真实 A2A Adapter 与 MCP SDK、0.3 兼容报文、SSE 回退、断线与重试、权限校验、任务超时、跨实例文件引用与共享目录。可选的 `--extra dsh` 测试启动官方运行时并连接本地模拟模型，不消耗模型额度。查看[版本记录](CHANGELOG.md)、[运维说明](docs/operations.md)和[新增适配器的方法](docs/adapters.md)。
