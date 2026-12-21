<h1 align="center">
  <img src="docs/banner.svg" alt="a2a-mcp" width="100%">
</h1>

<p align="center">
  <strong>给你的 AI 编程助手找个搭档。</strong><br>
  一条命令，把 Codex、Claude Code 等支持 ACP 的 Agent 变成 MCP 服务。
</p>

<p align="center">
  <a href="https://github.com/evanzlh/a2a-mcp/actions/workflows/ci.yml"><img src="https://github.com/evanzlh/a2a-mcp/actions/workflows/ci.yml/badge.svg?branch=master" alt="持续集成"></a>
  <a href="https://github.com/evanzlh/a2a-mcp/tags"><img src="https://img.shields.io/github/v/tag/evanzlh/a2a-mcp?label=version&amp;color=0d9488" alt="最新版本"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/python-3.11%2B-356da6" alt="Python 3.11+"></a>
</p>

<p align="center">
  <a href="README.md">English</a> · <strong>简体中文</strong>
  &nbsp; | &nbsp;
  <a href="#免账号体验">演示</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#选择-agent">Agent</a> ·
  <a href="#mcp-工具">MCP 工具</a> ·
  <a href="#远程接入">远程接入</a>
</p>

> 让开发机上的 Codex 对照构建日志看一下最近的提交。哪里出了问题？最小的复现用例怎么写？

