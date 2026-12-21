# 东华 DH7006B Phase 1 数据融合原型

本模块是东华 DH7006B 数据融合处理的 Phase 1 本地原型，遵循“文件批次为主、日志旁路为辅、人工确认补字段”的路线：

- 不依赖厂商开放接口；
- 只读复用仓库已有 `donghua/app/pipeline/parse_dat.py`、`parse_dh_txt.py`；
- `.dhsln` 解析器随本模块提供（`parse_dhsln.py`），不修改已有业务模块；
- 不修改采集 PC/盒子/设备，不提交真实实验数据和运行产物。

## 能力范围

- 实验目录扫描、`.dhsln` / `.dat` / `.txt` 配对
- EIS / LSV / CV 解码与 SI 单位换算
- `experiment_id`、`content_sha1`、`core_sha1`、`revision_id`
- 不可变 `revisions/`、`current/` 指针、`manifest.jsonl`、`observations.jsonl`、`state/paths/`
- 完成证据绑定/更正/冲突仲裁、批量确认、幂等重跑
- `.txt` 对账（warning，不阻断）、身份认领
- `dataset` 多版本发布/查询/比较
- `run_boundary` 路径复用（generation+1）
- Phase 1b 只读 REST 适配器原型（标准库 HTTP）

## 目录

```text
donghua/fusion_phase1/
├─ __init__.py
├─ dh_phase1_local.py    本地规范化 / 确认 / 数据集 / 比较 / run-boundary CLI
├─ dh_read_adapter.py    Phase 1b 只读 REST 适配器原型（serve / selftest）
├─ parse_dhsln.py        .dhsln 解析器（本模块自带）
├─ README.md
└─ .gitignore            忽略 outputs/、缓存等本地运行产物
```

## 运行

在仓库根目录执行（`--inbox` 指向原始实验目录，`--out` 指向本地输出目录，输出目录被 `.gitignore` 忽略）：

```bash
# 构建契约输出
python donghua/fusion_phase1/dh_phase1_local.py build --inbox "<inbox路径>" --out outputs/outbox_fusion

# 查看状态 / 校验
python donghua/fusion_phase1/dh_phase1_local.py list --out outputs/outbox_fusion
python donghua/fusion_phase1/dh_phase1_local.py verify --out outputs/outbox_fusion

# 导出确认模板并批量确认
python donghua/fusion_phase1/dh_phase1_local.py export-confirm --out outputs/outbox_fusion --file outputs/confirm_batch.json
python donghua/fusion_phase1/dh_phase1_local.py confirm --out outputs/outbox_fusion --file outputs/confirm_batch.json

# dataset / 比较 / run_boundary
python donghua/fusion_phase1/dh_phase1_local.py build-dataset --out outputs/outbox_fusion --kind std_vs_pbsf_characterization --rule-version 1.0 --members-json outputs/members.json
python donghua/fusion_phase1/dh_phase1_local.py compare --out outputs/outbox_fusion --dataset-id <dataset_id>
python donghua/fusion_phase1/dh_phase1_local.py run-boundary --out outputs/outbox_fusion --experiment-id <id> --recorded-by tester --source-ref ref-1 --reason "same path restart"

# Phase 1b 只读 REST 适配器
python donghua/fusion_phase1/dh_read_adapter.py selftest --out outputs/outbox_fusion
python donghua/fusion_phase1/dh_read_adapter.py serve --out outputs/outbox_fusion --port 18095
```

## 测试

离线自检（合成小样本，不依赖真实实验数据、盒子、外网）：

```bash
python -m py_compile app/*.py tests/*.py
python tests/selftest_fusion_phase1.py
bash scripts/check.sh
```

## 边界与未覆盖

- 本模块是 Phase 1 文件批次原型，不含 Phase 1.5 真实分段解码；
- 不含 Phase 2 日志实时只读观察器；
- 不含平台生产代码集成（只提供只读适配器原型）；
- 不提交 `outputs/` 等运行产物和任何真实实验数据；
- 不修改 `donghua/app/pipeline/` 既有解析器与其他业务模块。
