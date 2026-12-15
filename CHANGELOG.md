# 版本记录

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
