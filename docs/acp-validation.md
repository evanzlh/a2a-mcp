# 1.0.1 验收记录

2026-12-16 · Linux x86-64 · `explore/direct-acp` · 在 `v1.0.0` 基础上复查

**结论**　八个预设共用一条 ACP stdio 执行路径。实测八种 Agent 均能完成多轮文本任务，并在桥接器重启后恢复已完成的会话。执行过程中断、旧 A2A 接入及上个大版本的专用参数不在兼容范围。升级前请核对[迁移说明](acp.md)。

## 回归结果

| 环境 | 通过 | 跳过 | 失败 |
| --- | ---: | ---: | ---: |
| 本机 Python 3.12.3，启用 DSH 和外部 CLI | 145 | 0 | 0 |
| 远端 Python 3.12.3，启用 DSH | 135 | 10 | 0 |
| Python 3.11，默认依赖 | 132 | 13 | 0 |
| Python 3.13，默认依赖 | 132 | 13 | 0 |
| Python 3.14，默认依赖 | 132 | 13 | 0 |

默认依赖跳过 10 项外部 CLI 测试和 3 项 DSH 测试。Ruff 格式、静态检查、mypy 严格检查、锁文件检查和构建均通过。单独验证的登录账号、SSH 隧道和安装包不计入上表。

## 复查和修复

本轮新增 12 项回归用例。在 1.0.0 的实现上，11 项能复现缺陷，1 项确认原有的托管文件哈希校验已有效。修复后全部通过。

| 复现条件 | 1.0.1 的行为 |
| --- | --- |
| 旧客户端使用 `send_message(task_id=...)` 追问，或误写成 `contextId` | 在创建任务前报错，避免静默创建独立会话。工具定义标明拒绝未声明参数。可选 ID 的字符串 `"null"` 也会报错 |
| 提交时上传尚未完成，上传完成后用原 `request_id` 重试 | 初次拒绝不再占用请求 ID。同时重试两次只执行一轮 |
| 引用的 `size` 或 `sha256` 与托管文件或共享 inbox 内容不符 | 在启动工作进程前拒绝。外部 URL 由 Agent 读取，不由桥接器下载校验 |
| 任务还可查询，输出文件已过期 | 保留任务状态，`file_warnings` 提示产物过期。普通文本任务不受影响 |
| 客户端省略默认端口或使用不同的域名大小写 | 等价的 Host 和 Origin 通过，错误端口和来源仍被拒绝。覆盖 IPv4、IPv6 和带路径的 HTTPS 公共地址 |

## 跨设备验证

两台 Linux 主机均运行由同一份代码构建的 wheel。远端用独立的无特权用户在临时目录运行。以下场景均通过。

| 调用方 → 提供方 | 连接方式 | 验证内容 |
| --- | --- | --- |
| 本机 DSH → 远端 DSH | SSH 本地转发 | 真实 DeepSeek 模型，确认调用事件、任务 ID 和最终乘积 1702 |
| 远端 DSH → 本机 DSH | `--ssh-reverse` | 相同委派，客户端和服务端使用不同端口 |
| 远端 DSH → 本机 Codex、Antigravity | `--ssh-reverse` | 真实登录，分别核对客户端调用和查询、答案 1702，以及提供方成功保存的会话 |
| 两个方向的 MCP SDK 客户端 → DSH | SSH 本地或反向转发 | 每组重启完整服务，核对随机六位数。发送含 27、13、4 的文本文件，DSH 使用共享目录读写，客户端通过 HTTP 下载 `answer.txt`，内容为 44 |
| 两个方向的 MCP SDK 客户端 → 独立 ACP 测试程序 | SSH 本地或反向转发 | 每个方向均测 HTTP 和共享目录。拒绝未授权调用和重复上传，核对并发、幂等、进度、长轮询、取消。每组传输 2,097,153 个随机字节，验证反转后的 SHA-256 和完整字节内容 |

另外，在任务执行时连续两次中断由桥接器管理的 OpenSSH 子进程。每次重连后以相同 `request_id` 重试，得到相同任务 ID，进度仍可见。最后从远端取消，提供方收到取消请求。

DSH 文件验证使用 `--yolo` 允许单次 ACP 审批，保留原生沙箱，读写工作目录内的测试文件。没有验证远端沙箱能否执行任意 shell 命令。跨设备使用 SSH 保护两端的回环服务，未对外开放 MCP 端口。使用真实账号的委派和文件测试单独执行，不加入默认 CI。

## Agent 实测

对可配置本地模型的程序，真实启动 Agent，用回环 HTTP 端点提供可重复的模型响应。测试读取模型收到的历史，或直接检查工具操作后的文件。Codex 和 Antigravity 另用已登录账号验证续聊。

| Agent | 实测程序 | 核对内容 |
| --- | --- | --- |
| Codex | CLI 0.177.4、codex-acp 2.16.0 | 真实账号只读模式续聊。回环模型验证 shell 读取测试文件、进度和历史 |
| Antigravity | agy 1.5.31 | 真实账号在临时目录中重启续聊，启用原生沙箱 |
| Claude Code | claude-agent-acp 0.118.0、SDK Linux 二进制 0.3.347 | 工具进度与跨会话历史。原生模式为 `default`，默认拒绝写入，`--yolo` 写出预期的测试文件 |
| Pi | pi-acp 0.0.36、Pi 1.10.0 | 读取测试文件、进度和历史 |
| omp | omp 19.7.0、Bun 1.4.5 | 多轮、隔离、回收和恢复 |
| CodeBuddy | codebuddy 2.191.3 | 多轮、隔离、回收和恢复，未验证企业账号策略 |
| OpenClaw | openclaw 2026.12.13 | 使用独立临时令牌启动本地 Gateway，验证多轮、隔离、回收和恢复 |
| DeepSeek Harness | runtime-bin 0.2.3a3 | 多轮、隔离、回收、重启和权限模式。两种审批设置下，模型收到的原生沙箱说明均为 `workspace-write` |

