# config/ —— 运行配置与 secrets

真实文件只在盒子上，**不进 git**：

- `console.crt` / `console.key`：控制台 TLS 自签证书（600）
- `.mcp_token`：MCP 共享 token（600）
- `td.env`：`TD_PW=…`（600）
- `.control_enabled`：低风险控制总闸（存在才启用）

目录权限建议 `700`，文件 `600`。示例见 `td.env.example`。