在代码所在的机器上运行 `a2a-mcp`，让你的助手从[本机](#快速开始)或[另一台设备](#远程接入)连接。Codex 直接使用自己的工作目录、工具和登录账号。你可以在原会话里继续追问、查看进度，还能[把生成的文件取回来](#双向文件)。

## 免账号体验

**无需模型账号或 API 密钥。** [演示脚本](examples/smoke.py)会启动真实的 MCP 服务和一个[模拟 Agent](examples/demo_agent.py)。第一轮告诉它城市名，第二轮只说“写张明信片”。脚本会下载明信片，核对城市名，再清理临时目录。

准备好 Git、[uv](https://docs.astral.sh/uv/) 和 Python 3.11+。

```bash
git clone https://github.com/evanzlh/a2a-mcp.git
cd a2a-mcp
uv run --locked python examples/smoke.py
```

```text
postcard.txt — Greetings from Shanghai!
PASS: ACP to MCP, multi-turn task and file download
```

## 快速开始

### 1. 启动只读的 Codex 审查助手

在代码所在的机器上登录 [Codex CLI](https://github.com/openai/codex)。用 npm 安装 Codex 的 ACP 适配器，用 [uv](https://docs.astral.sh/uv/) 安装桥接器（需要 Python 3.11+）。已安装 `codex-acp` 时可跳过第一行。

```bash
npm install -g @agentclientprotocol/codex-acp
uv tool install git+https://github.com/evanzlh/a2a-mcp.git
```

如果已为演示克隆了本项目，第二行也可以在源码目录用 `uv tool install .` 代替。接下来，进入**要审查的仓库**，运行以下命令并保持服务开启。

```bash
a2a-mcp codex --port 8011 --name Reviewer --acp-mode read-only \
  --description "审查代码提交，检查行为回归和测试遗漏"
```

### 2. 接入你的助手

在同一台机器的 MCP 客户端中添加 **Streamable HTTP** 服务 `http://127.0.0.1:8011/mcp`。以 Antigravity CLI 为例，将以下条目合并到 `~/.gemini/config/mcp_config.json`，再开启新会话。

```json
{
  "mcpServers": {
    "reviewer": {
      "serverUrl": "http://127.0.0.1:8011/mcp"
    }
  }
}
```

<details>
<summary>反过来，让 Codex 调用 Antigravity</summary>

登录 Antigravity CLI，在目标仓库中启动服务。这个 Worker 沿用 Antigravity 自己的权限设置。

```bash
a2a-mcp antigravity --port 8012 --name Reviewer
```

在另一个终端把它注册到 Codex，然后开启新的 Codex 会话。避免让 Worker 调用自己。

```bash
codex mcp add reviewer --url http://127.0.0.1:8012/mcp
```

</details>

### 3. 发起第一次审查

> 请让 Reviewer 检查它所在仓库的最近一次提交。如果发现行为回归，标出文件和行号。不要改动代码。等它完成后告诉我结果。

在工具记录里确认客户端先调用了 `send_message`，再调用 `get_task`。接着说 **“问问刚才那位审查助手，它会优先补哪个测试？”** 这次客户端应带上前一轮返回的 `context_id`。

<details>
<summary>工具能列出来，第一次委派却失败了？</summary>

桥接器收到第一个任务时才启动 Agent。先在同一个终端和目录里确认 `codex` 能正常工作。如果 npm 跳过了平台相关的可选依赖，`codex-acp --version` 可能显示正常，但适配器无法启动 Codex。在该终端运行 `export CODEX_PATH="$(command -v codex)"` 指向已安装的 Codex，再重启桥接器。

</details>

## 选择 Agent

每个实例通过 [MCP](https://modelcontextprotocol.io/) 提供一个 Worker，通过 [Agent Client Protocol](https://agentclientprotocol.com/) 与它通信。默认地址为 `http://127.0.0.1:9000/mcp`，可用不同端口同时提供多个 Worker。

```text
客户端 Agent  ── MCP / Streamable HTTP ──▶  a2a-mcp  ── ACP / stdio ──▶  Worker
```

| 启动服务 | 实际执行 | 在 Worker 所在机器上准备 |
| --- | --- | --- |
| `a2a-mcp codex` | `codex-acp` | 安装 Codex CLI 和 [codex-acp](https://github.com/agentclientprotocol/codex-acp) |
| `a2a-mcp claude` | `claude-agent-acp` | 为 Claude Code 安装 [Claude Agent ACP](https://github.com/agentclientprotocol/claude-agent-acp) |
| `a2a-mcp antigravity` | `agy acp` | 登录 Antigravity CLI |
| `a2a-mcp pi` | `pi-acp` | 配置 Pi，安装 [pi-acp](https://github.com/svkozak/pi-acp) |
| `a2a-mcp omp` | `omp acp` | 为 omp 配置模型 |
| `a2a-mcp dsh` | `dsh --profile acp` | 安装 DeepSeek Harness，或在源码目录运行 `uv tool install '.[dsh]'`，并配置模型凭据 |
| `a2a-mcp codebuddy` | `codebuddy --acp` | 配置 CodeBuddy CLI |
| `a2a-mcp openclaw` | `openclaw acp` | 启动 [OpenClaw Gateway](https://docs.openclaw.ai/cli/acp) |

**接入其他 Agent** 时，用 `--acp` 指定可执行文件，把程序参数写在 `--` 后面。例如 `a2a-mcp --acp agy --port 8012 -- acp` 和 Antigravity 预设启动的是同一个程序。

## MCP 工具

| 工具 | 客户端能拿到什么 |
| --- | --- |
| `get_agent_card()` | Worker 简介、委派指南和任务时限 |
| `send_message(message, …)` | 立即返回本轮的 `task_id` 和整段会话的 `context_id` |
| `get_task(task_id, wait_seconds=0)` | 当前状态、可选的 `progress.text`，完成后从 `message` 读取答复 |
| `cancel_task(task_id)` | 请求取消后的任务状态 |
| `prepare_upload(filename, size?)` | 临时上传地址和文件引用，仅在开启[双向文件](#双向文件)后提供 |

<details>
<summary>查看明信片示例的工具调用、超时和重试规则</summary>

下面是[演示脚本](examples/smoke.py)的调用顺序，尖括号代表服务端返回的 ID。

```text
send_message(message="Shanghai", request_id="demo-1", timeout_seconds=4500)
get_task(task_id="<first task_id>", wait_seconds=5)
send_message(message="Write a postcard", context_id="<first context_id>",
             request_id="demo-2", accept_files=true)
get_task(task_id="<second task_id>", wait_seconds=5)
```

- **等待结果**。状态为 `working` 时继续查询。交互任务建议每次等待 10–30 秒，单次最多 300 秒。等待超时或客户端断开连接，任务仍会继续。
- **设置执行时限**。每轮默认 30 分钟，可用 `timeout_seconds` 单独指定，默认上限为 2 小时。示例第一轮给了 75 分钟，第二轮恢复默认值。
- **读取结果**。`completed`、`failed` 和 `canceled` 都表示本轮已结束。若有 `permission_denied`、`file_warnings` 或 `cancel_reason`，请核查交付物和原因。
- **追问或重试**。上一轮完成后，追问沿用 `context_id`，换一个新的 `request_id`。重试同一次提交时，复用原 `request_id` 和全部参数。
- **重启后续聊**。任务 ID 和重试记录会在重启时丢失。若 Agent 支持会话恢复，上一轮已成功完成且记录尚未过期，就可以继续追问。

</details>

## 配置 Worker

把下面的配置保存为目标仓库中的 `worker.toml`。`[card]` 告诉客户端何时找这位审查助手，`system_prompt` 告诉助手要报告哪些内容。

```toml
[agent]
type = "codex"
cwd = "."
acp_mode = "read-only"
system_prompt = "每个回归问题都要标出文件、行号和复现步骤。"

[card]
name = "Reviewer"
description = "审查代码提交，检查行为回归和测试遗漏。"
instructions = "请提供提交或分支，并说明预期行为。"

[server]
port = 8011
```

```bash
a2a-mcp --config worker.toml
```

TOML 内的相对路径以配置文件所在目录为准。显式传入的命令行参数优先，例如加上 `--port 8012` 即可临时换端口。所有选项见[带注释的完整模板](examples/worker.toml)。

<details>
<summary>用 Markdown 分开管理公开指南和 Worker 指令</summary>

`--instructions` 指向调用方可通过 `get_agent_card` 读取的[公开指南](examples/AGENT.md)，`--system-prompt` 指向[发给 Worker 的执行指令](examples/WORKER.md)。使用 TOML 时，把内嵌文本改成 `card.instructions_file` 和 `agent.system_prompt_file` 即可。

如果 Worker 未声明支持 ACP 原生系统提示词，桥接器会把指令附在每轮用户消息里。可用 `--system-prompt-strict` 禁止回退，通过 `get_task` 返回的 `system_prompt_delivery` 核对实际方式。两个文件都不要写入密钥。

</details>

## 双向文件

> 把本地的 `sales.csv` 交给 Analyst，按地区汇总销售额，把它生成的 `report.xlsx` 下载到当前目录。

文件交换默认关闭。启动 Worker 时加上 `--enable-files`，让客户端连接 `http://127.0.0.1:8013/mcp`，即可在同一端口传输文件。两端都需要相应的文件和网络权限。

```bash
a2a-mcp codex --port 8013 --name Analyst --enable-files
```

<details>
<summary>查看上传文件和取回结果的步骤</summary>

1. 调用 `prepare_upload(filename="sales.csv")`，将原始字节用 HTTP PUT 上传到 `upload_url`，确认响应为 HTTP 201。
2. 将返回的 `file` 对象放入 `send_message` 的 `files` 数组。需要取回文件时设置 `accept_files=true`，没有输入文件时也可以单独设置。
3. 用 `get_task` 等到任务完成，按返回的 `files[].ref` 逐个通过 HTTP GET 下载。文件链接自带临时凭据，请妥善保管。文件请求无需附加 MCP 令牌。

默认单个文件上限为 500 MB，每个实例的托管存储上限为 2 GB，可用 `--max-file-size` 和 `--storage-limit` 调整。Worker 和桥接器能访问同一文件系统时，可用 `--file-mode shared --file-dir /path/to/exchange` 让 Worker 直接读写本地路径。

</details>

## 远程接入

在代码所在的机器上运行桥接器。如果这台机器能通过 SSH 登录客户端所在的机器，就可以建立反向隧道。先配置免交互登录、核对主机指纹，并在桥接器的环境中设置 `MCP_AUTH_TOKEN`。

```bash
a2a-mcp codex --port 8011 --acp-mode read-only \
  --ssh-reverse user@client-host --ssh-remote-port 18011
```

在 `client-host` 上连接 `http://127.0.0.1:18011/mcp`，请求头使用 `Authorization: Bearer <MCP_AUTH_TOKEN>`。已建立的隧道断开后会自动重连。

使用 HTTPS 反向代理时，将 `--public-url` 设为不含 `/mcp` 的公共基址。监听地址或公共地址为非回环地址时，必须设置 `MCP_AUTH_TOKEN`。

> [!IMPORTANT]
> 只向可信客户端开放。桥接器默认拒绝收到的 ACP 审批请求。Worker 原本就有权执行的操作仍可直接执行。`--yolo` 会为所有调用方自动选择可用的单次授权。要限制写入，请配置 Agent 原生沙箱或操作系统权限。单独指定工作目录无法实现隔离。

## 开发与验证

```bash
uv run --locked pytest -q
uv run --locked --extra dsh pytest -q tests/test_dsh.py
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
uv build
```

[客户端接入](docs/clients.md) · [配置字段表](docs/configuration.md) · [部署与运行](docs/operations.md) · [集成测试记录](docs/acp-validation.md) · [更新日志](CHANGELOG.md)

**从 0.x 升级？** 1.x 使用 ACP stdio 启动 Worker，已移除直接接入 A2A 服务地址的方式。请先阅读[迁移说明](docs/acp.md)。
