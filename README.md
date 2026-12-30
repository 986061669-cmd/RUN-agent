# RUN · 命令行 AI 搜索智能体

一个跑在终端里的最小形态 Agent：能对话、能联网搜索、能抓网页、能计算、能查百科、能翻译，**基于真实检索结果作答**，逐字流式输出，多轮记忆上下文。

不依赖任何搜索 API 的付费 key —— 搜索、抓取、百科、热榜全部用 `requests + BeautifulSoup` 自己实现。
一次 `web_search` 内部会并发查 **6 个检索源 + 3 个热榜**，做融合排序，并自动精读最相关网页、抽出一手原句再交给模型。

![预览](docs/preview.png)

---

## 特性

- **最小形态 Agent**：LLM 工具调用循环（最多 10 步），工具结果回填后继续推理，而不是一次性问答
- **7 个自写工具**：搜索 / 热榜 / 抓取 / 计算 / 时间 / 百科 / 翻译，每个一个文件，新增工具只改注册中心
- **多源检索**：头条、Bing、360 资讯、360、B 站视频、B 站专栏六路并发，微博/抖音/头条三个热榜补"刚火起来的内容"，再叠加百科定义层
- **登录墙兜底**：知乎主页/回答页对未登录 403，改走公开成员接口——先从收录的 `/people/` 链接反查 token、按姓名核对，再取回答数/粉丝数等结构化字段（带抓取时间）
- **融合排序**：Reciprocal Rank Fusion 合并六份排名，叠字段加权相关度与发布时间新鲜度，跨源去重
- **正文精读**：自动抓取最相关 3~4 篇网页，抽正文并挑出"直接回答问题的原句"（`key_points`）
- **脏结果过滤**：2-gram 相关性打分 + 功能页黑名单，解决"搜人名返回字典词条""搜美食返回『带』字解释"这类问题
- **工具预算**：单题最多 7 次搜索 + 2 次热榜 + 10 次抓取（单题默认 150s，预检题 42s），超了强制作答，避免在无效搜索里绕圈
- **像素风开场**：24 个字母灯逐个点亮，再让 R / U / N 单独闪一轮，播一遍就停（按任意键跳过）
- **真正能编辑的输入行**：方向键移动光标、行内插入删除、↑↓ 翻历史，不用"删错一个字就从头删到尾"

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

输入行支持编辑（不依赖 readline）：

| 按键 | 作用 |
|------|------|
| `←` `→` / `Home` `End` | 移动光标，在行内任意位置插入 |
| `Backspace` / `Delete` | 删光标前 / 后的一个字 |
| `↑` `↓` | 翻历史输入（存于 `~/.run_agent_history`，下次启动还在） |
| `Ctrl+A` / `Ctrl+E` | 跳到行首 / 行尾 |
| `Ctrl+U` / `Ctrl+K` | 删到行首 / 删到行尾 |
| `Ctrl+W` / `Ctrl+L` | 删前一个词 / 清屏 |

中文按双宽计算，长句折行后光标也不会错位。

## Headless 模式（给跑分平台 / 脚本调用）

加 `--headless`（或设环境变量 `AGENT_HEADLESS=1`）就是跑分模式：不打印 banner、不输出任何
ANSI 转义，一道题一个进程，按平台协议输出。

平台调用形式固定 6 个参数：

```
main.py --baseurl <模型地址> --key <临时凭据> prompt "<题目>"
```

`--baseurl` / `--key` 在运行时覆盖 `.env`（模型走平台网关，非流式请求）；`prompt` 后面那一段
原样当题目，也可以改走 stdin。

stdout 只留一组标记，里面一个 JSON 对象：

```html
<hb_result>{"answer":"42","outputs":[],"trace":"C:\\Temp\\hb_trace_1234.jsonl"}</hb_result>
```

`trace` 是本题轨迹文件（JSONL）：每行 `seq`（从 0 连续）/ `turn`（系统提示 0，其余 1）/
`time`（毫秒）/ `role`（system / user / assistant / tool）/ `content`，工具行额外带
`name`、对象 `arguments`、`result`——多一个字段都会被判 `output_error`，所以只显式构造这几个键。

退出码：`0` 正常、`1` 运行出错、`2` 没拿到题目。Windows 上建议用 `run_agent.cmd`
（自动在 `py -3` / `python` 之间选一个），路径带空格直接加引号：

```
harness-bench run --data-id websearch-bench@v1 -- "C:\code\bigfish-agent\run_agent.cmd"
```

### 提交前先本地跑通（不占提交次数）

平台只是把 `--baseurl / --key` 换成它派发的值，Agent 代码它不动。所以先用真实凭据
按同样的形式跑一题，能出答案再去提交：

```
run_agent.cmd --baseurl "https://api.deepseek.com" --key "sk-xxxx" prompt "奶娃的由来"
```

平台派发的模型名（如 `deepseek-v4.1-flash`）在厂商官方地址上可能不被接受，
`core/llm.py` 会按域名换一次通用名（`api.deepseek.com` → `deepseek-chat`）后重试，日志走 stderr。

离线协议自检（假网关，零 token、不联网）：

