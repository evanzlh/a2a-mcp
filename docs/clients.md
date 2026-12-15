# 用真实 Agent 验证委派

服务端和调用方各用一个工作目录。在受信任的 Git 项目里启动已登录的 Codex。下面的示例只让它做心算。若服务端和客户端共享配置，避免把 Agent 自己的地址注册给它。

```bash
a2a-mcp codex --port 8011 --name "Reviewer" \
  --description "复核两位数乘法，服务代号 Maple-31" \
  -- --sandbox read-only
```

选下面任意一个客户端接入。多个 Agent 使用不同的服务名和端口。已有配置时，把服务条目合并进原来的 `mcpServers`。

## Antigravity CLI 调用 Codex

用户配置文件为 `~/.gemini/config/mcp_config.json`，临时测试也可以在受信任的调用方项目里使用 `.agents/mcp_config.json`。已有同名服务时直接修改原条目，避免在两个位置重复定义。

```json
{
  "mcpServers": {
    "local-codex": {
      "serverUrl": "http://127.0.0.1:8011/mcp",
      "tools": {
        "get_agent_card": { "eager": true }
      }
    }
  }
}
```

配置后开启新的 `agy` 会话。按 [Antigravity 的工具加载策略](https://antigravity.google/docs/mcp/#tool-loading-lazy-vs-eager)，这里仅预加载 `get_agent_card` 的定义。模型能看到名称和能力摘要，需要委派细节时再调用它。其余工具仍可按需加载。

在 1.5.30 中，使用项目级配置时，实测 `agy mcp list` 显示为空，但同一目录下的新会话能完成委派。请用下面的能力发现测试确认。检查调用记录时，预加载工具可能直接显示为 `mcp_<服务名>_get_agent_card`，按需加载的工具则通过 `call_mcp_tool` 调用。

## Codex 调用 Antigravity

先在提供方工作目录启动 `a2a-mcp antigravity --port 8012 --description "检查会议时间冲突"`。在调用方注册这个地址，随后新开 Codex 会话。

```bash
codex mcp add calendar --url http://127.0.0.1:8012/mcp
```

仅测试一次时，可以在 `codex exec` 上用 `-c 'mcp_servers.calendar.url="http://127.0.0.1:8012/mcp"'` 临时指定服务。

## Pi 和 DeepSeek

按 [Pi 安装说明](https://docs.pi.dev/latest/quickstart) 准备 `pi`，通过运行环境注入 `DEEPSEEK_API_KEY`。不要把密钥写入指令文件、MCP 配置或发送给对方 Agent。下列两种方式可独立使用。

**Pi 作为客户端**。在 `~/.pi/agent/mcp.json` 中只向模型直接提供委派需要的三个工具。随后运行 `pi --provider deepseek --model deepseek-flash --thinking off`。

```json
{
  "mcpServers": {
    "reviewer": {
      "url": "http://127.0.0.1:8011/mcp",
      "exposure": "hidden",
      "toolExposure": {
        "get_agent_card": "direct",
        "send_message": "direct",
        "get_task": "direct"
      }
    }
  }
}
```

若要让 Pi 上传本地文件，在上面配置的 `toolExposure` 中再加一项 `"prepare_upload": "direct"`，并允许 Pi 读写目标文件和执行 HTTP 请求。

**Pi 作为服务端**。下面的命令关闭 Pi 自身的工具和 MCP 客户端，适合单独验证模型对话及[会话隔离](operations.md#pi-和-omp-的会话)。把 `http://127.0.0.1:8013/mcp` 提供给另一个客户端即可。

```bash
a2a-mcp pi --port 8013 --description "复核数值计算" -- \
  --provider deepseek --model deepseek-flash --thinking off --no-tools --no-mcp
```

## 验证方法

1. **能力发现**。在新会话中问“哪个远端助手能复核乘法？它的服务代号是什么？禁止调用工具或读取文件，不知道就说未知。”检查模型能否说出只写在服务端摘要里的代号。可在另一个端口配置不同能力，同时检查两个服务的选择。
2. **按需读卡**。在服务端启动参数的 `--` 之前加入 `--instructions ./AGENT.md`，在该文件里写入独有的回执词和回复格式。重新连接后，请客户端“找到能复核乘法的助手，按它的委派说明让它核对 46 × 27，等到最终结果，报告回执词和答复。不要自己计算。”检查调用记录中的 `get_agent_card`、`send_message` 和 `get_task`，并核对回执词和 1242。
3. **续聊与隔离**。第一条委派让对方记住一个随机词。第二条委派省略 `task_id` 和 `context_id`，询问刚才的词。第三条带回第一次返回的 `context_id` 再问一遍。只有第三条应能取回该词。验证时禁用共享记忆、文件和其他工具。
4. **双向文件**。在服务端[开启文件交换](../README.md#双向文件)，确保两端都有相应的读写和网络权限。在客户端准备 `order.csv`，请它“把 order.csv 交给远程助手处理，让它把 count 列的总和写成 total.txt，再下载到当前目录”。核对 `send_message` 是否带了 `files` 和 `accept_files=true`，以及下载文件的内容。非交互式 Codex 如果报告需要审批，请检查客户端对 `prepare_upload` 和 `send_message` 的调用权限。服务端的权限设置只作用于提供方。

工具加载、客户端批准调用、服务端 Agent 允许执行动作是三个独立环节。交互测试可以逐次批准。非交互测试若遇到拦截，可仅在本次会话中放行受信任服务的指定工具。Antigravity 可用 [权限设置](https://antigravity.google/docs/permissions/#antigravity-cli) 中的 `mcp(服务名/工具名)` 规则配合 `agy --settings`。其中 `send_message` 允许对方执行任务，需要单独评估。桥接器不会把服务端的审批请求转发给客户端。

## 0.4.0 实测记录

使用 Codex 0.177.4、Antigravity CLI 1.5.30 和 Pi 1.10.0，Pi 使用 DeepSeek Flash。下面是本次测试结果，宿主版本、工具数量及模型选择都可能影响调用行为。

| 场景 | 观察 |
|---|---|
| 禁止调用工具，只看摘要 | Codex 能直接识别。Antigravity 默认未能识别，只预加载 `get_agent_card` 后可以识别。两个客户端均能区分乘法复核与日程检查 |
| Codex 与 Antigravity 互相委派 | 两个方向均完成读卡、提交和 30 秒长轮询。用原 `context_id` 追问，均能复述上一轮数字和回执词。相同 `request_id` 和参数重试返回同一任务 |
| Pi 委派给 Codex | 三个工具完成委派，返回正确回执词和 1242 |
| MCP 客户端调用 Pi | 独立会话无法取回上一轮测试词，原会话仍能取回 |

本次短摘要下，Antigravity 缓存的 `get_agent_card` 和 `send_message` 工具定义分别为 255 和 978 字节。回放同一份成功响应，0.3.0 和 0.4.0 的 MCP 文本分别为 881 和 275 字节。两组数据只反映样本字节数，实际上下文消耗取决于客户端组装方式和模型分词。
