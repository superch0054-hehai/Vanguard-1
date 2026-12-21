# 本地推进：Phase 1 规范化原型（2026-12-21）

> 对应设计文档见仓库 `docs/东华数据融合处理_20261221/`（本任务目录中的 01–04）。

本目录是“依据现有东西最大化往前推进”的本地可运行成果，对应设计文档 `03_数据契约与示例.md` 的 Phase 1 文件批次契约。

## 边界（重要）

- **不修改原有盒子上的任何东西**：不修改 `box/parse_dat.py`、`box/parse_dhsln.py`、`box/dh_collect.py`、`box/dh_pull.py` 等仓库已有文件；只读 `import` 现有解析器。
- **不修改采集 PC / 不操作设备 / 不连接盒子 / 不依赖厂商接口**。
- **只读输入**：只读取工作区 `东华测试软件原数据/` 下的原始 `.dhsln`、`.dat`、`.txt`；所有新建/生成文件都在本原型目录内。
- 生成结果只写到本目录 `outputs/outbox_fusion/`，不写回 `inbox` 或原数据目录。

## 已实现能力

1. **31 个真实实验扫描与配对**：扫描 `东华测试软件原数据/`，默认排除软件工程目录 `Projects/`，得到 31 个实验（与 `02` 统计一致）。
2. **复用现有解码器**：只读 import 工作区 `box/parse_dat.py` 与 `box/parse_dhsln.py`，解析 `.dhsln` 与 `.dat`（EIS / LSV / CV），并将 mV/mA 换算为 SI 单位 V/A。
3. **契约输出（`outbox/fusion`）**：
   - `revisions/<experiment_id>/<revision_id>/experiment.json`（不可变版本）
   - `revisions/.../points/0.json`（逐点数据，分页文件）
   - `revisions/.../params.json`（配方段与参数）
   - `current/<experiment_id>.json`（原子指针）
   - `manifest.jsonl`（派生索引）
   - `observations.jsonl`（运行观测，不进入 revision 哈希）
   - `state/paths/<identity_digest>.json` + 派生 `state/paths.json`
   - `state/build_summary.json`
4. **ID 与哈希**：
   - `experiment_id = "DH-" + sha1(f"{instrument_id}::{source_path}#g{generation}")[:8]`
   - `content_sha1`（全部文件含 txt/mtime）、`core_sha1`（必选 `.dat`/`.dhsln`，不含 txt/mtime）
   - `revision_id = "r-" + sha1(canonical_json(experiment.json 去 revision_id))[:12]`
   - 样例 A 结果与设计文档示例完全一致：`DH-47a99787` / `r-2658995f7fdd`；内容哈希 `ce89a60c…`、核心哈希 `4d74180e…` 一致。
5. **完成状态与证据**：
   - 默认 31 个全部 `provisional`（空跑也是 `provisional`）。
   - 支持批量确认：30 个 `completed` + 1 个空跑 `interrupted` → `30 ready + 1 incomplete`。
   - 支持证据绑定 `experiment_id+core_sha1`、更正链 `corrects`、冲突仲裁（同时存在 completed/interrupted → `completion.status=conflict`/`status=provisional`）、幂等重放。
6. **幂等与不覆盖**：
   - 重复 `build` 不产生新 revision、不把 `ready` 回退成 `provisional`（保留已有完成证据并重算）。
   - 重复 `confirm`（相同 `confirmation_id` + 相同内容）不产生新 revision；同 ID 不同内容拒绝。
7. **`.txt` 对账**：调用现有 `box/parse_dh_txt.py` 对导出 txt 与 `.dat` 解码结果做范围过滤后的匹配率对账；低于 0.99 时生成 `txt_crosscheck_mismatch` warning（以 `.dat` 为权威）；当前只涉及 5 份 txt，其中 4 份匹配通过，1 份 CV 导出产生 1 条聚合 warning。
8. **dataset 多版本/比较**：`build-dataset` 按 `03` §2.5 公式生成 `dataset_id`/`dataset_revision`，写不可变版本文件 + current 指针 + manifest；`get-dataset`/`compare` 读取并计算程序侧指标（不含原始点数组）。
9. **run_boundary 路径复用**：`run-boundary` 生成 `RB-*` 边界记录、写路径日志、创建 `generation+1` 新实例（`previous_experiment_id`/`run_boundary_ref`），重复提交幂等；样例生成 `RB-1dbd158c` / 新实例 `DH-df9b5a75`，与设计示例一致。
10. **身份认领**：`state/identity_claims/<type>/<short>.json` 采用完整摘要+原子 no-overwrite 挂载，短 ID 冲突报错；目前生成 32 条认领（31 实验 + 1 数据集）。
11. **Phase 1b 只读 REST 适配器原型**：`dh_read_adapter.py` 使用标准库 HTTP，只读消费 `outbox/fusion`，提供 `/health`、`/devices`、`/experiments`、`/experiments/<id>`、`/experiments/<id>/points`（分页上限 500、越界 `page_out_of_range`）、`/datasets/<id>`、`/compare`、`/status`（无日志源返回 `no_status_source`）；`selftest` 9 项接口检查全部通过。
12. **查询与校验命令**：`list`、`verify`、`export-confirm`、`confirm`、`build-dataset`、`get-dataset`、`compare`、`run-boundary` 与适配器 `serve`/`selftest`。

