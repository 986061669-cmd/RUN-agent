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

### 4. 检索层为什么拆成子包
`tools/search/` 不是"一个搜索函数"，而是一条五段式流水线：

```
query.py(查询理解) → engines.py(六源并发) → rank.py(RRF 融合) → content.py(正文精读) → pipeline.py(打包)
                          ↑                                        ↑
                       hot.py(热榜)                            baike.py(定义层)
```

拆开的理由是可测：`test_search.py` 能离线断言查询改写、融合去重、日期抽取；
`bench_search.py` 能只测"检索给不给得出证据"，把大模型这个变量隔离出去。
如果把六件事写在一个 500 行的函数里，任何调参都会变成"改一处、错一片"。

三个关键不变量（改动时不要破坏）：
1. **相关度基准用自然短语**（`plan.natural`），不随检索式变化 —— 否则同一批结果会因关键词压缩方式不同而忽高忽低；
2. **RRF 只用名次**，不用各源自己的分数 —— 头条没有分数、B 站有播放量、Bing 是隐式排序，量纲根本不同；
3. **空结果不等于源故障** —— 中文源拿到英文查询本来就会空，计入熔断会把源误关。

### 5. 工具容错
- `web_search`：六源并发 + 9 秒总预算，单源超时/异常只丢那一份；源连续 3 次空结果熔断 45 秒；头条限流保护（0.4s 间隔 + 重试）；TTL 缓存避免同轮重复请求。实测 DDG 国内 10s+、Wikipedia 连不上，均已弃用
- `wikipedia`：wikimedia API 失败 → 多个端点尝试 → 回退 web_search 摘要
- `calculator`：asteval 安全求值（非 eval），`^` 转为 `**` 符合直觉
- `translate`：修正 MyMemory 的 `autodetect` 参数
- `web_fetch`：与精读共用同一套正文抽取，抓不到正文时退回整页纯文本，不直接失败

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
