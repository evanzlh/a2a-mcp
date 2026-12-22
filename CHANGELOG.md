# 版本记录

## 未发布

- `send_message` 根据每次请求的能力声明自动适配 [MCP Tasks](docs/operations.md#任务和会话)。支持该扩展的客户端可原生跟踪进度、取得结果和取消任务，其他客户端仍使用 `get_task` 和 `cancel_task`。两种方式共享任务和重试记录。

- SSH 隧道重连时连续 3 次远端转发失败会提示检查旧会话、端口占用和转发权限。新增[服务端保活配置示例](docs/operations.md#断线恢复与端口占用)，重连间隔保持不变。

## 1.4.0 · 2026-12-17

- 新增 [`--config FILE`](docs/configuration.md)，用一份 TOML 定义 Worker、Agent Card、服务监听、任务限制、文件交换及 SSH 反向隧道。原有命令行用法继续生效。
- 公开指南和系统提示词均可内嵌或引用 Markdown。显式命令行参数优先，配置内的相对路径以 TOML 文件所在目录为准。

## 1.3.1 · 2026-12-17

- `get_task` 提示交互式客户端在下次轮询前向用户简要转述 `progress.text` 中的实质性新进展，跳过重复内容和常规工具活动。返回字段和长轮询行为保持不变。

## 1.3.0 · 2026-12-17

- 新增 [`--system-prompt FILE`](docs/operations.md#worker-系统提示词)，在创建和恢复会话时优先通过 ACP `systemPrompt` 追加 Worker 指令。未声明支持的 Worker 默认在每轮用户消息中接收指令。
- `--system-prompt-strict` 禁止回退。任务快照的可选字段 `system_prompt_delivery` 和服务端日志显示实际方式。公开的 `--instructions` 仍只供调用方读取。
- 按 Worker 指令内容和严格模式隔离持久化会话与文件引用。未配置提示词的实例保持原有行为。

## 1.2.1 · 2026-12-17

- `send_message` 及其 `message` 参数引导调用方保留用户意图、范围和约束，避免额外调查、改动与交付物。
- `get_task` 和 `wait_seconds` 提示交互式任务每次建议等待 10–30 秒。默认值仍为 0，单次上限仍为 300 秒。
- 每轮 ACP 请求的第二个文本块增加通用协作提示，信息查询默认建议只读。工具接口、审批和沙箱行为保持不变。

## 1.2.0 · 2026-12-17

- `get_task` 在执行中可返回 `progress.text` 和 `progress.updated_at`，展示 Worker 最近一次文字汇报或当前 ACP 计划步骤。保留原有工具活动摘要、长轮询和超时行为。
- 每轮 ACP 请求增加独立的汇报引导文本块。桥接器识别并移除答复中的 `[progress] ` 汇报行，仅保留最新一条进度。详见[任务进度](docs/operations.md#任务进度)。

## 1.1.0 · 2026-12-17

- 默认任务执行时限由 600 秒改为 1800 秒。`send_message` 支持按轮指定 `timeout_seconds`，默认上限为 7200 秒，可用 `--max-task-timeout` 调整。工具描述、输入参数和 `get_agent_card` 公布当前配置。
- 任务快照新增 `elapsed_seconds` 和 `timeout_seconds`。取消时返回 `cancel_reason` 和说明，区分执行超时、客户端取消与 Agent 自行取消。长轮询等待到期只返回快照。
- HTTP 文件上传独立使用 600 秒超时。此前若以 `--task-timeout` 调整上传时间，升级后该参数只影响任务执行。若默认任务时限超过 7200 秒，启动时需一并指定上限。

## 1.0.2 · 2026-12-17

- HTTP 和共享目录模式的默认单文件上限从 100MB 提高至 500MB，每个实例的托管存储上限从 1GB 提高至 2GB。显式指定的 `--max-file-size` 和 `--storage-limit` 仍然优先。已运行的服务重启后使用新默认值。

## 1.0.1 · 2026-12-16

- 拒绝未声明的工具参数，避免旧 `task_id` 或拼错的 `context_id` 被静默丢弃后意外创建新任务。文件功能关闭时，带文件参数的请求也会被拒绝。
- 修复任务创建前的拒绝结果占用 `request_id` 的问题。上传完成或会话空闲后可重试同一次提交。
- 验证托管和共享目录输入声明的大小与哈希。任务结果尚在但产物已过期时返回 `file_warnings`。
- 修复域名大小写与默认端口省略导致的 Host 和 Origin 误拒绝。保留对非预期端口及来源的限制。
- 增加[跨设备实测记录](docs/acp-validation.md)和 [DSH 客户端示例](docs/clients.md#deepseek-harness-作为客户端)。

## 1.0.0 · 2026-12-16

- **破坏性变更**　提供方统一使用 ACP stdio，移除 `a2a-adapter`、`a2a-sdk`、外部 A2A 地址接入及旧专用适配器。升级请先阅读[迁移说明](docs/acp.md)。
- 保留八个 Agent 命令预设，增加 `--acp COMMAND` 和 `--acp-mode`。Codex、Claude Code、Pi 需要安装相应的 ACP 程序。
- 每轮异步提交产生独立任务。可用 `get_task` 等待结果、查看工具活动摘要。带 `context_id` 续聊，支持恢复的 Agent 可在进程回收和服务重启后继续已完成的会话。
- 默认拒绝 ACP 审批，`--yolo` 只自动允许单次操作。保留原生沙箱。返回 `permission_denied` 帮助调用方核对实际结果。
- 保留 HTTP 和共享目录双向文件、SSH 反向隧道及能力摘要。重启时关闭旧任务的上传入口，已交付文件可继续按原期限下载。

## 0.8.0 · 2026-12-15

- 开启文件交换后，`get_agent_card` 的工具描述标明支持文件收发，`send_message` 引导客户端上传本地文件、传递引用并按需请求文件产物。
- `prepare_upload` 提示客户端确认 HTTP 201 后再提交引用。有文件的结果新增 `instructions`，引导客户端用 HTTP GET 保存到指定位置。无文件的任务结果保持不变。
- 继续使用原有 MCP 地址、工具和参数。详见[双向文件](README.zh-CN.md#双向文件)。

## 0.7.0 · 2026-12-15

- 新增 [SSH 反向隧道](docs/operations.md#ssh-反向隧道)。在提供方指定 `--ssh-reverse user@server`，远端客户端即可通过回环地址访问服务。可用 `--ssh-remote-port` 指定远端端口，默认与本地相同。
- 复用系统 OpenSSH，要求设置 `MCP_AUTH_TOKEN`。首次绑定失败会报告错误，已建立的隧道断开后自动重连，停止服务时关闭隧道。
- 支持不同端口下的文件上传、下载和任务查询。保留本机或外部 A2A 提供方可访问的文件地址。MCP 工具参数不变。

## 0.6.0 · 2026-12-15

- 新增服务端启动参数 `--permission-mode default|yolo`，`--yolo` 用于免人工审批执行。默认保留原有配置。支持 Codex、Claude Code、Antigravity、omp、DSH 和已声明隔离环境的 CodeBuddy，详见[权限模式](https://github.com/evanzlh/a2a-mcp/blob/v0.8.0/docs/operations.md#权限模式)。
- DSH 按权限模式分开保存会话，切回默认模式时不会恢复由 `--yolo` 创建的高权限会话。Codex 与 DSH 的 YOLO 模式还会关闭各自的命令沙箱。
- 服务启动时提示 YOLO 风险。对不支持的 Agent、冲突的原生参数和外部 A2A 服务给出启动错误。MCP 协议、鉴权和工具参数保持不变。

## 0.5.0 · 2026-12-15

- 新增 `a2a-mcp codebuddy`，支持腾讯 CodeBuddy CLI 的 `codebuddy` 和 `cbc` 命令。按会话保存恢复标识，只公开最终答复，恢复失败时不自动重发任务。
- 新增 `a2a-mcp dsh`，通过可选依赖 `.[dsh]` 使用 DeepSeek Harness SDK 和内置运行时。支持独立持久会话、任务取消和模型参数配置，启动子进程时清空桥接认证变量。
- 增加[本地适配器开发说明](https://github.com/evanzlh/a2a-mcp/blob/v0.8.0/docs/adapters.md)和[启动示例](https://github.com/evanzlh/a2a-mcp/blob/v0.8.0/docs/operations.md#本地模式)。继续使用 `a2a-adapter 0.4.9`，MCP 工具契约保持不变。

## 0.4.0 · 2026-12-15

- 无参数的 `get_agent_card` 工具描述也包含 Agent 级摘要，支持只预加载这一个工具。`get_agent_card` 和 `get_task` 提供只读提示。补充[三种客户端的接入示例与实测结果](docs/clients.md)。
- 在 `send_message` 的工具描述中明确新任务、续聊、重试及长轮询的用法。压缩任务结果的 JSON 文本，本地 CLI 回复与唯一纯文本产物完全重复时只展示一份。完整产物仍可从 `structuredContent` 读取。
- 修复本地 Pi 在第二个独立会话报错的问题。Pi 和 omp 按会话保存历史，按轮次启动进程。升级后不会自动导入旧的单会话历史，详见[会话说明](https://github.com/evanzlh/a2a-mcp/blob/v0.8.0/docs/operations.md#pi-和-omp-的会话)。
- Antigravity CLI 在权限被拒且回复为空时，任务失败信息会指出权限问题，省去具体的命令、路径和参数。

## 0.3.0 · 2026-12-15

- **接口变更**。`get_agent_card()` 的文本结果改为 Markdown。结构化结果保留 `name`、`description` 和可选的 `instructions`。依赖原始 A2A 字段或 `skills` 数组的客户端需要调整。
- 本地和外部 A2A 模式都支持 `--instructions FILE`，用于按需提供详细的委派说明。工具列表仍只展示能力摘要。
- 未指定文件时，从上游名称、描述、能力和示例生成 Markdown，合并重复内容。增加[示例说明](examples/AGENT.md)。

## 0.2.0 · 2026-12-15

- 支持通过 `a2a-mcp codex`、`a2a-mcp claude` 等命令直接选择本地 Agent。保留原有 `--url` 入口。
- 内置 `a2a-adapter`，无需另开 A2A 端口。提供工作目录、可执行文件、Agent Card 名称及原生参数选项，退出时清理托管资源。
- 安装包包含适配器依赖，模型账户与各 Agent CLI 由使用者自行配置。

## 0.1.0 · 2026-12-14

首个可本地安装并验收的版本。

- 一个 A2A JSON-RPC 服务对应一个 Streamable HTTP MCP 地址。支持 1.0 与 SDK 的 0.3 兼容绑定。
- 工具描述提供 Agent 级能力摘要，完整 Agent Card 按需读取。
- 支持异步提交、直接消息、多轮会话、SSE 与轮询等待、取消、实例限流和有限窗口请求重放。
- 可选的 HTTP 与共享目录文件交换，支持临时上传、跨实例 FileRef、任务专属输出区和自动过期。
- 提供独立的上下游认证、命令行示例、无模型验收脚本及 Python 3.11–3.14 测试配置。

支持范围、重试语义与部署约束见[运维说明](docs/operations.md)。
