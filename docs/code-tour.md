# 代码导览：10 个站点

不要从头到尾读代码。按下面的顺序，每个站点只做三件事：**打开一个文件、跑一条命令、回答几个问题**。

每个站点 20–30 分钟。卡住就看 <code>docs/tour-answers.md</code>，但先自己答。

---

## 站点 1：一次 loop 迭代

**打开**：<code>harness/loop.py</code>，找 <code>AgentLoop.run</code>。

**跑**：

~~~bash
python -m harness demo --yes
python -m harness trace <run_id> --tail 20
~~~

**回答**：

1. 循环里哪一行决定“继续”还是“结束”？
2. final 和 terminal tool 的终止路径有什么不同？
3. 为什么 checkpoint 在工具执行之后、下一次模型调用之前？

---

## 站点 2：工具调用与参数校验

**打开**：<code>harness/tools.py</code>，找 <code>ToolRegistry.call</code> 和 <code>build_default_tools</code>。

**跑**：

~~~bash
python -m unittest tests.test_tools -v
~~~

**回答**：

1. 参数不合法时，handler 会被调用吗？
2. 工具结果为什要在进入上下文前截断？
3. 路径沙箱在 tools 和 policy 里各查了一次，为什么？

---

## 站点 3：上下文预算

**打开**：<code>harness/context.py</code>，找 <code>ContextBuilder.build</code>。

**跑**：

~~~bash
python -m unittest tests.test_context -v
~~~

**回答**：

1. 一个 turn 是怎么定义的？为什么不能按消息条数裁？
2. 装不下时先丢什么、后丢什么？
3. 摘要丢失的信息，靠什么补回来？

---

## 站点 4：崩溃恢复

**打开**：<code>harness/state.py</code> 和 <code>loop.py</code> 里的 <code>resume</code> 分支。

**跑**：

~~~bash
python -m harness demo --yes --crash-at 3
python -m harness resume <run_id> --yes --scripted
~~~

**回答**：

1. 崩溃后 <code>state.step</code> 是多少？恢复从第几步开始？
2. 为什么 scripted 模型用 assistant 消息数量推导步数？
3. 如果工具不幂等，恢复会有什么风险？

---

## 站点 5：权限与审批

**打开**：<code>harness/policy.py</code>，找 <code>Policy.decide</code>。

**跑**：

~~~bash
python -m unittest tests.test_policy -v
~~~

**回答**：

1. read / write / exec 三档风险分别怎么处理？
2. 路径逃逸和命令白名单各在哪一层拦？
3. 为什么拒绝要变成 observation，而不是抛异常？

---

## 站点 6：Trace 与 OTel

**打开**：<code>harness/trace.py</code> 和 <code>harness/telemetry.py</code>。

**跑**：

~~~bash
python -m harness trace <run_id> --otel .harness/otel.json
~~~

**回答**：

1. root span 是哪个？父子关系怎么建立？
2. 为什么 trace 的字段要贴近 OpenTelemetry？
3. 哪些事件没有变成 span，为什么？

---

## 站点 7：LLM 客户端与缓存

**打开**：<code>harness/llm.py</code>，找 <code>OpenAICompatClient.complete</code> 和 <code>_parse</code>。

**跑**：

~~~bash
python -m harness investigate alert_005 --yes --review auto --root .harness-tour
~~~

**回答**：

1. thinking 模式下为什么不发 temperature？
2. <code>reasoning_content</code> 什么时候要回传？
3. cache hit / miss 是怎么进 cost 的？

---

## 站点 8：MCP

**打开**：<code>harness/mcp/client.py</code> 和 <code>harness/mcp/server.py</code>。

**跑**：

~~~bash
python -m harness mcp tools --server "python -m harness.mcp.server --data examples/chain_data/alerts.json"
~~~

**回答**：

1. 为什么用子进程，而不是 in-process import？
2. readOnlyHint 如何映射成 policy 的风险级别？
3. 服务端退出时，客户端怎么感知？

---

## 站点 9：业务 Harness

**打开**：<code>harness/investigate.py</code> 和 <code>docs/alert-triage-sop.md</code>。

**跑**：

~~~bash
python -m harness investigate alert_001 --yes --review queue --root .harness-tour
~~~

**回答**：

1. submit_case 为什么是 terminal tool？
2. 证据至少 2 条、alert_id 必须匹配，这些约束在哪实现？
3. 决策 rubric 的哪一条最容易写错？

---

## 站点 10：人工复核与 Webhook

**打开**：<code>harness/review.py</code> 和 <code>harness/review_webhook.py</code>。

**跑**：

~~~bash
python -m harness review list --root .harness-tour
python -m harness review metrics --root .harness-tour
~~~

**回答**：

1. pending / approved / rejected / modified 的状态迁移是什么？
2. 为什么 reject 不删 case？
3. Webhook 和 CLI 共用哪个写路径？

---

## 最后：白板测试

不看代码，画出：

1. 一次 step 的数据流；
2. 崩溃恢复的时序；
3. 告警调查从 alert_id 到 case 文件的链路。

画不出来，回到对应站点。
