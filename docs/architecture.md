# 架构

这份文档回答一个问题：**这个仓库为什么长这样。**

不是 API 手册，也不是教程。它描述组件边界、数据流、不变量和取舍。读完之后，你应该能白板上画出这个系统，并解释每个部件为什么存在。

---

## 1. 它解决什么问题

一个 LLM 本身只会“生成文本”。要让它稳定地完成一件事，需要把它放进一套工程系统里：

- 给它任务边界和工具；
- 管理它能看到什么上下文；
- 保存它的状态，崩溃能恢复；
- 限制它能做什么，危险动作要审批；
- 记录它做了什么，失败能定位；
- 用评测判断改动是变好还是变坏。

这套系统就是 Harness。模型负责“会不会”，Harness 负责“能不能稳定、安全、可回滚地上生产”。

---

## 2. 组件

~~~text
                    ┌──────────────────────────────┐
   task ───────────▶│        ContextBuilder        │
                    │ system + task + summary      │
                    │ + recent turns, budget       │
                    └──────────────┬───────────────┘
                                   │ messages
                                   ▼
                    ┌──────────────────────────────┐
                    │          AgentLoop           │
                    │ build → ask → act → observe  │
                    │      → checkpoint            │
                    └───────┬──────────────┬───────┘
                            │              │
                  tool calls│              │final
                            ▼              ▼
                    ┌──────────────┐  ┌──────────────┐
                    │    Policy    │  │   RunStore   │
                    │ allow/ask/deny│ │    SQLite    │
                    └──────┬───────┘  └──────────────┘
                           ▼
                    ┌──────────────┐      ┌──────────────┐
                    │ ToolRegistry │─────▶│  workspace   │
                    │ schema/timeout│      │  + MCP proc  │
                    └──────┬───────┘      └──────────────┘
                           ▼
                    ┌──────────────┐
                    │    Tracer    │  JSONL → OTLP / HTML
                    └──────────────┘
~~~

七个部件，每个都能单独测试：

| 部件 | 文件 | 一句话 |
|---|---|---|
| Loop | <code>harness/loop.py</code> | 一次迭代怎么走、什么时候停 |
| Tools | <code>harness/tools.py</code> | 参数校验、超时、结果截断 |
| Context | <code>harness/context.py</code> | 模型能看到什么 |
| State | <code>harness/state.py</code> | 崩溃后从哪继续 |
| Policy | <code>harness/policy.py</code> | 什么能做、什么要人批 |
| Trace | <code>harness/trace.py</code> | 出了事怎么查 |
| Eval | <code>harness/eval.py</code> | 怎么证明改动没变坏 |

---

## 3. 一次 step 的数据流

以“读文件 → 改文件 → 跑测试”为例：

1. <code>AgentLoop.run</code> 调 <code>ContextBuilder.build(task, messages)</code>。
2. Builder 保留 system + task + 最近几个完整 turn，旧 turn 压成摘要，工具结果截断。
3. 调 <code>LLM.complete(messages, tools)</code>，拿回 <code>tool_calls</code> 或 <code>final</code>。
4. 对每个 tool call：
   - <code>Policy.decide</code>：allow / approval / deny；
   - deny 或审批拒绝 → 生成 <code>policy_denied</code> 的 observation，模型能看到；
   - allow → <code>ToolRegistry.call</code>，参数先过 JSON Schema，再执行、截断、返回。
5. 把 assistant 消息和 tool 结果写回 <code>state.messages</code>。
6. <code>RunStore.save(state)</code> 落盘，<code>Tracer.emit</code> 记录 span。
7. 如果命中 terminal tool（如 <code>submit_case</code>）或 <code>final</code>，结束；否则进入下一 step。

停止条件只有四个：final、terminal tool、max_steps、budget_exceeded。

---

## 4. 状态与恢复

状态全部外置在 SQLite：

~~~text
runs(run_id, task, status, step, state_json, created_at, updated_at)
~~~

<code>state_json</code> 里是完整的 messages、workspace、meta。每个 step 结束前必须 save。

恢复流程：

~~~text
load(run_id) → status=running, step=N
从 N+1 继续，messages 原样恢复
scripted 模型的“第几步”由 assistant 消息数量推导，不依赖进程内计数器
~~~

这带来一个约束：**计划必须幂等，或者能从历史推导。** 依赖隐藏内存状态的 agent 无法恢复。

