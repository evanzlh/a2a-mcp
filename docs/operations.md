# 部署与运行

启动参数也可以保存在[单个 Worker TOML 文件](configuration.md)中。显式命令行参数优先，下文各功能的默认值和运行限制同样适用。

## 任务和会话

同一个 `/mcp` 地址按每次 `tools/call` 的能力声明自动选择结果格式。只有 `send_message` 会创建原生任务。客户端名称和版本号不参与判断，服务端无需额外开关。

**原生 MCP Tasks**　协议版本为 `2026-07-28` 且 `params._meta["io.modelcontextprotocol/clientCapabilities"].extensions` 包含 `"io.modelcontextprotocol/tasks": {}` 时，`send_message` 返回 `resultType: "task"` 和 `taskId`。Harness 通过 `tasks/get` 轮询，建议间隔为 2 秒。执行期间，`statusMessage` 会显示最新公开进度或工具活动摘要。任务完成后是否自动开始下一轮推理，由客户端决定。当前不推送状态通知。

- 正常完成时从 `result.structuredContent` 读取下表中的快照，包括 `context_id` 和可选的 `files`。Worker 执行失败属于工具错误，外层状态仍为 `completed`，内层 `result.isError` 为 `true`，快照状态为 `failed`。
- `tasks/cancel` 返回确认。用 `tasks/get` 核实最终状态。取消或超时的原生状态为 `cancelled`，`statusMessage` 说明原因。任务不存在或已过期时返回 `-32602`。
- 两种模式共享任务 ID 和重试记录。原生 `taskId` 也可用于 `get_task` 和 `cancel_task`。跨模式重试仍需复用同一 `request_id` 和原始参数。任务与结果仅保存在当前服务进程中。

**普通工具**　其他请求沿用原有流程。`send_message` 接受任务后立即返回 `working`、`task_id` 和 `context_id`。`get_task` 默认即时返回快照，`wait_seconds` 可以设置为 0 到 300。任务完成、失败、取消或等待窗口结束时返回。中途的工具事件和文字汇报只更新快照，不会提前结束长轮询。客户端断开连接不会取消执行。

**等待建议**　交互式任务每次建议等待 10–30 秒，方便客户端在两次查询之间检查用户补充、汇报进度。客户端何时处理新消息取决于它自身的调度。无人值守任务可选择更长的等待窗口。

| 状态 | 调用方应如何处理 |
| --- | --- |
| `working` | 继续查询。`message` 可见工具调用次数、类别和最近状态，没有工具事件时可能为空。可选的 `progress` 包含文字进度 |
| `completed` | 读取 `message` 和可选的 `files`。有 `permission_denied` 或 `file_warnings` 时核对交付物 |
| `failed` | 检查 `message`、提供方登录和配置。执行中断不代表已发生的操作会回滚 |
| `canceled` | 检查 `cancel_reason` 和 `message`。`timeout` 表示执行超时，`client_request` 表示调用方取消，`agent` 表示 Agent 自行取消。已发起的外部操作可能继续运行 |

**执行时限**　`send_message` 的工具描述和参数定义会公布当前默认值和上限。`get_agent_card` 的 Markdown 和结构化结果也提供这些信息，字段分别为 `limits.default_task_timeout_seconds` 和 `limits.max_task_timeout_seconds`。例如，预计排查需要一小时，可以用 `send_message(message="分析现场日志", timeout_seconds=4500)` 预留 15 分钟余量。超出上限或非正数会在提交前被拒绝。

每轮独立计时。服务端接受任务后开始计时，包含 ACP 启动和会话初始化。进度更新、重试和轮询均不会重置截止时间。即使客户端不再查询，到期后服务端也会自动取消并尝试停止工作进程。`get_task(wait_seconds=30)` 只控制本次查询等待多久。任务快照包含 `elapsed_seconds` 和本轮生效的 `timeout_seconds`，终态后耗时和取消原因保持不变。

