# 金属机 Detail 接收与 TDengine 导入程序

这是部署到 `10.208.17.75` 的裸金属侧程序，对应
`TDengine-Excel明细导入-代码设计说明书.md`。它只处理
`Data_Original_*/*_Detail*.xlsx`，不处理 `Cycle`、`Statis` 或
`Data_Processed_*`。

## 运行结构

```text
发送端
  POST /api/v1/import-datasets
  PUT  /api/v1/import-datasets/{upload_id}/parts/{part_no}
          │
          ▼
metal-importer.service（接收与归档）
  staging → 大小/SHA-256 校验 → archive → SQLite 任务状态
          │
          ▼  清单中的全部分卷到齐
metal-importer-worker.service（单工作进程）
  schema 校验 → 全数据集预检 → taosws WebSocket 批量写入 → 数据库验收
```

接收和导入是两个进程。HTTP `201` 只表示文件安全归档，不表示已经写入
数据库；只有任务状态为 `verified` 才算导入完成。

## 文件

```text
metal_importer/
  server.py       上传与状态 API
  worker.py       后台导入进程
  engine.py       两遍预检、唯一时间戳、qc_flags、验收
  workbook.py     仅用标准库的 XLSX 流式读取与字段解析
  tdengine.py     taosws WebSocket 批量写入、重连及 schema 校验
  ledger.py       SQLite 接收/导入台账
  manifest.py     清单、分卷和子表命名规则
  cli.py          本地预检、清单生成、任务查询与重试
deploy/
  install.sh
  metal-importer.service
  metal-importer-worker.service
  metal-importer.env.example
```

程序在金属机上使用 Ubuntu 自带 Python 3.12，仅增加官方
`taos-ws-py==0.7.1` WebSocket 驱动；不依赖 `openpyxl`、`taospy`、
FastAPI 或 httpx。Worker 通过 `taosws` 连接本机
`ws://127.0.0.1:6041`，再由 taosAdapter 写入 taosd，不使用 REST SQL。

## 安装

把整个目录复制到金属机后执行：

```bash
sudo bash deploy/install.sh
sudo install -m 0600 /etc/metal-importer/env.example /etc/metal-importer/env
sudo vi /etc/metal-importer/env
sudo vi /etc/metal-importer/config.toml
sudo systemctl enable --now metal-importer metal-importer-worker
```

`deploy/install.sh` 会把随包提供的 `taos-ws-py==0.7.1` manylinux wheel
解压到 `/opt/metal-importer/vendor`，无需金属机安装 pip 或访问 PyPI。

`/etc/metal-importer/env` 至少包含：

```text
METAL_IMPORTER_TOKEN=<高熵专用令牌>
TDENGINE_USERNAME=root
TDENGINE_PASSWORD=<数据库密码>
```

生产环境还应在 `[server]` 配置 `tls_cert` 与 `tls_key`，或者把服务放在
受控反向代理后。不要把令牌或数据库密码写入代码或日志。

## 先验 schema

程序不会自动创建、修改或删除正式数据库、超级表和子表。先由管理员执行
`tdengine_detail_schema.sql`，再检查：

```bash
sudo PYTHONPATH=/opt/metal-importer/vendor:/opt/metal-importer \
  python3 -m metal_importer.cli check-schema \
  --config /etc/metal-importer/config.toml \
  --env-file /etc/metal-importer/env \
  --dataset-id Data_Original_1000mAh/Dongzhen_Lyu_001
```

当前示例必须检查到子表 `detail_e5a24912d5154fe7ce7005d3`，标签为
`Data_Original_1000mAh/Dongzhen_Lyu_001` 和 `provisional`。若结构不同，
工作进程会在导入前停止。

## API

除 `/healthz` 外，所有请求都要带 `Authorization: Bearer <token>`。

创建清单：

```http
POST /api/v1/import-datasets
Content-Type: application/json
```

清单格式由 `metal_importer.cli manifest` 生成：

```bash
python3 -m metal_importer.cli manifest \
  --source-group Data_Original_1000mAh \
  --dataset-directory Dongzhen_Lyu_001 \
  --dataset-dir /path/to/Dongzhen_Lyu_001
```

上传分卷：

```http
PUT /api/v1/import-datasets/{upload_id}/parts/{part_no}
Authorization: Bearer <token>
X-File-SHA256: <manifest sha256>
X-File-Size: <manifest file_size>
X-Idempotency-Key: <dataset_id:part_no:sha256>
Content-Type: application/octet-stream
```

相同哈希重复上传返回 `200`；首次接收返回 `201`；同分卷不同内容返回
`409`。服务器必须收到清单中的全部分卷后才开始预检。

查询任务：

```http
GET /api/v1/import-datasets/{upload_id}
```

主要状态依次为：

```text
waiting_for_parts → ready_for_import → preflighting
→ preflight_passed → importing → verified
```

失败状态保留在 SQLite 和 API 中，不会删除归档。确认可重试后执行：

```bash
sudo PYTHONPATH=/opt/metal-importer/vendor:/opt/metal-importer \
  python3 -m metal_importer.cli retry \
  --config /etc/metal-importer/config.toml \
  --env-file /etc/metal-importer/env \
  --upload-id <upload_id>
```

## 当前示例的只读预检

在源文件所在机器上可以直接预检，不连接 TDengine：

```bash
python3 -m metal_importer.cli preflight \
  --source-group Data_Original_1000mAh \
  --dataset-directory Dongzhen_Lyu_001 \
  --dataset-dir "D:/温大数据/Data_Original_1000mAh/Dongzhen_Lyu_001"
```

验收基线：

- 16 卷，共 `4,192,227` 条物理记录
- `source_seq` 范围 `1..4,192,224`
- 3 条与上一物理行完全相同的记录，`qc_flags` 包含 `4`
- 最大同原始秒物理行数为 3
- 原始时间 `2021-04-30 20:48:30..2021-06-19 11:45:06`

时间戳按固定 UTC+8 解析原始秒，再加该秒内从 0 开始的物理行序。完全重复
行也占用新的行序，因此不会互相覆盖。相同文件重跑会生成完全相同的
`ts` 和 `qc_flags`。

## 测试

```bash
python3 -m unittest discover -s tests -v
```

