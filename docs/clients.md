# 用真实 Agent 验证委派

服务端和调用方各用一个工作目录。在提供方安装 `codex-acp`，进入工作目录并确认 Codex 已登录。下面的示例只让它做心算。若服务端和客户端共享配置，避免把 Agent 自己的地址注册给它。

```bash
a2a-mcp codex --port 8011 --name "Reviewer" \
  --description "复核两位数乘法，服务代号 Maple-31" \
  --acp-mode read-only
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

**Pi 作为服务端**　配置 Pi 的默认模型并安装 `pi-acp`，然后启动服务。调用方使用 `http://127.0.0.1:8013/mcp`。

```bash
a2a-mcp pi --port 8013 --description "复核数值计算"
```

## DeepSeek Harness 作为客户端

在 DSH 0.2.3a3 的 headless 配置里，使用 [DSH MCP 客户端插件](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/mcp/mcp-client/README.md) 连接受信任的服务器。下面的配置已用两台 Linux 设备验证。将以下片段保存为 `review.patch.yml`。

```yaml
- insert:
    - id: mcp-review
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: review
        transport: streamable-http
        url: !!js process.env.REVIEW_MCP_URL
        headers:
          Authorization: !!js process.env.REVIEW_MCP_BEARER
        failOnStartupError: true
```

给客户端进程配置模型凭据、`DSH_HOME` 和 `REVIEW_MCP_BEARER`。后者应为完整的 `Bearer <令牌>`，通过环境变量或密钥管理工具注入。以下示例假设[反向隧道](operations.md#ssh-反向隧道)在调用方监听 18011。

```bash
export REVIEW_MCP_URL=http://127.0.0.1:18011/mcp
dsh --profile headless --patch "$PWD/review.patch.yml" --json \
  "用 review 的 send_message 让远端计算 37 × 46，用 get_task 等到完成。只报告远端的答案。"
```

检查事件中是否出现提交、任务 ID 和查询，并核对答案 1702。客户侧的工具审批策略独立生效。

## 验证方法

1. **能力发现**。在新会话中问“哪个远端助手能复核乘法？它的服务代号是什么？禁止调用工具或读取文件，不知道就说未知。”检查模型能否说出只写在服务端摘要里的代号。可在另一个端口配置不同能力，同时检查两个服务的选择。
2. **按需读卡**。在服务端启动参数的 `--` 之前加入 `--instructions ./AGENT.md`，在该文件里写入独有的回执词和回复格式。重新连接后，请客户端“找到能复核乘法的助手，按它的委派说明让它核对 46 × 27，等到最终结果，报告回执词和答复。不要自己计算。”检查调用记录中的 `get_agent_card`、`send_message` 和 `get_task`，并核对回执词和 1242。
3. **续聊与隔离**。第一条委派让对方记住一个随机词。第二条委派省略 `context_id`，询问刚才的词。第三条带回第一次返回的 `context_id` 再问一遍。只有第三条应能取回该词。验证时禁用共享记忆、文件和其他工具。
4. **双向文件**。在服务端[开启文件交换](../README.zh-CN.md#双向文件)，确保两端都有相应的读写和网络权限。在客户端准备 `order.csv`，请它“把 order.csv 交给远程助手处理，让它把 count 列的总和写成 total.txt，再下载到当前目录”。核对 `send_message` 是否带了 `files` 和 `accept_files=true`，以及下载文件的内容。非交互式 Codex 如果报告需要审批，请检查客户端对 `prepare_upload` 和 `send_message` 的调用权限。服务端的权限设置只作用于提供方。

工具加载、客户端批准调用、服务端 Agent 允许执行动作是三个独立环节。交互测试可以逐次批准。非交互测试若遇到拦截，可仅在本次会话中放行受信任服务的指定工具。Antigravity 可用 [权限设置](https://antigravity.google/docs/permissions/#antigravity-cli) 中的 `mcp(服务名/工具名)` 规则配合 `agy --settings`。其中 `send_message` 允许对方执行任务，需要单独评估。桥接器不会把服务端的审批请求转发给客户端。
