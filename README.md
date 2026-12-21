<h1 align="center">
  <img src="docs/banner.svg" alt="a2a-mcp" width="100%">
</h1>

<p align="center">
  <strong>Give your coding agent a teammate.</strong><br>
  Turn Codex, Claude Code, or another ACP agent into an MCP server in one command.
</p>

<p align="center">
  <a href="https://github.com/evanzlh/a2a-mcp/actions/workflows/ci.yml"><img src="https://github.com/evanzlh/a2a-mcp/actions/workflows/ci.yml/badge.svg?branch=master" alt="CI"></a>
  <a href="https://github.com/evanzlh/a2a-mcp/tags"><img src="https://img.shields.io/github/v/tag/evanzlh/a2a-mcp?label=version&amp;color=0d9488" alt="Latest tag"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/python-3.11%2B-356da6" alt="Python 3.11+"></a>
</p>

<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a>
  &nbsp; | &nbsp;
  <a href="#demo">Demo</a> ·
  <a href="#quickstart">Quickstart</a> ·
  <a href="#supported-agents">Agents</a> ·
  <a href="#mcp-tools">MCP tools</a> ·
  <a href="#remote-access">Remote access</a>
</p>

> Ask Codex on the dev box to check the build log against the latest commit. What broke, and what's the smallest test that would catch it?

