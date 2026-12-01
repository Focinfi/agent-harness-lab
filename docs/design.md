# 设计笔记

这份文档记录几个不那么显然的决定，以及它们的代价。

---

## 1. 五条不变量

无论怎么重构，这五条不能被破坏：

1. **每一步都先 checkpoint，再进入下一次模型调用。**
   顺序反了，崩溃就会丢一整步。
2. **tool 消息永远跟在它对应的 assistant 消息后面。**
   上下文裁剪按 turn 分组，就是为了守住这一条。
3. **策略拒绝不抛异常。**
   拒绝变成一条 observation，模型有机会换路。
4. **单个 run 一定有终止条件。**
   步数上限是硬约束，不依赖模型自觉说「完成」。
5. **写操作与命令执行必须经过 policy。**
   工具自己不做权限判断，避免两套规则打架。

---

## 2. 一次循环的时序

~~~text
step N:
  ContextBuilder.build(task, history)
    ├─ 取最近 keep_last_turns 个完整 turn
    ├─ 更早的 turn → 摘要
    ├─ 工具结果超过阈值 → 头尾截断
    └─ 按预算从新到旧装入
  LLM.complete(messages, tools)
  append assistant
  for each tool_call:
      Policy.decide
        ├─ deny      → ToolResult(policy_denied)
        ├─ approval  → 人工确认 → 否 → ToolResult(policy_denied)
        └─ allow     → ToolRegistry.call
  append tool results
  RunStore.save(state)
  Tracer.emit(checkpoint)
~~~

---

## 3. 上下文预算

预算 = 系统提示 + 任务 + 摘要 + 最近 turn。

装入顺序是从新到旧：越新的 turn 越重要。装不下的旧 turn 不会直接消失，而是进入摘要（每个 turn 一到两行）。

代价：摘要是**有损**的。模型可能忘掉早期的细节。缓解办法是把关键状态写进任务描述或工作区文件，而不是指望对话历史。这也是为什么 Anthropic 在长任务里用 progress 文件 + JSON 清单，而不是只靠 compaction。

一个已知的改进方向：让摘要也带结构化字段（已完成、待办、阻塞、证据），而不是自由文本。

---

## 4. 崩溃恢复协议

~~~text
run N:
  step 3 完成 → save(messages, step=3, status=running) → 进程被杀
resume:
  load(run_id) → status=running, step=3
  从 step=4 开始，messages 原样恢复
  scripted 模型的「第几步」由 assistant 消息数量推导，而不是进程内计数器
~~~

这带来一个约束：**模型计划必须是幂等的，或者可以从历史推导的。** 如果模型依赖进程内的隐藏状态，resume 就会错位。scripted 模型用消息数量推导，就是为了让这个约束显式化。

真实 LLM 没有这个问题（它的「状态」就是 messages），但工具如果有副作用，就需要幂等键。生产环境应该给每个 tool call 一个 <code>run_id + step + call_id</code> 的幂等键。

---

## 5. 权限威胁模型

当前防的是：

- 路径逃逸（<code>../</code>、绝对路径、软链接指向外部）；
- 敏感文件（<code>.env</code>、密钥、<code>.git/</code>）；
- 任意命令（只允许 unittest / pytest / compileall 前缀）；
- 未审批的写入与执行。

当前**没有**防的：

- 工具实现本身的漏洞；
- 模型通过合法工具组合造成的破坏（例如先读密钥再写进一个新文件）；
- 资源耗尽（token、磁盘、进程数）；
- 供应链（依赖投毒）。

生产环境需要 OS 级沙箱、网络出口控制、资源配额和独立的审计系统。这个仓库的 policy 只是「应用层最小权限」，不是安全边界。

---

## 6. 评测为什么要有失败模型

如果评测里只有 oracle，pass@1 永远是 1.0，你无法区分「harness 变好了」和「grader 根本没跑」。

加入 lazy 和 blind 之后，评测同时在验证两件事：

