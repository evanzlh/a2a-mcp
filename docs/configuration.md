# a2a-mcp Worker 配置模板与字段说明

适用于 a2a-mcp 1.4.0。一个 UTF-8 TOML 文件定义一个 Worker。只在启动时读取 `--config` 指定的文件，修改后需重启服务。

[完整模板](#完整模板) · [Agent](#agent) · [能力卡片](#card) · [服务地址](#server) · [任务](#task) · [文件交换](#files) · [SSH 隧道](#ssh) · [命令行覆盖](#命令行覆盖与路径)

## 快速开始

使用已安装并登录的 Codex 时，把下面两行保存为 `worker.toml` 即可。其他 Agent 的准备工作见[预设安装说明](../README.md#选择-agent)。

```toml
[agent]
type = "codex"
```

```bash
a2a-mcp --config worker.toml
```

最小配置使用**启动命令所在目录**作为工作目录，客户端连接 `http://127.0.0.1:9000/mcp`。如果希望 Worker 只能读取代码，请看下方模板中的 `acp_mode` 和 `permission_mode`。

## 完整模板

[直接使用 examples/worker.toml](../examples/worker.toml)。本例创建一个只读 Codex 审查助手，监听 `127.0.0.1:8011`。模板列出全部 30 个字段，`#` 开头的配置未启用。**示例值与默认值可能不同**，各字段的默认值见下方表格。

```toml
[agent]
type = "codex"
# command = "codex-acp"  # 自定义启动程序时删除 type
args = []
cwd = ".."               # 本例指向仓库根目录。复制后改为目标项目路径
permission_mode = "default"
acp_mode = "read-only"   # Codex 的只读模式，使用其他 Agent 时请核对模式 ID
system_prompt = '''
只读审查指定的变更。每项发现附上文件位置、触发条件和实际影响。
如果未发现问题，简要说明检查范围和尚未验证的部分。
'''
# system_prompt_file = "WORKER.md"  # 改用文件时删除上面的 system_prompt 整段
system_prompt_strict = false

[card]
name = "Code Reviewer"
description = "只读审查代码变更，检查行为回归和测试遗漏。"
instructions = '''
请提供要审查的提交、分支或文件路径，并说明预期行为。
如果需要审查未提交的变更，请明确指出。
'''
# instructions_file = "AGENT.md"  # 改用文件时删除上面的 instructions 整段

[server]
host = "127.0.0.1"
port = 8011
# public_url = "https://worker.example.com"
# state_dir = "~/.local/state/a2a-mcp"

[task]
timeout = 1800
max_timeout = 7200
max_concurrent = 8
rate_limit = 60
request_timeout = 30
request_ttl = 3600

[files]
mode = "off"
# dir = "~/.local/state/a2a-mcp/files"  # shared 模式必填
ttl = 86400
max_file_size = "500MB"
storage_limit = "2GB"

[ssh]
# reverse = "user@server"  # 启用前在环境中设置 MCP_AUTH_TOKEN
# remote_port = 18011      # 仅在设置 reverse 时可用
```

从仓库根目录启动示例。第二条命令展示如何临时改用其他项目和端口，两条命令任选其一。

```bash
a2a-mcp --config examples/worker.toml
a2a-mcp --config examples/worker.toml --cwd ~/work/my-project --port 8012
```

第一条命令的 MCP 地址为 `http://127.0.0.1:8011/mcp`。第二条命令要求 `~/work/my-project` 已存在，地址为 `http://127.0.0.1:8012/mcp`。

## agent

`[agent]` 决定启动哪个程序、在哪里工作以及如何约束执行。只用 TOML 选择 Agent 时，`type` 和 `command` 必须且只能填写一个。如果命令行已指定预设或 `--acp`，两者都可以省略。

| 字段 | 类型与可选值 | 省略时 | 含义 |
| --- | --- | --- | --- |
| `type` | 字符串，见下表的 8 个预设 | 无默认预设 | 根据名称选择 ACP 启动命令。 |
| `command` | 非空字符串，程序名或路径 | 使用 `type` 的预设命令 | 自定义 ACP 可执行文件。程序名按 `PATH` 查找。参数另写在 `args` 中。 |
| `args` | 字符串数组，如 `["--profile", "acp"]` | `[]` | 追加到预设参数或自定义命令之后。每个数组元素是一个参数，含空格的值也无需拆分。 |
| `cwd` | 已存在的目录路径 | 启动命令所在目录 | Worker 的工作目录。`"."` 指向 TOML 所在目录。工作目录本身不限制可访问范围。 |
| `permission_mode` | `"default"`、`"yolo"` | `"default"` | 桥接器收到工具审批时，前者拒绝，后者选择本次允许。缺少单次允许选项时仍拒绝。 |
| `acp_mode` | 非空字符串，Agent 支持的会话模式 ID | 沿用 Agent 原生模式 | 创建或恢复会话后、下发任务前切换模式。切换失败时任务失败。Codex 只读示例为 `"read-only"`。 |
| `system_prompt` | 非空字符串，可用多行 Markdown | 无自定义正文 | 发送给 Worker 的执行指令。与 `system_prompt_file` 互斥。 |
| `system_prompt_file` | UTF-8 文本文件路径 | 不读取文件 | 从文件读取执行指令，效果与内嵌正文相同。 |
| `system_prompt_strict` | 布尔值 `true`、`false` | `false` | `true` 要求已配置执行指令，且 Worker 支持 ACP 原生追加。`false` 允许在未声明支持时回退。 |

### Agent 预设

| `type` | 实际启动命令 | `type` | 实际启动命令 |
| --- | --- | --- | --- |
| `"codex"` | `codex-acp` | `"claude"` | `claude-agent-acp` |
| `"antigravity"` | `agy acp` | `"pi"` | `pi-acp` |
| `"omp"` | `omp acp` | `"codebuddy"` | `codebuddy --acp` |
| `"dsh"` | `dsh --profile acp` | `"openclaw"` | `openclaw acp` |

例如，自定义下面的启动方式等价于 `a2a-mcp --acp agy -- acp --disable-telemetry`。使用 `type = "antigravity"` 时，预设已包含 `acp`，只需把 `"--disable-telemetry"` 放入 `args`。

```toml
[agent]
command = "agy"
args = ["acp", "--disable-telemetry"]
```

### 如何选择 Codex 会话模式

下表是本次验证中 `codex-acp 2.16.0` 声明的会话模式。不同 Agent 和版本提供的 ID 可能不同，填写时以对应 ACP 程序返回的 `availableModes` 为准。

| `acp_mode` | Codex 的行为 |
| --- | --- |
| `"read-only"` | 读取工作区。编辑文件和访问网络需要审批。 |
| `"workspace-write"` | 允许编辑工作区。写入工作区外部或访问网络需要审批。 |
| `"agent"` | 由 Codex 自动审查操作，可能对有风险的操作请求审批。 |
| `"agent-full-access"` | 允许访问网络及当前系统账号可访问的文件。只读场景请勿使用。 |

**只读问答与排障。** 对于 Codex，建议同时设置 `acp_mode = "read-only"` 和 `permission_mode = "default"`。前者选择原生只读沙箱，后者拒绝发往桥接器的审批请求。单独设置 `"default"` 无法阻止 Agent 已经获准的写入。系统提示词可说明工作边界，实际写权限由沙箱、系统权限和可用工具决定。详见[权限模式](operations.md#权限模式)。

### 系统提示词与模型

支持原生注入时，以 `append` 追加并保留原有指令。未声明支持时，默认在每轮用户消息中附加正文，严格模式下任务在握手后失败。若已声明支持却拒绝原生请求，两种设置都会使任务失败。用 `get_task` 返回的 `system_prompt_delivery` 查看实际方式。详见[系统提示词](operations.md#worker-系统提示词)。

1.4.0 不接受 `agent.model` 和 `agent.reasoning_effort`。模型及推理强度由所选 Agent 自己的配置决定。

## card

`[card]` 面向发起委派的客户端。`name` 和 `description` 进入 `get_agent_card`、`send_message` 的工具描述。客户端调用 `get_agent_card` 后才能读取完整委派指南。

| 字段 | 类型与可选值 | 省略时 | 含义 |
| --- | --- | --- | --- |
| `name` | 非空字符串 | Agent 名称加工作目录名，如 `Codex (project)` | 对外显示名称。自定义程序用可执行文件名作为前缀。名称折叠为单行，最多 128 个字符。 |
| `description` | 字符串 | `""` | 用一句话说明适合委派的任务。工具摘要最多展示 384 个字符，卡片的结构化结果保留完整简介。 |
| `instructions` | 非空字符串，可用多行 Markdown | 无自定义正文 | 给调用方的详细指南，例如所需输入、适用范围和交付形式。与 `instructions_file` 互斥。 |
| `instructions_file` | UTF-8 文本文件路径 | 不读取文件 | 从文件读取公开指南。不会自动搜索项目内的指令文件。 |

两个指南字段都省略时，卡片用名称、简介和任务时限生成文本，结构化结果省略 `instructions`。`agent.system_prompt` 不会自动放入卡片。公开指南和系统提示词中都请勿写入密钥。

如需复用两份 Markdown 文件，可用下列配置替换对应的内嵌写法。两个文件与 TOML 放在同一目录，正文必须非空。

```toml
[agent]
type = "codex"
acp_mode = "read-only"
system_prompt_file = "WORKER.md"
system_prompt_strict = true

[card]
name = "Code Reviewer"
instructions_file = "AGENT.md"
```

## server

`[server]` 设置服务在本机监听的位置，以及客户端用来连接和交换文件的地址。

| 字段 | 类型与可选值 | 省略时 | 含义 |
| --- | --- | --- | --- |
| `host` | 非空字符串，本机 IP 或主机名 | `"127.0.0.1"` | 监听地址。`"0.0.0.0"` 监听所有 IPv4 接口，`"::"` 监听所有 IPv6 接口。 |
| `port` | 整数 `1–65535` | `9000` | 本机 MCP 和文件服务共用的端口。需选用未被占用的端口。 |
| `public_url` | 完整 HTTP(S) 基址，如 `"https://worker.example.com"` | 从 `host` 和 `port` 生成 HTTP 基址 | 客户端可达的对外基址。不要添加 `/mcp`、凭据、查询参数或片段。填写 HTTPS 地址时需另配 TLS 终止服务。 |
| `state_dir` | 目录路径 | `$XDG_STATE_HOME/a2a-mcp`，未设置该环境变量时用 `~/.local/state/a2a-mcp` | 保存会话恢复记录，也是 HTTP 文件存储的默认根目录。 |

使用非回环监听地址、非回环 `public_url` 或 SSH 反向隧道时，必须在服务进程的环境中设置 `MCP_AUTH_TOKEN`。客户端用同一值发送 `Authorization: Bearer <令牌>`。当 `host` 为 `"0.0.0.0"` 或 `"::"` 且开启文件交换时，必须指定 `public_url`。详见[远程接入](operations.md#远程接入)。

## task

`[task]` 控制任务时限、并发和保留时间。所有时长均以秒为单位。正数可写整数或小数，必须大于零且有限。标为正整数的字段不接受小数。

| 字段 | 类型与可选值 | 默认值 | 含义 |
| --- | --- | --- | --- |
| `timeout` | 正数，不超过 `max_timeout` | `1800`（30 分钟） | 每轮任务默认执行时限，包含 ACP 初始化。到期自动取消，`cancel_reason` 为 `timeout`。 |
| `max_timeout` | 正数，不小于 `timeout` | `7200`（2 小时） | 调用方通过 `send_message(timeout_seconds=…)` 指定单轮时限的上限。 |
| `max_concurrent` | 正整数 | `8` | 单实例同时提交和执行的任务总数上限。同一会话同时只执行一轮。文件上传另有同样大小的并发限制。 |
| `rate_limit` | 正整数 | `60` | 单实例在最近 60 秒内允许的新提交次数。命中重试缓存的请求不计数。 |
| `request_timeout` | 正数 | `30` | ACP 握手、创建或恢复会话、设置会话模式的合计时限。初始化先超时时，任务返回 `failed`。 |
| `request_ttl` | 正整数 | `3600`（1 小时） | 任务结束后，结果、重试记录和空闲会话的保留时间。服务重启后不能按旧 `task_id` 查询结果。 |

例如排障需要 1 小时，保留默认配置即可，调用方在 `send_message` 中传 `timeout_seconds=3600`。`get_task(wait_seconds=30)` 只让本次查询最多等待 30 秒，等待结束后任务可继续运行。详见[任务和会话](operations.md#任务和会话)。

## files

`[files]` 控制输入文件和结果文件的交换。启用后，客户端可调用 `prepare_upload`，并在 `send_message` 中使用 `files` 和 `accept_files`。

| 字段 | 类型与可选值 | 默认值 | 含义 |
| --- | --- | --- | --- |
| `mode` | `"off"`、`"http"`、`"shared"` | `"off"` | 关闭文件交换、通过 HTTP 交换，或让 Worker 使用共享目录。 |
| `dir` | 目录路径 | HTTP 模式沿用 `server.state_dir` | 托管文件的存储根目录。`"shared"` 模式必须显式指定。建议使用独立目录。 |
| `ttl` | 正整数，单位为秒 | `86400`（24 小时） | 从申请上传或创建交换区开始计算的保留时间。一次性上传地址的有效期取该值和 3600 秒中的较小值。 |
| `max_file_size` | 正整数字节或容量字符串 | `"500MB"` | 单个文件的大小上限。 |
| `storage_limit` | 正整数字节或容量字符串 | `"2GB"` | 本实例托管文件的总容量上限，包含共享输入副本和正在写入的内容。 |

`"http"` 适合 Worker 能访问上传和下载地址的环境。`"shared"` 适合桥接器与 Worker 能访问相同绝对路径的 POSIX 环境。共享模式仍允许远端客户端通过 HTTP 上传和下载。使用只读 Worker 时，还要核对它是否有读取输入文件所需的网络或目录权限。详见[文件交换](operations.md#文件交换)。

容量后缀按 1024 进位，大小写不敏感，支持 `K`、`M`、`G`、`T` 及对应的 `KB`、`KiB` 等写法。`1048576`、`"1MB"` 和 `"1MiB"` 等价。要设置 1.5 GB，请写 `"1536MB"`。

## ssh

`[ssh]` 让运行 Worker 的设备主动连接远端 SSH 服务器，在远端回环地址提供 MCP 入口。省略整组时不开启隧道。

| 字段 | 类型与可选值 | 省略时 | 含义 |
| --- | --- | --- | --- |
| `reverse` | 非空字符串，`"主机"`、`"用户@主机"` 或 SSH 配置别名 | 不开启隧道 | 远端 SSH 登录目标。需要 `MCP_AUTH_TOKEN`、已验证的 SSH 主机密钥和非交互登录。 |
| `remote_port` | 整数 `1–65535` | 与 `server.port` 相同 | 远端 MCP 监听端口。只能与 `reverse` 一起使用。SSH 登录端口由 OpenSSH 配置决定。 |

例如本机 `server.port = 8011`，远端 `ssh.remote_port = 18011`，远端客户端应连接 `http://127.0.0.1:18011/mcp`。详见[SSH 反向隧道](operations.md#ssh-反向隧道)。

## 命令行覆盖与路径

- **优先级**为显式命令行参数 > TOML > 程序默认值。命令行预设或 `--acp` 会覆盖配置中的 Agent 选择。`--` 后的参数整体替换 `agent.args`，只传 `--` 可清空额外参数。预设自带的参数仍然生效。
- **路径**以各自的来源为准。TOML 中的目录、引用文件和带目录的可执行文件路径相对于 TOML 所在目录，支持 `~`。命令行路径相对于启动目录。`agent.args` 原样传给程序，由程序解释其中的路径。
- **正文覆盖**时，`--instructions FILE` 和 `--system-prompt FILE` 分别替换公开指南和执行指令，原引用文件不会被读取。`--no-system-prompt-strict` 可临时允许回退。
- **格式校验**在启动时执行。表名和字段名区分大小写。未知键、错误类型或同一组互斥字段同时出现都会导致启动失败。布尔值写 `true` 或 `false`，数字直接写 `8011`，都不加引号。
- **配置来源**应可信，文件可指定可执行程序和权限。TOML 不展开 `$HOME` 或 `${VAR}`。令牌和 API Key 通过环境变量或 Agent 自身的登录配置提供。
