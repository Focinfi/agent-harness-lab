# Contributing

## 环境

- Python 3.10+
- 零运行时依赖，只用标准库
- 不需要 API Key；离线 demo 和测试都能跑

~~~bash
python -m unittest discover -s tests -v
python -m harness demo --yes
python -m harness eval --k 1
~~~

## 代码风格

- 标准库优先，不引入运行时依赖；
- 公共函数写类型标注；
- 错误用结构化 error code，不吞异常；
- 新增行为必须有测试，测试放 <code>tests/</code>；
- 不提交 <code>.env</code>、<code>.harness*</code>、<code>__pycache__</code>。

## 提交前

1. <code>python -m unittest discover -s tests -q</code> 全绿；
2. <code>python -m harness demo --yes</code> 测试通过；
3. 如果改了评测，跑一次 <code>eval --gate-model</code>；
4. 提交信息用一句话说清“改了什么、为什么”。

## 新增工具

参考 <code>labs/lab1_tool</code>：schema、handler、错误码、测试。

## 新增业务 Harness

参考 <code>harness/investigate.py</code>：SOP prompt、结构化出口、领域评测。
