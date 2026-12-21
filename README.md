# 电池实验室边端数据平台

边缘盒子（TY1200，10.201.9.180）上的数据采集、报告、控制台与 Agent 平台。
代码唯一出处是本仓库；盒子上所有文件都是 `部署.sh` 的部署产物，**不在盒子上改代码**。

## 目录

```
app/          Python 运行模块（采集/报告/控制台/Agent/TDengine/东华/…）+ paths.py
tests/        29 个 selftest_*.py + _bootstrap.py
scripts/      service.sh、dh_service.sh、dh_setup.sh、asr_setup.sh、td_*.sh、status.sh、check.sh、deploy_check.sh
scaffold/     报告任务_脚手架（模板/提示词/校验/渲染；唯一权威）
model_ops/    模型运维（vLLM 容器启停/核对/自检）
donghua/      东华电化学报告工作台（8095）
assets/       echarts.min.js、battery_grid_web.html
config/       证书/token/td.env/控制开关（真实 secrets 不进 git）
runtime/      data / logs / state / backups / run（盒子上）
vendor/       dh_pkgs / asr_pkgs / asr_bundle / asr / dh_bundle（盒子上）
docs/         设计/计划/接入资料
```

盒子上另有：

- 共享数据目录 `/home/admin/jerry/batterylab-data/`（只放数据/报告/报告工具副本，不改结构）
- `~/tdengine/`（TDengine 用户态数据库，不搬）
- `~/wheels/`、`~/tdengine_pkg/`（离线包）

## 本地开跑

```bash
cd neware_comms
python -m py_compile app/*.py tests/*.py
# 迭代时可只跑相关套件（映射不到改动会退化为全量）
bash scripts/check.sh --changed
bash scripts/check.sh --only selftest_ui_ai.py
bash scripts/check.sh          # 提交/发布前的完整回归
for f in tests/selftest*.py; do python "$f" >/dev/null || echo "FAIL $f"; done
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

完整 `check.sh` 通过后会写本地 `runtime/tmp/check_stamp.json`（不进 git）；`--fast` 仅在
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
| `bash scripts/dh_service.sh start\|stop\|status` | 东华工作台（8095） |
| `bash scripts/td_start.sh` / `td_stop.sh` | TDengine（6030/6041） |
| `bash scripts/td_backup.sh` | TDengine 备份（每周日 04:00 cron） |
| `cd /home/admin/jerry/batterylab-data && bash 换通道出报告.sh 10-1 10-2` | 出报告 |

## 数据

- 原始桶：`runtime/data/channel=<全名>/testid=<测试号>/`（`detail.csv` / `steps.csv` / `progress.json`）
- 索引：`runtime/data/manifest.jsonl`
- 看板快照：`runtime/data/grid_live.json`（运行时缓存，不是数据资产）
- 日志：`runtime/logs/`；状态/租约：`runtime/state/`；备份：`runtime/backups/`

口径、字段、单位与合并契约见 [`docs/数据契约.md`](docs/数据契约.md)（唯一真相是 `app/data_contract.py`）。

多源标准读取入口、字段和新增厂商示例见 [`docs/多源数据统一契约.md`](docs/多源数据统一契约.md)。

统一数据接口 v1 已接入报告任务包与共享摘要；页面、分析工作台、导出和 Agent 逐圈指标经只读快照取得标准工步，共用文件读取的适配器与映射规则。原始工步预览继续保留。迁移范围与验证见 [消费者迁移验收](docs/统一读取接口消费者迁移验收.md)。运行与字段规则见上面的多源数据契约；完整数据链路验收：`python3 tests/selftest_analysis_pipeline.py`（报告部分使用已有 matplotlib 环境）。

数据模板的当前交付范围见 [v1 总结](docs/数据模板v1总结.md)；下一版优先级、技术方案与验收条件见 [v2 技术设计与实施评估](docs/数据模板v2技术设计与实施评估.md)。
