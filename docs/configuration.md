# a2a-mcp Worker 配置模板与字段说明

适用于 a2a-mcp 1.4.0。一个 UTF-8 TOML 文件定义一个 Worker。只在启动时读取 `--config` 指定的文件，修改后需重启服务。

[完整模板](#完整模板) · [Agent](#agent) · [能力卡片](#card) · [服务地址](#server) · [任务](#task) · [文件交换](#files) · [SSH 隧道](#ssh) · [命令行覆盖](#命令行覆盖与路径)

## 快速开始

使用已安装并登录的 Codex 时，把下面两行保存为 `worker.toml` 即可。其他 Agent 的准备工作见[预设安装说明](../README.zh-CN.md#选择-agent)。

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
acp_mode = "read-only"       # 让 Codex 使用只读沙箱。省略时沿用 Agent 自己的模式
permission_mode = "default"  # 拒绝发给 a2a-mcp 的审批请求。yolo 会尝试逐次批准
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
mode = "off"  # off 关闭附件交换，http 给 Worker URL，shared 给 Worker 本地路径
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

## 三种模式怎么选

假设客户端要求 Worker “查一下启动失败的原因，只分析，不改代码”。先确认日志在哪里，再决定是否需要开启文件交换。

| 需要决定的事 | 对应字段 | 只读排障时怎么选 |
| --- | --- | --- |
| Worker 平时能直接做哪些操作？ | [`agent.acp_mode`](#如何选择-codex-会话模式) | Codex 选 `"read-only"`，允许读取已有代码和日志。 |
| Worker 要求额外授权时，谁来答复？ | [`agent.permission_mode`](#如何处理审批请求) | 选 `"default"`，由 a2a-mcp 自动拒绝。 |
| 客户端怎样把日志交给 Worker？ | [`files.mode`](#如何选择文件交换方式) | 日志在 Worker 可读路径中用 `"off"`。日志在客户端设备上时，可按下文选择 `"shared"` 或 `"http"`。 |

**关闭文件交换不会禁止 Worker 读写本机文件。** 同样，开启文件交换也不会扩大 Worker 的文件系统或网络权限。

## agent

`[agent]` 决定启动哪个程序、在哪里工作以及如何约束执行。只用 TOML 选择 Agent 时，`type` 和 `command` 必须且只能填写一个。如果命令行已指定预设或 `--acp`，两者都可以省略。

| 字段 | 类型与可选值 | 省略时 | 含义 |
| --- | --- | --- | --- |
| `type` | 字符串，见下表的 8 个预设 | 无默认预设 | 根据名称选择 ACP 启动命令。 |
| `command` | 非空字符串，程序名或路径 | 使用 `type` 的预设命令 | 自定义 ACP 可执行文件。程序名按 `PATH` 查找。参数另写在 `args` 中。 |
| `args` | 字符串数组，如 `["--profile", "acp"]` | `[]` | 追加到预设参数或自定义命令之后。每个数组元素是一个参数，含空格的值也无需拆分。 |
| `cwd` | 已存在的目录路径 | 启动命令所在目录 | Worker 的工作目录。`"."` 指向 TOML 所在目录。工作目录本身不限制可访问范围。 |
| `acp_mode` | Agent 支持的非空模式 ID，例如 `"read-only"` | 不主动切换 | 选择 Worker 的[原生会话模式](#如何选择-codex-会话模式)，具体权限由 Agent 实现。 |
| `permission_mode` | `"default"`、`"yolo"` | `"default"` | 设置 a2a-mcp 如何[答复 Worker 的审批请求](#如何处理审批请求)。 |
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

`acp_mode` 传给 Agent 的 ACP 程序，相当于命令行的 `--acp-mode`。省略这个字段时，新会话使用 Agent 自己的设置，恢复的会话可沿用原模式。显式指定时，a2a-mcp 在创建或恢复会话后、发送任务前请求切换模式。如果 Agent 拒绝切换，任务返回 `failed`，任务正文不会下发。

下表是本机 `codex-acp 2.16.0` 在 `availableModes` 中声明的 ID。其他 Agent 或版本可能使用不同的名称。若要依赖只读限制，请先确认目标 Agent 具备相应模式。只填 `permission_mode = "default"` 不能保证只读。

| `acp_mode` | Codex 的行为 |
| --- | --- |
| `"read-only"` | 可读取代码和日志。沙箱限制写入和网络访问。需要额外权限时，操作可能被直接拦截或触发审批。适合只读咨询和排障。 |
| `"workspace-write"` | 可以直接编辑工作区内的文件。访问网络或写入工作区外部通常需要额外授权。适合需要修改代码的任务。 |
| `"agent"` | 允许工作区写入，由 Codex 自动审查操作。部分有风险的操作可能仍需审批。 |
| `"agent-full-access"` | Codex 放开文件系统和网络沙箱限制，操作仍受系统账号权限约束。只读场景请勿使用。 |

### 如何处理审批请求

只有当 Worker 通过 ACP 向 a2a-mcp 请求批准某个操作时，`permission_mode` 才会生效。两种取值都由服务端自动答复，无需人在终端确认，也不会把审批转交客户端。

| `permission_mode` | 收到一次审批请求时 | 命令行等价写法 |
| --- | --- | --- |
| `"default"`（默认） | 拒绝本次操作。优先选择 `reject_once`，没有该选项时也会拒绝。 | `--permission-mode default` |
| `"yolo"` | 对每一次请求都尝试选择 `allow_once`。只有永久授权选项时仍会拒绝。对该服务的所有调用方生效。 | `--permission-mode yolo` 或 `--yolo` |

**以“修改一个源码文件”为例**，两项设置的组合会直接影响结果。

| `acp_mode` | `permission_mode` | 可能发生什么 |
| --- | --- | --- |
| `"read-only"` | `"default"` | 沙箱限制直接写入，发给桥接器的额外授权请求也会被拒绝。推荐用于只读排障。 |
| `"workspace-write"` | `"default"` | 工作区内的普通修改可能直接成功，因为 Codex 无需申请额外授权。 |
| `"read-only"` | `"yolo"` | 如果 Codex 申请临时放宽限制，桥接器会尝试批准。若沙箱直接阻止操作，没有发起审批，`"yolo"` 也无法解除限制。请勿依赖此组合保证只读。 |

`get_task` 返回 `permission_denied = true` 表示桥接器至少拒绝过一次请求，Worker 仍可能利用已有信息完成回答。若操作由沙箱直接拦截，该字段可能缺失。需要严格禁止修改时，还要约束系统账号、目录挂载和可用工具的写权限。详见[权限模式](operations.md#权限模式)。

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

`[files]` 控制客户端与 Worker 之间的附件交换。`mode` 对应 `--file-mode`，与 `[agent]` 下的两项权限设置独立。

| 字段 | 类型与可选值 | 默认值 | 含义 |
| --- | --- | --- | --- |
| `mode` | `"off"`、`"http"`、`"shared"` | `"off"` | [选择文件交换方式](#如何选择文件交换方式)，决定是否提供附件工具，以及 Worker 收到下载地址还是本地文件路径。 |
| `dir` | 目录路径 | HTTP 模式沿用 `server.state_dir` | 托管文件的存储根目录。`"shared"` 模式必须显式指定。建议使用独立目录。 |
| `ttl` | 正整数，单位为秒 | `86400`（24 小时） | 从申请上传或创建交换区开始计算的保留时间。一次性上传地址的有效期取该值和 3600 秒中的较小值。 |
| `max_file_size` | 正整数字节或容量字符串 | `"500MB"` | 单个文件的大小上限。 |
| `storage_limit` | 正整数字节或容量字符串 | `"2GB"` | 本实例托管文件的总容量上限，包含共享输入副本和正在写入的内容。 |

容量后缀按 1024 进位，大小写不敏感，支持 `K`、`M`、`G`、`T` 及对应的 `KB`、`KiB` 等写法。`1048576`、`"1MB"` 和 `"1MiB"` 等价。要设置 1.5 GB，请写 `"1536MB"`。

### 如何选择文件交换方式

**先看 Worker 如何取得文件。** 在 `"shared"` 模式中，共享目录的双方是 a2a-mcp 服务进程和 Worker。客户端可以在另一台机器上，无需挂载这个目录。

| `files.mode` | Worker 怎样读输入 | Worker 怎样交付文件 | 使用条件 |
| --- | --- | --- | --- |
| `"off"`（默认） | 可按自身权限读取已有文件，例如项目内的日志。客户端也可在消息中粘贴少量脱敏文本。 | 通过消息回答，桥接器不收发附件。 | 无需传文件。不会提供 `prepare_upload` 或 `send_message` 的附件参数。 |
| `"http"` | 收到文件 URL，Worker 需要通过 HTTP GET 下载。 | Worker 在回复前通过 HTTP POST 上传到本轮专用地址。 | Worker 能访问文件服务的 URL，并具备相应工具和网络权限。`--enable-files` 等价于此模式。 |
| `"shared"` | 桥接器把本实例托管的输入暂存到任务的 `input/` 目录，Worker 直接读取给出的本地路径。 | Worker 把交付物写到本轮 `output/` 目录，桥接器在任务结束后发布其中的顶层普通文件。 | 需设置 `files.dir`，使用支持共享模式的 POSIX 系统。服务进程和 Worker 必须能看到相同的绝对路径。 |

**客户端的操作在 `"http"` 和 `"shared"` 下相同。** 假设日志只在客户端电脑上，直接发送它的本地路径，Worker 通常无法读取。应按下面的流程传入日志。

1. 客户端调用 `prepare_upload`，用 HTTP PUT 上传日志，再把返回的文件引用放入 `send_message.files`。
2. 如果只需要文字诊断，省略 `accept_files` 即可。需要下载报告时，客户端在 `send_message` 中设置 `accept_files=true`，让服务为本轮准备输出位置。
3. 任务完成后，客户端从 `get_task` 读取文字答复。如返回 `files`，用 HTTP GET 下载各个 `ref` 指向的文件。没有产物时检查 `file_warnings`。

**只读 Worker 接收远端日志。** 如果 Worker 禁止联网，但能读取服务端的交换目录，可以保留 `"read-only"` 和 `"default"`，将模板中的整个 `[files]` 段替换为以下内容。请将交换目录放在源码仓库之外。

```toml
[files]
mode = "shared"
dir = "~/.local/state/a2a-mcp/diagnostic-files"
```

这里由 a2a-mcp 写入上传的日志，Worker 只读取并返回文字。要生成附件，Worker 还须具备写入 `output/` 的权限。外部 HTTP(S) 链接不会被自动下载到共享目录，仍需 Worker 自己访问。详见[文件交换](operations.md#文件交换)。

## ssh

`[ssh]` 让运行 Worker 的设备主动连接远端 SSH 服务器，在远端回环地址提供 MCP 入口。省略整组时不开启隧道。

| 字段 | 类型与可选值 | 省略时 | 含义 |
| --- | --- | --- | --- |
| `reverse` | 非空字符串，`"主机"`、`"用户@主机"` 或 SSH 配置别名 | 不开启隧道 | 远端 SSH 登录目标。需要 `MCP_AUTH_TOKEN`、已验证的 SSH 主机密钥和非交互登录。 |
| `remote_port` | 整数 `1–65535` | 与 `server.port` 相同 | 远端 MCP 监听端口。只能与 `reverse` 一起使用。SSH 登录端口由 OpenSSH 配置决定。 |

例如本机 `server.port = 8011`，远端 `ssh.remote_port = 18011`，远端客户端应连接 `http://127.0.0.1:18011/mcp`。详见[SSH 反向隧道](operations.md#ssh-反向隧道)。

长期运行时，建议在远端 `sshd_config` 为隧道账号配置 `ClientAliveInterval` 和 `ClientAliveCountMax`，让失联会话及时释放端口。详见[断线恢复与端口占用](operations.md#断线恢复与端口占用)。

## 命令行覆盖与路径

- **优先级**为显式命令行参数 > TOML > 程序默认值。命令行预设或 `--acp` 会覆盖配置中的 Agent 选择。`--` 后的参数整体替换 `agent.args`，只传 `--` 可清空额外参数。预设自带的参数仍然生效。
- **路径**以各自的来源为准。TOML 中的目录、引用文件和带目录的可执行文件路径相对于 TOML 所在目录，支持 `~`。命令行路径相对于启动目录。`agent.args` 原样传给程序，由程序解释其中的路径。
- **正文覆盖**时，`--instructions FILE` 和 `--system-prompt FILE` 分别替换公开指南和执行指令，原引用文件不会被读取。`--no-system-prompt-strict` 可临时允许回退。
- **格式校验**在启动时执行。表名和字段名区分大小写。未知键、错误类型或同一组互斥字段同时出现都会导致启动失败。布尔值写 `true` 或 `false`，数字直接写 `8011`，都不加引号。
- **配置来源**应可信，文件可指定可执行程序和权限。TOML 不展开 `$HOME` 或 `${VAR}`。令牌和 API Key 通过环境变量或 Agent 自身的登录配置提供。