**重试**　如果输入尚未上传或会话忙碌，桥接器会在创建任务前拒绝提交。条件满足后可带原 `request_id` 重试。成功提交后，相同 `request_id` 和相同参数返回最初的提交响应。结果用 `get_task` 获取。不同参数复用同一 ID 会被拒绝。传递未声明的工具参数会报错，追问应使用 `context_id`。保留期包括整个执行时间和结束后的 `--request-ttl`。任务和重试记录都在内存中。服务重启后无法按原任务 ID 查询，也不能靠旧请求 ID 去重。对于有副作用的工作，先核实实际执行情况。

**续聊**　一个 `context_id` 同时只允许一轮。不同会话使用独立进程。达到进程数上限后优先回收最久未用的空闲进程。若 Agent 没有声明会话恢复能力，进程退出后需要开始新会话。

**重启恢复**　对于声明恢复能力的 Agent，成功结束一轮后将 `context_id`、原生会话 ID 与过期时间保存到 `<state-dir>/<实例标识>/sessions.sqlite3`。桥接器不在此库保存消息正文。Agent 自身仍可能保留提示、文件 URL 和工具记录。下一轮优先使用 `session/resume`，仅声明加载能力时使用 `session/load`。恢复握手失败后可修复配置再试。开始执行新一轮后不再回退到上轮记录。失败、取消、服务中断时正在执行的工作不会自动重发。`session_warning` 表示答复已生成，但本轮恢复记录保存失败。

`--state-dir` 默认取 `$XDG_STATE_HOME/a2a-mcp` 或 `~/.local/state/a2a-mcp`。实例标识取决于工作目录、实际启动命令、端口、权限模式、ACP 模式、MCP 令牌和部分配置目录环境变量。改变这些设置会隔离旧会话及文件。桥接器无法识别在同一目录内切换的登录账号。不同信任域请单独配置系统用户、Agent 账号和数据目录。每个实例使用单进程。

| 参数 | 默认值 | 含义 |
| --- | ---: | --- |
| `--max-concurrent` | 8 | 单实例同时提交和执行的任务总数上限。上传另有同样大小的并发限制 |
| `--rate-limit` | 60 | 每分钟新提交次数，重试命中缓存不计数 |
| `--request-timeout` | 30 | ACP 初始化、创建或恢复会话、设置模式合计的超时秒数 |
| `--task-timeout` | 1800 | 未指定 `timeout_seconds` 时每轮的执行时限，单位为秒。须为正数且不超过 `--max-task-timeout` |
| `--max-task-timeout` | 7200 | `send_message` 可指定的最大执行秒数。若启动时需要更长的默认时限，请一起提高该值 |
| `--request-ttl` | 3600 | 终态结果、重试记录与空闲会话的保留秒数。单实例最多保留 1024 个任务和 10000 条重试记录 |

单次 HTTP 文件上传的超时为 600 秒，独立于任务执行时限。`--request-timeout` 仍单独限制 ACP 初始化。若初始化先超时，任务状态为 `failed`，`message` 会说明初始化超时。

## 任务进度

等待窗口结束时，仍在执行的 `get_task` 可能返回这样的快照。

```json
{
  "task_id": "abc123",
  "context_id": "ctx456",
  "status": "working",
  "message": "Tools started: 12. Latest: read (completed).",
  "progress": {
    "text": "已发现三次重启，正在核对重启前的内存占用。",
    "updated_at": "2026-12-17T08:32:15Z"
  },
  "elapsed_seconds": 93.2,
  "timeout_seconds": 1800
}
```

每次委派都会附带简短的 Worker 协作和汇报提示。无需额外的工具、模型调用或客户端配置。

对于交互式任务，`get_task` 的工具描述会引导客户端在下次轮询前，向用户简要转述 `progress.text` 中有实质意义的新进展。跳过重复内容和常规工具活动。进度只反映当前阶段，最终结论以终态答复为准。是否展示进度由客户端决定。

