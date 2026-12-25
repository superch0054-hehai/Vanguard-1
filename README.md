# 电池实验室边端数据平台

边缘盒子（TY1200，10.201.9.180）上的数据采集、报告、控制台与 Agent 平台。
代码唯一出处是本仓库；盒子上所有文件都是 `部署.sh` 的部署产物，**不在盒子上改代码**。

## 目录

```
app/          Python 运行模块（采集/报告/控制台/Agent/TDengine/东华/…）+ paths.py
tests/        selftest*.py + _bootstrap.py
scripts/      服务/状态/检查/交付检查与一次性运维脚本
scaffold/     报告任务_脚手架（模板/提示词/校验/渲染；唯一权威）
model_ops/    模型运维（vLLM 容器启停/核对/自检）
donghua/      东华电化学报告工作台（8095）
assets/       echarts.min.js、battery_grid_web.html
config/       设备/映射与运行配置（真实 secrets 不进 git）
runtime/      data / logs / state / backups / run（盒子上）
vendor/       dh_pkgs / asr_pkgs / asr_bundle / asr / dh_bundle（盒子上）
docs/         当前契约/接入资料；历史文档见 docs/_archive/ 与 docs/归档-*
```

盒子上另有：

- 共享数据目录 `/home/admin/jerry/batterylab-data/`（只放数据/报告/报告工具副本，不改结构）
- `~/tdengine/`（TDengine 用户态数据库，不搬）
- `~/wheels/`、`~/tdengine_pkg/`（离线包）

## 本地开跑

```bash
cd neware_comms
python -m py_compile app/*.py tests/*.py
bash scripts/check.sh --changed
bash scripts/check.sh --only selftest_ui_ai.py
bash scripts/check.sh          # 提交/发布前的完整回归
```

## 部署

```bash
bash scripts/check.sh          # 本地/盒子全套，紧凑输出
bash scripts/status.sh         # 版本/服务/端口/快照/租约
bash scripts/deploy_check.sh   # 部署漂移，只打印差异
```

```bash
bash 部署.sh --check      # 只核对
bash 部署.sh              # 完整自检 → 备份 → 上传 → LF → 逐字节核对 → 刷新共享目录
bash 部署.sh --fast       # 只复用“当前干净 commit 已完整通过 check.sh”的通过戳；否则拒绝
```

完整 `check.sh` 通过后，`部署.sh` 写本地 `runtime/tmp/check_stamp.json`（不进 git）；`--fast` 仅在
commit、Python 主次版本一致且部署范围无未提交改动时生效。正式发布仍建议默认完整部署。

部署完成后重启服务：

```bash
ssh ty1200 'cd ~/batterylab && bash scripts/service.sh restart'
ssh ty1200 'cd ~/batterylab && bash scripts/dh_service.sh restart'
```

## 盒子入口

| 命令 | 作用 |
|---|---|
| `bash scripts/service.sh start\|stop\|restart\|status` | 采集器 + 控制台（8090/8091） |
| `bash scripts/service.sh restart-console` | 仅重载网页控制台（不改动采集器） |
| `bash scripts/dh_service.sh start\|stop\|status` | 东华工作台（8095） |
| `bash scripts/td_start.sh` / `td_stop.sh` | TDengine（6030/6041） |
| `bash scripts/td_backup.sh` | TDengine 备份（每周日 04:00 cron） |
| `cd /home/admin/jerry/batterylab-data && bash 换通道出报告.sh 10-1 10-2` | 出报告 |

## 数据

- 原始桶：`runtime/data/channel=<全名>/testid=<测试号>/`（`detail.csv` / `steps.csv` / `progress.json`）
- 索引：`runtime/data/manifest.jsonl`
- 看板快照：`runtime/data/grid_live.json`（运行时缓存，不是数据资产）
- 日志：`runtime/logs/`；状态/租约：`runtime/state/`；备份：`runtime/backups/`

数据契约与口径的唯一实现：
- 既有 11 列 / 指纹 / 体检：`app/data_contract.py`、`app/data_quality.py`、`app/validate.py`
- 圈号 / 单位 / 保持率 / 末圈：`app/probe.py` + `tests/selftest_analysis.py`、`tests/selftest_cycles_grouping.py`
- 多源标准契约与映射：`app/measurement_contract.py`、`app/adapters/`、`docs/多源数据统一契约.md`

说明文档只做导航，不再复制数值口径：
- [`docs/数据契约.md`](docs/数据契约.md)
- [`docs/多源数据统一契约.md`](docs/多源数据统一契约.md)
- 当前消费者接入边界见 [`docs/统一读取接口消费者迁移验收.md`](docs/统一读取接口消费者迁移验收.md)（历史验收快照）。

来源登记、适配器绑定、旧接口兼容和失败降级见 [来源绑定交付](docs/来源登记与适配器绑定交付.md)；目录读取边界的独立安全修订见 [安全修复交付记录](docs/安全修复交付记录.md)。

规则检查：`tests/selftest_repo_rules.py`（Python 3.11、LF、无内联 style、红线静态检查）；交付包检查：`python scripts/check_delivery.py <包>`。
