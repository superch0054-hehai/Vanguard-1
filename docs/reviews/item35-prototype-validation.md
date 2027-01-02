# Item 35：原型对齐修复与验证报告

日期：2027-01-02
工作区：`feat/agent-design`
远端基线：`upstream/main` / `FETCH_HEAD` = `1794a05a3228fb3d7bbfc1fa1a47923b57ac2b95`（本次 `git fetch upstream main` 成功，远端与缓存一致）
修复前 HEAD：`36a793d1a38546ef7704572c1af2bcba03b2298a`
实现提交：`d73dfe8`（`fix(ui): preserve AI prefills and complete overview data`）<br>
复审修复提交：`0b7ca17`（214 快照聚合、东华卡片目标、展开后定位）
本轮修复已提交：最近样品跨设备关联状态与档案入口、设备状态及快捷入口

## 修改内容

- AI 路由预填在 HTML 中只进入经 `html.escape` 转义的 textarea value，并由 `data-route-prefill` 标记。JS 在异步会话列表返回前就锁定新会话状态；历史存在时不打开、不回放旧会话，预填不自动发送。用户手动发送仍走既有 `/ai/ask` 流程。
- 总览最近样品取 manifest 的真实记录；设备卡从设备 registry、逐设备 Neware 实时快照和东华 health/catalog 汇总；214 的异常按其 80 个注册通道独立统计。超声设备没有 registry 或数据接口，不作为可操作设备卡呈现；未加入任何原型样例数据。
- 总览增加设备异常区、快捷入口和独立 AI 助手入口。通道总数按 registry 汇总 188 与 214 的 88 个已登记通道；已注册设备完全缺少快照时明确显示“暂无实时快照”警告。188 与 214 各有设备页和数据档案入口，东华提供数据档案与报告入口。
- 离线/暂停通道仍链接到对应设备页；没有待确认报告时显示空状态。
- 待确认报告入口改为 `/neware/ai?pending=1`；AI 页立即读取既有 `/ai/pending`，在确认区展开后再定位可操作内容。开始生成仍须用户点击既有确认按钮，服务端沿用原校验及报告启动流程。
- 未改变新威设备控制 API、Agent 工具权限或报告确认服务端契约。

## 原型页面映射

原型共有 19 个 `page-*` 页面。新版总览 `page-accueil2` 对应 `/today`；旧版 `page-accueil` 是同一路由的早期原型，不另建生产页面。当前 `/neware` 保留为既有独立 AI 助手入口。工作台 `/today` 对应真实 manifest、快照、东华状态、报告状态和待处理请求，不呈现原型中的演示样品或虚构告警。

| 原型页 | 当前入口 / 处理 | 数据与交互 |
|---|---|---|
| `page-accueil2`, `page-accueil` | 新版 `/today`；`page-accueil` 为旧原型，`/neware` 保持既有 AI 助手入口 | manifest 最近样品、电芯循环与显式样品/批次键下的东华 EIS/CV 关联、Neware snapshots、东华 health/catalog；三台已接入设备卡状态、各设备页面/档案快捷入口、异常区与空状态 |
| `page-ia` | `/neware/ai` | `/ai/sessions`、`/ai/sessions/messages`、`/ai/ask` SSE、`/ai/agent/health`、`/ai/pending`；预填不自动发送 |
| `page-steps`, `page-steps-complet`, `page-steps-source`, `page-steps-lib`, `page-steps-recent` | `/neware/steps` 的模板、来源/保护、计算、预览和导出流程 | `/neware/steps/api/catalog`、`analyze`、`compute`、`revise`、`export`、`xml` |
| `page-bts`, `page-bts214`, `page-dh` | `/neware/devices/bts`、`/neware/devices/bts214`、`/neware/datasets/donghua`（旧 `/neware/devices/dh` 会重定向至此） | 新威通道实时快照；东华 catalog；保持只读展示及原设备权限边界 |
| `page-data`, `page-data214`, `page-datadh` | `/neware/datasets/neware`、`neware214`、`donghua` | 新威归档 manifest/bucket 与东华 catalog；空数据仍使用现有空状态 |
| `page-rnew`, `page-rbts` | `/neware/reports/new`（含 `instrument` 参数） | 既有设备和真实数据集选择、报告草稿/预览流程 |
| `page-reports`, `page-rdh` | `/neware/reports`、`/neware/reports/donghua` | 既有 Neware 报告历史及东华表征报告流程 |
| `page-analyse` | `/neware/analysis` | 现有数据集选择和分析 API |

原型中的固定样品编号、无法由共同显式键证明的样品关联、保存/导出演示结果及虚构告警均未接入运行页面；缺少关联键时显示未关联，并仍可打开各自档案。

