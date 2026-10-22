# -*- coding: utf-8 -*-
"""指令条：把一句话解析成白名单动作。规则优先，保证断网/模型不可用时也能用。"""

EXAMPLES = [
    "用 PBSF 数据生成对比报告",
    "生成一份报告",
    "演示一下生成过程（不调模型）",
    "打开报告库",
]


def parse(text, dataset_list):
    t = (text or "").strip()
    low = t.lower()
    if not t:
        return {"action": "unknown", "reply": "请输入指令，或者直接点“生成报告”。",
                "examples": EXAMPLES}

    if any(k in t for k in ("报告库", "历史", "之前的报告", "已有报告")):
        return {"action": "library", "reply": "已打开报告库。"}

    if any(k in t for k in ("帮助", "怎么用", "教程", "说明")):
        return {"action": "help", "reply": "三步：选数据集 → 点生成 → 看进度、下载报告。"}

    wants = any(k in t for k in ("生成", "出一份", "来一份", "跑一份", "做一份", "报告"))
    if not wants:
        return {"action": "unknown",
                "reply": "我只认“生成报告 / 打开报告库 / 帮助”这几类指令。",
                "examples": EXAMPLES}

    mock = any(k in t for k in ("演示", "示例", "mock", "不调模型", "测试版"))
    dataset_id = None
    for d in dataset_list:
        keys = [d["id"], d.get("name", "")]
        if any(k and (k.lower() in low or k in t) for k in keys):
            dataset_id = d["id"]
            break
    if dataset_id is None:
        if len(dataset_list) == 1:
            dataset_id = dataset_list[0]["id"]
        else:
            return {"action": "clarify", "reply": "你要用哪一组数据？",
                    "datasets": [{"id": d["id"], "name": d.get("name")} for d in dataset_list]}

    name = next((d.get("name", d["id"]) for d in dataset_list if d["id"] == dataset_id), dataset_id)
    mode = "演示模式（不调模型）" if mock else "正式模式（调用盒子 35B 模型）"
    return {
        "action": "generate",
        "dataset_id": dataset_id,
        "mock": mock,
        "reply": f"将使用「{name}」生成报告，{mode}。确认后开始。",
        "explain": [
            f"数据集：{name}",
            "报告类型：CV / EIS / LSV 对比分析",
            f"运行方式：{mode}",
        ],
    }
