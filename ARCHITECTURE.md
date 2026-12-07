# Agent 架构说明

## 整体数据流

```
用户输入
   │
   ▼
main.py  ── 命令行 REPL（rich 彩色界面 + Live 流式显示）
   │
   ▼
core/agent.py run_agent()  ── Agent 循环（生成器，逐字 yield）
   │   1. 拼 messages = system prompt + 历史 + 用户输入
   │   2. chat() 调用 LLM，附带 6 个工具 schema
   │   3. 若返回 tool_calls → 执行工具 → 结果回填 messages → 重复（最多 10 步）
   │   4. 若无 tool_calls → chat_stream() 用已收集的工具结果流式生成最终回答
   │   5. 全部消息写入 RunResult.messages，供下一轮保持完整上下文
   ▼
core/llm.py  ── OpenAI 兼容客户端
   ├── chat()        非流式，带自动重试（429/5xx 退避，401 快速失败）
   └── chat_stream() 流式 SSE 解析，逐块 yield
   ▼
tools/registry.py  ── 工具注册中心（TOOLS schema + HANDLERS 分发）
   ├── web_search    搜索（Bing / 360 搜索，LRU 缓存）
   ├── web_fetch     网页正文提取（BeautifulSoup）
   ├── calculator    数学计算（asteval 安全求值，^ → **）
   ├── datetime_tool 时区安全的日期时间
   ├── wikipedia     百科查询（多源容错 + 搜索兜底）
   └── translate     翻译（MyMemory 免费接口）
```

## 关键设计

### 1. 为什么 run_agent 是生成器
流式输出要求「边生成边显示」。用生成器 `yield` 每个文本块，main.py 用 rich 的 `Live` 实时刷新。
生成器 `return` 的值拿不到，所以用 `RunResult` 容器传出最终的 answer 和完整 messages。

### 2. 工具调用与流式分离
- **工具决策阶段**用非流式 `chat()`：保证 `tool_calls` 结构完整，不会被 SSE 分片打断
- **最终回答阶段**用流式 `chat_stream()`：把已收集的工具结果重新喂给模型，逐字生成
- 若流式失败，自动回退到非流式的完整回答，保证稳定性

### 3. 多轮上下文完整性
每轮结束后，`history = result.messages`（包含 system、user、assistant、**以及所有 tool 消息**）。
这样下一轮模型能看到之前的搜索结果，实现真正的多轮推理。

### 4. 工具容错
- `web_search`：Bing 优先（国内服务器 ~0.6s，超时 6s 快速失败）→ 360 搜索兜底（~0.9s）→ LRU 缓存避免重复请求。实测 DDG 国内 10s+、Wikipedia 连不上，均已弃用为兜底
- `wikipedia`：wikimedia API 失败 → 多个端点尝试 → 回退 web_search 摘要
- `calculator`：asteval 安全求值（非 eval），`^` 转为 `**` 符合直觉
- `translate`：修正 MyMemory 的 `autodetect` 参数

## 如何新增一个工具

1. 在 `tools/` 下新建 `my_tool.py`，写 `my_tool()` 函数和 `SCHEMA` 字典
2. 在 `tools/registry.py` 里 import，加入 `TOOLS` 列表和 `HANDLERS` 字典
3. 在 `tests/test_tools.py` 加一个测试
4. 完成 —— agent 会自动识别并使用新工具

## API 配置说明

| key 前缀 | 套餐 | baseurl |
|----------|------|---------|
| `sk-ws-` | 阿里云百炼 Coding Plan | `https://dashscope.aliyuncs.com/compatible-mode/v1` |
| 其他 `sk-` key | 自建中转 | 对应的 `/v1` 地址 |

**key 与 baseurl 必须配套，混用返回 401。**