[真实 CLI 测试](../tests/test_acp_harnesses.py)对 Codex、Claude Code、Pi、omp、CodeBuddy、OpenClaw 设置 `--max-concurrent 1`，按 A1、A2、B1、A3 发送。B 会挤出 A 的进程。随后关闭桥接器和全部工作进程，再从相同目录恢复 A。最后一次请求必须包含 A 的全部标记，不含 B 的标记。[DSH 测试](../tests/test_dsh.py)独立验证该行为，并检查切换到 `--yolo` 时不能使用原会话。

1.0.0 的 Codex 和 Antigravity 真实账号续聊测试使用空工作目录，第一轮请 Agent 记住随机六位数并只回复 OK，重启后用同一 `context_id` 索要数字，第二轮提示没有包含该数字。在安装后的 wheel 上，分别为每种 Agent 启动两次完整的服务进程，通过 MCP 发起请求。Codex 与 Antigravity 的首轮回复和重启后的六位数均精确匹配。较早一次仅测试桥接器时，Antigravity 的首轮确认未严格匹配 OK，第二轮仍准确复述。调用方不宜依赖模型始终遵守固定字面格式。

安装 Codex ACP 时曾使用 npm 的 `--omit=optional`，导致适配器能显示版本号，实际提交时却找不到匹配的 Codex 可执行文件。恢复平台包后通过了上述验证。使用独立安装的 Codex 时也可显式指定 `CODEX_PATH`。

## 任务、文件和网络

- [任务测试](../tests/test_acp.py)覆盖真实 MCP 客户端、独立协议进程、进度快照、长轮询断开、取消、超时、异常退出、登录失败、拒绝永久授权和超大回复。POSIX 下还核对取消后辅助进程不能继续写入测试文件。
- 满负载测试同时使用 8 个会话，每个会话执行 128 轮，每轮并发提交两次同一 `request_id`。2048 次提交只执行 1024 轮，逐轮核对会话和序号。另测运行时间超过重试保留期的任务。
- 复查中额外并发运行 240 轮工作进程取消与异常退出，8 路并行。测试前后进程持有的文件描述符数量相同，未残留子进程，事件循环无未处理异常。
- [恢复测试](../tests/test_sessions.py)覆盖实例隔离、过期、取消、恢复握手失败和写入失败。若任务已成功而恢复记录写入失败，保留成功结果并返回 `session_warning`。
- [文件测试](../tests/test_files.py)覆盖 HTTP 和共享目录双向文件、两个独立服务之间转交引用、大小限制和异常退出后关闭输出入口。文件持久化与运行中任务的生命周期独立。
- 1.0.0 另用安装后的 wheel、系统 OpenSSH 客户端、临时 AsyncSSH 服务和独立 ACP 测试进程搭建真实回环隧道。转发端口 45609，服务端口 47215。无令牌请求返回 401。通过隧道上传 1 MiB 随机字节，提供方取回并反转字节后上传，客户端按返回引用下载，逐字节核对通过。该测试在同一台 Linux 主机上完成。
- 安装包测试在新的 Python 3.12 环境中只安装 wheel 及其运行依赖，确认无法导入 `a2a` 和 `a2a_adapter`。[八个启动预设](../tests/test_local.py)使用独立 ACP 测试程序，每个预设分别启动两次完整服务进程，验证参数、单次授权、续聊和关闭。另运行[双向文件示例](../examples/smoke.py)，下载的明信片内容正确。

## 如何复现

锁文件使用 `agent-client-protocol 1.1.0` 和 `mcp 2.3.0`。普通回归无需模型账号或 Node 工具。

```bash
uv run --isolated --locked --python 3.12 --extra dsh pytest -q
uv run --isolated --locked ruff check .
uv run --isolated --locked ruff format --check .
uv run --isolated --locked mypy
uv run --isolated --locked python examples/smoke.py
```

可选集成测试需要在 PATH 上准备对应的 ACP 命令、Codex CLI、Node 和 Bun。本次全量运行使用 Node 24.22.1。测试使用临时目录和回环模型。可以用 `-k` 单独选择一个程序。

```bash
TEST_ACP_HARNESSES=1 uv run --isolated --locked --python 3.12 --extra dsh pytest -q
TEST_ACP_HARNESSES=1 uv run --isolated --locked pytest -q tests/test_acp_harnesses.py -k codex
```

## 适用范围

工具进度和权限审批取决于 Agent 实际发送的事件。原生沙箱和外部服务权限由提供方管理。企业登录、每个 Agent 的所有工具、跨公网部署和非 Linux 平台没有在本轮逐一验证。重启续聊依赖原生历史和未过期的会话记录，不能恢复运行中的任务，也不提供跨进程重试去重。详见[运行说明](operations.md)。
