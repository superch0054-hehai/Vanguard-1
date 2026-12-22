# 214 离线回放夹具（2026-11-25 17:08 录制）

> 录制时设备地址为 `10.201.38.28`；现行设备地址以 `config/devices.json` 为准。

## 来源

从盒子 `ty1200` 直连 `10.201.38.28:502`，用已部署的 `app/neware_client.py` 录制。
四个命令**各只发一次**，每次返回全部 80 路：

| 文件 | 命令 | 行数 | 耗时 | 字节 |
|---|---|---|---|---|
| `getdevinfo.xml` | `getdevinfo` | 80 通道 | 0.015 s | 9,322 |
| `getchlstatus.xml` | `getchlstatus` | 80 状态 | 0.026 s | 8,881 |
| `inquire.xml` | `inquire` | 80 实时值 | 0.118 s | 18,824 |
| `inquiredf.xml` | `inquiredf` | 80 测试号/上传行数 | 16.59 s | 7,916 |

`capture_meta.json` 记了时间、耗时、条码统计。

## 为什么这样录

- **单次 80 路**而不是每路一次：实测 BTS Client 一次就能回 80 行（比按 20 路分 4 次还快），
  夹具因此是“一次请求 → 一次回应”的形状，回放器不用拼接。
- **录原始 XML** 而不是手写状态机（对照 `tests/selftest_collector.py:44` 的做法）：
  80 路的字段组合手写必失真，真实报文能连带把“没预料到的字段/单位”一起测出来。

## 边界

- 只调用 `getdevinfo / getchlstatus / inquire / inquiredf`；
  **未调用** `start / stop / reset / light / clearflag / resetalarm / setpause / goto / continue`。
- 连接用完即关；未向 `10.201.47.169` 新建任何连接。
- **无条码**（`barcodes_present=0`），不需要脱敏；测试号是设备编号，不是实验内容。
- 落盘位置是仓库 `tests/fixtures/`，不是盒子的 `runtime/`。

## 用法

回放器按请求里的通道集合过滤行（80 行里只回被问到的那些），
所以同一份夹具既能测“一次问 80 路”，也能测“只问跳变的那 1 路”。

⚠️ 夹具是**录制快照**，不是持续真实的设备：`inquiredf.xml` 里的 `count` 会随时间增长，
测试断言不要依赖具体行数，只依赖“同一通道 testid 稳定、行数单调”这类性质。
