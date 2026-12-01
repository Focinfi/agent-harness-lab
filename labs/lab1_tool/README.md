# Lab 1：加一个 count_lines 工具

## 目标

实现 <code>build_count_lines_tool()</code>，返回一个可注册的 Tool：

- 参数：<code>path</code>（必填，非空字符串）；
- 成功：返回 <code>"N lines"</code>；
- 文件不存在：抛 <code>ToolError("not_found", ...)</code>；
- 不允许逃出 workspace。

## 提示

- 用 <code>safe_path(ctx.workspace, args["path"])</code>；
- 读文件用 <code>read_text(encoding="utf-8", errors="replace")</code>；
- 行数用 <code>splitlines()</code>。

## 通过标准

~~~bash
python -m unittest labs.lab1_tool.test_lab -v
~~~

三条测试全绿。
