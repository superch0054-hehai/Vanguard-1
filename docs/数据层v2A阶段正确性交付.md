# 数据层 v2 A 阶段正确性交付

日期：2026-12-23。基线：`feat/data-v2-sync` 的 `e6e47f2`（包含 `f0639ae`，基于主干 `78b1e6d`）。交付分支：`feat/data-v2-correctness`。

## 圈号与报告

原始 `source_cycle`、标准绝对 `cycle`、窗口局部 `analysis_index` 分开保留。真实 266 明细的原始首圈为 53，绝对范围为 64–78，旧报告仍为局部 1–15。

`NormalizedDataset.analyze(requested, table="steps", mode="absolute")` 返回独立的 `analysis-v2.1` 结果。`cycle_basis` 和 `baseline.basis` 明确坐标；绝对第 4 圈不在输入范围内时，保持率为 null，原因 `baseline_cycle_unavailable`。不自动读取另一范围的工步基准，也不从明细局部第 4 圈补齐。没有工步区间且未显式声明来源绝对圈号时，标准 `cycle` 为 null，逐圈绝对指标返回 `absolute_cycle_unavailable`。

`mode="legacy"` 允许按当前窗口局部序位 `analysis_index` 分析，基准仍明确为窗口局部第 4 圈；结果中的 `cycle` 始终保留绝对依据或 null。既有 `load_cell()`、SOH/逐圈公共字段及数值保留；报告全局上下文新增独立的 `cycle_coordinates_v2` 段，说明 legacy 圈号和基准。`report_pack.load_cell_v2()` 返回 `report-evidence-v2`，分别包含原 legacy 报告与绝对分析证据；它在同一来源签名窗口内复算，变化即失败。旧模板未切换到绝对圈号，266 的旧报告保持率仍按旧局部基准复现。

## 冻结配置和指标能力

`analysis_profile.py` 仅支持 `legacy_neware_soh_v1`，版本 `1.0`。冻结字段包括实验体系约定、CE 方向（充电容量/放电容量）、能量效率方向、绝对/legacy 圈号依据、第 4 圈基准、工步总量与点表工步末值累计语义、进行中末圈排除规则和缺失值规则。该配置代表本项目既有实验口径，不代表任意厂商或电池体系经过认证。新体系需要 owner 证明语义适用并显式绑定；改变语义须新配置 ID/版本及独立 golden 对账。

未知 profile 在 mapping 校验时拒绝；未绑定 profile 可使用标准读取，分析文件入口、快照标准工步及 v2 分析明确拒绝。来源注册沿用 `source.json` 的绑定校验。配置完整内容和 SHA-256 进入 `provenance.analysis_configuration_v1` 及 `view_sha256`。v2 结果另带 `result_sha256`，覆盖来源范围/视图、profile、请求、模式、结果与分析实现指纹；原始内容哈希和 `snapshot_id` 的定义保留。

支持请求：`capacity`、`ce`、`energy`、`energy_efficiency`、`average_voltage`、`retention`、`dcir`、`voltage_time`、`current_time`。返回 `available / partial / unavailable`、受影响的绝对圈/局部序位及分支原因。容量/能量分别给充放电侧；缺某圈容量只降级相应圈和依赖指标，能量不造零，真实零保留。时间图需要点表与完整有序的绝对时间；不把每工步归零的时间串成全局坐标。仅工步仍可算容量/CE，缺点表仅使时间图不可用。仅点表可在显式 `cycle_rule=source` 且 `cycle_base` 已声明时计算绝对逐圈指标；没有绝对依据时只提供明确的 legacy 窗口口径。进行中排除圈仍保留测量值和 `eligible=false`、`unfinished_tail_excluded`，不用于基准。

此能力模型通过显式 v2 入口使用。旧 MCP/HTTP 严格 meta 和旧容量读取的失败规则保留；没有擅自把所有旧页面/报告缺容量错误切换成部分结果。没有新增运行依赖，没有改变 TDengine 或设备出口。

```python
from normalized import open_dataset

source = open_dataset(bucket)
absolute = source.analyze(["capacity", "ce", "retention"], table="points")
legacy = source.analyze(["retention"], table="points", mode="legacy")
coverage = source.coverage()
```