```
python -m pytest tests -q
```

覆盖：标记唯一、JSON 三字段、trace 每行字段白名单 / seq 连续、空题目退 2、凭据不外泄、模型名兜底。

不想自己找路径，就跑 `run-bench.ps1`：它自动定位项目目录 → 挑一个依赖齐全的 Python →
生成 `run_agent.cmd` → 本地喂一句话自检 → 再调 `harness-bench` 提交。

---

## 工具

| 工具 | 功能 | 典型触发 |
|------|------|----------|
| `web_search` | 六源并发检索 + 融合排序 + 正文精读 + 百科背景（`depth` 可控精读篇数） | 新闻、热梗、价格、最新信息 |
| `trending` | 微博 / 抖音 / 头条实时热榜，可按主题筛选 | "最近最火的梗""今天有什么热搜" |
| `web_fetch` | 打开网页并提取正文 | 搜索摘要不够详细 |
| `calculator` | 安全数学求值（`^` 即幂） | 任何计算 |
| `get_datetime` | 日期 / 时间 / 星期（多时区） | "今天几号" |
| `wikipedia` | 百科词条（多源容错，带别名重定向） | 概念、人物、流行语释义 |
| `translate` | 多语言翻译 | 翻译需求 |

---

## 架构

```
main.py                命令行 REPL，流式渲染；--headless 走纯文本模式
run.bat / run.sh       交互启动脚本（装依赖 + 开 REPL）
run_agent.cmd          Windows headless 入口（跑分平台调用它）
run-bench.ps1          跑分一键脚本：找目录 → 查依赖 → 自检 → harness-bench
core/
  agent.py             Agent 循环：拼消息 → 调模型 → 执行工具 → 回填 → 再推理
  llm.py               OpenAI 兼容客户端（手写 HTTP，无 SDK；重试 + SSE 流式）
  config.py            .env 读取
tools/
  registry.py          工具注册中心（schema + handler 分发）
  web_search.py        搜索工具入口（参数校验 + 结果打包）
  trending.py          热榜工具入口
  search/              检索子包
    query.py             查询理解：口语清洗、关键词压缩、检索式生成、时间/定义意图
    engines.py           六个检索源实现 + 每源偏好的检索式 + 限流保护
    hot.py               三个热榜源 + 相关性筛选
    rank.py              RRF 融合、字段加权相关度、时效加权、去重、功能页过滤
    content.py           正文抽取（简化 readability）、表格行抽取（科目 | 本期 | 上期）、关键句筛选、并发精读
    wire.py              通讯社原文层：财报/科目类问句查 PR Newswire 电头稿 + 中英科目对照定位表格行
    baike.py             百科词条层（别名重定向 + 两层相关性校验）
    zhihu.py             知乎公开成员接口（姓名→token 反查核对→answer_count 等）
    cache.py             TTL 缓存 + 引擎健康度（熔断与冷却）
    textutil.py          解析器兼容、2-gram、日期抽取、URL 规范化
  web_fetch.py         正文提取（复用同一套抽取逻辑）
  calculator.py        安全求值（asteval）
  datetime_tool.py     时区安全的时间
  wikipedia.py         百科（百科 API 优先，维基兜底）
  translate.py         翻译
ui/
  banner.py            像素底图 + 24 个字母灯的灯位
  display.py           彩色面板、开场动画、帮助
  lineedit.py          可编辑输入行：光标移动、行内删除、历史记录
tests/
  test_tools.py        工具单元测试
  test_lineedit.py     输入行单测（含迷你终端模拟，验证重绘与折行）
  test_search.py       检索层单测（查询理解 / 融合 / 去重 / 日期）
  test_wire.py         通讯社原文层 + 表格抽取 + 中英科目定位单测
  test_zhihu.py        知乎公开成员接口单测
  test_web_fetch_fallback.py  登录墙 / 多入口 / PDF 兜底单测
  test_headless_protocol.py   跑分协议单测（假网关）
  bench_search.py      检索评测（18 题：覆盖率、源数、精读数、耗时）
  bench_teacher.py     题库端到端跑分
docs/
  ARCHITECTURE.md      架构说明
  EVAL.md              题库实测记录（耗时 / 工具链路 / 结论）
```

数据流：`用户输入 → agent 拼 messages（system + 历史 + 本轮）→ chat() 带 tool schema → 有 tool_calls 就执行并回填 → 无 tool_calls 就用已收集结果流式作答 → 写回历史`。

---

## 搜索是怎么做的

搜索不是"调一个搜索引擎然后取前 4 条摘要"。整条链路分五段，代码在 `tools/search/`：

```
查询理解 → 多源并发召回 → RRF 融合排序 → 正文精读 → 打包给模型
```

**1. 查询理解（`query.py`）**
把口语问句拆成"每个源吃得动的检索式"：剥掉"是多少 / 给我链接"这类尾巴，去掉"赞美 / 吐槽"这类没有区分度的评价动词，
压缩成 `APEC 特朗普 帽子 美食` 这种名词串——整句丢给搜索引擎会被拆错词（搜"带帽子美食"时 Bing 直接返回了"带"字字典页）。
同时识别三类意图：**时效**（最新/今年/热搜）、**定义**（是什么/出处/梗）、**网络梗**，它们会改变后续排序权重和补充动作。

