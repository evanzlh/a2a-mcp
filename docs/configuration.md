# Worker 配置

一个 UTF-8 TOML 文件定义一个 Worker。仅在指定 `--config FILE` 时读取，修改后重启生效。保留原有命令行用法。以下命令在仓库根目录执行，任选一种。

```bash
a2a-mcp codex
a2a-mcp --config examples/worker.toml
a2a-mcp --config examples/worker.toml --port 8012 --cwd ./project
```

## 内嵌正文或引用文件

[单文件示例](../examples/worker.toml)使用 TOML 多行字符串保留 Markdown 格式。最小配置只需 `[agent]` 下的 `type = "codex"`。省略 `cwd` 时 Worker 使用启动命令所在目录。

如果多台 Worker 共用指令，可以把以下内容保存为 `worker.toml`，将两份 Markdown 放在它旁边。

```toml
[agent]
type = "codex"
cwd = "./project"
system_prompt_file = "WORKER.md"
system_prompt_strict = true

[card]
name = "Code Reviewer"
description = "审查代码变更。"
instructions_file = "AGENT.md"
```

- `card.instructions` 和 `card.instructions_file` 二选一。调用方通过 `get_agent_card` 读取公开指南。
- `agent.system_prompt` 和 `agent.system_prompt_file` 二选一。桥接器把指令发送给 Worker，优先使用 ACP 原生追加。详见[系统提示词和回退条件](operations.md#worker-系统提示词)。
- 这两组可以分别选择正文或文件，也可以省略。正文和引用文件都应为非空 UTF-8 文本。

## 覆盖规则与路径

同一项配置优先采用显式命令行参数，其次采用 TOML，最后使用程序默认值。未知字段、类型错误和互斥字段同时出现都会导致启动失败。

- `--instructions FILE` 和 `--system-prompt FILE` 各自替换对应正文或文件引用。被覆盖的文件不会读取。`--no-system-prompt-strict` 可临时允许回退。
- 命令行中的预设名称或 `--acp COMMAND` 覆盖 TOML 中的 Agent 选择。`--` 之后的参数整体替换 `agent.args`。只传 `--` 可清空这组额外参数，预设自带的参数仍然生效。
- TOML 里的目录、引用文件和带目录的可执行文件路径相对于配置文件所在目录，支持 `~`。例如 `cwd = "."` 指向配置文件所在目录。命令行路径相对于启动目录。`agent.args` 中的字符串原样传给程序，由程序解释路径。
- 配置可以指定可执行文件、审批方式和网络监听地址。请只运行可信的配置。凭据继续通过环境变量或 Agent 自己的登录配置提供。TOML 不展开环境变量，`MCP_AUTH_TOKEN` 不写入文件。

## 字段表

字段名区分大小写。时长以秒为单位。文件大小可用整数字节或带单位的字符串，例如 `"500MB"` 和 `"2GB"`。

| 表 | 字段 | 作用 |
| --- | --- | --- |
| `[agent]` | `type` 或 `command` | [Agent 预设](../README.md#选择-agent)或自定义 ACP 可执行程序。裸命令名按 `PATH` 查找 |
| | `args` | 额外参数的字符串数组，如 `["--profile", "acp"]`，不经过 shell |
| | `cwd`、`acp_mode` | 工作目录和可选的 ACP 会话模式 |
| | `permission_mode` | `"default"` 或 `"yolo"`，详见[权限模式](operations.md#权限模式) |
| | `system_prompt`、`system_prompt_file`、`system_prompt_strict` | 执行指令、文件引用和是否要求原生注入。严格模式默认为 `false` |
| `[card]` | `name`、`description` | 工具描述中的名称与能力摘要 |
| | `instructions`、`instructions_file` | 公开委派指南或文件引用 |
| `[server]` | `host`、`port`、`public_url`、`state_dir` | 监听地址、端口、对外基址和状态目录。默认监听 `127.0.0.1:9000` |
| `[task]` | `timeout`、`max_timeout` | 默认任务时限 1800，调用方可指定的上限 7200 |
| | `max_concurrent`、`rate_limit` | 最大并发数和每分钟新任务数 |
| | `request_timeout`、`request_ttl` | ACP 初始化时限和任务结果、重试、闲置会话的保留时间 |
| `[files]` | `mode`、`dir`、`ttl` | `"off"`、`"http"` 或 `"shared"`，存储目录和保留时间。共享模式需要 `dir` |
| | `max_file_size`、`storage_limit` | 单文件和总容量限制 |
| `[ssh]` | `reverse`、`remote_port` | SSH 目标和远端回环端口，详见[反向隧道](operations.md#ssh-反向隧道) |

自定义 ACP 程序和传入参数也可以完全写在 TOML 中。以下配置等价于 `a2a-mcp --acp agy -- acp --disable-telemetry`。

```toml
[agent]
command = "agy"
args = ["acp", "--disable-telemetry"]
```
