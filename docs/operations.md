# 部署与验收

## 本地模式

```bash
a2a-mcp codex --port 8011 --cwd /path/to/project
a2a-mcp claude --port 8010 --cwd /path/to/project --name "Review" --description "审查当前项目"
a2a-mcp codex --port 8012 --executable /path/to/codex -- --model MODEL_ID
```

每行是一个独立示例。仅向受信任的调用方开放本地模式，Agent 将以服务进程的账户权限、指定工作目录及自身配置执行任务。启动前完成登录或配置提供方凭据。启动时检查本地依赖和工作目录，首次委派任务时才会真正调用 Agent。

| 位置参数 | 默认可执行文件 |
|---|---|
| `codex` | `codex` |
| `claude` | `claude` |
| `pi` | `pi`，可用 `A2A_PI_COMMAND` 指定命令 |
| `omp` | `omp`，可用 `A2A_OMP_COMMAND` 指定命令 |
| `openclaw` | `openclaw` |
| `antigravity` | `agy` |
| `codebuddy` | 腾讯 CodeBuddy Code 的 `codebuddy`，找不到时尝试 `cbc` |
| `dsh` | 使用 DeepSeek Harness SDK 自带的运行时，无需系统安装 `dsh` |

- `--cwd` 默认为启动目录。`--executable` 指定可执行文件名或路径，优先于默认值和命令环境变量。`--name` 设置显示名，默认采用产品与项目目录名。
- CLI 模式下，`--` 之前是桥接器参数，之后是 Agent 原生参数，逐个传递。适配器保留输出格式、会话恢复等参数。`dsh` 使用专用 SDK 参数。`--task-timeout` 同时传给本地适配器。
- 进程内通过 `a2a-adapter` 和 ASGI 调用 A2A JSON-RPC。卡中以 `.a2a.invalid` 结尾的主机是内部标识，不对外监听。外部只使用 `/mcp` 和可选的 `/files/*`。本地长轮询通过快照查询实现，避免进程内 HTTP 传输缓冲 SSE。
- 本地模式忽略 `A2A_AUTH_TOKEN`。自动清空传给 Agent 的两个桥接认证变量。`MCP_AUTH_TOKEN` 仍控制外部访问。CLI 模式通过文本说明交换文件，可以使用 `--enable-files` 或 `--file-mode shared --file-dir ...`。`--native-files` 和 `--rpc-url` 仅适用于外部上游。
- 停止本地服务会关闭适配器和它管理的子进程。重启会丢失进程内的 A2A 任务记录，底层会话能否恢复取决于具体适配器。避免让 Agent 在自身工具配置中调用自己的地址。

### 权限模式

`--permission-mode default` 等同于省略该参数，保留 Agent 的配置、环境变量和原生选项。已有的免审批设置仍然有效。`--permission-mode yolo` 或 `--yolo` 启用 Agent 的免人工审批模式，放在原生参数分隔符 `--` 之前。以下两行等价。

```bash
a2a-mcp dsh --port 8013 --permission-mode yolo
a2a-mcp dsh --port 8013 --yolo
```

权限由运行 Agent 的服务端在启动时选择。远程部署时，在远端执行启动命令。所有获准调用该实例的客户端共享这一设置，单次 MCP 请求无法修改它。启动时会输出警告。**只对可信调用方开放，使用隔离环境和低权限账户，避免挂载无关项目或生产凭据。** `--cwd` 仅指定工作目录。MCP 鉴权、操作系统权限、组织策略和工具本身的访问限制仍然生效。

