提示词包（fusion 报告族，独立于 scaffold/提示词/；PR-4 按式样 2.0 校准）
- _system_prompt.txt：系统提示词（数据纪律/数字白名单/术语/输出格式/单设备边界）
- _schema.json：各 AI 块输出类型与键（与 fusion_report_build._ai_schema 一致，键固定不改）
- <BLOCK_ID>.txt：各 AI 块写法要求；文件名与块 ID 完全一致（如 3.1.txt、4.1_1.txt、TBL_MAIN.txt）
- 块 ID 清单：SUM1-3、TBL_MAIN、TBL_2_3、TBL_3_5、3.1-3.4、4.1_1..3、4.2_1..4、4.3_1..2、4.4_1..5、5.1_1..2、5.2
- 术语：统一「库仑效率」「首圈库仑效率」；4.1/4.2 编号前缀由模板添加，AI 输出不带前缀；4.4 为无编号独立段落。
