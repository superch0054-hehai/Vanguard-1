# Cycle / Statis PostgreSQL 汇总导入器

本程序把电池测试的 `Cycle` 和 `Statis` 工作簿导入 PostgreSQL，并通过
TDengine Detail 聚合补齐点数、源序列范围和质量位统计。

## 存储分工

```text
TDengine cycle_data.detail_point_v1
    逐点 Detail

PostgreSQL battery_summary / schema cycle
    cycle.cycle_summary     Cycle，每循环一行
    cycle.step_summary      Statis，每工步一行
    cycle.dataset_registry  数据集和 TDengine 子表绑定
    cycle.import_batch      来源文件批次
    cycle.import_issue      审计和质量提示
```

不建立独立的 `statis` schema；Statis 是 `cycle.step_summary`，与
`cycle.cycle_summary` 放在同一事务域中。

## 与 Detail 的关联

PostgreSQL 与 TDengine 不建立跨库外键，使用稳定业务键关联：

```text
step_summary.dataset_id = Detail.dataset_id
step_summary.cycle_no   = Detail.cycle_no
step_summary.step_no    = Detail.step_no
```

`cycle.dataset_registry` 同时保存每个数据集的物理目标：

```text
detail_database  cycle_data
detail_stable    detail_point_v1
detail_table     detail_<sha256(dataset_id) 前 24 位>
```

`step_summary` 还保存从 Detail 聚合得到的：

- `first_source_seq`
- `last_source_seq`
- `point_count`
- `qc_point_count`
- `start_ts`

导入时程序会查询 TDengine，要求 Statis 与 Detail 的
`cycle_no + step_no` 键集合完全一致，并在 PostgreSQL 保存点数及源序列范围。

## 表

- `cycle.dataset_registry`
- `cycle.import_batch`
- `cycle.cycle_series`
- `cycle.cycle_summary`
- `cycle.step_summary`
- `cycle.import_issue`
- 视图 `cycle.cycle_summary_with_retention`

DDL 位于项目根目录 `postgresql_summary_schema.sql`。

## 部署依赖

金属机需要：

- PostgreSQL 16
- `battery_summary` 数据库
- `cycle_admin`、`cycle_importer`、`cycle_reader`、`cycle_auditor`
- `cycle_importer_app` PostgreSQL 登录角色
- `/etc/battery-summary/env`
- `/opt/metal-importer` 中的 `metal_importer` 与 `taosws`
- `/opt/battery-summary-importer/summary_importer`
- `/var/lib/metal-importer/summary-source/<dataset_id>/`

`/etc/battery-summary/env` 包含 PostgreSQL 连接信息和 TDengine 凭据，
权限应为 `root:metal-importer 0640`。

## 导入命令

```bash
sudo -u metal-importer \
  env PYTHONPATH=/opt/metal-importer/vendor:/opt/metal-importer:/opt/battery-summary-importer \
  python3 -m summary_importer.cli import-dataset \
  --dataset-id Data_Original_1000mAh/Dongzhen_Lyu_001 \
  --display-name Dongzhen_Lyu_001 \
  --cycle-file /var/lib/metal-importer/summary-source/Data_Original_1000mAh/Dongzhen_Lyu_001/Dongzhen_001_Cycle.xlsx \
  --statis-file /var/lib/metal-importer/summary-source/Data_Original_1000mAh/Dongzhen_Lyu_001/Dongzhen_001_Statis.xlsx \
  --config /etc/metal-importer/config.toml \
  --env-file /etc/battery-summary/env
```

程序在一个 PostgreSQL 事务中写入：

1. 数据集登记与 TDengine 子表绑定；
2. Cycle 和 Statis 两个来源批次；
3. 循环序列和基线容量；
4. Cycle 汇总；
5. Statis 工步汇总；
6. 零放电容量等质量提示。

任一校验或写入失败会回滚整个事务。

## 当前样例验收

`Dongzhen_Lyu_001`：

```text
Cycle：683 行，循环 1..683
Statis：4,107 行，工步 1..4,107
Detail 点数：4,192,227
```

`Dongzhen_Lyu_002`：

```text
Cycle：772 行，循环 1..772
Statis：4,629 行，工步 1..4,629
Detail 点数：3,758,322
```

两个数据集最后一个循环放电容量均为 0，已保留并生成
`ZERO_DISCHARGE_CAPACITY` 警告。