1. 任务本身是可解的（oracle 通过）；
2. grader 是有效的（lazy / blind 必须失败）。

这是一种廉价的「测试的测试」。真实接入 LLM 后，还应该加：

- 同一任务的多次采样（pass@k 才有意义）；
- 失败样本的轨迹分析（是工具错、上下文错还是规划错）；
- 成本与时延的回归阈值。

---

## 7. 如果要上生产，我会先改什么

1. 沙箱换成容器或 microVM，路径检查只作为第二道防线。
2. 工具调用加幂等键和去重表。
3. 审批改成异步工单，带超时和升级。
4. 上下文换成官方 tokenizer，预算按模型动态计算。
5. trace 接 OpenTelemetry，指标进 Prometheus。
6. eval 进 CI，作为合并门禁；线上 badcase 自动回流成 eval case。
7. 加并发编排（supervisor/worker），但先证明单 Agent 的天花板在哪。

---

## 8. 已知的坑

- Windows 控制台默认 GBK，直接 print 含 emoji 或替换字符的文本会崩。CLI 启动时把 stdout/stderr 重设为 UTF-8。
- <code>ThreadPoolExecutor</code> 的超时只能让调用方放弃等待，不能杀死线程。真正的硬超时需要子进程或信号。
- SQLite 单连接不适合高并发；这里是单进程工具，够用。
- 工具结果的截断是字符级的，可能切断多字节字符或代码块，接真实模型时应按 token 截断。


---

## 9. Provider 抽象与 DeepSeek 的两个坑

Harness 只依赖一个很小的协议：

~~~python
class LLMClient(Protocol):
    name: str
    def complete(self, messages, tools) -> LLMResponse: ...
~~~

loop、context、policy 都不知道背后是 DeepSeek、OpenAI 还是脚本模型。换 provider 只改配置，不改循环。

**坑一：thinking 模式下 temperature 无效。**
DeepSeek 在 thinking 模式下会忽略 temperature。客户端在 thinking=enabled 时不发送这个字段，避免"我明明设了 0 却没用"的错觉。

**坑二：带 tools 时 reasoning_content 要回传。**
DeepSeek 的文档明确：如果请求带 tools，历史 assistant 的 reasoning_content 应该回传并会拼进上下文。如果丢掉，多轮工具调用的推理链会断。内部消息结构因此保留 reasoning_content，只在 DeepSeek provider 下回传；OpenAI 不认识这个字段，发了可能 400。

**重试策略。**
429 / 5xx 重试，优先读 Retry-After；401 / 402 不重试，直接报错，因为重试也不会成功。

**没有抽象的部分。**
流式输出、多模态、Anthropic 原生 Messages API、Responses API 都没有接。它们不是这个阶段要解决的问题；硬接会让 LLMClient 变成一个大而全的接口，反而不好替换。


---

## 10. 评测饱和之后：从结果到过程

多文件 hard suite 加进来之后，deepseek-flash 仍然是 4/4。这说明"测试是否通过"已经不再是一个有区分度的信号。

trace 暴露了两件更值得修的事：

1. **成本没有进评测。** eval 自己构造 LoopConfig，绕过了 CLI 的价格配置，所以 cost 恒为 0。评测不记成本，就没法比较"同样正确，谁更便宜"。
2. **没有搜索工具。** 模型面对 9 个调用点，只能 list_dir 再逐个 read_file。这不是模型的问题，是工具集缺了一块。加 search_text 之后，同一个任务从 9 步降到 8 步，但 token 反而略升——搜索结果的上下文也有成本。这个取舍要如实记录，不能只报步数。

下一步的评测应该检查行为而不是结果：

- 最小 diff：改一个 import 不应该重写整个文件；
- 不改测试：已经用 deny_write_patterns 挡住；
- 向后兼容：旧 API 必须还能用；
- 失败用例：修 bug 时要补一个能复现的测试。

这些都需要结构化 grader（AST、diff、source check），而不是跑一遍 unittest。到那一步，"评测"才真的开始约束 agent 的行为，而不只是验收结果。


