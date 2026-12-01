# agent-harness-lab

> **Agent = Model + Harness。** 模型决定「会不会」，Harness 决定「能不能稳定、安全、可回滚地上生产」。

[![ci](https://github.com/Focinfi/agent-harness-lab/actions/workflows/ci.yml/badge.svg)](https://github.com/Focinfi/agent-harness-lab/actions/workflows/ci.yml)
[![python](https://img.shields.io/badge/python-3.10%2B-3776AB)](https://www.python.org/)
[![license](https://img.shields.io/badge/license-MIT-green)](LICENSE)

一个**不依赖任何 Agent 框架、只用 Python 标准库**实现的 Agent Harness。它把「Agent 为什么不稳定」拆成七个可以单独测试、单独替换的部件：循环、工具、上下文、状态、权限、追踪、评测。

这不是一个产品，也不是又一个 LangChain 套壳。它是一个**可读的参考实现 + 可复现的实验台**：每一个失败模式都有对应的代码和测试。

## 从这里开始

| 我想… | 去哪 |
|---|---|
| 先跑起来 | 下面的「60 秒跑起来」 |
| 理解整体架构 | <code>docs/architecture.md</code> |
| 跟读代码 | <code>docs/code-tour.md</code>（10 个站点） |
| 按天学习 | <code>docs/study-plan.md</code>（7 天） |
| 动手练 | <code>labs/README.md</code>（3 个 Lab） |
| 看业务案例 | <code>docs/alert-triage-sop.md</code> |
| 看设计取舍 | <code>docs/design.md</code> |

---

## 为什么做这个

大多数「Agent 项目」的代码是这样的：一段 prompt、几个工具、一个 while 循环，跑通了就上线。

然后线上开始出问题：

- 上下文爆了，模型开始忘记前面的约束；
- 工具参数写错，模型在同一个错误上循环五次；
- 进程被重启，任务从头再来一遍；
- Agent 说「已完成」，其实测试根本没跑；
- 它试图写工作区之外的文件，或者执行一条不该执行的命令；
- 出了事故，没有任何执行记录可以回放。

这些问题**不在模型里，在 Harness 里**。这个仓库把每个问题都做成一个部件，并且用测试证明它被处理了。

---

## 60 秒跑起来

只需要 Python 3.10+，不需要 API Key，不需要联网。

~~~bash
cd agent-harness-lab

# 1. 离线 demo：修一个坏掉的 calculator
python -m harness demo --yes

# 2. 模拟进程被 kill -9，然后从 checkpoint 恢复
python -m harness demo --yes --crash-at 3
python -m harness resume <run_id> --yes --scripted

# 3. 离线评测：三个模型，同一套任务
python -m harness eval --k 2

# 4. 单测
python -m unittest discover -s tests -v

# 5. 查看某次执行的 trace
python -m harness trace <run_id>
~~~

demo 的真实输出：

~~~text
workspace: .../.harness/demo
policy   : mode=auto (writes and commands still logged)

========================================================================
run summary
========================================================================
run_id     : run-20261127-095106-bx0o
status     : done   steps: 6
tokens     : in=1758 out=24
tools      : 5 calls, 0 denials
compactions: 0
failures   : none

final answer:
  Tests pass. The bug is fixed.

tests: PASS
~~~

---

## 架构

~~~text
                    ┌──────────────────────────────────────────┐
   task ───────────▶│              ContextBuilder              │
                    │  system + task + summary + recent turns  │
                    │  budget / truncate / compact             │
                    └───────────────────┬──────────────────────┘
                                        │ messages
                                        ▼
                    ┌──────────────────────────────────────────┐
                    │                 AgentLoop                │
                    │  build → ask → act → observe → checkpoint│
                    └───────┬───────────────────────┬──────────┘
                            │                       │
                  tool calls│                       │final answer
                            ▼                       ▼
                    ┌──────────────┐        ┌──────────────┐
                    │    Policy    │        │   RunStore   │
                    │ allow/approve│        │    SQLite    │
                    │    /deny     │        │  checkpoint  │
                    └──────┬───────┘        └──────────────┘
                           │
                           ▼
                    ┌──────────────┐        ┌──────────────┐
                    │ ToolRegistry │───────▶│  workspace   │
                    │ schema/timeout│        │  (sandbox)   │
                    └──────┬───────┘        └──────────────┘
                           │
                           ▼
                    ┌──────────────┐
                    │    Tracer    │  JSONL spans: llm/tool/policy/compact
                    └──────────────┘
~~~

---

## 七个部件

| 文件 | 职责 | 关键设计 |
|---|---|---|
| <code>harness/loop.py</code> | 一次 ReAct 循环：建上下文 → 问模型 → 执行工具 → 观察 → checkpoint | 步数上限；拒绝是 observation 不是 exception；每步落盘 |
| <code>harness/tools.py</code> | 工具注册、JSON-Schema 校验、超时、错误码、结果截断 | 参数不合法不进 handler；结果进上下文前先截断；路径沙箱 |
| <code>harness/context.py</code> | 上下文预算、turn 分组、工具结果裁剪、旧步骤摘要 | 绝不拆散 assistant tool_call 与它的 tool result |
| <code>harness/state.py</code> | SQLite 持久化：task、messages、step、workspace | 状态外置，进程被杀后可恢复 |
| <code>harness/policy.py</code> | 工具白名单、路径沙箱、命令白名单、写/执行审批、审计日志 | 默认最小权限；策略与工具解耦，可单测 |
| <code>harness/trace.py</code> | JSONL span：llm / tool / deny / compact / checkpoint | 字段贴近 OpenTelemetry，后续可直接导出 |
| <code>harness/eval.py</code> | 任务集、grader、pass@1 / pass@k、失败样本 | 用「会失败的模型」当基线，证明 grader 有效 |

---

## 关键设计取舍

**1. 手写 loop，不用 LangGraph。**
如果我用框架，我能讲的是「我怎么配置框架」；手写之后，我能讲的是「loop 的每一步在干什么、框架替我做了什么、在哪会坑我」。面试官会追问后者。

**2. 状态外置到 SQLite，而不是留在内存。**
只要 messages 还在内存里，一次重启就归零。checkpoint 必须发生在下一次模型调用之前，而不是整个任务结束之后。

**3. 策略拒绝是 observation，不是 exception。**
Agent 需要看到「你被拒绝了，原因是 X」，才能换一种做法。抛异常只会让整个 run 挂掉，而且模型永远学不会边界。

**4. 上下文压缩按 turn 分组。**
OpenAI 的 tool 消息必须跟在带 <code>tool_call_id</code> 的 assistant 消息后面。按消息条数裁剪，很容易切出一个孤儿 tool result，请求直接 400。这里按「assistant + 它的全部 tool results」为一组来丢。

**5. 评测里必须有一个会失败的模型。**
只有 oracle 的评测没有意义。仓库里有 <code>lazy</code>（什么都不做就宣布完成）和 <code>blind</code>（不读、不测，凭记忆打一个错补丁），grader 必须能把它们判失败。否则你的 eval 只是在自我表扬。

**6. 所有工具结果都截断，所有写操作都过 policy。**
上下文是稀缺资源；权限是最后一道闸。两件事都不能交给 prompt 自觉。

---

## 实测结果

环境：Python 3.12.14，Windows 11；模型侧使用 deepseek-flash（thinking=disabled）与离线 scripted 模型。

| 实验 | 结果 |
|---|---|
| 离线 demo | 6 步完成，5 次工具调用，tokens ≈1.8k / 24，测试 PASS |
| 硬杀恢复 | 第 3 步后 <code>os._exit(137)</code>，resume 后继续到第 6 步，测试 PASS，消息数 11 与未崩溃时一致 |
| 单测 | 106 个核心测试（+ 3 个 Lab）全部通过（含 HTTP 客户端、崩溃恢复两个集成测试） |
| 评测 | oracle pass@1 = 1.00；lazy = 0.00；blind = 0.00 |
| 真实链路（mock 端点） | model-check PASS；run 3 步完成 read → patch → 验证；workspace 测试 PASS |
| 真实模型（deepseek-flash） | model-check PASS（793ms）；单任务 6 步 / 7 次工具调用 / 7268→375 tokens / 约 $0.0026；easy 3 任务、hard 8 任务均 pass@1 = 1.00 |
| MCP + 真实模型 | 5 步、8 次 MCP 工具调用、12,573→1,020 tokens、$0.005；输出完整的告警调查报告 |
| 告警调查 Harness | 单案 4 步、$0.0048；6 案评测 decision accuracy 1.00，平均 4.17 步、11.5k tokens |
| 人工复核 + ROI | pending → approved，最终 case 带 reviewer/note；1000 案/月净省约 ¥99,960 |
| 复核 Webhook | HTTP 审批：pending → approved，reviewer=web-analyst，median 0.28 min |
| OTel + 成本预算 | 单 run 导出 16 spans / traceId 32；$0.0001 预算在 1 步内停止，未执行工具 |
| CI 评测门禁 | oracle 1.00 通过（exit 0）；blind 0.00 失败（exit 1），结果写入 GitHub Job Summary |
| 上下文缓存 | 76% hit；单案 $0.00165 vs 无缓存 $0.00361，省 54% |

评测明细（k=2，3 个任务；数字来自一次实测，耗时会随机器变化）：

~~~text
model          pass@1   pass@k  runs  avg_steps  avg_tokens
oracle           1.00     1.00     6        6.0      ≈1.9k
lazy             0.00     0.00     6        1.0       158.3
blind            0.00     0.00     6        2.0       325.3
~~~

blind 的失败不是靠人看出来的，是 grader 跑测试跑出来的：

~~~text
FAIL: test_subtract
AssertionError: -2 != 2
~~~

---

## 故障模式与对策

| 失败模式 | 本仓库的处理 | 在哪 |
|---|---|---|
| 上下文丢失 / 膨胀 | 预算 + turn 分组 + 工具结果裁剪 + 旧步骤摘要 | <code>context.py</code> |
| 工具误用 | JSON-Schema 校验 + 结构化错误码 + 可用工具列表 | <code>tools.py</code> |
| 死循环 | <code>max_steps</code> 强制终止，状态标记 <code>max_steps</code> | <code>loop.py</code> |
| 虚标完成 | 评测用真实测试做 grader，不信 final answer | <code>eval.py</code> |
| 越权写入 / 执行 | 路径沙箱 + 命令白名单 + 审批门 + 审计 | <code>policy.py</code> |
| 进程崩溃 | 每步 checkpoint，SQLite 恢复，消息数与未崩溃一致 | <code>state.py</code> |
| 无法定位问题 | 每一步都有 span：tokens、耗时、决策、错误码 | <code>trace.py</code> |
| 模型/供应商锁定 | 只依赖一个 <code>LLMClient</code> 协议 | <code>llm.py</code> |

---

## 接真实模型（DeepSeek）

任何 OpenAI 兼容的 <code>/chat/completions</code> 端点都可以，但仓库默认走 DeepSeek：国内访问稳定、支持 tool calls、按 token 计费便宜。DeepSeek 当前的模型名是 <code>deepseek-flash</code> / <code>deepseek-v4-pro</code>；**老教程里的 <code>deepseek-chat</code> 已不在官方模型列表中**，请直接换新的。

### 1. 拿 key 并写进 .env

去 https://platform.deepseek.com/api_keys 创建，然后：

~~~bash
cp .env.example .env
# 编辑 .env，填入 DEEPSEEK_API_KEY=sk-...
~~~

<code>.env</code> 已在 <code>.gitignore</code> 里，不会被提交。

### 2. 先验通路，不要直接改仓库

~~~bash
python -m harness doctor        # 看解析出来的 provider / model / key 是否存在
python -m harness model-check   # 真的发一次请求，并要求模型调用 ping 工具
~~~

<code>model-check</code> 的输出形如（数字随网络变化）：

~~~text
provider : deepseek
base_url : https://api.deepseek.com
model    : deepseek-flash
api_key  : sk-1...9abc
thinking : disabled

latency  : 1840 ms
tokens   : in=612 out=48
finish   : tool_calls
tool_call: ping({"value": 42})

RESULT: PASS - the endpoint is reachable and tool calling works
~~~

它验证三件事：key 有效、模型可达、**这个模型真的会调用工具**。如果只连通但不调用工具，会返回 WARN 而不是 PASS。

### 3. 跑一个真实任务

~~~bash
python -m harness run "修复失败的测试并验证" --workspace .\your-repo --ask
~~~

默认就是 <code>--ask</code>：每一次写入/执行前都会停下来问你；只有显式加 <code>--yes</code> 才自动批准，且只应在隔离的仓库里用。每一步都会写入 SQLite，中断后可以 <code>resume</code>。

### 模型与 thinking

| 配置 | 说明 |
|---|---|
| <code>deepseek-flash</code> | 默认。便宜、快、支持 tool calls，适合日常 agent loop |
| <code>deepseek-v4-pro</code> | 更强更贵，适合难任务 |
| <code>HARNESS_THINKING=disabled</code> | 关闭思考，更快更省，适合紧凑的工具循环 |
| <code>HARNESS_THINKING=enabled</code> | 开启思考，适合复杂规划 |
| <code>HARNESS_THINKING=auto</code> | 不传参数，跟服务端默认值（当前默认开启） |

两个 DeepSeek 特有的坑已经处理：

- **thinking 模式下 temperature 无效**，所以开启 thinking 时客户端不会发送 temperature；
- **带 tools 时，历史 assistant 的 <code>reasoning_content</code> 需要回传**，harness 会把它存在消息里并在后续请求带上（OpenAI 等其他 provider 不会带，避免字段不兼容）。

### 成本

按 1M tokens 计费。deepseek-flash 的峰值价约为输入 $0.30、输出 $1.20，非峰值减半（2026-12 官网，实际以账单为准）。trace 里的 cost 只是估算，可用 <code>HARNESS_PRICE_IN</code> / <code>HARNESS_PRICE_OUT</code> 覆盖。

### 已验证到什么程度

2026-12-01 用 <code>deepseek-flash</code>（thinking=disabled）实测：

| 项目 | 结果 |
|---|---|
| <code>model-check</code> | PASS，793 ms，310 / 36 tokens，返回 <code>ping({"value": 42})</code> |
| 真实修复任务 | 6 步、7 次工具调用、7268 / 375 tokens、约 $0.0026、6.1 s LLM 时间，测试 PASS |
| 3 任务评测 | pass@1 = 1.00，平均 6.33 步、7534 tokens |

真实任务的 trace 全程可查：<code>dir → read → run_tests → replace → run_tests → final</code>。这三个 easy 任务偏简单（单文件、单 bug），3/3 只能说明链路通了，不能说明模型强；所以下面又加了一组多文件任务。

跑同一套评测：

~~~bash
python -m harness eval --live --models deepseek --k 1
~~~

### 更硬的评测：8 个多文件任务

| 任务 | 约束 |
|---|---|
| <code>rename_line_total</code> | 改签名，5 个文件 6 个调用点 |
| <code>move_slugify</code> | 新建模块、迁移函数、改 2 处 import |
| <code>two_bugs</code> | 两个文件两个 bug |
| <code>rename_wide</code> | 9 个 service 文件，漏一个全挂 |
| <code>compat_get</code> | 加参数但不能破坏 <code>get(url, 2)</code> 的位置参数 |
| <code>minimal_fix</code> | 改动行数 ≤ 6，禁止重写文件 |
| <code>add_regression_test</code> | 必须新增一个在原始 buggy 代码上会失败的测试 |
| <code>large_file_bug</code> | 文件 64 KB，bug 在末尾，必须分页读取 |

除了跑测试，还有四个结构化检查：

- **existing_tests_unchanged**：改测试直接判失败；
- **behavior_probe**：跑一段独立断言，专门验证向后兼容；
- **minimal_diff<=6**：diff 行数超预算判失败；
- **regression_test_required**：把源码还原成 buggy 版本，新测试必须在那里失败。

<code>deepseek-flash</code> 的结果：**8/8，平均 6.5 步、13.5k tokens、$0.0376**。

### 第一个真实失败样本（已修复）

第一次跑 <code>large_file_bug</code>：**0/1，16 步打满，38,230 tokens，$0.0124**。

trace 里它 7 次 <code>search_text</code> + 4 次 <code>read_file</code>，永远拿不到 <code>compute_total</code> 的函数体：

~~~text
step 1  search_text "def compute_total"   -> 命中行号
step 2  read_file big.py                  -> 只返回前 200 行
step 5  search_text "def compute_total"   -> 还是只有行号
step 8  read_file big.py                  -> 同样的前 200 行
...
step 16 search_text "discount"            -> max_steps
~~~

根因不在模型，在工具：<code>read_file</code> 一次只返回前 200 行 / 8k 字符，而且**没有行号范围参数**；<code>search_text</code> 只给匹配行，不给函数体。模型知道 bug 在第 2810 行，却读不到那里。

修复：给 <code>read_file</code> 加 <code>start_line</code> / <code>end_line</code>，截断时明确告诉模型"下面还有 N 行、用 start_line/end_line 翻页"。

修复后同一个任务：**1/1，7 步，11,030 tokens，$0.0037**——步数降 56%，token 降 71%。trace 里它先 search 拿到行号，再 <code>read_file(start_line=2790, end_line=2830)</code>，一次就看到了函数体。

这就是"真实失败样本 → 定位 → 改 harness → 复测"的完整闭环。

## MCP：把真实系统接进来

前面的工具都是本地的文件操作。MCP 让 agent 调用**另一个进程**提供的工具——可以是链上查询、工单系统、对账服务，也可以是别人写好的 MCP server。

仓库里实现了一个最小但完整的 MCP 栈：

- **协议**：JSON-RPC 2.0 over stdio，一行一个 JSON，协议版本 2024-11-05；
- **能力**：只实现 tools（list / call），够用且不臃肿；
- **客户端**：子进程 + 读线程 + 请求队列，支持超时、服务退出、错误映射；
- **服务端**：<code>harness/mcp/server.py</code> + 一个只读的链上金融数据集。

### 服务端：5 个只读工具

~~~bash
python -m harness.mcp.server --data examples/chain_data/alerts.json
~~~

| 工具 | 用途 |
|---|---|
| <code>list_alerts</code> | 按状态/严重级别列出合规告警 |
| <code>get_alert</code> | 取一条告警 + 交易 + 账户证据 |
| <code>get_transaction</code> | 按 hash 查交易 |
| <code>search_transactions</code> | 按账户/金额搜转账 |
| <code>account_profile</code> | 账户聚合：进出账、告警历史 |

数据集是合成的，但结构是真实的：账户、转账、告警、规则、严重级别。

### 客户端：先看有什么工具

~~~bash
python -m harness mcp tools --server "python -m harness.mcp.server --data examples/chain_data/alerts.json"
~~~

~~~text
server  : chain-data (protocol 2024-11-05)
tools   : 5
  list_alerts                read   List compliance alerts...
  get_alert                  read   Get one alert with its transaction...
~~~

### 接进 agent loop

~~~bash
python -m harness run "调查 open 告警，挑最严重的一条并给出证据" --workspace .\scratch --ask --mcp "python -m harness.mcp.server --data examples/chain_data/alerts.json"
~~~

MCP 工具会被注册成 <code>mcp_list_alerts</code>、<code>mcp_get_alert</code> 这样的名字，和本地工具走**同一条** policy / trace / audit 链路：

- <code>annotations.readOnlyHint = true</code> → 按只读处理，不需要审批；
- <code>readOnlyHint = false</code> → 按写操作处理，走审批门；
- 每次调用都有 span 和 audit 记录，和本地工具没有区别。

### 真实模型 + MCP 的实测

任务：调查 open 告警，挑最严重的一条，给出交易、账户和可疑理由。

~~~text
status : done   steps: 5
tools  : 8 calls, 0 denials
tokens : in=12573 out=1020
cost   : $0.0050
~~~

工具的调用分布：

~~~text
mcp_list_alerts           1
mcp_get_alert             2
mcp_account_profile       3
mcp_search_transactions   1
mcp_get_transaction       1
~~~

最终输出不是“我查了一下”，而是一份带证据链的报告：两个 high 告警通过同一个高风险钱包关联、30,000 USDT 正好卡在报告阈值、17 分钟内完成资金过账、以及 round-trip 告警的关联分析。

### 边界

- **服务端默认只读。** 没有转账、改告警、删数据的工具。这是故意的：调查型 agent 不应该有账本写权限。
- **MCP 不是沙箱。** 服务端自己的权限就是它的边界；客户端只负责把 readOnlyHint 映射成 policy 风险级别。
- **没有认证。** stdio + 子进程意味着信任本地进程。接远程 MCP 需要加 token / mTLS。
- **resume 暂不支持重新挂 MCP。** 中断的 run 恢复时需要手动带上同样的 <code>--mcp</code>，目前还没做。

---

## 旗舰：把一条告警调查 SOP 做成 Harness

这是 16 周计划里 P3 的落地版：不是"做个聊天机器人"，而是把一条真实业务流程变成有边界的系统。

~~~text
alert_id
   │
   ▼
MCP 只读工具（告警 / 交易 / 账户 / 关联搜索）
   │
   ▼
调查 Agent（固定 SOP + 决策 rubric）
   │
   ├─ submit_case（结构化 JSON，唯一出口）
   │      │
   │      ▼
   │   policy：写操作 → 人工审批
   ▼
case 文件 + trace + audit
~~~

### 跑一条

~~~bash
python -m harness investigate alert_002 --yes
~~~

~~~text
status : done   steps: 4
tokens : in=10603 out=1336
cost   : $0.0048
~~~

输出是一份符合 schema 的 case：decision、severity、6 条带真实 hash/id 的证据、rationale、confidence。写文件走 policy 的写审批，审批记录进 audit。

### 业务规则写进 SOP，不是留给模型发挥

<code>docs/alert-triage-sop.md</code> 里是可执行的决策 rubric：

| 顺序 | 条件 | 结论 |
|---|---|---|
| 1 | 告警已关闭 | close（只有告警时间之后的新交易才能重开） |
| 2 | 证据确认高风险模式 | escalate |
| 3 | 证据不足以确认或排除 | needs_info（写明缺什么） |
| 4 | 其他 | close |

这张表就是 system prompt。规则由业务方定义，模型负责取证和执行。

### 评测：3/6 → 5/6 → 6/6

6 条带标注的告警，同一模型、同一套工具，只改 SOP：

| 版本 | 改了什么 | decision accuracy |
|---|---|---|
| v1 | 没有 rubric，模型自由判断 | 0.50（3/6） |
| v2 | 加入 rubric + "closed 不重开" | 0.83（5/6） |
| v3 | 明确"触发告警的那笔交易不算新活动" | **1.00（6/6）** |

v3 的 6 案总成本 $0.0267，平均 4.17 步、11.5k tokens。

三次提升没有换模型、没有改代码，改的是**业务规则的可执行性**。这是我认为 Harness 工程在业务域最值钱的地方：模型能力不变，系统把它的判断约束到业务能接受的边界内。

### 约束

- <code>submit_case</code> 是唯一出口，schema 不通过就重来；
- 证据至少 2 条，必须是工具返回的真实 hash / id；
- case 落盘是写操作，必须过审批；
- 工具全部只读，Agent 不能改账本或告警状态；
- 每次运行都有 trace 和 audit，可回放。

### 面试怎么讲

不要说"我做了个 Agent 能查告警"。要说：

> 我把一条人工调查 SOP 拆成 5 个只读工具、1 个结构化出口和 4 条决策规则，用 6 条带标注的案例做评测。第一版准确率 50%，问题不是模型，是"已关闭告警该不该重开"这条规则没有写进 SOP；补上后 83%，再明确"触发交易不算新活动"后 100%。整个迭代没有换模型。

## 人工复核与 ROI

Agent 升级不等于结案。decision 是 escalate 的 case 进队列，人工决定 approve / reject / modify，通过后才写最终文件。

~~~bash
python -m harness investigate alert_001 --review queue
python -m harness review list
python -m harness review show <case_id>
python -m harness review decide <case_id> --action approve --reviewer analyst --note "证据链完整，升级 AML"
python -m harness review metrics
python -m harness review roi --manual-minutes 25 --review-minutes 5 --hourly-rate 300 --volume 1000
~~~

### 实测流程

~~~text
case-20261201-091443-91qm  alert_001  escalate  pending   $0.0049
        │
        ├─ review decide --action approve --reviewer analyst
        ▼
approved  → cases/alert_001.json（带 review.status / reviewer / note）
~~~

metrics：

~~~json
{
  "total": 1,
  "pending": 0,
  "approved": 1,
  "approval_rate": 1.0,
  "median_review_minutes": 0.08,
  "avg_agent_cost_usd": 0.004869,
  "avg_steps": 4.0
}
~~~

0.08 分钟是因为 demo 里秒级点掉了，**不代表真实人工复核时长**。真实值需要接工单系统后测。

### ROI

| 项目 | 单案 |
|---|---|
| 人工全流程（25 分钟 × ¥300/h） | ¥125.00 |
| Agent（$0.0049 × 7.2） | ¥0.04 |
| 人工复核（5 分钟 × ¥300/h） | ¥25.00 |
| **净节省** | **¥99.96** |
| 1000 案/月 | **¥99,960** |

其中“复核 5 分钟”是假设，不是实测。这也是下一步最该采集的数据：真实复核时长、采纳率、驳回原因分布。

### 约束

- reject 不删 case，保留供审计，并写入 review note；
- 只有 approve / modify 才写最终文件；
- 每次决策记录 reviewer、时间、note；
- 队列指标包括 pending 深度、采纳率、复核时长中位数。

## 接工单系统：review webhook

CLI 的 <code>review decide</code> 只是 fallback。真实团队不会让人 SSH 到服务器敲命令，所以加了一个 HTTP 服务，把审批接到飞书卡片 / Jira automation / 内部工单。

~~~bash
python -m harness review serve --root .harness --port 8765 --token dev-token --feishu-token ft-...
~~~

### 端点

| 方法 | 路径 | 认证 | 用途 |
|---|---|---|---|
| GET | <code>/health</code> | 无 | 探活 |
| GET | <code>/metrics</code> | Bearer | 队列指标 |
| GET | <code>/queue?status=pending</code> | Bearer | 待办列表 |
| GET | <code>/items/&lt;id&gt;</code> | Bearer | case 详情 |
| POST | <code>/decide</code> | Bearer | approve / reject / modify |
| POST | <code>/webhooks/feishu</code> | Feishu token | URL 验证 + 卡片回调 |

### 实测

~~~text
investigate alert_003 --review queue
  → pending, 5 步, $0.005657

POST /decide {"action":"approve","reviewer":"web-analyst"}
  → approved

GET /metrics
  → median_review_minutes 0.28, approval_rate 1.0
~~~

最终 case 里带上了 <code>review.reviewer = web-analyst</code> 和审批备注。

### Feishu 适配

- <code>type=url_verification</code> → 原样回 <code>challenge</code>；
- 卡片按钮回调 → 读 <code>action.value.item_id</code> / <code>action.value.action</code>，走同一个 <code>decide()</code>；
- 可选 <code>--feishu-token</code> 校验回调来源。

### 安全边界

- API 用 Bearer token（共享密钥，不是 OAuth）；
- <code>/health</code> 之外都要 token；
- Feishu 回调用 verification token；
- 生产环境还应该加：内网/网关、mTLS、审计日志、token 轮换。

现在“人工复核时长”终于可以从 webhook 的 <code>created_at → decided_at</code> 真实采集，而不是继续拍 5 分钟。

## 可观测性：OTel + 成本预算 + HTML 报告

### OTLP 导出

~~~bash
python -m harness trace <run_id> --otel .harness/otel.json
~~~

~~~text
otlp : .../otel.json (16 spans)
~~~

输出是标准 OTLP/JSON：<code>resourceSpans → scopeSpans → spans</code>，traceId 32 位，root span 是 <code>agent run</code>，LLM / tool / deny / compact 都是子 span。可以丢给支持 OTLP/JSON 的 collector（Jaeger、Tempo 等）看时间线。

### 成本预算

~~~bash
python -m harness investigate alert_005 --max-cost 0.0001
~~~

~~~text
status : budget_exceeded   steps: 1
tokens : in=1307 out=53
cost   : $0.000456
review : (none)
no case submitted
~~~

预算在每次模型调用**之后**检查，所以最后一次调用可能超过阈值（这里是 $0.000456 vs $0.0001），但不会继续执行工具或提交 case。想要严格上限，需要在调用前估算 token，或者直接用 provider 的配额。

### HTML 报告

~~~bash
python -m harness report <run_id> --out .harness/report.html
~~~

自包含 HTML（无 JS、无外部资源，约 8.5 KB）：状态卡片、逐步时间线、工具调用参数、最终答案。可以直接贴进工单或面试时打开。

## CI 评测门禁

评测不只是一个报告，它应该能卡住合并。

~~~bash
python -m harness eval --k 1 --models oracle,blind \
  --gate-model oracle --min-accuracy 1.0 --max-cost 0.01
~~~

~~~text
gate model : oracle
accuracy   : 1.00 (min 1.00)
cost       : USD 0.0000 (max 0.0100)
GATE       : PASS
~~~

把 gate 换成 blind，命令会以 exit code 1 结束：

~~~text
gate model : blind
accuracy   : 0.00 (min 0.50)
GATE       : FAIL
  - accuracy 0.00 < required 0.50
~~~

### GitHub Actions

- <code>.github/workflows/ci.yml</code>：每次 push / PR 跑单测、离线 demo、离线 eval + gate；失败直接红。
- 结果自动写进 <code>GITHUB_STEP_SUMMARY</code>，Actions 页面能看到 Markdown 表格。
- <code>.github/workflows/live-eval.yml</code>：手动触发，需要仓库 Secrets 里配 <code>DEEPSEEK_API_KEY</code>；跑 easy suite，门槛 accuracy ≥ 0.90、cost ≤ $0.05。

### 设计取舍

- gate 只对**指定模型**生效，避免 oracle 和 blind 混在一起时误伤；
- accuracy 和 cost 是两个独立阈值，任一不满足都失败；
- 阈值由调用方传，不写死在代码里——不同团队的容忍度不一样；
- 没有接 GitHub Checks API，先用 exit code + summary，够用。

## 上下文缓存：76% 命中，成本减半

DeepSeek 会自动做前缀缓存，但 API 返回的 <code>prompt_cache_hit_tokens</code> / <code>prompt_cache_miss_tokens</code> 以前被我们忽略了——所有 input 都按 cache miss 计价，成本被高估了将近一倍。

现在 usage 解析、计价、trace、HTML 报告都区分 hit 和 miss。

实测 alert_006：

~~~text
steps     : 4
tokens in : 8674   (hit 6656 / miss 2018, 77%)
tokens out: 839
cost      : $0.001651
~~~

同一组 token 如果全部按 miss 计：

~~~text
8674 / 1M * $0.30 + 839 / 1M * $1.20 = $0.003609
~~~

**实际省了 54%。** 命中率高是因为 system prompt、5 个 MCP 工具 schema 和前面的消息构成稳定前缀，后续 step 直接复用。

### 配置

| 变量 | 含义 | DeepSeek 默认 |
|---|---|---|
| <code>HARNESS_PRICE_IN</code> | cache miss 输入价 / 1M | 0.30 |
| <code>HARNESS_PRICE_CACHE_HIT</code> | cache hit 输入价 / 1M | 0.006 |
| <code>HARNESS_PRICE_OUT</code> | 输出价 / 1M | 1.20 |

价格只是估算，真正账单以 provider 为准。trace 里每个 LLM span 都有 <code>cache_hit_tokens</code> / <code>cache_miss_tokens</code>，HTML 报告也加了命中率卡片。

### 这为什么重要

成本预算（<code>--max-cost</code>）现在按真实缓存价格计算。如果继续用“全 miss”计价，预算会比实际更早触发，或者反过来低估节省——两种都会让成本决策失真。

## 目录结构

~~~text
agent-harness-lab/
├── harness/
│   ├── loop.py          # 循环与终止条件
│   ├── tools.py         # 工具注册、校验、执行、截断
│   ├── context.py       # 上下文预算与压缩
│   ├── policy.py        # 权限、审批、审计
│   ├── state.py         # SQLite checkpoint
│   ├── trace.py         # JSONL span
│   ├── llm.py           # OpenAI 兼容客户端（DeepSeek / OpenAI）
│   ├── config.py        # provider 预设、.env 解析、密钥解析
│   ├── mcp/             # MCP client + server + 链上只读工具
│   ├── investigate.py   # 告警调查 harness：SOP、submit_case、领域评测
│   ├── review.py        # 人工复核队列、指标、ROI
│   ├── review_webhook.py # HTTP 审批 + Feishu 回调
│   ├── telemetry.py     # OTLP/JSON 导出
│   ├── report.py        # 单 run HTML 报告
│   ├── scripted.py      # 离线确定性模型（oracle/lazy/blind）
│   ├── eval.py          # 任务集、grader、pass@k
│   ├── schema.py        # 最小 JSON-Schema 校验
│   ├── types.py         # 数据类型
│   └── cli.py           # 命令行
├── examples/broken_calc/ # demo 用的坏仓库
├── examples/chain_data/  # MCP demo 数据集
├── docs/
│   ├── architecture.md  # 组件、数据流、不变量
│   ├── code-tour.md     # 10 个跟读站点
│   ├── study-plan.md    # 7 天学习计划
│   ├── tour-answers.md  # 导览参考答案
│   ├── design.md        # 设计取舍
│   └── alert-triage-sop.md # 业务 SOP 与决策 rubric
├── labs/                # 3 个动手练习（默认失败）
├── tests/               # 106 个核心测试（+ 3 个 Lab）
└── .github/workflows/
    ├── ci.yml
    └── live-eval.yml
~~~

---

## 路线图

按 16 周计划推进，当前是 **v1.2（+ 架构文档 / 代码导览 / 动手 Lab）**：

- [x] agent loop + 工具 + 上下文 + 状态 + 权限 + trace + eval
- [x] 崩溃恢复（硬杀 + resume）
- [x] 离线评测（oracle / lazy / blind）
- [x] 接真实模型：DeepSeek 预设 + 工具调用 + reasoning 回传 + model-check
- [x] live eval：同一套 grader 跑真实模型，输出 pass@1 / 步数 / tokens / 成本
- [x] 多文件 hard suite + search_text 工具 + 测试目录写保护
- [x] 结构化 grader：最小 diff / 向后兼容 / 回归测试 / 测试不可改
- [x] 大文件分页读取（由真实失败样本驱动）
- [x] 告警调查旗舰：SOP → 工具 → 结构化 case → 审批 → 带标注评测
- [x] 人工复核队列：pending / approved / rejected / modified + 复核时长 + ROI
- [x] HTTP Webhook：/decide + /queue + /metrics + Feishu 卡片回调
- [x] 可观测性：OTLP/JSON 导出 + 单 run HTML 报告 + 成本预算
- [x] 缓存感知计费：hit/miss 分开计费，trace 与报告展示命中率
- [x] 可学习性：architecture / code-tour / study-plan / 3 个 Lab
- [x] W2：MCP server / client，把真实系统接进来（stdio + tools 能力）
- [ ] W3：向量检索 + 长记忆，替换当前的启发式摘要
- [x] W5：eval 接入 CI，作为合并门禁（阈值 + exit code + Job Summary）
- [ ] W6：OpenTelemetry 导出 + 成本看板
- [ ] W7：supervisor / worker / judge 多 Agent 对比实验
- [ ] Web UI：trace 回放与单步执行

---

## 局限（诚实版）

- **单进程、单 Agent。** 没有并发编排，没有分布式调度。
- **沙箱是路径级的，不是 OS 级的。** 生产环境应该用容器 / microVM / gVisor，这里只做最小可用。
- **token 估算是启发式的。** CJK 按 1 token、其他按 0.25 token 估算，接真实模型后应换成官方 tokenizer。
- **scripted 模型不是 LLM。** 它们只用于验证 harness 行为，不能用来评估模型能力。
- **没有原生 Anthropic Messages API 客户端。** 走 OpenAI 兼容网关，或者自己实现一个 <code>LLMClient</code>。
- **审批是同步的。** 真实系统里应该是异步工单 + 超时。

---

## 这个项目证明了什么

如果我是面试官，我会从这三个角度看这个仓库：

1. **你知不知道 Harness 的边界。** 七个部件各自负责什么、在哪一层拦什么问题，代码里写得出来。
2. **你会不会做故障注入。** 崩溃恢复、策略拒绝、虚标完成，都有可复现的实验，不是口头承诺。
3. **你有没有评测意识。** 不是「我觉得它变好了」，而是 pass@1 / pass@k / 失败样本。

---

## License

MIT
