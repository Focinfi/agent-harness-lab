# Labs：三个必须自己动手的练习

看代码不等于会。这里的三个 Lab 都是**故意失败的测试**，你要改到通过。

## 规则

- 先自己写，卡住再看 <code>labs/solutions/</code>。
- 每个 Lab 不超过 30 分钟。超过就去看对应文档，不要硬耗。
- 做完后，用一句话解释“这个改动为什么放在这一层”。

## 运行

全部（一开始会失败，这是正常的）：

~~~bash
python -m unittest discover -s labs -t . -p "test_*.py" -v
~~~

单个：

~~~bash
python -m unittest labs.lab1_tool.test_lab -v
python -m unittest labs.lab2_policy.test_lab -v
python -m unittest labs.lab3_metric.test_lab -v
~~~

## 三个 Lab

| Lab | 练什么 | 对应架构 |
|---|---|---|
| <code>lab1_tool</code> | 加一个工具：schema、handler、错误码 | <code>tools.py</code> |
| <code>lab2_policy</code> | 加一条权限规则：子类化 Policy | <code>policy.py</code> |
| <code>lab3_metric</code> | 加一个业务指标：聚合复核理由 | <code>review.py</code> |

## 做完之后

回到 <code>docs/code-tour.md</code> 的站点 2、5、10，确认你能回答那里的问题。
