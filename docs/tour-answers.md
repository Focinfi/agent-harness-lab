# 导览参考答案

先自己答，再对照。答案不是唯一解，重点是理由。

---

## 站点 1

1. <code>while state.step &lt; max_steps</code> 是外层条件；循环体内遇到 final、terminal tool、budget 会 break。
2. final 是模型直接给文本；terminal tool 是工具成功返回后，把工具结果当作最终答案。后者用于结构化输出。
3. 先执行工具再 checkpoint，保证恢复时这一步的 observation 是完整的；放在下一次模型调用前，避免重复执行同一步。

## 站点 2

1. 不会。validate 失败直接返回 <code>invalid_arguments</code>，handler 不执行。
2. 上下文是稀缺资源；一个 2MB 的日志会挤掉真正重要的内容。截断保留头尾，兼顾可读和成本。
3. 纵深防御。tool 层保证“即使 policy 有 bug 也出不去”；policy 层负责“该不该做”。

## 站点 3

1. 一个 assistant 消息 + 它触发的所有 tool 消息。按消息条数裁可能把 tool_call 和结果拆开，OpenAI/DeepSeek 会直接 400。
2. 先截断旧工具结果，再把最旧的 turn 压成摘要；最新的 turn 永远保留。
3. 任务文本、workspace 文件、结构化 progress。不要指望对话历史记住一切。

## 站点 4

1. <code>step=3</code>（最后完成的步）；恢复从第 4 步开始。
2. 进程内计数器在崩溃后丢失；assistant 消息数量是持久化历史的一部分，天然可恢复。
3. 可能重复执行。生产环境要给 tool call 加 <code>run_id + step + call_id</code> 的幂等键。

## 站点 5

1. read 直接 allow；write/exec 在 ask 模式要审批，auto 模式放行，deny 模式拒绝。
2. 路径逃逸在 tools 的 <code>safe_path</code> 和 policy 的路径检查各拦一次；命令白名单在 policy。
3. 抛异常会终止整个 run，模型没有机会换一种做法；observation 让它看到边界并调整。

## 站点 6

1. root span 是 <code>agent run</code>；所有子 span 的 <code>parentSpanId</code> 指向它。
2. 为了能被 Jaeger/Tempo 等标准工具消费，不用为每个后端写适配。
3. checkpoint、run_start 是控制事件，不是“工作”span；都变成 span 会淹没真正有用的 LLM/tool 信息。

## 站点 7

1. thinking 模式会忽略 temperature；发出去只会造成“我设了 0 但没用”的错觉。
2. 请求带 tools 时，历史 assistant 的 reasoning_content 应该回传（DeepSeek 文档要求），否则推理链会断。
3. usage 里解析 hit/miss token，按两个单价分别计费；<code>estimate_cost</code> 用 hit 价和 miss 价相加。

## 站点 8

1. 真实 MCP server 可能是别的语言、容器或远程桥；进程边界就是权限边界，也能测到真实传输行为。
2. <code>readOnlyHint=true</code> → risk=read，直接执行；false → risk=write，走审批。
3. 读线程读到 EOF 后往队列放一个 None；请求等待时收到 None 就抛 <code>MCPError</code>，并带上 stderr 尾部。

## 站点 9

1. 它是唯一被接受的输出；成功即结束，避免模型继续聊天；schema 校验保证结构。
2. <code>build_submit_case_tool</code> 的 handler 检查 alert_id；schema 用 required / minItems 检查证据条数。
3. 只有 <code>tx.timestamp &gt; alert.created_at</code> 才算新活动；触发告警的那笔交易是原始事件，不是新活动。

## 站点 10

1. pending → approved / rejected / modified；只有 pending 能决策，决策后是终态。
2. 审计需要，且驳回理由是后续改 SOP 的输入。
3. 都调用 <code>ReviewQueue.decide</code>；不存在两套状态机。
