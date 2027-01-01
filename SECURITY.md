# Security Policy / 安全策略

## 项目定位

SmartLab 是一个**演示项目（Demo）**，未针对生产环境进行安全性加固，按“现状”（AS IS）提供，不附带任何明示或默示的担保。详见 [README](./README.md) 顶部的演示项目声明。

## 支持的版本

仅维护默认分支 `main` 上的最新代码。历史版本和已发布压缩包不保证提供安全修复。

## 报告漏洞

**请勿在公开 Issue、Discussion 或 PR 中披露安全漏洞细节。**

请通过 GitHub 的私密漏洞报告功能提交：

- https://github.com/anexcellentboy/smartlab/security/advisories/new

提交时请尽量包含：

- 问题描述与影响范围
- 复现步骤或最小 PoC
- 受影响的文件、接口、版本或 commit
- 可能的修复建议（如有）

维护者会以 best-effort 方式查看报告，但**不承诺响应时限或修复时限**，也不提供漏洞赏金。若该私密报告入口暂不可用，请先通过 GitHub 联系维护者 [@anexcellentboy](https://github.com/anexcellentboy)，不要在公开渠道透露细节。

## 范围

以下内容属于本项目关注范围：

- 认证、授权、会话与 token 处理问题
- 接口越权、路径穿越、任意文件读写、SSRF、注入等
- 敏感数据/密钥泄露
- 前端 XSS、CSRF、CORS 等与当前实现相关的风险

以下内容通常不属于本项目范围：

- 需要攻击者已完全控制教师机、浏览器或局域网设备的攻击
- 未配置模型 API、未启用 HTTPS 等已知演示/部署限制（项目本身未做生产加固）
- 第三方依赖自身的漏洞（请直接向对应上游项目报告，或等待 Dependabot 告警/更新）