- 每轮只保留最新一条进度，最多 500 个字符。`updated_at` 是服务端收到这条内容的 UTC 时间。内容相同时，重复汇报和轮询都不会刷新时间。
- Worker 尚未发出文字汇报时，显示 ACP 计划中第一个正在执行的步骤。收到主动汇报后，本轮以主动汇报为准。没有可用信息以及进入终态后，快照中省略 `progress`。
- Worker 是否汇报取决于模型及适配器。长时间没有更新不能证明任务已停止。需要立即查看时，用 `wait_seconds=0` 查询。
- 桥接器忽略思考事件、原始工具参数和工具输出，并在文字进度中遮蔽包含 `/files/` 的 HTTP(S) 链接。汇报和计划文本对调用方可见，自动遮蔽无法识别所有敏感数据。请勿在其中写入密钥或私密内容。

## 权限模式

工具描述会提示调用方保留用户意图、范围和约束。Worker 单独收到协作提示，按任务需要决定调查深度和答复详略，信息查询默认采用只读操作。桥接器不会自动改写委派内容或根据任务文字切换权限。若必须禁止写入，请在 Agent 原生沙箱或操作系统层面限制写权限。

`--permission-mode default` 拒绝发往桥接器的 ACP 工具审批。`--yolo` 等同于 `--permission-mode yolo`，对当前会话选择 `allow_once`。缺少该选项时拒绝。不会选择永久授权，也不会把审批转交调用方。普通提示无法改变设置。

Agent 自己已经允许的操作可能直接执行。`--acp-mode` 在发送提示前要求 Agent 切换到指定的原生会话模式，设置失败会停止本轮。例如 Codex 可使用 `--acp-mode read-only`。工作目录本身不限制文件系统访问。请在提供方单独配置原生沙箱和系统权限。`--yolo` 不能修复设备不支持沙箱的情况。

## 对外能力说明

`--name` 和 `--description` 生成工具摘要，名称最多 128 个字符，简介最多 384 个字符。`--instructions` 在启动时读取指定的 UTF-8 Markdown，调用 `get_agent_card` 后可见。桥接器不自动读取项目内的指令文件。请仅包含可以公开给调用方的说明。更新后重启并刷新客户端的工具列表。

## Worker 系统提示词

提供方可给一个实例的所有任务设置相同的执行指令。以下示例同时配置了[调用方可见的委派指南](../examples/AGENT.md)和[发送给 Worker 的审查指令](../examples/WORKER.md)。

```bash
a2a-mcp codex --port 8011 --cwd ./project \
  --instructions examples/AGENT.md --system-prompt examples/WORKER.md
```

`--system-prompt FILE` 在服务启动时读取一次非空 UTF-8 文本。相对路径以启动命令所在目录为准，`--cwd` 只指定 Worker 的工作目录。修改文件后重启服务生效。指令内容或严格模式改变后，实例会隔离旧会话和旧文件引用。未设置此参数的实例沿用原来的存储目录。

桥接器在首次委派或恢复会话时与 Worker 握手。服务日志会记录采用的方式。会话就绪后，`get_task` 的任务快照包含 `system_prompt_delivery`。未配置或仍在初始化时省略该字段。

| `system_prompt_delivery` | Worker 收到的指令 |
| --- | --- |
| `acp_append` | 通过 ACP `systemPrompt` 追加到已有指令，保留 Worker 内置提示。具体模型角色由 Worker 决定 |
| `user_message` | Worker 未声明支持，桥接器记录警告并在每轮用户消息中附加指令。它与用户请求处于相同层级，每轮都会占用上下文 |

如需强制使用原生方式，请同时指定 `--system-prompt-strict`。Worker 未声明支持时，`send_message` 已提交的异步任务会在握手后以 `failed` 结束，任务内容不会发给 Worker。即使没有开启严格模式，已声明支持却拒绝原生请求的 Worker 也会使任务失败，桥接器不会降级重发。

