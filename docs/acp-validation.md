# ACP 直连验收记录

2026-12-16 · Linux x86-64 · 对照版本 `v0.8.0` · 实验分支 `explore/direct-acp`

**保留现有本地适配器。** 八种 Agent 都能完成多轮文本任务，也都通过了空闲进程回收后的续聊验证。新部署如果能提供 ACP 命令，且不要求服务重启后继续旧会话，可以使用 `--acp`。直接替换稳定版会丢失一部分现有功能。

## 为什么仍需两种入口

| 验收点 | 稳定版的本地入口 | ACP 直连的实测结果或实现边界 |
| --- | --- | --- |
| 提交、轮询、取消、重试 | 同一组 MCP 工具 | 通过。调用方沿用 MCP 地址和工具，跨轮使用 `context_id` |
| 进度 | 取决于具体适配器 | 能从工具事件生成摘要。长轮询仍在终态或等待超时时返回 |
| 空闲进程回收 | 部分适配器按轮启动并保存会话标识 | 在同一桥接服务内，已完成且支持恢复的会话可以续聊 |
| 服务重启 | DSH 在同一工作目录和权限模式下可续聊 | 同一 DSH 运行时和状态目录下，桥接器重启后旧 `context_id` 被拒绝 |
| 权限 | DSH 的 `--yolo` 选择 `danger-full-access`，按权限隔离历史 | 默认和 `--yolo` 两组请求中，DSH 向模型声明的沙箱均为 `workspace-write`。ACP 的单次授权只影响送到桥接器的审批 |
| 启动与配置 | 保留 `a2a-mcp codex` 等命令、原生参数校验和 DSH 的模型、配置、状态目录等选项 | 服务端需提供相应的 ACP 程序及参数。Codex、Claude、Pi 测试分别用了额外的 ACP 程序。原命令行参数不会自动转换 |
| 结果与协作 | 外部 A2A 支持 `input_required` 后用 `task_id` 继续 | ACP 返回本轮助手文本和托管文件，可能包含版本提示。没有将 ACP 审批转为人工审批或 A2A 任务续答。外部 `--url` 独立保留 |

DSH 两组测试共享同一种本地模型端点，直接检查模型请求中的历史和权限说明，见 [test_dsh.py](../tests/test_dsh.py)。测试没有在高权限环境里执行危险命令。此前依靠 DSH 原生模式解决沙箱限制的部署，不能仅靠给 `--acp` 加 `--yolo` 获得相同行为。

## 真实进程验证

