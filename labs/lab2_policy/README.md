# Lab 2：给写操作加一个大小上限

## 目标

实现 <code>SizeLimitedPolicy</code>：

- 继承 <code>Policy</code>，构造时接收 <code>max_bytes</code>（默认 1024）；
- 先调用父类 <code>decide</code>；
- 如果父类返回 <code>allow</code>，且工具是 <code>write_file</code>，且 <code>content</code> 的 UTF-8 字节数超过上限，返回 <code>Decision("deny", ...)</code>；
- 其他情况原样返回。

## 提示

- 不要改父类；
- 只拦 <code>write_file</code>，不要误伤 read；
- 用 <code>len(content.encode("utf-8"))</code> 算字节。

## 通过标准

~~~bash
python -m unittest labs.lab2_policy.test_lab -v
~~~