## 验证

item 36 定向验证：`bash scripts/check.sh --only selftest_ui_models.py selftest_ui_routes.py selftest_ui_ai.py selftest_write_auth.py`：4/4 套件通过，0 skip；`git diff --check` 通过。item 37 同样运行这 4 套，覆盖生产 `_manifest_row`→`rebuild_manifest`→`list_experiments`→`_donghua_peers` 的显式键关联、Neware 缺键/不匹配时未关联，以及 `grid_live.status_view` 的真实输出到运行/完成/告警映射、设备入口和待确认定位。matplotlib、私有东华数据、numpy/scipy 与真实浏览器引擎未验证，不计为通过。

- 定向：`bash scripts/check.sh --only selftest_ui_ai.py selftest_ui_routes.py selftest_ui_models.py selftest_ui_layout.py selftest_write_auth.py`：5/5 套件通过，0 skip。模型测试覆盖 88 通道总数、缺失 214 快照告警和 188/214 数据入口。
- 全量：`PATH=/tmp/item35-bin:$PATH bash scripts/check.sh`：76 套，70 PASS、6 FAIL；13 条 SKIP 记录分布在 9 套。没有套件以 137 退出。该次运行包含最新 overview alert 排序与稀疏快照回归。
- 6 个全量失败套件均由环境缺少 matplotlib 引起：`selftest_analysis_pipeline.py`、`selftest_console_snapshot.py`、`selftest_figures_mpl.py`、`selftest_report.py`、`selftest_report_mass.py`、`selftest_source_binding.py`。`console_snapshot` 的 17 项 SVG/渲染断言都因该导入失败。
- 首次全量运行还暴露本机没有 `python` 命令，导致 `selftest_deploy.py` 的临时假 SSH 脚本无法启动。使用 `/tmp/item35-bin/python -> /usr/bin/python3` 兼容入口重跑后 `selftest_deploy.py` 通过；没有修改项目部署脚本、SSH 配置或安装依赖。
- `vendor/dh_pkgs` 不存在，系统 Python 3.12.3 无 matplotlib；项目已有 `scripts/dh_setup.sh` 要求的离线包也不在工作区，故未更改依赖或部署环境。
- SKIP 来自缺少本机东华样本目录，以及报告级测试缺少 numpy/scipy。Node 22.23.3 的 DOM/VM 行为测试、真实控制台 HTTP 路由冒烟、模型/快照测试和写权限测试均通过；本机没有 Chromium/Playwright 等浏览器运行时，因此未声称完成真实浏览器引擎截图验收。
- `python3 -m compileall -q app/ui tests/selftest_ui_ai.py tests/selftest_ui_models.py tests/selftest_ui_routes.py` 与 `git diff --check` 通过。

## PR 复审

首轮 PR 评审 bot 指出 3 项问题：总览未聚合 214 快照、东华设备卡落到旧重定向入口、确认区在填充内容前滚动。修复与回归已并入 `0b7ca17`。
第二轮 bot 复审确认上述修复，并指出三项总览遗漏：总通道数仍硬编码为 8、缺少 214 快照时未告警、所有数据集入口只到 188 列表。本轮已修复并补充对应测试。
第三轮 bot 复审指出：大量 188 单通道异常可能挤掉 214 缺失快照警告，且只收到一条运行快照时未提示其他通道缺失。第四轮复审又指出 188 暂停告警可能遮住 214 的部分通道故障。已针对登记通道少于预期的情况显示快照不完整提示，并在裁剪前将 214 异常排在 188 之前；模型测试覆盖稀疏运行快照、混合设备故障和 214 部分快照。
最终只读 PR 复审检查 `b0d9bc8`，报告上述路径无具体剩余问题。复审方没有重跑测试；作者在复审前已完成定向及全量运行。本机没有 Chromium/Playwright，真实浏览器引擎验证未完成。作者未自行判定评审合格。


item 36 修复：最近样品新增电芯循环及东华 EIS/CV 同行信息；只使用两侧相同的 `sample_id`、`barcode` 或 `batch_id` 显式键关联，关联实验可打开既有东华分析页，缺键时明确显示未关联并保留档案入口。item 37 修复：东华 `_manifest_row`/重建链路透传已有显式关联键，不从实验名或路径推导；设备快照按 `status_view` 实际值分类，`running` 为运行，`warn`+`deviceStatus=finish/stop` 为完成，其余 `warn`、`error`、`offline` 为告警；东华 health online 显示正常。模型/路由使用临时 manifest 和 `status_view` 输出验证；私有东华目录/数据未验证。设备卡继续提供 188、214 与东华现有页面/档案或报告入口，新威动作沿用原权限/确认流程；待确认报告仍需用户点击批准后才开始。
