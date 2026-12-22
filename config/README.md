# config/ —— 运行配置与 secrets

已跟踪的配置（不含密钥）：
- `devices.json`：设备与通道注册
- `mappings/*.json`：多源字段映射
- `td.env.example`：TDengine 环境变量样例

真实 secrets 只在盒子上，**不进 git**（权限 600，目录 700）：
- `console.crt` / `console.key`：控制台 TLS 自签证书
- `.mcp_token`：MCP 共享 token
- `.console_write_token`：控制台写操作 token
- `td.env`：`TD_PW=…`
- `.control_enabled` / `.startstop_enabled`：低风险控制/启停总闸（存在才启用）