Run `a2a-mcp` where the code lives. Connect your assistant [locally](#quickstart) or [over SSH](#remote-access). Codex uses its own tools and login. Your assistant can check progress, ask follow-up questions, and [download files](#file-exchange).

## Demo

**No model account or API key required.** The [demo](examples/smoke.py) starts a real MCP server and a [scripted ACP agent](examples/demo_agent.py). It sends a city name, asks for a postcard without repeating the city, then downloads and checks the file.

You'll need Git, [uv](https://docs.astral.sh/uv/), and Python 3.11+.

```bash
git clone https://github.com/evanzlh/a2a-mcp.git
cd a2a-mcp
uv run --locked python examples/smoke.py
```

```text
postcard.txt — Greetings from Shanghai!
PASS: ACP to MCP, multi-turn task and file download
```

## Quickstart

### 1. Start a read-only Codex reviewer

On the machine with the code, sign in to [Codex CLI](https://github.com/openai/codex). Install the Codex ACP adapter with npm and the bridge with [uv](https://docs.astral.sh/uv/) (Python 3.11+). Skip the first command if you already have `codex-acp`.

```bash
npm install -g @agentclientprotocol/codex-acp
uv tool install git+https://github.com/evanzlh/a2a-mcp.git
```

If you cloned this repo for the demo, you can use `uv tool install .` for the second command. Then start the reviewer **in the repository you want reviewed** and leave it running.

```bash
a2a-mcp codex --port 8011 --name Reviewer --acp-mode read-only \
  --description "Review commits for regressions and missing tests"
```

### 2. Connect your assistant

On the same machine, add `http://127.0.0.1:8011/mcp` as a **Streamable HTTP** server in your MCP client. For example, merge this entry into Antigravity CLI’s `~/.gemini/config/mcp_config.json` and start a new session.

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
<summary>Use Codex as the client and Antigravity as the worker</summary>

Sign in to Antigravity CLI and start it in the target repository. This worker uses Antigravity’s own permissions.

```bash
a2a-mcp antigravity --port 8012 --name Reviewer
```

In a second terminal, register the worker with Codex and open a new session. Avoid registering a worker as its own client.

```bash
codex mcp add reviewer --url http://127.0.0.1:8012/mcp
```

</details>

### 3. Delegate a review

> Use Reviewer to inspect the latest commit in its repository. Report any regression with a file and line number. Make no changes. Wait for the result.

Look for `send_message` followed by `get_task` in the tool history. Try a follow-up like **“Ask the same reviewer which test it would add first.”** The client should reuse the returned `context_id`.

<details>
<summary>Tools show up, but the first task fails?</summary>

The first task starts the agent. Check that `codex` works in the same shell and directory. If npm skipped optional platform dependencies, `codex-acp --version` can work even though the adapter cannot launch Codex. Run `export CODEX_PATH="$(command -v codex)"` in that shell and restart the bridge.

</details>

## Supported agents

Each instance exposes one worker over the [Model Context Protocol](https://modelcontextprotocol.io/) (MCP) and talks to it via the [Agent Client Protocol](https://agentclientprotocol.com/) (ACP). The default endpoint is `http://127.0.0.1:9000/mcp`. Use different ports to offer multiple workers.

```text
Client agent  ── MCP / Streamable HTTP ──▶  a2a-mcp  ── ACP / stdio ──▶  Worker
```

| Start the server | ACP command | Set up on the worker machine |
| --- | --- | --- |
| `a2a-mcp codex` | `codex-acp` | Codex CLI and [codex-acp](https://github.com/agentclientprotocol/codex-acp) |
| `a2a-mcp claude` | `claude-agent-acp` | [Claude Agent ACP](https://github.com/agentclientprotocol/claude-agent-acp) for Claude Code |
| `a2a-mcp antigravity` | `agy acp` | Sign in to Antigravity CLI |
| `a2a-mcp pi` | `pi-acp` | Configure Pi and install [pi-acp](https://github.com/svkozak/pi-acp) |
| `a2a-mcp omp` | `omp acp` | Configure a model for omp |
| `a2a-mcp dsh` | `dsh --profile acp` | Install DeepSeek Harness or run `uv tool install '.[dsh]'` from source. Set model credentials |
| `a2a-mcp codebuddy` | `codebuddy --acp` | Configure CodeBuddy CLI |
| `a2a-mcp openclaw` | `openclaw acp` | Start [OpenClaw Gateway](https://docs.openclaw.ai/cli/acp) |

**Custom agent?** Pass the ACP executable to `--acp` and its arguments after `--`. For example, `a2a-mcp --acp agy --port 8012 -- acp` runs the same command as the Antigravity preset.

## MCP tools

| Tool | What your client gets |
| --- | --- |
| `get_agent_card()` | Worker description, delegation instructions, and task limits |
| `send_message(message, …)` | A `task_id` for this turn and a `context_id` for the conversation, returned immediately |
| `get_task(task_id, wait_seconds=0)` | Current status, optional `progress.text`, and the final reply in `message` |
| `cancel_task(task_id)` | Task status after requesting cancellation |
| `prepare_upload(filename, size?)` | Temporary upload URL and file reference when [file exchange](#file-exchange) is enabled |

<details>
<summary>See the demo’s tool calls, timeouts, and retry rules</summary>

The [working example](examples/smoke.py) follows this sequence. The IDs below stand for values returned by the server.

```text
send_message(message="Shanghai", request_id="demo-1", timeout_seconds=4500)
get_task(task_id="<first task_id>", wait_seconds=5)
send_message(message="Write a postcard", context_id="<first context_id>",
             request_id="demo-2", accept_files=true)
get_task(task_id="<second task_id>", wait_seconds=5)
```

- **Wait** while the status is `working`. For interactive work, set `wait_seconds` to 10–30. Each call can wait up to 300 seconds. A poll timeout or disconnect leaves the task running.
- **Set a deadline** with `timeout_seconds`. The default is 30 minutes per turn with a configurable ceiling of 2 hours. The demo gives the first turn 75 minutes. The second uses the default.
- **Read the result** on `completed`, `failed`, or `canceled`. Check `permission_denied`, `file_warnings`, or `cancel_reason` when present.
- **Follow up** after the previous turn finishes. Reuse `context_id` with a new `request_id`. To retry the same submission, repeat its original ID and arguments.
- **After a restart**, task IDs and retry records are gone. Unexpired conversations can resume after a successful turn if the agent supports session recovery.

</details>

## Configure a worker

Save this as `worker.toml` in the repository to review. The card tells clients when to call the reviewer. The system prompt tells the reviewer what to report.

```toml
[agent]
type = "codex"
cwd = "."
acp_mode = "read-only"
system_prompt = "Report each regression with file, line, and repro steps."

[card]
name = "Reviewer"
description = "Review commits for regressions and missing tests."
instructions = "Send a commit or branch and describe the expected behavior."

[server]
port = 8011
```

```bash
a2a-mcp --config worker.toml
```

Relative paths resolve from the TOML file. Explicit CLI flags take precedence, so `--port 8012` overrides the saved port. See the [annotated template](examples/worker.toml) for all options.

<details>
<summary>Use Markdown files for the public guide and worker instructions</summary>

Use `--instructions` for the [public guide](examples/AGENT.md) returned by `get_agent_card` and `--system-prompt` for [worker instructions](examples/WORKER.md). In TOML, replace the inline strings with `card.instructions_file` and `agent.system_prompt_file`.

If the worker lacks native ACP system prompt support, the bridge includes the instructions in each user message. Set `--system-prompt-strict` to reject that fallback. Inspect `system_prompt_delivery` in `get_task` to see which method was used. Keep secrets out of both files.

</details>

## File exchange

> Send `sales.csv` to the analyst, ask it to total sales by region, and save the returned `report.xlsx` here.

Start a worker with `--enable-files` and connect your client to `http://127.0.0.1:8013/mcp`. HTTP transfers use the same port and are off by default. Both sides need file and network permissions.

```bash
a2a-mcp codex --port 8013 --name Analyst --enable-files
```

<details>
<summary>Upload a file and retrieve the result</summary>

1. Call `prepare_upload(filename="sales.csv")`. PUT the raw bytes to `upload_url` and check for HTTP 201.
2. Pass the returned `file` object in the `files` array of `send_message`. Set `accept_files=true` to request outputs, even for a task with no inputs.
3. Poll `get_task` until complete, then GET each returned `files[].ref`. File URLs carry temporary credentials. Keep them private and omit the MCP bearer token from file requests.

Defaults are 500 MB per file and 2 GB of managed storage per instance. Adjust them with `--max-file-size` and `--storage-limit`. If the worker and bridge share a filesystem, `--file-mode shared --file-dir /path/to/exchange` gives the worker local paths.

</details>

## Remote access

Run the bridge on the machine with the repository. If it can SSH into the client machine, use a reverse tunnel. Configure non-interactive SSH login, verify the host key, and set `MCP_AUTH_TOKEN` in the bridge environment first.

```bash
a2a-mcp codex --port 8011 --acp-mode read-only \
  --ssh-reverse user@client-host --ssh-remote-port 18011
```

On `client-host`, connect to `http://127.0.0.1:18011/mcp` with `Authorization: Bearer <MCP_AUTH_TOKEN>`. The tunnel reconnects automatically.

For an HTTPS reverse proxy, set `--public-url` to the public base URL without `/mcp`. Both non-loopback listeners and non-loopback public URLs require `MCP_AUTH_TOKEN`.

> [!IMPORTANT]
> Only connect trusted clients. The bridge rejects ACP approval requests by default. The worker can still do anything its own sandbox already permits. `--yolo` grants one-time approvals to all callers when available. Use the worker’s native sandbox or OS permissions to restrict writes. A working directory alone provides no isolation.

## Development

```bash
uv run --locked pytest -q
uv run --locked --extra dsh pytest -q tests/test_dsh.py
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
uv build
```

The detailed guides are in Chinese. [Client setup](docs/clients.md) · [Configuration](docs/configuration.md) · [Operations](docs/operations.md) · [Integration tests](docs/acp-validation.md) · [Changelog](CHANGELOG.md)

**Upgrading from 0.x?** Version 1.x uses ACP stdio workers and drops direct A2A endpoints. See the [migration guide](docs/acp.md).