---

## 11. 大文件与分页读取：一个真实失败样本

<code>large_file_bug</code> 第一次跑的结果是 0/1，16 步打满，38k tokens。trace 很清楚：

- 模型用 <code>search_text</code> 找到了 <code>compute_total</code> 的行号；
- 它反复 <code>read_file big.py</code>，每次都只拿到前 200 行；
- 它又反复换 query 搜索，但 <code>search_text</code> 只返回匹配行，不返回函数体；
- 16 步之后它仍然不知道函数体长什么样。

这不是模型不够聪明，是工具没有提供"读第 2790 到 2830 行"的能力。原来的 <code>read_file</code> 只有整文件读取，而整个文件被截断到前 200 行 / 8k 字符。

修复很直接：<code>read_file</code> 增加 <code>start_line</code> / <code>end_line</code>，并且在截断时明确告诉模型"还有 N 行，用 start_line/end_line 翻页"。修复后同一任务 7 步、11k tokens 通过。

这个样本带来两个教训：

1. **工具的错误信息要能指导下一步。** 只返回截断内容，模型会不断重试同一个动作。返回"还有 2810 行，用 start_line/end_line"才会改变行为。
2. **上下文预算不只是压缩，还包括按需读取。** 与其把大文件塞进上下文再压缩，不如让模型精确读取它需要的那 40 行。

同类问题还会出现在：日志文件、大型 JSON、生成代码。分页读取是通用解，不是这个任务的补丁。


---

## 12. MCP：为什么用子进程，而不是 in-process 调用

把一个 MCP server 当函数库 import 进来会简单很多，但那样就绕过了协议本身：

- 真实世界的 MCP server 可能是 Node、Go、Rust 写的，也可能跑在容器里；
- 进程边界才是权限边界。stdio 子进程至少能确保 server 的崩溃不会带走 agent；
- 请求/响应、超时、通知、错误码这些行为，只有走真实传输才能测出来。

所以客户端就是一个子进程 + 读线程 + 请求队列。代价是需要处理管道、僵尸进程和编码问题；收益是以后接远程 MCP 只需要换 transport，不用重写调用层。

### readOnlyHint 不是装饰

MCP 工具可以声明 <code>annotations.readOnlyHint</code>。客户端把它映射成 harness 的风险级别：

- true → read，直接执行；
- false → write，走审批门。

这不是完美的安全边界（server 可以撒谎），但它让"这个工具会不会改东西"成为 policy 的输入，而不是靠 prompt 里的自觉。

### 没有做的部分

认证、资源（resources）、提示（prompts）、采样（sampling）、远程 transport 都没做。当前只需要 tools；其余能力等有真实需求再加，避免把协议实现成一个半成品 SDK。


---

## 13. 业务 Harness：规则比模型更重要

告警调查这个旗舰项目，最能说明"业务流程 → harness"到底在做什么。

### 结构

- **工具只读**：5 个 MCP 工具，没有任何写账本的能力；
- **唯一出口**：submit_case 是 terminal tool，调用成功即结束；
- **schema 即验收**：decision、severity、至少 2 条证据、rationale、confidence；
- **写操作过审批**：case 落盘是 write，走 policy；
- **评测带标注**：6 条告警，按 rubric 标注 decision。

### 迭代

同一模型、同一套工具，只改 SOP：

| 版本 | 规则变化 | accuracy |
|---|---|---|
| v1 | 没有 rubric | 0.50 |
| v2 | 加 rubric，closed 不重开 | 0.83 |
| v3 | 触发交易不算"新活动" | 1.00 |

v2 剩下的错误是把 alert_006 重新升级：模型把"触发告警的那笔交易"当成了"告警之后的新活动"。这不是模型读不懂时间，是规则没有定义清楚"新"的边界。

### 教训

