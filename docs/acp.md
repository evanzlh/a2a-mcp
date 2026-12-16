# 实验性 ACP 直连

`--acp` 使用 [Agent Client Protocol v1](https://agentclientprotocol.com/protocol/v1/initialization)。桥接器通过标准输入输出控制本机进程，客户端仍然只连接 MCP。默认的本地适配器和外部 A2A 服务入口保持独立。

```text
客户端 Agent ── MCP /mcp ──► a2a-mcp ── ACP stdio ──► Agent 或适配器
```

本分支按稳定版 `v0.8.0` 对照验证。请先阅读[兼容性结论和复现步骤](acp-validation.md)，尤其是服务重启和权限差异。

## 运行

在运行桥接器的机器上安装并登录所选程序。下面的命令在本分支根目录执行，选一条即可。可在分隔符前加 `--cwd /path/to/project` 替换工作目录。客户端填写 `http://127.0.0.1:8012/mcp`。

```bash
uv run --locked a2a-mcp --acp agy --port 8012 -- acp
uv run --locked a2a-mcp --acp codex-acp --port 8012 --acp-mode read-only
uv run --locked a2a-mcp --acp claude-agent-acp --port 8012 --acp-mode default
uv run --locked a2a-mcp --acp pi-acp --port 8012
uv run --locked a2a-mcp --acp codebuddy --port 8012 -- --acp
```

DSH 可以使用本项目的可选运行时。先在提供方设置 `DEEPSEEK_API_KEY`。

```bash
DSH_HOME="$HOME/.dsh" uv run --locked --extra dsh a2a-mcp --acp dsh --port 8012 -- --profile acp
```

`--acp` 接一个可执行文件，`--` 后的参数原样传给它。启动时只检查命令是否可执行，首次提交时才握手和创建会话。登录失败等错误通过 `get_task` 返回。可用 `--name`、`--description`、`--instructions` 配置客户端看到的能力说明。

适配器安装见 [Codex](https://github.com/agentclientprotocol/codex-acp)、[Claude](https://github.com/agentclientprotocol/claude-agent-acp)、[Pi](https://github.com/svkozak/pi-acp)。桥接器不会自动下载安装这些程序。其他支持 ACP v1 stdio 的命令也可以试用。

## 任务与进度

1. 用 `send_message(message="...", request_id="...")` 提交。返回的 `working` 代表桥接器已接收，包含 `task_id` 和 `context_id`。
2. 用 `get_task(task_id="...", wait_seconds=30)` 等待终态。超时只结束本次等待。若仍在执行，`message` 可能包含工具调用次数、最近的类别和状态。工具事件不会提前唤醒长轮询。需要即时查看时用 `wait_seconds=0`。
3. 完成后 `message` 包含本轮 ACP 助手文本。它可能包括适配器发出的版本提示或警告。进度摘要只采用工具类别和状态，不发布思考、原始参数或工具输出。Agent 自己写进回复的内容会原样返回。
4. 用上次返回的 `context_id` 续聊，每轮都会得到新的任务 ID。ACP 模式不接收带 `task_id` 的追问或审批答复。取消使用 `cancel_task`，桥接器尝试发送 `session/cancel` 并关闭该会话的子进程。在 POSIX 系统上，桥接器还会清理同一进程组内的辅助进程。自行脱离进程组的命令和已发生的外部操作不在取消范围内。

文件交换沿用[现有的 HTTP 和共享目录方式](../README.md#双向文件)，通过文本向 Worker 提供文件指引。`--native-files` 仅适用于外部 A2A。跨设备访问仍可使用[SSH 反向隧道](operations.md#ssh-反向隧道)。

## 权限与隔离

- 为每个会话单独启动进程，隔离会话历史与取消信号。进程仍能按本机权限访问同一工作目录、环境与账号。桥接器从传给子进程的环境中移除 `MCP_AUTH_TOKEN` 和 `A2A_AUTH_TOKEN`。
- 默认对 ACP 的 `session/request_permission` 选择 `reject_once`。显式加 `--yolo` 时选择 `allow_once`，对所有调用方生效。没有对应单次选项就取消请求。桥接器不会选择永久授权，也不会为此更改系统沙箱。
- `get_task` 的可选字段 `permission_denied: true` 表示本轮至少有一次发给桥接器的工具审批未获批准。若 Agent 在被拒后仍给出答复，任务可能是 `completed`。需要交付文件时应同时检查 `files` 和文件内容。
- Harness 可能自动批准某些操作。需要固定原生模式时用 `--acp-mode ID`，桥接器在发送提示前要求 `session/set_mode` 成功。不同程序的模式 ID 和权限含义不同。请在受控环境中验证。
- 暂无人工审批转发、跨重启会话恢复或实时推送。每个会话一次只接受一轮请求，多个会话可并行。达到 `--max-concurrent` 时，新会话会回收最久未使用的空闲进程。所有进程都忙时拒绝新任务。回收后旧任务仍可查。
- 对于已完成的会话，若 Agent 声明支持恢复，桥接器在有效期内保留其会话标识。续聊时优先使用 `session/resume`，只支持 `session/load` 时忽略回放的旧消息。Agent 不支持恢复、恢复失败或上下文已过期时会明确报错。不会自动重发提示或改用空白会话。
- 结果与空闲会话保留到 `--request-ttl` 指定的秒数，默认 3600 秒，服务重启会清空。任务记录上限为 1024 条，单次文本回复上限为 2,097,152 个字符。大文件请通过文件交换返回。

## 离线验证

```bash
uv run --locked pytest -q tests/test_acp.py
uv run --locked --extra dsh pytest -q tests/test_dsh.py -k direct_acp
```

第一组测试用独立的 stdio 进程模拟 ACP Agent，通过真实 MCP HTTP 服务覆盖委派、续聊、审批策略、取消和双向文件交换。第二组用本地模拟模型服务驱动真实 DSH 运行时。两组都无需模型账号。