---

## 5. 业务 Harness

告警调查是同一个内核的第二个场景：

~~~text
alert_id
  → MCP 只读工具（告警/交易/账户）
  → Investigator（固定 SOP + 决策 rubric）
  → submit_case（schema 校验，terminal tool）
  → ReviewQueue（pending → approved/rejected）
  → ReviewWebhook（HTTP / Feishu 回调）
~~~

它复用了 loop、policy、trace、eval，只新增三样东西：

- <code>harness/mcp/</code>：把外部系统包成工具；
- <code>harness/investigate.py</code>：SOP、case schema、领域评测；
- <code>harness/review*.py</code>：人工队列与审批入口。

**这就是 Harness 的可迁移性：换业务只换工具和规则，不换内核。**

---

## 6. 数据模型

| 存储 | 位置 | 内容 |
|---|---|---|
| Run state | <code>.harness/runs.db</code> | task、messages、step、workspace、cost |
| Trace | <code>.harness/trace.jsonl</code> | llm/tool/deny/compact/checkpoint span |
| Audit | <code>.harness/audit.jsonl</code> | 每次工具调用的决策与结果 |
| Review | <code>.harness/review.db</code> | pending/approved/rejected、reviewer、时长 |
| Case | <code>workspace/cases/</code> | 结构化调查结论 |

---

## 7. 五条不变量

1. **每个 step 先 checkpoint，再进入下一次模型调用。**
2. **tool 消息永远跟在它对应的 assistant 消息后面。** 压缩按 turn 分组就是为了守住这条。
3. **策略拒绝是 observation，不是异常。** 模型要能看到拒绝并换路。
4. **run 一定有终止条件。** max_steps 是硬约束，不靠模型自觉。
5. **写操作必须过 policy。** 工具自己不做权限判断，避免两套规则。

---

## 8. 扩展点

| 想加什么 | 改哪里 | 参考 |
|---|---|---|
| 新工具 | <code>tools.build_default_tools</code> 或 MCP server | <code>labs/lab1_tool</code> |
| 新权限规则 | 继承 <code>Policy</code>，覆盖 <code>decide</code> | <code>labs/lab2_policy</code> |
| 新指标 | <code>ReviewQueue.metrics</code> / <code>Tracer.summary</code> | <code>labs/lab3_metric</code> |
| 新模型 | <code>config.PRESETS</code> + 一个兼容客户端 | <code>llm.py</code> |
| 新评测任务 | <code>eval.EvalTask</code> | <code>eval.py</code> |
| 新业务 SOP | <code>investigate.INVESTIGATOR_PROMPT</code> + 工具 | <code>docs/alert-triage-sop.md</code> |

---

## 9. 失败模式

| 失败 | 表现 | 本仓库的对策 |
|---|---|---|
| 上下文丢失 | 忘记早期约束 | 预算 + turn 分组 + 摘要 |
| 工具误用 | 参数错、循环重试 | schema + 结构化错误码 |
| 虚标完成 | 说“做完了”但没验证 | eval grader 跑测试 |
| 死循环 | 一直调同一个工具 | max_steps |
| 越权 | 写工作区外/敏感文件 | 路径沙箱 + policy |
| 崩溃 | 进程被杀，任务归零 | checkpoint + resume |
| 成本失控 | token 烧穿 | budget + cache 计价 |
| 无法定位 | 出了事没记录 | trace + audit + OTLP |

---

## 10. 代码地图

~~~text
harness/
  loop.py          循环、终止、预算
  context.py       上下文预算、压缩
  tools.py         工具注册、校验、执行
  policy.py        权限、审批、审计
  state.py         SQLite checkpoint
  trace.py         JSONL span 与汇总
  llm.py           OpenAI 兼容客户端、缓存用量
  config.py        provider 预设、.env
  eval.py          任务集、grader、gate
  mcp/             MCP client/server + 链上工具
  investigate.py   告警 SOP、submit_case、领域评测
  review.py        人工队列、指标、ROI
  review_webhook.py HTTP 审批
  telemetry.py     OTLP 导出
  report.py        HTML 报告
  cli.py           命令行入口
~~~

---

## 接下来读什么

- 想跟读代码：<code>docs/code-tour.md</code>
- 想动手：<code>labs/README.md</code>
- 想知道每天学什么：<code>docs/study-plan.md</code>