ACP 指 [Agent Client Protocol](https://agentclientprotocol.com/protocol/v1/session-setup)。每种情况下都启动了真实的 Agent 进程。模拟模型只接收本地 HTTP 请求并按约定返回事件。测试会检查发给模型的请求或磁盘上的文件，避免将固定的成功文本当作工具执行证据。

| Agent | 本次使用的程序或运行时 | 验证内容 |
| --- | --- | --- |
| Codex | CLI 0.177.4 和 [codex-acp](https://github.com/agentclientprotocol/codex-acp) 2.16.0 | 已登录账号以只读模式完成两轮标记回忆。本地模型验证 shell 读取文件、进度、续聊和回收后恢复 |
| Antigravity | `agy acp` 1.5.31 | 已登录账号在临时目录中完成两轮回忆。另做 A、B、A 三次调用，回收 A 后仍能准确复述其六位标记 |
| Claude Code | [claude-agent-acp](https://github.com/agentclientprotocol/claude-agent-acp) 0.118.0 和 SDK Linux 二进制 0.3.347 | 本地模型验证恢复、进度和真实写文件。原生模式为 `default`，默认拒绝写入，`--yolo` 成功写出指定内容 |
| Pi | [pi-acp](https://github.com/svkozak/pi-acp) 0.0.36 和 Pi 1.10.0 | 本地模型验证读文件、进度、历史隔离和恢复 |
| omp | `omp acp` 19.7.0 和 Bun 1.4.5 | 自定义本地模型，验证多轮、历史隔离和恢复 |
| CodeBuddy | `codebuddy --acp` 2.191.3 | 自定义本地端点，验证多轮、历史隔离和恢复。未验证企业账号策略 |
| OpenClaw | `openclaw acp` 2026.12.13 | 独立启动带临时令牌的[本地 Gateway](https://docs.openclaw.ai/cli/acp)，验证多轮、历史隔离和恢复 |
| DeepSeek Harness | SDK 与 runtime-bin 0.2.3a3，`dsh --profile acp` | 本地模型对比原生与 ACP 的多轮、进程回收、重启和权限 |

对六个可配置的 CLI，测试将 `--max-concurrent` 设为 1，依次发送 A1、A2、B1、A3。最后一轮请求必须含 A1、A2、A3 且不含 B1。DSH 独立执行 A1、B1、A2。恢复时优先使用 `session/resume`，仅声明加载能力时调用 `session/load`。桥接器只采用自己创建过的会话标识，过滤加载阶段的历史回放，恢复失败时拒绝执行本轮提示。

## 故障复现与修复

| 复现条件 | 修复后观察 |
| --- | --- |
| DSH 在单进程上限下挤出 A 后再续聊，原先报上下文过期 | 恢复 A 时等待旧进程退出，再重新设置所选模式。恢复失败、权限拒绝和不支持恢复均有独立测试 |
| 取消后，辅助进程仍能在一秒后写入标记文件 | POSIX 下为每个 worker 创建独立进程组。先请求取消并关闭会话，再清理同组进程。检查取消回执及延迟文件均符合预期 |
| Claude 的写入被拒，后续模型回复依然使本轮进入 `completed` | 增加可选字段 `permission_denied`，同时验证拒绝时没有创建文件。下一轮不会继承该标记。详见 [ACP 工具调用](https://agentclientprotocol.com/protocol/v1/tool-calls) |
| 并发已达 8 时，已完成提交偶尔同时计入待提交和运行中，下一轮误报忙碌 | 仅统计未完成的提交。独立 stdio 测试进程跑满 8 个会话，每个 128 轮，每轮并发提交两份同一 `request_id`，2,048 次提交共执行 1,024 轮，逐轮核对上下文和序号 |
| 旧版启动时提前导入 CodeBuddy 模块，使 `--acp` 也需要 `a2a_adapter` | 改为按需导入。在临时 wheel 环境移除该包，Codex、Claude、Pi 的 ACP 调用以及外部 A2A 多轮与下载均通过。正式安装仍声明该依赖，供原有本地入口使用 |

## 文件、网络与边界

- [独立协议进程测试](../tests/test_acp.py)覆盖真实 MCP HTTP 客户端、HTTP 和共享目录双向文件、32 路同键重试、轮询断开、超时、异常退出、协议版本不匹配、登录失败、超大回复、拒绝和取消。
- 在同一台 Linux 主机上，用系统 OpenSSH 和仅监听回环地址的临时 SSH 服务端做了一次独立验证。桥接器监听 45347，客户端经反向隧道访问 46943。无认证请求收到 401。带认证的客户端上传 1 MiB 随机数据，测试 worker 经 HTTP 读取并逆序上传，客户端逐字节校验下载结果。此项使用真实隧道和模拟 ACP worker，未覆盖真实跨设备网络故障。
- 压测调高了入口速率限制。默认结果保留 3,600 秒，最多同时保留 1,024 条任务。第 1,025 个新任务在历史未过期时被明确拒绝。这个测试验证并发正确性和容量边界，无法推断真实模型吞吐量或长期稳定性。
- 取消无法撤销已发生的外部操作，脱离进程组的后台任务不受同组清理保证。未验证 Windows。真实账号测试只覆盖 Codex 和 Antigravity 的短对话，没有在每个 Agent 上逐项跑完整的权限、取消和文件组合。

## 回归结果

| 环境 | 通过 | 跳过 | 失败 |
| --- | ---: | ---: | ---: |
| Python 3.12.3，DSH 和可选 CLI 测试全部启用 | 185 | 0 | 0 |
| Python 3.11，默认依赖 | 171 | 14 | 0 |
| Python 3.13，默认依赖 | 171 | 14 | 0 |
| Python 3.14，默认依赖 | 171 | 14 | 0 |

跳过的用例包括 10 项可选 CLI 测试和 4 项依赖 DSH 运行时的测试。表中不含单独进行的账号、隧道和 wheel 验证。四组运行均有一条来自 A2A SDK 的旧追踪接口弃用警告。Ruff 检查、格式检查、严格类型检查和 wheel 构建通过。打包版的原有本地 CLI 回归 8 项通过。

## 复现

使用 `agent-client-protocol 1.1.0`、`a2a-adapter 0.4.9`、`a2a-sdk 1.4.1` 和 `mcp 2.3.0`。普通回归无需模型账号或 Node 工具。

```bash
uv run --isolated --locked --python 3.12 --extra dsh pytest -q
uv run --isolated --locked ruff check .
uv run --isolated --locked ruff format --check .
uv run --isolated --locked mypy
```

可选的 [真实程序集成测试](../tests/test_acp_harnesses.py) 使用临时 HOME 和回环模型。先在 PATH 上准备表中的命令、Codex CLI、Node 和 Bun。本次全量运行使用 Node 24.22.1。可通过 `-k` 选择单个程序。运行前请确认 `codex --version` 可用，尤其是 PATH 上存在多个同名启动器时。

```bash
TEST_ACP_HARNESSES=1 uv run --isolated --locked --python 3.12 --extra dsh pytest -q
TEST_ACP_HARNESSES=1 uv run --isolated --locked pytest -q tests/test_acp_harnesses.py -k codex
```

手工账号验证使用空目录，设置 `--max-concurrent 1`。给会话 A 一个随机标记，要求只回复 OK。另起 B，要求回复另一段固定文本。最后用 A 的 `context_id` 要求复述标记，核对精确内容。敏感凭据、原始会话与临时测试配置不入库。

## 移除旧路径前还需完成的工作

1. 为已有启动命令和参数提供经过测试的迁移方式，明确各程序额外的安装、认证及 Gateway 要求。
2. 让需要持久会话的部署能在服务重启后恢复，并验证不同工作区、账号、权限模式之间不会串用历史。
3. 对原来支持免审批的 Agent 逐一验证原生权限行为。避免在通用 ACP 层静默提升沙箱权限。
4. 迁移 DSH 可选依赖和旧适配器测试夹具。在无 `a2a-adapter` 的正式安装环境中复跑本地和外部 A2A 用例。外部 `--url` 及内部任务类型仍使用 `a2a-sdk`。