**2. 多源并发（`engines.py`）**
六个源并行抓取，每个源手写 HTML/JSON 解析，总预算 9 秒，超时的源直接放弃不影响其他：

| 源 | 定位 | 权重 |
|---|---|---|
| 今日头条 `so.toutiao.com` | 中文热点、博主、网络梗召回最好 | 1.25 |
| 360 资讯 `news.so.com` | 每条自带发布时间，判断"是不是最近" | 1.15 |
| Bing `cn.bing.com` | 英文、外媒、技术文档 | 1.10 |
| B 站专栏 `api.bilibili.com` | 长文密度高，讲得清一个梗的来龙去脉 | 0.95 |
| 360 `so.com` | 中文通用，第三召回线 | 0.90 |
| B 站视频 `api.bilibili.com` | 梗的一手出处、二创 | 0.85 |

**3. 融合排序（`rank.py`）**
`score = 0.50×RRF + 0.35×相关度 + 0.15×时效`（时效类问题改成 0.42/0.28/0.30）。
RRF 只用名次不用分数，天然免疫"某个源分数虚高"；相关度按 **标题 : 摘要 = 3 : 1** 加权；
时效由标题/摘要里的"3 小时前""2026-11-26"换算成距今天数，半衰期 7 天。
同一事件被多个源同时召回会加一点分——这正是"真实热点"的信号。最后按 URL 规范键 + 标题相似度去重，并过滤文库/图片这类功能页。

**4. 正文精读（`content.py`）**
摘要只有一两句话，回答"为什么/怎么回事"远远不够。这里并发抓最相关的 3~4 篇网页，
用简化版 readability 抽正文（语义容器优先 → `<p>` 密度兜底），再按查询词覆盖率挑 4 句**原文**放进 `key_points`。
模型拿到的不是二手摘要，而是能直接引用的一手句子。

**5. 热榜补时效（`hot.py`）**
微博、抖音、头条三个实时榜单并联。问"最近最火的梗"时，先把榜单里相关的条目作为证据；
榜单里没有 → 给出当前最热话题作为"环境信息"，让模型判断这个东西"是不是还没火"。
通用搜索常常召回旧文章（索引没跟上），热榜正好补这一块。

**6. 登录墙站点：公开数据接口（`zhihu.py`）**
知乎主页/回答页未登录直接 403，但公开成员接口 `/api/v4/members/<token>` 对普通浏览器 UA 仍返回 JSON
（`answer_count` / `follower_count` / `headline`）。触发条件只认"知乎 + 统计类词"（回答数/粉丝/主页…），
先剥掉站点名/日期/疑问词拿人名 → 用百度移动端收录的 `/people/` 链接拿 token 候选 →
再调成员接口核对 `name` 一致才采信（猜 `zhao-ling-77` 会撞上同名的另一个号）。
`web_search` 结果里给 `zhihu_profile` 字段、`web_fetch` 抓个人主页也会自动走这条通道；
数值是抓取时刻的实时值（`as_of`），接口没有历史快照，不许编造过去某天的数字。

**7. 通讯社原文层 + 表格行（`wire.py` / `content.py`）**
新闻摘要只写营收、净利几个大数；"上市开支 / 行政开支 / 研发费用"这类明细科目只在业绩公告原文的表格里。
问句同时含拉丁专名（公司/产品名）与财报词（业绩/财报/interim/results…）或科目词（营收/开支/毛利…）时，
额外并行查通讯社站内检索（PR Newswire，`keyword=<公司> interim/annual/quarterly results`），把原文页置顶进结果。
正文抽取现在会把 `<table>` 还原成一行行 `科目 | 本期 | 上期`（旧逻辑按"格子太短"把 `5,733` 这类数值全丢了），
`web_search` 的 `tables` 与 `web_fetch` 的 `tables` 都会带上；再用中英科目对照把问句里的中文科目定位到英文表格行，
写进 `key_points`（`表格： Listing expenses | 5,733 | 2,943`）。`source=prwire` 即通讯社原文。
另外 360 的跳转链（`so.com/link?m=…`）会在引擎内还原成真实网址（旧实现被当成跳转页整体过滤，等于少一个源）。

**降级策略**：某个源连续空结果会被熔断 45 秒（避免一次抖动把源永久关掉）；命中英文查询时不把中文源的空结果算作故障；
结果全部不相关时返回 `ok: false` 并建议换关键词，而不是把垃圾结果塞给模型。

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
python tests/test_search.py      # 检索层单测（离线）
python tests/test_tools.py       # 工具单测
python tests/test_lineedit.py    # 输入行单测（模拟按键 + 迷你终端，验证光标与重绘）
python tests/bench_search.py     # 检索评测：18 题，输出源覆盖 / 相关性 / 精读数 / 耗时
python tests/bench_teacher.py    # 题库端到端跑分（会真实调用大模型）
```

---

## License

MIT
