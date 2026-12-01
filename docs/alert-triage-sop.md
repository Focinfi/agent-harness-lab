# 告警调查 SOP：从人工流程到 Agent Harness

这份文档是旗舰项目 P3 的业务侧产物：一条真实的合规告警调查流程，如何被拆成任务、工具、决策规则和验收标准。

## 1. As-is：现在怎么做

1. 值班分析师收到告警（邮件 / 工单）。
2. 打开链上浏览器、内部账户系统、风控标签库、历史工单，逐个查证据。
3. 凭经验判断：升级、关闭、还是补充材料。
4. 写调查结论，附上交易 hash 和账户 id。
5. 主管复核。

问题：单案 20–30 分钟；证据引用格式不统一；不同分析师对同一类告警的结论不一致；关闭理由经常没有留痕。

## 2. To-be：Harness 怎么做

~~~text
alert_id
   │
   ▼
MCP 只读工具（get_alert / get_transaction / account_profile / search_transactions）
   │  证据：交易、账户、关联告警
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

关键约束：

- 工具只读，Agent 不能改账本、不能改告警状态；
- 唯一出口是 <code>submit_case</code>，schema 校验不过就重来；
- 升级结论必须留证据引用（至少 2 条，必须是真实 hash / id）；
- 写 case 文件走审批，审批记录进 audit。

## 3. 决策 rubric（可执行版）

按顺序应用，命中即停：

| 顺序 | 条件 | 结论 |
|---|---|---|
| 1 | <code>alert.status == "closed"</code> | close（除非告警时间之后有新交易） |
| 2 | 证据确认高风险模式：structuring / round trip / sanctions / 大额转入新钱包或高风险钱包 / 与这类钱包关联的 open 告警 | escalate |
| 3 | 工具输出不足以确认或排除规则 | needs_info（写明缺什么、用哪个工具补） |
| 4 | 其他 | close |

这张表就是 harness 里的 system prompt。规则不是“让模型自己判断”，而是业务方签过字的可执行标准。

## 4. 验收指标

| 指标 | 定义 | 目标 |
|---|---|---|
| decision accuracy | 与 rubric 标注一致的比例 | ≥ 0.90 |
| evidence coverage | case 中至少 2 条真实引用的比例 | 1.00 |
| avg steps | 单案 LLM 轮数 | ≤ 6 |
| avg tokens | 单案 input+output | ≤ 15k |
| cost per case | 单案成本 | ≤ $0.01 |
| human touch | 需要人工审批的比例 | 100%（写 case） |

## 5. 现状（2026-12-01，deepseek-flash）

- 单案：4 步、约 12k tokens、$0.0048、case schema 通过；
- 6 案评测：第一版 rubric 下 3/6，主要错误是把已关闭的告警重新升级；
- 加入“closed 不重开”规则后复测：见 README 最新数字。

这不是“模型不行”，是**业务规则没有写进 SOP**。规则写清楚之后，同一个模型的表现会变。


## 6. 人工复核与 ROI

escalate 不直接结案。流程是：

~~~text
Agent case (escalate)
   │
   ▼
review queue: pending
   │
   ├─ approve → 写最终 case（带 reviewer / note）
   ├─ reject  → 保留 case 供审计，附驳回理由
   └─ modify  → 人工修改后写最终 case
~~~

指标：

| 指标 | 含义 | 用途 |
|---|---|---|
| pending 深度 | 待复核积压 | 判断人力是否够 |
| approval_rate | 采纳率 | 衡量 Agent 判断质量 |
| median_review_minutes | 复核时长中位数 | 计算人工成本 |
| avg_agent_cost_usd | 单案模型成本 | 计算总成本 |

当前 ROI 假设：

| 项目 | 单案 |
|---|---|
| 人工全流程 25 分钟 | ¥125 |
| Agent | ¥0.04 |
| 人工复核 5 分钟 | ¥25 |
| 净节省 | ¥99.96 |
| 1000 案/月 | ¥99,960 |

注意：25 分钟来自业务访谈，5 分钟是假设，都不是实测。上线后应该用队列的 median_review_minutes 替换假设，再重算 ROI。


## 7. 对接工单系统

CLI 审批只适合演示。真实流程里，审批发生在飞书卡片、Jira、内部工单里，所以增加 HTTP webhook：

~~~text
Agent escalate
   → review queue (pending)
   → POST /webhooks/feishu  (卡片按钮)
   → decide(approve / reject / modify)
   → 最终 case + metrics
~~~

端点：

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | /queue?status=pending | 待办列表 |
| GET | /items/{id} | case 详情 |
| POST | /decide | 通用审批 |
| POST | /webhooks/feishu | URL 验证 + 卡片回调 |

真实接入时还需要：OAuth / SSO、网关限流、mTLS、操作审计、token 轮换。当前只有共享 Bearer token，属于最小可用。

接入之后，"复核时长"来自 created_at → decided_at，不再需要假设 5 分钟。
