# Lab 3：统计驳回理由

## 目标

实现 <code>rejection_reasons(queue, limit=100)</code>：

- 取所有 <code>rejected</code> 的 review item；
- 按 <code>note</code> 分组计数；
- 返回 <code>dict[str, int]</code>；
- 没有 note 的记成 <code>"(no note)"</code>；
- pending / approved 不算。

## 提示

- <code>ReviewQueue.list(status="rejected", limit=...)</code>；
- <code>collections.Counter</code>；
- 这是业务指标：驳回理由分布用来改 SOP。

## 通过标准

~~~bash
python -m unittest labs.lab3_metric.test_lab -v
~~~
