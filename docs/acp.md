# 从 0.x 迁移到 1.0

1.0 只保留一条执行路径。调用方通过 MCP 调用提供方，提供方按会话启动 [Agent Client Protocol](https://agentclientprotocol.com/) 标准输入输出进程。项目名和命令名保留 `a2a-mcp`。安装包已移除 `a2a-adapter` 和 `a2a-sdk`。

## 升级前核对

| 现有用法 | 1.0 中的做法 |
| --- | --- |
| `a2a-mcp codex`、`claude`、`pi` | 命令名不变。提供方还需要 `codex-acp`、`claude-agent-acp`、`pi-acp` 中对应的程序。只装原 CLI 可能无法启动 |
| `antigravity`、`omp`、`codebuddy`、`dsh`、`openclaw` | 预设调用各自的 ACP 入口。详见[启动命令表](../README.zh-CN.md#选择-agent) |
| `--executable`、旧的 CLI 参数 | 用 `--acp COMMAND` 指定程序，`--` 之后写该 ACP 程序的参数。旧 CLI 的参数不会自动转换 |
| DSH 的专用模型、状态和权限参数 | 使用 DSH 的原生配置、环境变量或 ACP 启动参数。可选依赖 `.[dsh]` 安装运行时。预设优先使用 PATH 上的 `dsh`。未设置 `DSH_HOME` 时，子进程使用 `<state-dir>/dsh` |
| `--url`、`--rpc-url`、`A2A_AUTH_TOKEN` | 仅有 A2A 地址的服务无法直接接入。可在 Agent 所在机器运行 1.0，调用方改连它的 MCP 地址。必须继续接入纯 A2A 服务时请保留 `v0.8.0` |
| `--poll-interval`、`--native-files` | 移除上游轮询和 A2A 文件部件。客户端沿用 `get_task` 长轮询和[文件引用](operations.md#文件交换) |
| 读取 Agent Card 的技能或协议字段 | 用 `--name`、`--description` 和可选的 `--instructions` 声明能力。`get_agent_card` 只返回公开的委派信息 |
| `send_message(task_id=...)` 续答 | 一次提交对应一次对话轮次。追问用 `context_id` 和新的 `request_id`。`task_id` 用于查询和取消 |
| `--yolo` | 仅对本轮 ACP 审批自动选择 `allow_once`。不会自动修改 Agent 原生沙箱或授予永久权限 |

## 验证升级

1. 让 0.x 上的任务完成，保存需要的答复并下载产物。旧任务、会话和文件链接不会导入 1.0。
2. 在提供方安装或更新所选 ACP 程序，配置登录和工作目录。先用另一个端口试运行。旧服务可以继续运行。
3. 用 MCP 客户端发现工具，发送第一条消息，轮询到终态，再带 `context_id` 追问。若需要跨重启续聊，用相同的端口、状态目录和配置重启后再测一次。
4. 核对[权限、文件和远程访问](operations.md)后，停用旧实例，按需复用原地址。回退时可从 [v0.8.0](https://github.com/evanzlh/a2a-mcp/tree/v0.8.0) 恢复旧部署及其配置。

在 1.0 源码目录使用以下示例，不改变全局安装。

```bash
uv run --locked a2a-mcp codex --port 18011 --cwd . --acp-mode read-only
```

## 自定义 Agent

任何提供兼容 ACP stdio 入口的程序都可直接尝试接入。程序与参数分别传入，桥接器不解析 shell 命令。比如以下命令会在指定工作目录执行 `/opt/bin/my-agent acp --profile review`。

```bash
a2a-mcp --acp /opt/bin/my-agent --port 8011 --cwd ./project \
  --description "按团队规范复核代码" -- acp --profile review
```

程序应支持 ACP v1 初始化、创建会话、文本提示及助手文本更新，标准输出只写协议帧。需要工具进度时发送 ACP 工具事件。需要回收或重启后续聊时，提供可持久化的 `session/resume` 或 `session/load`。桥接器不实现供 Agent 反向调用的终端或文件系统，也不代理交互式登录。无账号示例见 [demo_agent.py](../examples/demo_agent.py)。

### 接收 Worker 系统提示词

支持原生追加指令的 ACP 程序在 `initialize` 响应中声明 `agentCapabilities.sessionCapabilities.systemPrompt`，空对象 `{}` 即可。配置 [`--system-prompt FILE`](operations.md#worker-系统提示词) 后，桥接器在 `session/new`、`session/resume` 或 `session/load` 请求中传入以下字段。

```json
{
  "systemPrompt": {
    "mode": "append",
    "content": [{"type": "text", "text": "只读审查指定的变更。"}]
  }
}
```

同一活跃会话的后续 `session/prompt` 不重复发送原生指令。未声明支持的程序默认在每轮 `session/prompt` 的第二个文本块中收到指令，位置在通用协作提示之前。严格模式禁止这种回退。没有配置文件时，桥接器省略 `systemPrompt`，保留原有消息格式。

### 让 Worker 汇报进度

`session/prompt` 的第一个文本块保留原始任务和按需追加的文件指令。第二个文本块包含通用协作和进度提示，引导 Worker 遵守委派范围、按需调查、对信息查询默认只读，并在长任务的重要节点汇报。它随每轮提示发送，不会替换 Worker 的系统指令。`--instructions` 指定的委派指南仅通过 `get_agent_card` 提供给调用方。

自定义 ACP 程序应将两个文本块交给模型。也可以自行通过 `agent_message_chunk` 发送独立的汇报行。

```text
[progress] 已核对 12 个实例，正在比较异常节点的日志。
```

保留行首的 `[progress] ` 前缀和空格，并以换行结束。标记和正文可以跨多个分片。桥接器在收到换行、消息 ID 切换或本轮结束时处理整行，去掉非空汇报行，保留普通答复、行内示例和 Markdown 围栏代码块。请分开输出最终答复，勿仅发送进度。要在执行期间及时展示汇报，须在后续长操作前发出换行。

ACP v1 的 `plan` 事件也可以提供 `status=in_progress` 的步骤。客户端响应格式和优先级见[任务进度](operations.md#任务进度)。
