# 7 天吃透这个项目

目标不是“看完”，而是**能讲、能改、能白板画**。

每天 1.5–2 小时，按“读一小块 → 跑一次 → 写三句话 → 答问题”的节奏。不要一次读完整仓库。

---

## Day 1：跑起来 + loop + trace

**读**：<code>docs/code-tour.md</code> 站点 1、6；<code>harness/loop.py</code> 的 <code>run</code>。

**跑**：

~~~bash
python -m harness demo --yes
python -m harness trace <run_id> --tail 20
~~~

**写**：用自己的话写 5 行，解释“一次 step 发生了什么”。

**自测**：

- 循环的四个终止条件是什么？
- 为什么 checkpoint 在工具执行之后？
- trace 里 root span 是哪个？

---

## Day 2：工具与权限

**读**：站点 2、5；<code>tools.py</code> 的 <code>ToolRegistry.call</code>；<code>policy.py</code> 的 <code>decide</code>。

**跑**：

~~~bash
python -m unittest tests.test_tools tests.test_policy -v
~~~

**写**：列出 read / write / exec 三类工具分别经过哪些检查。

**自测**：

- 参数不合法时 handler 会被调用吗？
- 路径沙箱为什么查两次？
- 拒绝为什么不能抛异常？

---

## Day 3：上下文与状态

**读**：站点 3、4；<code>context.py</code>、<code>state.py</code>。

**跑**：

~~~bash
python -m harness demo --yes --crash-at 3
python -m harness resume <run_id> --yes --scripted
python -m unittest tests.test_context tests.test_state -v
~~~

**写**：画一张“崩溃 → 恢复”的时序图。

**自测**：

- 一个 turn 包含哪些消息？
- 装不下时先丢什么？
- 恢复时 step 从几开始？

---

## Day 4：模型与 MCP

**读**：站点 7、8；<code>llm.py</code>、<code>mcp/client.py</code>、<code>mcp/server.py</code>。

**跑**：

~~~bash
python -m harness investigate alert_005 --yes --review auto --root .harness-study
python -m harness mcp tools --server "python -m harness.mcp.server --data examples/chain_data/alerts.json"
~~~

**写**：解释 cache hit 为什么能省钱，以及 MCP 为什么用子进程。

**自测**：

- thinking 模式下 temperature 为什么没用？
- reasoning_content 什么时候回传？
- readOnlyHint 怎么变成 policy 决策？

---

## Day 5：业务 Harness

**读**：站点 9；<code>investigate.py</code>；<code>docs/alert-triage-sop.md</code>。

**跑**：

~~~bash
python -m harness investigate alert_001 --yes --review queue --root .harness-study
python -m harness review list --root .harness-study
~~~

**写**：把“人工调查 SOP”改写成 5 条可执行规则。

**自测**：

- submit_case 为什么是 terminal tool？
- 证据至少两条在哪校验？
- closed 告警的重开条件是什么？

---

## Day 6：评测与门禁

**读**：<code>eval.py</code>、<code>tests/test_gate.py</code>、<code>.github/workflows/ci.yml</code>。

**跑**：

~~~bash
python -m harness eval --k 1 --models oracle,blind --gate-model oracle --min-accuracy 1.0
~~~

**写**：解释 oracle / lazy / blind 三个模型分别在证明什么。

**自测**：

- 为什么 gate 只对指定模型生效？
- blind 失败说明 grader 有效还是无效？
- 门禁的 exit code 怎么被 CI 使用？

---

## Day 7：白板 + 讲解 + Lab

**做**：

1. 不看代码，白板画三条链路：step、崩溃恢复、告警调查。
2. 录一段 10 分钟讲解，主题“我是怎么把一条 SOP 变成 Harness 的”。
3. 做 <code>labs/README.md</code> 里的 Lab 1。

**验收**：

- 能连续讲 10 分钟不卡；
- 能回答“为什么不用 LangGraph”“怎么证明它有效”“multi-agent 什么时候值得”。

---

## 学完之后

你不需要记住每个函数。你需要能回答三类问题：

1. **它是什么**：七个部件、五条不变量。
2. **为什么这样设计**：状态外置、拒绝是 observation、按 turn 压缩。
3. **怎么证明**：eval、trace、预算、审批。

这三类问题，就是面试官会问的。