**业务 agent 的准确率，首先取决于规则是否可执行，而不是模型是否聪明。** 模型可以取证、可以写 rationale，但"已关闭的告警要不要重开"这种判断必须由业务方定义，写进 prompt，再用案例验证。

这也是 harness 工程师和 prompt 工程师的区别：前者把规则变成 schema、policy、terminal tool 和 eval；后者只能反复改提示词，无法证明改好了。


---

## 14. Human-in-the-loop 是队列，不是弹窗

最早的审批是一个 input() 弹窗：写文件前问一句 y/n。它能防误操作，但不能回答业务问题：

- 现在积压了多少单？
- 人工多久处理一单？
- Agent 的建议被采纳了多少次？
- 驳回的理由是什么？

所以审批被拆成两层：

1. **policy 层**：写操作必须经过 approver，这是安全边界；
2. **队列层**：escalate 的 case 进 SQLite 队列，approve/reject/modify 都有 reviewer、时间、备注。

队列让"准确率"变成"业务指标"：approval_rate 衡量判断质量，median_review_minutes 衡量人工成本，pending 深度衡量人力缺口。

这也暴露了一个诚实的假设：ROI 里的"复核 5 分钟"目前是拍的。没有真实工单系统之前，任何 ROI 数字都只能当量级参考，不能当承诺。面试时要把这个假设说清楚，而不是报一个漂亮的年省数字。


---

## 15. Webhook：把审批搬出 CLI

CLI 审批的问题是位置不对：需要审批的人不在终端前。Webhook 不是把 CLI 包一层，而是把同一个 decide() 暴露成团队已经在用的入口。

三个设计点：

1. **一个写路径。** HTTP handler 和 CLI 都调用 ReviewQueue.decide；不存在两套状态机。
2. **SQLite WAL。** HTTP 是并发的，读多写少，WAL + busy_timeout 足够撑住小团队；真上量再换 Postgres。
3. **适配器很薄。** Feishu 只做两件事：url_verification 回 challenge，卡片 value 映射到 item_id/action。平台格式变化只改适配器，不动队列。

安全是明显短板：共享 Bearer token，没有 OAuth、没有 mTLS、没有限流。它适合内网或本地演示，不适合直接暴露公网。这一点必须写在文档里，而不是等出事再说。


---

## 16. 可观测性与预算：让 trace 能被外部消费

### OTLP 映射

内部 trace 已经是 span 形状（llm / tool / deny / compact），导出时只做三件事：

- 用 run_id 的 md5 当 traceId，root span 叫 agent run；
- 每个事件的 ts 减去 duration_ms 得到 startTime，父 span 是 root；
- 属性做类型化（intValue / doubleValue / boolValue / stringValue）。

输出是 OTLP/JSON，不依赖 SDK。代价是只导出文件，不直接 push 到 collector；接 collector 需要再加一个 HTTP exporter。

### 预算检查的位置

预算在**模型调用之后**检查，所以最后一次调用会超阈值。这是刻意的取舍：调用前估算需要 tokenizer 和更复杂的预留逻辑，收益不大；调用后停止能保证不执行工具、不写 case。

如果要严格上限，有两条路：

1. 调用前用上一轮的 token 数做保守估算，先扣预算；
2. 把预算交给 provider 的配额/网关，harness 只做二次保护。

### HTML 报告

报告不引入前端框架，直接由 trace + state 生成。它不是监控系统，是"把一次 run 讲清楚"的交付物：面试、工单、复盘都能用。


---

## 17. 门禁：让评测有后果

一份 eval 报告如果没人看，它和没有 eval 差不多。门禁做两件事：

1. 把准确率和成本变成退出码，CI 能卡住合并；
2. 把结果写进 GitHub Job Summary，评审时不用点进日志。

阈值是参数，不是常量。oracle 和 blind 混跑时，gate 只对指定模型生效，否则一个故意失败的基线会把整个门禁带红。

没有接 GitHub Checks API。exit code + summary 已经能覆盖 90% 的用法，等真的需要逐行注解再上 Checks。