## 已验证结果（实际运行）

运行命令：

```bash
cd 本地推进_Phase1原型_20261221
python dh_phase1_local.py build --inbox "../../东华测试软件原数据" --out outputs/outbox_fusion
python dh_phase1_local.py export-confirm --out outputs/outbox_fusion --file outputs/confirm_batch.json
python dh_phase1_local.py confirm --out outputs/outbox_fusion --file outputs/confirm_batch.json
python selftest_local.py outputs/outbox_fusion --inbox "../../东华测试软件原数据" > outputs/validation_report.json
python dh_phase1_local.py verify --out outputs/outbox_fusion --report outputs/verify_confirmed.json

# 数据集 / 比较 / 读取适配器自检
python dh_phase1_local.py build-dataset --out outputs/outbox_fusion --kind std_vs_pbsf_characterization --rule-version 1.0 --members-json outputs/sample_dataset_members.json
python dh_phase1_local.py compare --out outputs/outbox_fusion --dataset-id DS-e6aa0cfe
python dh_read_adapter.py selftest --out outputs/outbox_fusion
```

结果：

| 项目 | 结果 |
|---|---|
| 实验数 | 31 |
| 首次构建状态 | 31 `provisional`（空跑也 `provisional`） |
| 批量确认后状态 | **30 `ready` + 1 `incomplete`** |
| 可解码文件 | EIS 16 份、LSV/CV 14 份 |
| 点数 | EIS 1,088 + LSV/CV 258,856 = **259,944** |
| 样例 A | `DH-47a99787` / 初始 revision `r-2658995f7fdd`；确认后 `ready` |
| 空跑样例 | `DH-6f1a4f63`；确认 `interrupted` 后 `incomplete` |
| 幂等重跑 | 重建/重放确认后 revision 总数保持 62（31 初始 + 31 确认），状态不回退 |
| 自检 | `outputs/validation_report.json` 中 `ok: true`，`problems: []`；仲裁单元测试 4 项全过；dataset/身份认领/run_boundary 检查通过 |
| 数据集样例 | `DS-e6aa0cfe` / `dr-c8366d848452`（样例 A ready revision `r-83366b59c65b`），compare 输出程序计算指标 |
| run_boundary 隔离测试 | `RB-1dbd158c`，新实例 `DH-df9b5a75`，generation=1，`previous_experiment_id=DH-47a99787`，重复提交幂等，verify 通过 |
| 读取适配器自检 | `outputs/adapter_selftest_report.json`：`ok: true`，9 项接口检查全过（含分页/越界/未知/数据集/比较/状态缺口） |
| 原始文件/box | 未修改任何 `box/` 文件或 `东华测试软件原数据/` 文件 |

## 当前原型未覆盖（后续实现项）

以下按设计文档仍属后续工作，本原型不声称完成：

- Phase 1.5 真实分段解码（当前只出合并数据流，`segment_mapping.available=false`）。
- 跨设备 link 注册表（samples.jsonl/links.jsonl）与融合视图完整查询；当前已支持 dataset 与 compare。
- 生产级多进程并发锁（当前身份认领为原子文件、单进程本地运行；尚未实现实验/路径全局跨进程锁的完整并发测试）。
- `.txt` 对账目前为范围过滤+匹配率的原型级实现（1 份 CV 导出存在 warning 冲突）；未实现全量精确认证与多段一一映射。
- Phase 2 日志只读观察器（`ChannelState`/水位/时钟证明/轮转关闭证明）。
- 平台生产代码集成（原型提供只读 REST 适配器与自检，不修改平台仓库/8090/8091 生产代码）。
- 盒子部署脚本/容器运行（本原型只在本地读写任务目录，不改盒子与现场）。

## 目录结构

```text
本地推进_Phase1原型_20261221/
├─ README.md                      本说明
├─ dh_phase1_local.py             本地规范化/确认/校验/数据集/边界 CLI（Phase 1 原型）
├─ dh_read_adapter.py             Phase 1b 只读 REST 适配器原型（stdlib HTTP + 自检）
├─ selftest_local.py              输出自检 + 仲裁单元测试 + dataset/claims/boundary 检查
├─ 验证报告.md                    本次实际运行与验证结果
└─ outputs/
   ├─ outbox_fusion/              31 个实验的契约输出目录（最终为确认后 30 ready + 1 incomplete）
   ├─ confirm_batch.json          本地生成的批量确认样例（30 completed + 1 interrupted）
   ├─ confirm_result.json         确认结果
   ├─ rebuild_result.json         幂等重建结果
   ├─ verify_confirmed.json       最终 verify 输出
   └─ validation_report.json      自检报告（ok=true）
```