| Agent | YOLO 的原生设置 | 注意事项 |
|---|---|---|
| `dsh` | 子进程使用 `DSH_PERMISSION_MODE=danger-full-access` | 默认 SDK 配置下关闭文件和[命令沙箱](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/shell/bash-sandbox/README.md)，不再启动 Bubblewrap。自定义 profile 需支持该设置 |
| `codex` | [`--dangerously-bypass-approvals-and-sandbox`](https://developers.openai.com/codex/cli/reference/) | 同时关闭命令沙箱。工作目录的 Git 信任检查单独控制 |
| `claude`、`antigravity` | `--dangerously-skip-permissions` | 在首轮和续聊中都跳过工具审批 |
| `omp` | `--approval-mode yolo` | 每次启动会话进程时传入 |
| `codebuddy` | `--dangerously-skip-permissions` | 按[官方说明](https://www.codebuddy.cn/docs/cli/env-vars)还需在隔离环境中设置 `CODEBUDDY_IS_SANDBOX=1`，否则高风险操作仍可能要求确认，桥接器会拒绝启动。该变量只声明环境已隔离，不会创建沙箱 |

`pi` 和 `openclaw` 目前没有接入等价开关，指定 YOLO 会报错。使用 `--url` 时请在外部 A2A 服务中配置权限。避免将 YOLO 与原生权限选项混用，例如 `--yolo -- --sandbox read-only`。

DSH 会在恢复会话时读取保存的权限。为防止跨模式沿用权限，两种模式下同一 `context_id` 分别保存历史。首次切换会开启新会话，切回后可以继续原模式的对话。工作区中的文件仍然共享。默认模式继续使用升级前的会话。

### CodeBuddy CLI

按[官方安装指南](https://www.codebuddy.cn/docs/cli/installation)安装腾讯 CodeBuddy Code，在运行服务的账户下完成模型配置。若系统里的 `cbc` 指向其他软件，请用 `--executable` 明确指定 CodeBuddy 路径。

```bash
a2a-mcp codebuddy --port 8014 --cwd /path/to/project
a2a-mcp codebuddy --port 8014 -- --model MODEL_ID --tools ""
```

第二条示例关闭内置工具，适合验证对话。桥接器按[非交互模式](https://www.codebuddy.cn/docs/cli/headless)每轮启动一次 CLI，从标准输入传入任务，只向调用方返回最终答复。默认不会加入 `-y`，需要授权的操作可能被 CLI 拦截。免审批执行的条件见[权限模式](#权限模式)。

同一 `context_id` 的请求依次执行，使用保存的 `session_id` 通过 `--resume` 续聊。映射保存在 `$XDG_STATE_HOME/a2a-adapter/codebuddy/<工作目录摘要>/sessions.json`。会话恢复失败时，桥接器不会在新会话中自动重发原任务。输出格式、会话选择和后台运行参数由桥接器管理。异步提交和长轮询由桥接器处理，单次 CLI 进程退出后不托管 CodeBuddy 内部的后台任务。

### DeepSeek Harness

在项目根目录安装 `uv tool install '.[dsh]'`。通过服务管理器或当前终端的环境提供 `DEEPSEEK_API_KEY`，无需把凭据放入命令或 MCP 配置。

```bash
a2a-mcp dsh --port 8013 --cwd /path/to/project
a2a-mcp dsh --port 8013 --model deepseek-v4-flash --max-tokens 4096
```

直接传入 `--model`、`--provider`、`--profile`、`--reasoning-effort`、`--max-tokens`、`--dsh-home` 或 `--startup-timeout`。SDK 不接收 `--` 后面的 CLI 选项。只有使用自备的 SDK 运行时才需要 `--executable`。默认沿用上游的 `sdk` 配置，启动超时为 30 秒。切换配置前检查其工具权限。

上游在首次请求时启动运行时，各会话共用一个运行时，任务串行执行。每个 `context_id` 对应独立的持久化会话。会话目录依次取 `--dsh-home`、`DSH_HOME`、`$XDG_STATE_HOME/a2a-adapter/deepseek-harness/<工作目录摘要>/`。取消运行中的任务会关闭当前运行时，下次任务会重新启动。详见[上游适配器](https://github.com/hybroai/a2a-adapter/blob/v0.4.9/a2a_adapter/integrations/deepseek_harness.py)。

### Pi 和 omp 的会话

从 0.4.0 开始，桥接器按 `context_id` 分开保存本地 Pi 和 omp 的会话历史。每轮按需启动一个 RPC 子进程，完成后关闭。续聊会多一次 CLI 启动开销。单个实例内，同一会话按顺序执行，不同会话可以并发。省略 `context_id` 和 `task_id` 即可独立开聊。

历史位于 `$XDG_STATE_HOME/a2a-adapter/<agent>/<工作目录摘要>/contexts/<会话摘要>/`，状态根目录默认是 `~/.local/state`。升级后不自动导入 0.3.0 的单会话历史。文件交换的过期时间不影响会话历史。使用同一账户、同一 Agent 和同一工作目录的实例会共用这份存储，避免跨进程同时写入同一会话。会话分开存储不提供用户间的权限隔离。

## 外部 A2A 模式

```bash
uv run --locked a2a-mcp --url http://127.0.0.1:9011 --port 9000
```

- `--url` 可以是 A2A 基址，或以 `.json` 结尾的 Agent Card 完整地址。默认在基址后添加 `/.well-known/agent-card.json`。桥接器启动时取卡，更新能力后重启实例。
- 支持 [A2A 1.0](https://a2a-protocol.org/latest/specification/) JSON-RPC 和官方 SDK 的 0.3 兼容绑定。桥接器保留卡上 JSON-RPC 路径，并固定使用配置中的协议、主机和端口，避免凭证被转发到卡里声明的其他主机。RPC 需要另一个入口时，显式指定可信 `--rpc-url`。桥接器直连上游，不跟随重定向或继承代理。
- MCP 使用 [Streamable HTTP](https://modelcontextprotocol.io/specification/latest/basic/transports/streamable-http)，客户端地址为 `<base>/mcp`。不依赖 MCP Tasks、Webhook 或客户端反向监听。
- 一台设备暴露多个 Agent 时，各用一个端口。客户端为每个 MCP 地址起一个容易区分的名称。
- 使用 `--url` 时先启动上游。桥接器退出不会关闭上游或主动取消已提交的远程工作。重启后可用原来的 `task_id` 查询，前提是上游仍保存该任务。

## 对外能力说明

两种模式都支持 `--description` 和 `--instructions`。例如，已有 A2A 服务可以这样配置。

```bash
a2a-mcp --url http://127.0.0.1:9011 \
  --description "审查代码变更" --instructions ./examples/AGENT.md
```

工具索引使用 Agent 名称和一行简述，分别最多 128 和 384 个字符。简述默认取自上游的 `description`。客户端可通过 `get_agent_card` 或 `send_message` 的工具定义读取摘要。`get_agent_card()` 保留完整描述，工具调用参数为空。不同客户端的加载策略及验证方法见[客户端接入](clients.md)。

| 配置 | MCP 文本结果 | `structuredContent` |
|---|---|---|
| 指定 `--instructions` | 指定的 Markdown 正文，取代自动生成的详情 | `name`、`description` 和正文 `instructions` |
| 省略文件 | 自动生成的 Markdown，包含名称、描述和去重后的能力及示例 | `name`、`description`，有额外详情时才包含 `instructions` |

从 v0.2 升级时，原先解析 `skills` 的客户端请改为读取 Markdown。调用方无需解析 A2A 地址、协议、鉴权或传输字段，这些字段也不再返回。上游名称、描述、能力文本和示例可能包含自行填写的内部信息，请在开放服务前检查可见内容。

文件路径相对于运行 `a2a-mcp` 命令时的目录解析，`--cwd` 只设置 Agent 工作目录。桥接器只读取显式指定的文件，不扫描项目目录。文件应为非空 UTF-8 文本，无需特殊头部。文件不可读、内容为空或编码错误时启动失败。更改文件后重启服务生效。

任何获准调用此 MCP 服务的客户端都能读取这份说明。请只写可分享的委派建议、能力边界和示例，避免放入密钥或私有提示词。执行权限仍由 Agent 和运行环境控制。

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

**文件交换**。启用 `--file-mode http` 或 `shared` 后，远端通过同一 SSH 端口访问 `/files/*`，本机 Agent 使用本机地址或共享目录。桥接器根据已配置的入口生成文件链接。即使两端端口不同，也无需手工改链接。回环链接仅适合所在设备使用。外部 A2A 服务同样支持 `--ssh-reverse`，使用 HTTP 文件时，若上游位于第三台机器，请另外设置上游可达的 `--public-url`。

### HTTPS 反向代理

建议在提供 Agent 的设备上运行桥接器。以下示例由同机 HTTPS 反向代理转发到回环地址。环境变量通过服务管理器或秘密管理工具注入。

```bash
# 需要 MCP_AUTH_TOKEN。若上游启用了鉴权，另设 A2A_AUTH_TOKEN。
uv run --locked a2a-mcp \
  --url http://127.0.0.1:9011 \
  --host 127.0.0.1 --port 9000 \
  --public-url https://agent.example.com \
  --file-mode http --file-dir /srv/a2a-exchange
```

只需在客户端配置 `https://agent.example.com/mcp` 和请求头 `Authorization: Bearer <MCP_AUTH_TOKEN>`。客户端可能有独立的密钥管理设置。这个版本用预共享 Bearer Token，不提供 OAuth 登录或多租户隔离。两个方向的 Token 分别配置，MCP 请求头不会原样转发给 A2A。

| 边界 | 部署要求 |
|---|---|
| 本地 | 默认监听 `127.0.0.1`，同机进程都可能调用。若设备上存在不受信任的本地进程，也应设置 `MCP_AUTH_TOKEN` |
| 远程 | 监听非回环地址或声明非回环公共 URL 时，必须设置 `MCP_AUTH_TOKEN`。跨设备使用 HTTPS 或已保护的专用网络 |
| 反向代理 | 同时转发 `/mcp` 和 `/files/*`，保留公共 Host。若公共 URL 带子路径，由代理剥离前缀。代理超时应长于等待窗口，上传限制应涵盖 multipart 开销 |
| 文件授权 | URL 内含临时访问凭证，下载者无需 MCP Token。代理应停用文件路径的访问日志。监控、会话记录和提供方日志也可能留存这些 URL |
| 权限隔离 | 同一实例视为一个信任域。需要隔离时应同时隔离桥接器、上游进程、工作目录和凭证 |

直连局域网可使用 `--host 0.0.0.0`。开启文件交换并监听通配地址时，还要指定双方可达的 `--public-url`，例如 `http://192.168.1.10:9000`。只在受保护网络中使用明文 HTTP。配置的基址不含 `/mcp`。

## 任务生命周期

```text
send_message ──┬─ Message ─────────────────────► completed
               └─ Task ──► submitted / working ──┬─ completed / failed / canceled / rejected
                             ▲                  └─ input_required / auth_required
                             └────── 补充输入或完成上游授权 ───────┘
```

桥接器请求上游立即返回。只支持同步响应的上游可能保持阻塞，受 `--request-timeout` 限制。`get_task` 获取快照后优先使用 SSE 订阅，订阅不支持或中断时改用查询。终态再从上游读取完整产物，避免只返回最后一个增量。等待结束时若仍处于执行中，返回最近快照。需要再次调用工具才能获取之后的变化。

| 参数 | 默认值 | 含义 |
|---|---:|---|
| `--max-concurrent` | 8 | 单实例待提交及已确认执行中的任务数上限。上传另有相同大小的并发限制 |
| `--rate-limit` | 60 | 每分钟新提交次数，命中重放缓存不消耗次数 |
| `--request-timeout` | 30 | 单次上游请求的超时秒数 |
| `--task-timeout` | 600 | 对已确认仍在运行的任务，达到期限后尝试取消。也限制单次上传耗时 |
| `--poll-interval` | 1 | 订阅不可用时的查询间隔秒数 |
| `--request-ttl` | 3600 | `request_id` 重放窗口秒数，单实例最多缓存一万条记录 |

**重试语义**。相同 `request_id` 与相同参数共用一次提交并重放原始响应。要读最新状态，请用 `get_task`。相同 ID 配不同参数会被拒绝。客户端断开时，进行中的提交仍可在原实例完成。若上游是否收到请求无法确认，会返回 `submission_unknown`，同一 ID 的重试也会得到这个错误。桥接器不会盲目重新发送。缓存和任务看护仅在进程内有效，上游是否用 `messageId` 去重由对方决定。重启、过期或多实例场景下不保证恰好一次执行。

**容量边界**。看护协程定期确认上游状态，释放已完成或等待输入的任务占用。网络分区、上游拒绝取消、提交未确认或桥接器重启都可能使远程工作继续。执行环境还应自行设置资源上限。实例限流不能识别整条跨 Agent 调用链。

## 文件交换

文件功能默认关闭。开启后由同一个进程和端口提供 HTTP 文件路由。`--enable-files` 等价于 `--file-mode http`。

HTTP 和共享目录模式都按需提供客户端引导，无需另配提示词。只预加载 `get_agent_card` 也能发现文件能力。`send_message` 的工具描述引导客户端上传本地文件、传递引用和请求产物。上传失败时应报告原因，避免把文件内容粘贴进消息。

`prepare_upload` 返回的 `instructions` 说明如何上传。任务结果仅在包含 `files` 时附带下载 `instructions`，包括 `send_message` 直接拿到的结果和 `get_task` 查到的结果。该字段出现在 MCP 文本和结构化结果中，独立于 `get_agent_card` 的委派说明。下载前确认来源可信，勿将 MCP Bearer 令牌附加到文件请求。

| 地址 | 调用方 | 语义 |
|---|---|---|
| `PUT /files/uploads/{token}` | 客户端 | 按原始字节上传，成功一次后凭证失效 |
| `POST /files/exchanges/{token}` | 上游 Agent | 每次用 multipart 表单字段 `file` 上传一个结果，允许多次上传 |
| `GET /files/{token}` | 持有链接的调用方 | 下载指定文件。链接可在过期前转交给其他受信任 Agent |

- 客户端不能只将个人电脑上的路径发给远端。先调用 `prepare_upload`，再用具备 HTTP 能力的工具上传。`expires_in` 指上传地址的剩余有效期上限，最长一小时。文件名只能是普通文件名。若声明了 `size`，上传的字节数必须一致。
- `files` 可包含最多 64 个互不重名的输入。外部 HTTP(S) 引用原样交给 Agent，不由桥接器抓取。Agent 必须能访问相应 URL，并应自行约束允许访问的网络范围。可用两个独立实例分别发布和消费同一引用。
- `accept_files=true` 为任务分配独立输出区。即使没有输入文件，也能要求对方回传结果。HTTP 模式会在 A2A 消息中附加本次任务的操作说明和上传 URL。等待补充输入期间保留同一交换区，观察到终态后关闭输出入口。上传要先于任务完成。文本指令无法保证每个 Agent 都会正确执行，请同时检查 `status`、`files` 和 `file_warnings`。
- 上游原生支持文件时，可加 `--native-files`，将 HTTP 输入作为 A2A URL Part 传递。启用输出交换后，内联二进制结果会尝试存成可下载文件。原生 URL 产物保留上游地址。大文件优先使用 HTTP，内联二进制仍需要在 A2A 侧解析。
- 未涉及文件的普通任务原样转发。无需调用单独的产物检索工具。

### 共享目录

当桥接器和提供方 Agent 可以看到同一绝对路径时，可以使用 POSIX 共享模式。

```bash
uv run --locked a2a-mcp --url http://127.0.0.1:9011 \
  --file-mode shared --file-dir /srv/a2a-exchange
```

共享模式保留客户端 PUT 和 GET。桥接器把输入暂存到本次交换的 `input/`，将输入和 `output/` 路径写入提供方指令。只发布 `output/` 顶层的普通文件，跳过目录、符号链接和多重硬链接。确保提供方的沙箱允许读写这些路径。只向受信任的提供方开放共享区，私有存储目录应仅由桥接器管理。

若客户端也可以访问共享目录，可将普通文件放入 `/srv/a2a-exchange/inbox/`，使用 `{"name":"x.csv","ref":"file:///srv/a2a-exchange/inbox/x.csv"}`。只接受这个目录的直接子文件。该 inbox 由操作者管理，文件不会自动删除。

### 存储与清理

- `--file-dir` 默认位于 `$XDG_STATE_HOME/a2a-mcp` 或 `~/.local/state/a2a-mcp`。共享模式需要显式指定。按上游 URL、端口和文件模式划分实例目录，本地模式还区分工作目录，单实例单写入进程。
- `--file-ttl` 默认 86400 秒，从申请上传或创建交换区开始计算。过期后不能再下载。启动时及运行中定期清理。文件与任务关联使用本地 JSON 清单，同一路径和配置重启后可恢复。服务停止期间链接不可用。
- `--max-file-size` 默认 100MB，`--storage-limit` 默认 1GB。尺寸后缀按 1024 进位。限额覆盖已发布的文件、共享输入副本和正在写入的文件内容。multipart 临时空间和上游写入的共享输出需另留磁盘余量，生产部署建议设置文件系统配额。

## 故障定位

| 现象 | 优先检查 |
|---|---|
| Agent 看得到服务名，却说不出能力 | 重新连接服务，检查客户端是否预加载了 `get_agent_card` 的工具描述 |
| 提交时出现 `Not inside a trusted directory` | 检查服务端 Codex CLI 的工作目录。用 `--cwd` 指向你信任的 Git 项目 |
| Antigravity 任务返回 `failed` 和 `permission denial` | 检查服务端 `agy` 的权限策略。非交互执行期间，MCP 客户端无法代替服务端进行人工审批 |
| 进程启动失败 | 访问 `<A2A 基址>/.well-known/agent-card.json`，检查名称、JSON-RPC 接口和授权 |
| MCP 返回 401 | 检查客户端 Bearer Token 与 `MCP_AUTH_TOKEN` |
| 返回 403 或 421 | 检查 Host、Origin、`--public-url` 和代理是否保留主机头 |
| 工具提示 A2A access denied | 检查服务进程的 `A2A_AUTH_TOKEN` 与上游配置 |
| 文件上传返回 409 或 413 | 检查是否已使用凭证、声明大小、单文件和总容量限制 |
| 文件链接返回 404 | 检查是否上传成功、任务是否封存、链接是否过期、路由是否指向原实例 |
| 任务完成但未收到文件 | 检查是否启用了 `accept_files`、提供方的 HTTP 或共享目录能力，以及 `file_warnings` |
