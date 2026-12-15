# 新增本地 Agent 适配器

每个服务实例通过 `to_a2a(adapter)` 在进程内获得统一的 A2A 接口。MCP 层只处理能力描述、任务和文件交换。已有外部 A2A 服务可以直接用 `--url` 接入。

## 选择接入方式

| 提供方 | 本项目的接入位置 | 示例 |
|---|---|---|
| 上游已支持的 CLI | 在 [local.py](../src/a2a_mcp/local.py) 的 `DRIVERS` 中声明命令、适配器注册名和路径参数 | Codex |
| 上游已支持的 SDK | 在本地启动层检查可选依赖并传入 SDK 构造参数。需要补充子进程配置时使用 [adapters.py](../src/a2a_mcp/adapters.py) | DeepSeek Harness |
| 新的第三方 CLI | 实现 `BaseA2AAdapter`，使用上游的 [register_adapter](https://github.com/hybroai/a2a-adapter/blob/v0.4.9/a2a_adapter/loader.py) 注册，再加入 `DRIVERS` | [CodeBuddy](../src/a2a_mcp/codebuddy.py) |

## 以 CodeBuddy 为例

1. 将 Agent 独有的参数校验、命令组装和输出解析放在单独的模块。用 `@register_adapter("codebuddy")` 注册类。项目在 `local.py` 中显式导入该模块，确保调用 `load_adapter` 前已完成注册。服务不会扫描工作目录或执行调用方提交的插件代码。
2. 在 `DRIVERS` 添加入口。键决定启动命令与默认的技能 ID。`adapter` 必须和注册名一致。`executable_param` 对应构造函数的可执行文件参数。`validate` 设置为该 CLI 的参数校验函数，避免上游内置命令校验器查找未收录的名称。
3. 复用上游子进程管理、超时、取消和会话存储。按 `context_id` 选择历史，按 `task_id` 定位要取消的任务。委派内容走标准输入，原生参数按数组传递。无法判断指令是否已执行时，不自动重试。
4. 通过 `get_metadata()` 返回名称、描述及能力。在解析结果时分开处理正常答复、进度、工具调用和错误。客户端可见的错误只包含可安全分享的提示。
5. 若原生接口支持免审批执行，在 `_YOLO_OPTIONS` 中登记对应的构造参数，并在 `_validate_yolo` 校验冲突选项。默认路径保留原有的权限配置。检查恢复会话时是否会沿用保存的权限，必要时像 DSH 一样分开存储。

## 验证

在 [test_local.py](../tests/test_local.py) 中加入测试程序模拟最后一层 CLI，使用真实 MCP 客户端验证读卡、委派、会话恢复、权限拒绝、取消和退出清理。SDK 可以参考 [test_dsh.py](../tests/test_dsh.py) 连接本地模型接口。更新上游依赖时，要复查适配器调用的受保护方法及 SDK 子进程的环境变量处理。

0.5.0 还测试了官方 CodeBuddy CLI 2.191.1 和 DeepSeek Harness SDK 0.2.3a3。模型接口由本地 HTTP 服务模拟，只回显请求中的测试词。两者均通过新会话隔离、带 `context_id` 续聊、重启后恢复会话和取消运行中任务的检查。未验证云端账号、计费或实际模型的工具使用行为。

0.6.0 的 DSH 测试复用同一工作目录、状态目录和 `context_id`，依次启动默认、YOLO、默认三次，检查运行时实际使用的文件策略和会话历史。其他 CLI 的自动化测试检查传给进程的参数或 RPC 启动命令。
