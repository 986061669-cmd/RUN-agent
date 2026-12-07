# RUN · 命令行 AI 搜索智能体

一个跑在终端里的最小形态 Agent：能对话、能联网搜索、能抓网页、能计算、能查百科、能翻译，**基于真实检索结果作答**，逐字流式输出，多轮记忆上下文。

不依赖任何搜索 API 的付费 key —— 搜索、抓取、百科全部用 `requests + BeautifulSoup` 自己实现。

![预览](docs/preview.png)

---

## 特性

- **最小形态 Agent**：LLM 工具调用循环（最多 10 步），工具结果回填后继续推理，而不是一次性问答
- **6 个自写工具**：搜索 / 抓取 / 计算 / 时间 / 百科 / 翻译，每个一个文件，新增工具只改注册中心
- **四源搜索 + 百科兜底**：中文热点走今日头条，正式信息走 Bing，360 与 B 站兜底；查不到再补百科词条
- **脏结果过滤**：2-gram 相关性打分，低于阈值直接丢弃，解决"搜人名返回字典词条"这类问题
- **工具预算**：单题最多 3 次搜索 + 2 次抓取，超了强制作答，避免在无效搜索里绕圈
- **像素风开场**：24 个字母灯逐个点亮，再让 R / U / N 单独闪烁，循环播放（按任意键跳过）

---

## 快速开始

```bash
git clone https://github.com/986061669-cmd/run-agent.git
cd run-agent
pip install -r requirements.txt

cp .env.example .env     # 填入自己的 API_KEY
python main.py
```

看到像素动画和 `你 ❯ ` 提示符后，直接输入问题即可。任何兼容 OpenAI `chat/completions` 协议的服务都能用（阿里云百炼、自建中转都行）。

---

## 用法

```
你 ❯ 最近很火的"一人公司"是什么意思
你 ❯ APEC 期间特朗普夸的那道带盖子的菜是什么
你 ❯ 帮我算 2^20 + sqrt(144)
你 ❯ 把"人工智能改变世界"翻译成日语
你 ❯ 打开 https://www.python.org/ 告诉我这网站是干嘛的
```

内置命令：

| 命令 | 作用 |
|------|------|
| `help` / `?` | 帮助 |
| `tools` | 列出全部工具 |
| `clear` | 清空对话历史 |
| `model` | 显示当前模型 |
| `exit` / `quit` | 退出（显示轮数与总用时） |

---

## 工具

| 工具 | 功能 | 典型触发 |
|------|------|----------|
| `web_search` | 多源搜索（头条 / Bing / 360 / B站 + 百科定义，相关性过滤 + LRU 缓存） | 新闻、热梗、价格、最新信息 |
| `web_fetch` | 打开网页并提取正文 | 搜索摘要不够详细 |
| `calculator` | 安全数学求值（`^` 即幂） | 任何计算 |
| `get_datetime` | 日期 / 时间 / 星期（多时区） | "今天几号" |
| `wikipedia` | 百科词条（多源容错，带别名重定向） | 概念、人物、流行语释义 |
| `translate` | 多语言翻译 | 翻译需求 |

---

## 架构

```
main.py                命令行 REPL，流式渲染
core/
  agent.py             Agent 循环：拼消息 → 调模型 → 执行工具 → 回填 → 再推理
  llm.py               OpenAI 兼容客户端（手写 HTTP，无 SDK；重试 + SSE 流式）
  config.py            .env 读取
tools/
  registry.py          工具注册中心（schema + handler 分发）
  web_search.py        四源搜索 + 百科兜底 + 相关性过滤 + 缓存
  web_fetch.py         正文提取
  calculator.py        安全求值（asteval）
  datetime_tool.py     时区安全的时间
  wikipedia.py         百科（百科 API 优先，维基兜底）
  translate.py         翻译
ui/
  banner.py            像素底图 + 24 个字母灯的灯位
  display.py           彩色面板、开场动画、帮助
tests/
  test_tools.py        单元测试
  bench_teacher.py     题库批量跑分
docs/
  ARCHITECTURE.md      架构说明
  EVAL.md              题库实测记录（耗时 / 工具链路 / 结论）
```

数据流：`用户输入 → agent 拼 messages（system + 历史 + 本轮）→ chat() 带 tool schema → 有 tool_calls 就执行并回填 → 无 tool_calls 就用已收集结果流式作答 → 写回历史`。

---

## 搜索是怎么做的

`tools/web_search.py` 不是简单调一个搜索引擎，而是做了五件事：

1. **多源抓取**：中文问题走今日头条搜索（国内热点、博主、网络梗覆盖最好），英文/正式信息走 Bing，360 与 B 站兜底。每个源都是手写 HTML 解析。
2. **相关性过滤**：查询切 2-gram，与结果标题+摘要算命中率，低于阈值丢弃 —— 专门解决"搜『瓦龙三人组』却返回『瓦』字百科"这类脏结果。
3. **失败换源**：某源拿不到 2 条以上有效结果就换下一个，而不是把脏数据丢给模型。
4. **百科定义兜底**：新闻搜不到、或问题本身在问"是什么/为什么叫这个"时，再查一次百科词条，结果放在单独的 `background` 字段，不占前几条结果名额。百科接口免费、支持别名重定向（搜"炮姐"直接返回"御坂美琴"）。
5. **查询清洗 + 词序重排 + 缓存**：先去掉"是多少 / 给我链接"这类口语尾巴；把最长的实体词挪到最前（实测"APEC 特朗普 帽子 美食"出来的是会议通稿，换成"特朗普 APEC 帽子 美食"第一条就是答案）；相同查询走 LRU 缓存。

---

## 配置

`.env`（从 `.env.example` 复制）：

```ini
API_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
API_KEY=你的密钥
MODEL=deepseek-v4.1-flash
API_TIMEOUT=120
MAX_STEPS=10
MAX_HISTORY=20
```

| 变量 | 说明 |
|------|------|
| `API_BASE_URL` | OpenAI 兼容接口地址，需与 key 配套 |
| `API_KEY` | 服务密钥（不要提交到仓库） |
| `MODEL` | 模型名，需支持工具调用 |
| `MAX_STEPS` | 单轮最多工具调用步数 |
| `MAX_HISTORY` | 保留的历史消息条数 |

`BANNER_SECONDS=0` 或 `NO_BLINK=1` 可关掉开场动画。

---

## 测试

```bash
python -m unittest discover -s tests -v
```

---

## License

MIT
