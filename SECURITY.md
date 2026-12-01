# Security

## 密钥

- 所有密钥放在 <code>.env</code>，已被 <code>.gitignore</code> 忽略；
- 不要提交 API Key、token、cookie；
- 一旦误提交，立刻在 provider 侧轮换，而不是只删文件。

## 沙箱边界

这个项目的路径沙箱是**应用层**的，不是 OS 级隔离：

- <code>safe_path</code> 阻止 <code>..</code> 逃逸；
- policy 阻止敏感路径和未审批命令；
- 但工具仍在同一用户权限下运行。

生产环境应使用容器 / microVM / gVisor，并限制网络出口。

## MCP

- stdio + 子进程默认信任本地 server；
- <code>readOnlyHint</code> 是 server 自己声明的，不能当安全保证；
- 接远程 MCP 需要 token / mTLS / 网关。

## Webhook

- 共享 Bearer token，不是 OAuth；
- 适合内网/演示，不要直接暴露公网；
- 生产需要 SSO、限流、审计、token 轮换。

## 报告问题

这是个人学习项目，没有正式的漏洞响应流程。请不要在公开 issue 里贴密钥或真实客户数据。