```bash
python app/normalized.py --bucket tests/fixtures/dev_data/channel=27-188-10-4/testid=266 --table points --analyze capacity ce retention
python app/normalized.py --bucket tests/fixtures/dev_data/channel=27-188-10-4/testid=266 --coverage
```

## 来源覆盖

`NormalizedDataset.coverage()` 以已有适配器的原 mapping 声明和来源目录树生成只读 `source-coverage-v1`。工步范围读取保留完整声明供覆盖审计；`read_scope` 与报告 mapping 哈希分别注明。没有增加第二套索引或写入旁文件；绑定真相继续是 `source.json`，发现继续走 manifest。

每个声明文件/实际文件记录相对路径、角色、字节数、SHA-256、表、解析状态和接受/拒绝/忽略计数。标准列、显式扩展和未知列逐项列出；未知物理量单位为 null，未知列值保留在原有 aux。重复扩展名以及与未知列产生的 aux 名称冲突拒绝。未声明文件和子目录中的附件逐项记录为原样保留但未解释；派生的质量/指纹/锁文件明确排除。已知元数据仅验证 JSON 对象可解析，不宣称已执行其物理含义。非 CSV 适配器未提供覆盖解析器时明确标为未支持。

CSV 审计扫描全部记录，可同时返回接受和拒绝记录及行号原因，空记录明确计为忽略；正式标准读取仍对坏输入失败，不发布所谓修复数据。整文件解码/表头/结构失败标为 `incomplete`，剩余范围未验证，拒绝计数中包含一个文件级错误事件。逐记录接受计数不代表跨行序号、工步定位或物理质量检查通过；这些仍由 normalized/quality 检查。若同一文件声明为两张表，按每个逻辑表分别报告解析覆盖。

覆盖审计计算附件指纹，成本随整个来源树字节量增长；目录清单及文件签名前后变化即失败，路径必须仍在授权来源根内。哈希扫描额外发生在显式覆盖请求，不进入持锁快照窗口。附件指纹位于覆盖报告，不改变已有仅测量输入的内容版本定义。原始文件字节保持不变。

## 验证与交付边界

新增 `tests/selftest_analysis_v2.py` 覆盖 266 的 64–78/1–15、缺绝对基准、缺基准容量、缺某圈容量、缺能量/时间、点表/工步表单独可用性、未知/未绑定 profile，以及真实 244/266 容量、CE、DCIR 与第 4 圈基准对账。`tests/selftest_source_coverage.py` 覆盖声明缺失、完整/工步读取范围、元数据、附件（含子目录）、未知列、冲突、拒绝和忽略计数、错误表头、路径边界与原始字节不变。

部署沿用既有全量 app/selftest 自动清单，并在共享工具显式清单增加 `analysis_profile.py`、`analysis_v2.py`、`source_coverage.py`；备份、上传、核对和通过戳机制保留。部署假项目同步包含新增必需模块。

最终回归（使用 `/workspace/code/battery_Lab/.venv/bin` 优先的 PATH）：

| 命令/检查 | 结果 |
|---|---|
| `PATH=/workspace/code/battery_Lab/.venv/bin:$PATH bash scripts/check.sh` | 66 套件通过，失败 0，跳过记录 0，含跳过套件 0 |
| `python tests/selftest.py` | 122 项通过，失败 0 |
| `python tests/selftest_analysis_v2.py` | 11 项通过 |
| `python tests/selftest_source_coverage.py` | 6 项通过 |
| `python tests/selftest_deploy.py` | 38 项通过 |
| `git diff --check`、暂存差异检查 | 通过 |
| `bash -n 部署.sh scripts/check.sh` | 通过 |
| 已跟踪 `.sh` LF 检查 | 17 个文件通过 |

未 push、未创建 PR、未部署盒子、未连接设备、未迁移原始桶。真实第二厂商、东华/NDA、百万行性能与长期不可变明细快照尚未验收；本批不宣称支持这些范围。owner 后续仍需决定是否将报告正式切换为绝对口径及如何选择跨范围基准，本次仅保留可区分的显式模式。