MCP 调用方不能通过工具参数设置此文件。桥接器不会在工具描述、Agent Card 或日志里直接展示指令正文。Worker 可能在会话历史中保存指令，也可能在回复中引用它。请勿写入密钥。提示词不会改变[审批和沙箱权限](#权限模式)。

## 远程接入

### SSH 反向隧道

在运行 Agent 的本机启动桥接器。它主动连接远端的 SSH 服务，向远端申请一个仅在该机回环地址上监听的端口。远端客户端通过这个入口调用本机的 MCP 和文件服务，无需在远端安装 a2a-mcp。以下两条命令任选其一。

```bash
a2a-mcp codex --port 8011 --ssh-reverse user@server
a2a-mcp codex --port 8011 --ssh-reverse user@server --ssh-remote-port 18011
```

第一条命令让远端客户端访问 `http://127.0.0.1:8011/mcp`。第二条将远端端口改为 `18011`，适合远端已有进程占用 `8011` 的情况。

```text
远端客户端 → 远端 127.0.0.1:18011 → SSH 隧道 → 本机 127.0.0.1:8011 → Codex
```

1. 本机需要系统 OpenSSH 客户端。首次连接先用 `ssh user@server` 核实主机指纹并配置密钥登录。桥接器使用非交互模式和严格主机密钥检查，复用 SSH 配置别名、密钥和 ssh-agent。SSH 登录使用非默认端口时，可在 `~/.ssh/config` 中为别名指定 `Port`。例如 `--ssh-reverse my-server` 使用该别名的配置。`--ssh-remote-port` 只设置远端 MCP 端口，范围为 1 至 65535。
2. 在本机为桥接器设置 `MCP_AUTH_TOKEN`，并把同一令牌配置到远端 MCP 客户端的 `Authorization: Bearer <令牌>` 请求头。可用 `openssl rand -hex 32` 生成随机值并保存在密钥管理器。SSH 登录与 MCP 鉴权分别生效。远端同一网络命名空间内的其他进程也能访问回环端口，请保护令牌，尤其是使用 `--yolo` 时。
3. 远端 SSH 账户需允许远程端口转发。桥接器请求绑定 `127.0.0.1`，建议保留远端 [GatewayPorts](https://man.openbsd.org/sshd_config.5#GatewayPorts) 的默认值 `no`。如果服务器明确报告强制改为对外监听，桥接器将关闭该连接。不要在相同 SSH 别名下附带无关的转发规则。
4. 本地监听成功后，桥接器启动独立的 [OpenSSH 连接](https://man.openbsd.org/ssh.1#R)。收到远端端口绑定确认后打印 `SSH connected` 和远端地址。首次认证、绑定失败或 30 秒内未收到确认时，命令以非零状态退出。排查时检查主机密钥、密钥登录权限、远端转发策略和端口占用。
5. 连接建立后若中断，桥接器保留本机 Agent 和任务，依次等待 1、2、4、8、16、30 秒重试，之后每次等待 30 秒。稳定连接 60 秒后退避重置。客户端可用原 `task_id` 继续查询，提交结果不明时用原 `request_id` 和相同参数重试。停止桥接器会关闭 SSH 子进程并释放转发。

**文件交换**　启用 `--file-mode http` 或 `shared` 后，远端通过同一 SSH 端口访问 `/files/*`，本机 Agent 使用本机地址或共享目录。桥接器根据已配置的入口生成文件链接。即使两端端口不同，也无需手工改链接。回环链接仅适合所在设备使用。

#### 断线恢复与端口占用

长期运行时，建议在**远端 SSH 服务器**上开启客户端存活检查。桥接器已设置 [`ServerAliveInterval 15` 和 `ServerAliveCountMax 3`](https://man.openbsd.org/ssh_config.5#ServerAliveInterval)，本机 SSH 客户端在远端约 45 秒无响应后会断开。若网络中断时远端没有收到断开通知，旧的 `sshd` 会话可能继续占用转发端口，导致新连接通过认证后仍无法转发。

使用专用隧道账号时，可在远端 `sshd_config` 末尾加入以下配置，将 `a2a-tunnel` 换成实际的专用账号名。

```sshconfig
Match User a2a-tunnel
    ClientAliveInterval 30
    ClientAliveCountMax 3
```

用 `sshd -t` 检查配置，通过后重载 SSH 服务并重新建立隧道。配置只对新连接生效。按此设置，[远端 sshd](https://man.openbsd.org/sshd_config.5#ClientAliveInterval) 会在客户端约 90 秒无响应后关闭会话。能正常响应探测的空闲连接会保留。端口释放后，桥接器按原退避策略重试。

重连时若连续 3 次收到远端转发失败的报告，桥接器会在该轮失败中提示一次。OpenSSH 客户端无法仅凭这条错误区分端口占用和转发策略限制。请核对远端 SSH 服务日志和端口监听者，例如在 Linux 上用 `sudo ss -ltnp 'sport = :18011'` 检查示例端口。确认旧会话失效且没有其他用途后再处理。桥接器不会结束远端进程或自动更换端口。

### HTTPS 反向代理

建议在提供 Agent 的设备上运行桥接器。以下示例由同机 HTTPS 反向代理转发到回环地址。环境变量通过服务管理器或秘密管理工具注入。

```bash
# 在运行前设置 MCP_AUTH_TOKEN
a2a-mcp codex \
  --host 127.0.0.1 --port 9000 \
  --public-url https://agent.example.com \
  --file-mode http --file-dir /srv/a2a-exchange
```

只需在客户端配置 `https://agent.example.com/mcp` 和请求头 `Authorization: Bearer <MCP_AUTH_TOKEN>`。客户端可能有独立的密钥管理设置。这个版本用预共享 Bearer Token，不提供 OAuth 登录或多租户隔离。

| 边界 | 部署要求 |
|---|---|
| 本地 | 默认监听 `127.0.0.1`，同机进程都可能调用。若设备上存在不受信任的本地进程，也应设置 `MCP_AUTH_TOKEN` |
| 远程 | 监听非回环地址或声明非回环公共 URL 时，必须设置 `MCP_AUTH_TOKEN`。跨设备使用 HTTPS 或已保护的专用网络 |
| 反向代理 | 同时转发 `/mcp` 和 `/files/*`，保留公共 Host。若公共 URL 带子路径，由代理剥离前缀。代理超时应长于等待窗口，上传限制应涵盖 multipart 开销 |
| 文件授权 | URL 内含临时访问凭证，下载者无需 MCP Token。代理应停用文件路径的访问日志。监控、会话记录和提供方日志也可能留存这些 URL |
| 权限隔离 | 同一实例视为一个信任域。需要隔离时应同时隔离桥接器、Agent 进程、工作目录和凭证 |

直连局域网可使用 `--host 0.0.0.0`。开启文件交换并监听通配地址时，还要指定双方可达的 `--public-url`，例如 `http://192.168.1.10:9000`。只在受保护网络中使用明文 HTTP。配置的基址不含 `/mcp`。

## 文件交换

文件功能默认关闭。开启后由同一个进程和端口提供 HTTP 文件路由。`--enable-files` 等价于 `--file-mode http`。

HTTP 和共享目录模式都按需提供客户端引导，无需另配提示词。只预加载 `get_agent_card` 也能发现文件能力。`send_message` 的工具描述引导客户端上传本地文件、传递引用和请求产物。上传失败时应报告原因，避免把文件内容粘贴进消息。

`prepare_upload` 返回的 `instructions` 说明如何上传。终态结果仅在包含 `files` 时附带下载 `instructions`。该字段出现在 MCP 文本和结构化结果中，独立于 `get_agent_card` 的委派说明。下载前确认来源可信，勿将 MCP Bearer 令牌附加到文件请求。

| 地址 | 调用方 | 语义 |
|---|---|---|
| `PUT /files/uploads/{token}` | 客户端 | 按原始字节上传，成功一次后凭证失效 |
| `POST /files/exchanges/{token}` | 提供方 Agent | 每次用 multipart 表单字段 `file` 上传一个结果，允许多次上传 |
| `GET /files/{token}` | 持有链接的调用方 | 下载指定文件。链接可在过期前转交给其他受信任 Agent |

- 客户端不能只将个人电脑上的路径发给远端。先调用 `prepare_upload`，再用具备 HTTP 能力的工具上传。`expires_in` 指上传地址的剩余有效期上限，最长一小时。文件名只能是普通文件名。若声明了 `size`，上传的字节数必须一致。
- `files` 可包含最多 64 个互不重名的输入。在引用中提供 `size` 或 `sha256` 时，桥接器会校验本实例托管的文件和共享 inbox 输入。外部 HTTP(S) 引用交给 Agent，桥接器不下载和校验外部文件。Agent 必须能访问相应 URL，并应自行约束允许访问的网络范围。可用两个独立实例分别发布和消费同一引用。
- `accept_files=true` 为任务分配独立输出区。即使没有输入文件，也能要求对方回传结果。HTTP 模式在本轮提示中附加任务专用的操作说明和上传 URL。无需客户端轮询，任务结束后桥接器就会关闭输出入口。上传要先于任务完成。文本指令无法保证每个 Agent 都会正确执行，请同时检查 `status`、`files` 和 `file_warnings`。
- 未涉及文件的普通任务不会追加文件交换指令。无需调用单独的产物检索工具。

### 共享目录

当桥接器和提供方 Agent 可以看到同一绝对路径时，可以使用 POSIX 共享模式。

```bash
a2a-mcp codex \
  --file-mode shared --file-dir /srv/a2a-exchange
```

共享模式保留客户端 PUT 和 GET。桥接器把输入暂存到本次交换的 `input/`，将输入和 `output/` 路径写入提供方指令。只发布 `output/` 顶层的普通文件，跳过目录、符号链接和多重硬链接。确保提供方的沙箱允许读写这些路径。只向受信任的提供方开放共享区，私有存储目录应仅由桥接器管理。

若客户端也可以访问共享目录，可将普通文件放入 `/srv/a2a-exchange/inbox/`，使用 `{"name":"x.csv","ref":"file:///srv/a2a-exchange/inbox/x.csv"}`。只接受这个目录的直接子文件。该 inbox 由操作者管理，文件不会自动删除。

### 存储与清理

- HTTP 的 `--file-dir` 默认为 `--state-dir`。共享模式必须显式指定。文件存放于 `<file-dir>/<实例标识>-<模式>/`，每个目录只能由一个服务进程管理。
- `--file-ttl` 默认 86400 秒，从申请上传或创建交换区开始计算。过期后不能再下载。如果产物先于任务过期，`get_task` 仍可返回文本答复和 `file_warnings`。启动时及运行中定期清理。同一路径和配置重启后，已发布文件的下载链接仍可使用，未完成任务的产物上传入口关闭。服务停止期间链接不可用。
- `--max-file-size` 默认 500MB，`--storage-limit` 默认 2GB。尺寸后缀按 1024 进位。限额覆盖已发布的文件、共享输入副本和正在写入的文件内容。multipart 临时空间和提供方写入的共享输出需另留磁盘余量，生产部署建议设置文件系统配额。

## 故障定位

- 启动提示找不到 ACP 程序时，核对提供方服务进程的 PATH 和[预设表](../README.zh-CN.md#选择-agent)。可通过 `--acp` 指定完整可执行路径。
- 工具能列出但首轮失败时，先在相同用户、环境和工作目录检查 Agent 登录、ACP 入口和原生模式。握手在首次提交后进行。
- 使用 npm 安装的 `codex-acp` 时，请保留对应平台的可选二进制依赖。若安装时跳过了这些依赖，`codex-acp --version` 仍可能正常，但提交时会断开。可安装完整依赖，或在启动服务前设置 `export CODEX_PATH="$(command -v codex)"` 指向已有的 Codex CLI。
- 续聊提示上下文过期时，核对端口、命令、状态目录、令牌、账号和保留期。恢复还依赖 Agent 自己保存的历史。请勿将原生会话 ID 传给客户端。
- 任务显示完成但文件缺失时，检查 `accept_files`、文件地址可达性、原生沙箱权限和 `file_warnings`。确认提供方已在回复前完成上传。
