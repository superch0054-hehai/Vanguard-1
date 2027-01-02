# Detail 本地发送代理

本目录是部署在本地 Windows 电脑上的发送端，第一版使用 Python 标准库即可运行，
不保存或使用 TDengine 凭据，也不直接执行数据库 SQL。

处理范围：

```text
Data_Original_800mAh/*_Detail*.xlsx
Data_Original_1000mAh/*_Detail*.xlsx
```

程序显式扫描配置的来源分组，不递归扫描 `D:\温大数据`，不会处理
`Cycle`、`Statis`、`Data_Processed_*` 或 Office 临时文件。

## 动态分卷

分卷数不写死。发送端按文件名解析：

- `*_Detail.xlsx`：第 1 卷
- `*_Detail_002.xlsx`：第 2 卷
- 后续同理，直到该数据集实际存在的最后一卷

因此同一套代码可以处理 1 卷、3 卷、16 卷或其他卷数。程序要求同一数据集的
分卷号从 1 连续且无重复，文件前缀一致；缺卷、重复卷或多前缀会停止并报错。
如果存在 `_READY.json`，其中的文件清单必须与实际文件完全一致。

## 配置

复制并修改：

```powershell
Copy-Item local_sender\config.example.toml local_sender\config.toml
$env:METAL_IMPORTER_TOKEN = (
  & ssh neware-10 "sudo sed -n 's/^METAL_IMPORTER_TOKEN=//p' /etc/metal-importer/env"
).Trim()
```

`config.example.toml` 默认连接 `https://10.208.17.75:8443`，使用随包提供的
`metal-importer.crt` 校验服务器证书。不要把令牌写进配置文件或仓库。

当前示例的 `Dongzhen_Lyu_003` 不需要任何代码修改。先运行：

```powershell
py -m local_sender.cli scan --config local_sender\config.toml
```

输出中的 `expected_part_count` 就是该目录实际发现的连续分卷数。

发送单份数据集：

```powershell
py -m local_sender.cli send `
  --config local_sender\config.toml `
  --source-group Data_Original_1000mAh `
  --dataset-directory Dongzhen_Lyu_003
```

等待金属机完成导入并验收：

```powershell
py -m local_sender.cli send `
  --config local_sender\config.toml `
  --source-group Data_Original_1000mAh `
  --dataset-directory Dongzhen_Lyu_003 `
  --wait-import
```

持续扫描并发送：

```powershell
py -m local_sender.cli run --config local_sender\config.toml
```

查询本地台账或刷新服务器状态：

```powershell
py -m local_sender.cli status --config local_sender\config.toml
py -m local_sender.cli status --config local_sender\config.toml --remote
```

## 完成检测

优先读取数据集目录下的 `_READY.json`。支持以下格式：

```json
{
  "expected_part_count": 3,
  "files": [
    "Dongzhen_003_Detail.xlsx",
    "Dongzhen_003_Detail_002.xlsx",
    "Dongzhen_003_Detail_003.xlsx"
  ]
}
```

也可以在文件项中提供 `filename`、`file_size`、`sha256`。发送前会核对文件清单；
提供大小或哈希时也会核对对应值。

没有完成标记时，必须同时满足：

- 文件可以取得独占锁，不在写入或 Excel 打开状态
- `.xlsx` ZIP 结构和 CRC 完整
- 文件大小与修改时间连续多次扫描不变
- 修改时间和稳定等待时间达到配置阈值

默认无 `_READY.json` 时至少等待 30 秒，并通过两次扫描确认稳定。`--no-wait-ready`
只供人工确认文件已写完时使用。

## 上传与恢复

上传前按 1 MiB 分块计算每个 Excel 的 SHA-256，生成数据集清单。上传文件正文采用
流式 HTTP PUT，不会把完整 Excel 读入一个 `bytes` 对象。

本地 SQLite 台账保存：

- 数据集、上传任务 ID、清单哈希
- 每个分卷的本地路径、大小、SHA-256
- 上传次数、最近 HTTP 状态、服务器回执和错误
- `validated`、`uploading`、`received`、`verified`、`failed` 状态

相同清单重复创建任务时，服务器返回原有 `upload_id`；服务器已经接收且哈希一致的
分卷会跳过，不再重复上传。429、5xx 和网络中断采用指数退避；409、401、403、
413 等明确错误不会盲目重试。

`received`/`uploading` 本地状态只表示传输情况，最终仍以服务器任务状态
`verified` 为准。

