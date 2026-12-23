"""模板工步库：目录加载、指令匹配、电流计算与候选工步导出。"""
from __future__ import annotations

import copy
import json
import math
import re
import unicodedata
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from functools import lru_cache

import paths

CATALOG_PATH = paths.CONFIG_DIR / "step_library" / "catalog.json"
XML_DIR = CATALOG_PATH.parent / "xml"

DEC = r"(?:0|[1-9]\d*)(?:\.\d+)?"
COUNT = r"[1-9]\d*"
ALIAS = {
    "钴酸锂": "LCO",
    "NMC811": "NCM811",
    "三元811": "NCM811",
    "硬碳": "HC",
    "LFPPEO": "LFP-PEO",
    "LNMO/GR": "LNMO-Gr",
    "LNMO-GR": "LNMO-Gr",
    "硅碳": "SIC",
}
MREG = re.compile(r"(?:钴酸锂|NCM811|NMC811|三元811|LCO|LFP[-/]?PEO|LNMO[-/]GR|硬碳|HC|硅碳|SIC|HAP)")
MORE = [
    ("L01", re.compile(r"ICI|间歇断流|短时断流")),
    ("L02", re.compile(r"分段快充|多段快充")),
    ("L03", re.compile(r"开路电压|OCV")),
    ("L04", re.compile(r"日历老化")),
    ("L05", re.compile(r"储锂法|AURBACH")),
    ("T06", re.compile(r"中途恒压|预恒压|活化中.*恒压|3\.85V.*(?:24H|小时)")),
    ("T05", re.compile(r"浮充|漏电流|阶梯恒压充电")),
    ("T07", re.compile(r"自放电")),
    ("T08", re.compile(r"EIS|阻抗")),
    ("T09", re.compile(r"GITT|间歇恒流")),
    ("T10", re.compile(r"PITT|阶梯恒压测试")),
    ("T11", re.compile(r"CITT|分段恒流恒压")),
    ("T12", re.compile(r"容量标定|定容|测容量")),
    ("T13", re.compile(r"DCIR|内阻")),
    ("T14", re.compile(r"HPPC|双向脉冲")),
    ("T15", re.compile(r"SOC|回充")),
    ("T16", re.compile(r"锂铜|LI[-|/]*CU")),
    ("T17", re.compile(r"锂锂|LI[-|/]*LI|CCD|对称电池")),
]


class StepLibraryError(ValueError):
    pass


def _check(cond, message: str) -> None:
    if not cond:
        raise StepLibraryError(message)


def _jsnum(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value == 0:
            return "0"
        if value.is_integer() and abs(value) < 1e21:
            return str(int(value))
        if 1e-6 <= abs(value) < 1e21:
            text = format(Decimal(repr(value)), "f")
            return text.rstrip("0").rstrip(".") if "." in text else text
        return re.sub(r"e([+-])0+(\d+)", r"e\1\2", repr(value))
    return str(value)


def _jsval(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return _jsnum(value)
    return str(value)


def _js_exp(value: float) -> str:
    text = f"{value:.6e}"
    return re.sub(r"e([+-])0+(\d+)", r"e\1\2", text)


@lru_cache(maxsize=1)
def load_catalog() -> dict:
    raw = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    families = {f["id"]: f for f in raw["families"]}
    profiles = raw["profiles"]
    by_id = {p["id"]: p for p in profiles}
    return {
        "families": families,
        "family_list": raw["families"],
        "profiles": profiles,
        "by_id": by_id,
        "open": [p for p in profiles if p.get("editable")],
        "counts": raw.get("counts") or {},
        "source": raw.get("source") or {},
    }


def _xml_text(profile_id: str) -> str:
    return (XML_DIR / f"{profile_id}.xml").read_text(encoding="utf-8")


def clean(value) -> str:
    text = "" if value is None else str(value)
    text = unicodedata.normalize("NFKC", text).strip().upper()
    return re.sub(r"[\u200b-\u200d\ufeff]", "", text)


def v_text(profile: dict) -> str:
    if profile.get("lower") is not None and profile.get("upper") is not None:
        return f"{_jsnum(profile['lower'])}–{_jsnum(profile['upper'])} V"
    return ""


def qty(value: float) -> float:
    return float(f"{value:.10f}")


def _cn(text: str) -> str:
    digits = "零一二三四五六七八九"
    text = text.replace("两", "二").replace("〇", "零")
    if text and all(c in digits for c in text):
        return "".join(str(digits.index(c)) for c in text)
    ret = 0
    last = 0
    prev = 10000
    for c in text:
        n = digits.find(c)
        if n >= 0:
            _check(not last, "中文圈数不明确，请用数字输入。")
            last = n
        else:
            k = {"千": 1000, "百": 100, "十": 10}.get(c)
            _check(k is not None and k < prev and (last or (k == 10 and not ret)), "请用数字输入圈数。")
            ret += (last or 1) * k
            last = 0
            prev = k
    if last and prev > 10 and "零" not in text:
        raise StepLibraryError("圈数可能有歧义，请用数字输入。")
    return str(ret + last)


def numeral(text: str) -> str:
    return re.sub(r"[〇零一二两三四五六七八九十百千]+(?=\s*[圈次])", lambda m: _cn(m.group(0)), text)


def samples(text) -> list[dict]:
    raw = str(text or "").replace("\ufeff", "", 1).strip()
    lines = [line for line in re.split(r"\r?\n", raw) if line.strip()]
    if lines and re.match(r"^(样品编号|样品|编号|sample_id|id)[,，\t]", lines[0], re.I) and re.search(r"质量|mass", lines[0], re.I):
        lines = lines[1:]
    _check(lines and len(lines) <= 128, "请填入 1 至 128 个样品，每行一个。")
    ids: set[str] = set()
    channels: set[str] = set()
    result = []
    for i, line in enumerate(lines):
        cells = [re.sub(r'^"([^"]*)"$', r"\1", cell.strip()) for cell in re.split(r"[,，\t]", line)]
        pre = f"第 {i + 1} 行"
        _check(len(cells) in (2, 3), pre + "应为「样品编号，活性质量」，通道可以留空。")
        sample_id, mass_text = cells[0], cells[1]
        channel = cells[2] if len(cells) == 3 else ""
        _check(bool(re.fullmatch(r"[^\W_](?:[^\W_]|[.()（）\- ]){0,47}", sample_id)), pre + "的样品编号需以文字或数字开头。")
        key = clean(sample_id)
        _check(key not in ids, pre + "的样品编号与前面重复。")
        ids.add(key)
        mg = re.sub(r"\s*mg$", "", mass_text, flags=re.I)
        _check(bool(re.fullmatch(r"(?:0|[1-9]\d*)(?:\.\d{1,3})?", mg)) and 0 < float(mg) <= 100,
               pre + "请输入 0 到 100 mg 之间的正数，最多三位小数。")
        if channel:
            ck = re.sub(r"\s", "", clean(channel))
            ck = re.sub(r"\d+", lambda m: re.sub(r"^0+(?=\d)", "", m.group(0)), ck)
            _check(bool(re.fullmatch(r"(?:[^\W_\d]|\d)[\w./\- ]{0,31}", channel)), pre + "的通道备注格式不正确。")
            _check(ck not in channels, pre + "的通道已被占用，请检查清单。")
            channels.add(ck)
        result.append({"id": sample_id, "mass": float(mg), "channel": channel or None})
    return result


def validate_legs(legs: list[dict]) -> None:
    _check(bool(legs), "缺少循环阶段。")
    for b in legs:
        count = b.get("count")
        _check(isinstance(count, int) and not isinstance(count, bool) and 1 <= count <= 9999, "圈数请填 1 至 9999 的整数。")
        for key in ("charge", "discharge"):
            n = b.get(key)
            _check(isinstance(n, (int, float)) and not isinstance(n, bool) and math.isfinite(n) and 0 < n <= 10
                   and abs(n * 10000 - round(n * 10000)) < 1e-8,
                   "倍率须大于 0 且不超过 10C，最多四位小数。")


def _basic(x, n, di=None) -> dict:
    return {"charge": float(x), "discharge": float(di if di is not None else x), "count": int(n)}


def rate_text(b: dict) -> str:
    if b["charge"] == b["discharge"]:
        return f"{_jsnum(b['charge'])}C"
    return f"{_jsnum(b['charge'])}C充{_jsnum(b['discharge'])}C放"


def label(profile: dict, i: int) -> str:
    if profile.get("role") == "rate":
        return f"第 {i + 1} 档"
    if profile.get("role") == "act" or (i == 0 and profile.get("role") == "cycle"):
        return "活化"
    return "正式循环" if i == len(profile["legs"]) - 1 else "过渡循环"


def describe(profile: dict, legs: list[dict] | None = None) -> str:
    a = f"{profile['material']} {v_text(profile)}，"
    if profile.get("firstDis"):
        a += "先放后充，"
    if profile.get("role") == "rate":
        if legs is None or legs == profile["legs"]:
            return a + "倍率测试"
        return a + "倍率测试，" + "、".join(f"{rate_text(b)}×{b['count']}圈" for b in legs)
    if profile.get("cccv"):
        a += "恒流恒压，"
    parts = []
    for i, leg in enumerate(legs if legs is not None else profile["legs"]):
        name = label(profile, i)
        rate = f"{_jsnum(leg['charge'])}C充{_jsnum(leg['discharge'])}C放" if profile.get("cccv") and name != "活化" else rate_text(leg)
        parts.append(rate + {"正式循环": "循环", "活化": "活化", "过渡循环": "过渡"}[name] + f"{leg['count']}圈")
    return a + "，".join(parts)


def lookup(text: str) -> str | None:
    q = re.sub(r"\s", "", clean(text))
    catalog = load_catalog()
    for family_id, pattern in MORE:
        if pattern.search(q) or catalog["families"][family_id]["name"].upper() in q:
            return family_id
    return None


def _stage_list(rest: str) -> dict:
    blocks: list[dict] = []
    s = rest
    fast = re.fullmatch(
        rf"(?:倍率(?:序列|测试)?|阶梯)[:]?((?:{DEC}C(?:→|>|-|、|,))+{DEC}C)每(?:档|个倍率)({COUNT})圈"
        rf"(?:,?恢复({DEC})C(?:循环)?({COUNT})圈)?(?:,?随后({DEC})C(?:循环)?({COUNT})圈)?",
        s,
    )
    if fast:
        for t in re.finditer(r"(\d+(?:\.\d+)?)C", fast.group(1)):
            blocks.append(_basic(t.group(1), fast.group(2)))
        if fast.group(3):
            blocks.append(_basic(fast.group(3), fast.group(4)))
        if fast.group(5):
            blocks.append(_basic(fast.group(5), fast.group(6)))
        return {"role": "rate", "legs": blocks}
    if re.fullmatch(r"(?:倍率测试|倍率|原倍率表|阶梯倍率|分档循环)", s):
        return {"role": "rate", "legs": None}
    if s.startswith("倍率测试,"):
        for bit in re.split(r"[、,]", s[5:]):
            a = re.fullmatch(rf"({DEC})C(?:充({DEC})C放)?[×X*]({COUNT})圈", bit)
            _check(a is not None, "倍率档位请写成 0.1C×5圈、0.2C×5圈。")
            blocks.append(_basic(a.group(1), a.group(3), a.group(2)))
        return {"role": "rate", "legs": blocks}
    s = re.sub(r"(活化|循环|过渡)(?:用|以)?(\d+(?:\.\d+)?)C(?=\d+圈)", r"\2C\1", s)
    s = re.sub(r"(^|,)(充电|放电)(\d+(?:\.\d+)?)C", r"\1\3C\2", s)
    s = re.sub(r"C充电?", "C充", s)
    s = re.sub(r"C放电?", "C放", s)
    s = re.sub(r"C充,(\d+(?:\.\d+)?)C放", r"C充\1C放", s)
    staged = re.compile(
        rf"^(?:先|再|然后|接着|随后|进行|以|用|按|的|,)*(?:({DEC})C(?:充({DEC})C放|充放电?)?)(活化|过渡|循环)({COUNT})圈"
    )
    while s:
        a = staged.match(s)
        _check(a is not None, f"没有读懂「{s[:42]}」。请明确活化、循环的倍率和圈数，或从工步库选择原流程。")
        b = _basic(a.group(1), a.group(4), a.group(2))
        b["tag"] = a.group(3)
        b["split"] = bool(a.group(2))
        blocks.append(b)
        s = s[a.end():]
    _check(bool(blocks), "请补充倍率和圈数，例如 0.2C 活化 2 圈，1C 循环 200 圈。")
    if len(blocks) == 2 and blocks[0]["tag"] == "循环" and blocks[1]["tag"] == "活化":
        _check(not re.search(r"先.*循环.*活化|循环\d+圈,?(?:再|然后|接着).*活化", rest), "请核对顺序，常规工步先活化再循环。")
        blocks.reverse()
    tags = "/".join(b["tag"] for b in blocks)
    _check(tags in ("活化", "循环", "活化/循环", "活化/过渡/循环"), "请只给出一组活化、过渡和正式循环条件。")
    return {"legs": blocks, "role": "act" if tags == "活化" else "main" if tags == "循环" else "cycle"}


def choose(options: list[dict], legs: list[dict] | None, forced: str | None = None) -> dict:
    _check(bool(options), "现有工步没有匹配的配置，请核对材料、方向、充电方式与阶段数。")
    catalog = load_catalog()

    def score(p: dict) -> int:
        if not legs:
            return 0
        return sum(
            int(b["count"] != p["legs"][j]["count"])
            + int(b["charge"] != p["legs"][j]["charge"])
            + int(b["discharge"] != p["legs"][j]["discharge"])
            for j, b in enumerate(legs)
        )

    options = sorted(options, key=lambda p: (score(p), p["id"]))
    variants = {p["signature"] + ("" if legs else json.dumps(p["legs"], ensure_ascii=False, separators=(",", ":"))) for p in options}
    if not forced and len(variants) > 1:
        return {"kind": "choose", "options": options, "message": "有多份工步符合要求，搁置、保护、基准或档位不同。请核对后选择。"}
    p = next((a for a in options if a["id"] == forced), None) if forced else options[0]
    _check(p is not None, "所选来源与当前指令不一致，请重新匹配。")
    _check(p.get("editable") and catalog["by_id"].get(p["id"]) is p and (not legs or len(legs) == len(p["legs"])),
           "所选工步无法套用这组参数。")
    plan = [_basic(b["charge"], b["count"], b["discharge"]) for b in (legs if legs is not None else p["legs"])]
    validate_legs(plan)
    for j, b in enumerate(plan):
        raw = p["steps"][p["legs"][j]["ch"] - 1]["limit"].get("Stop_Rate")
        min_rate = float(raw) if raw not in (None, "") else 0.0
        if min_rate:
            _check(b["charge"] > min_rate, f"第 {j + 1} 段的充电倍率需高于恒压截止倍率 {_jsnum(min_rate)}C。")
    return {"kind": "ready", "source": p, "options": options, "legs": plan}


def _condense(q: str) -> str:
    q = re.sub(r"^[,、。:]+", "", q)
    q = re.sub(r"[,、。:]+$", "", q)
    return re.sub(r",+", ",", q)


def solve(text: str, forced: str | None = None) -> dict:
    catalog = load_catalog()
    s = numeral(clean(text))
    s = re.sub(r"(LFP|LNMO)[–—‑−](PEO|GR)", r"\1-\2", s).replace("激活", "活化")
    _check(bool(s) and len(s) < 700, "请输入一条简短的测试需求。")
    family = lookup(s)
    if family:
        return {"kind": "read", "family": family}
    _check(not re.search(r"(?<=\d)[,、\s]+(?=\d)", re.sub(r"(?:NCM|NMC|三元)\s*811", "X", s)),
           "数字之间有空格或逗号，请用小数点表示倍率。")
    s = re.sub(r"\s+", "", s).replace("LFP/PEO", "LFP-PEO")
    s = re.sub(r"(?:希望|我要|我想|需要|请帮我|帮我|给我|请|安排|做一个|做一组|做|进行|测试一下|电池|体系)", "", s)
    s = re.sub(r"(循环|活化)(\d+)次", r"\1\2圈", s)
    s = re.sub(r"[；;]", ",", s)
    hit = MREG.findall(s)
    _check(len(hit) <= 1, "一次请只指定一个材料。")
    material = ALIAS.get(hit[0], hit[0].replace("LFP/PEO", "LFP-PEO")) if hit else None
    if not material and re.search(r"磷酸铁锂|LFP", s):
        raise StepLibraryError("可调整的磷酸铁锂工步标注为 LFP-PEO。请核对电池体系，勿将参数通用于其他电池。")
    s = MREG.sub("", s)
    m = re.search(rf"({DEC})V?(?:-|–|—|~|至|到)({DEC})V", s)
    single = None if m else re.search(rf"({DEC})V", s)
    if m or single:
        _check(not re.search(r"[\d.\-]$", s[: (m or single).start()]), "请核对电压格式。")
    pool = [t for t in catalog["open"] if not material or t["material"] == material]
    if m:
        _check(float(m.group(1)) < float(m.group(2)), "电压下限应低于上限。")
        pool = [p for p in pool if p["lower"] == float(m.group(1)) and p["upper"] == float(m.group(2))]
    if single:
        pool = [p for p in pool if p["upper"] == float(single.group(1))]
    rest = s
    if m:
        rest = rest.replace(m.group(0), "", 1)
    elif single:
        rest = rest.replace(single.group(0), "", 1)
    rest = _condense(re.sub(r"^(?:,|的|在|电压范围|电压窗口)+", "", rest))
    if not material or not m:
        is_rate = bool(re.search(r"倍率|阶梯", rest))
        row = [t for t in pool if (t["role"] == "rate") == is_rate]
        arr = []
        seen = set()
        for t in row:
            key = t["material"] + v_text(t)
            if key in seen:
                continue
            seen.add(key)
            arr.append({"label": f"{t['material']} {v_text(t)}", "query": f"{t['material']} {v_text(t)}，{rest}"})
        _check(bool(arr), "没有找到对应的原始电压范围。请核对材料与电压，或到工步库查看。")
        if not material and not m:
            message = "请确认材料和完整电压范围。"
        elif not material:
            message = "请确认使用的材料。"
        elif single:
            message = "放电到多少伏停止？请选择匹配的电压范围。"
        else:
            message = "请确认测试电压上下限。"
        return {"kind": "ask", "message": message, "choices": arr}
    if not pool:
        ranges = []
        for t in catalog["open"]:
            if t["material"] == material:
                text_range = v_text(t)
                if text_range not in ranges:
                    ranges.append(text_range)
        raise StepLibraryError(f"没有 {material} {m.group(1)}–{m.group(2)} V 的可用工步。已有窗口为 {'、'.join(ranges)}。请核对电压。")
    body = rest.replace("充放电循环", "循环")
    body = re.sub(r"^恒流循环,", "恒流,", body)
    body = body.replace("正式循环", "循环").replace("CC-CV", "CCCV")
    fwd = "先充后放" in body
    back = "先放后充" in body
    _check(not (fwd and back), "充放电顺序有冲突。")
    cv = bool(re.search(r"恒流恒压|CCCV", body))
    cc = bool(re.search(r"恒流|^CC,", re.sub(r"恒流恒压|CCCV", "", body)))
    _check(not (cc and cv), "充电方式有冲突。")
    body = re.sub(r"(?:先充后放|先放后充|恒流恒压充电|恒流恒压|CCCV|恒流充电|纯恒流|恒流|^CC,)", "", body)
    body = re.sub(r"(?:常规循环|常规|长循环),", ",", body)
    body = _condense(body)
    stage = _stage_list(body)
    role, legs = stage["role"], stage["legs"]
    if legs:
        validate_legs(legs)
    options = [
        p for p in pool
        if p["role"] == role
        and (not legs or len(legs) == len(p["legs"]))
        and (not fwd or not p["firstDis"])
        and (not back or p["firstDis"])
        and (not cc or not p["cccv"])
        and (not cv or p["cccv"])
    ]
    if not options:
        if role == "rate" and any(x["role"] == "rate" for x in pool):
            counts = []
            for x in pool:
                if x["role"] == "rate" and len(x["legs"]) not in counts:
                    counts.append(len(x["legs"]))
            raise StepLibraryError(f"倍率段数与源文件不符。该窗口有 {' 或 '.join(str(c) for c in counts)} 段，包含恢复段。也可只写“倍率测试”读取原档位。")
        if role == "main" and any(x["role"] == "cycle" for x in pool):
            raise StepLibraryError("该流程含活化阶段，请写明活化倍率和圈数。")
        raise StepLibraryError("该电压范围下没有匹配的阶段数或充电方式。可从工步库选取真实示例。")
    if all(t["cccv"] for t in options) and (not cv or not legs or not legs[-1].get("split")):
        raise StepLibraryError("此工步采用恒流恒压充电。请写明“恒流恒压”和正式阶段的充、放电倍率，例如“0.2C充1C放循环1000圈”。")
    if legs and all(t["firstDis"] for t in options) and not back:
        raise StepLibraryError("该流程是先放电再充电，请在电压范围后加上“先放后充”确认顺序。")
    return choose(options, legs, forced)


def revise(profile: dict, old: list[dict], text: str) -> dict:
    legs = copy.deepcopy(old)
    _check(not re.search(r"(?<=\d)[,、\s]+(?=\d)", clean(text)), "数字中间请勿留空或加逗号。")
    s = numeral(clean(text))
    s = re.sub(r"\s", "", s)
    s = re.sub(r"^(?:请|帮我|把|将)+", "", s)
    s = re.sub(r"[。]$", "", s)
    _check(bool(s) and profile.get("role") not in ("rate",), "倍率表请直接编辑各档。")
    for part in re.split(r"[,、;]|并且|同时", s):
        part = re.sub(r"^(?:把|将|再)", "", part)
        part = re.sub(r"替换成|改为|改到|换成|调成|调整为|变成", "改成", part)
        m = re.fullmatch(
            rf"(活化|循环|正式循环|正式|过渡)?(圈数|倍率|充电倍率|放电倍率)?(?:从?({DEC})(C|圈))?改成({DEC})(C|圈)",
            part,
        )
        _check(m is not None, "请说明要调整的阶段，例如“活化改成0.5C，循环改成200圈”。")
        section, what, was, unit0, val, unit = m.groups()
        _check(not unit0 or unit == unit0, "修改前后的单位应相同。")
        _check(not what or (what == "圈数") == (unit == "圈"), "字段与单位不一致。")
        only = "charge" if what == "充电倍率" else "discharge" if what == "放电倍率" else None
        ids = []
        for j in range(len(legs)):
            if section:
                section_ok = section in label(profile, j)
            elif was is not None:
                section_ok = True
            elif unit == "圈":
                section_ok = label(profile, j) == "正式循环"
            else:
                section_ok = len(legs) == 1
            if not section_ok:
                continue
            if was is not None:
                if unit == "圈":
                    current_val = legs[j]["count"]
                elif only:
                    current_val = legs[j][only]
                elif legs[j]["charge"] == legs[j]["discharge"]:
                    current_val = legs[j]["charge"]
                else:
                    current_val = float("nan")
                if float(was) != current_val:
                    continue
            ids.append(j)
        _check(len(ids) == 1, "请明确要改哪一段，并核对原数值。")
        b = legs[ids[0]]
        if unit == "圈":
            _check(bool(re.fullmatch(r"\d+", val)), "圈数请使用正整数。")
            b["count"] = int(val)
        elif only:
            b[only] = float(val)
        else:
            _check(b["charge"] == b["discharge"], "充放电倍率不同，请分别指定充电或放电倍率。")
            b["charge"] = b["discharge"] = float(val)
    return choose([profile], legs, profile["id"])


def current(mass_mg: float, basis: float, rate: float) -> float:
    return qty(mass_mg * basis * rate / 1000)


def _round(value: float, precision: int) -> float:
    factor = 10 ** precision
    return math.floor(value * factor + 1e-8 + 0.5) / factor


def compute(plan: dict, text: str) -> dict:
    catalog = load_catalog()
    p = plan["source"]
    legs = plan["legs"]
    rows = samples(text)
    _check(bool(p) and p.get("editable") and catalog["by_id"].get(p["id"]) is p and len(legs) == len(p["legs"]), "工步配置失效。")
    choose([p], legs, p["id"])
    warnings = [
        "仅离线演示，未连接测试柜。",
        "按源文件推断电流精度、质量字段及计数方式，需对照客户端确认。",
        "待核对样品、电极方向、量程、通道、保护、温度和截止条件。",
    ]
    changes = []
    for j, b in enumerate(legs):
        for key in ("charge", "discharge", "count"):
            if b[key] != p["legs"][j][key]:
                changes.append({"stage": j + 1, "key": key, "from": p["legs"][j][key], "to": b[key]})
    out_samples = []
    for row in rows:
        sample_id, mass, channel = row["id"], row["mass"], row["channel"]
        steps = copy.deepcopy(p["steps"])

        def amp(rate: float) -> float:
            exact = current(mass, p["basis"], rate)
            out = _round(exact, p["precision"])
            _check(out > 0, f"样品 {sample_id} 的某个电流按来源精度取整后为零。请核对质量与量程。")
            return out

        stages = []
        for i, leg in enumerate(legs):
            src = p["legs"][i]
            c = steps[src["ch"] - 1]
            d = steps[src["di"] - 1]
            for step, rate in ((c, leg["charge"]), (d, leg["discharge"])):
                step["limit"]["Rate"] = _jsnum(rate)
                step["limit"]["Curr"] = _jsnum(amp(rate))
            steps[src["loop"] - 1]["limit"]["Cycle_Count"] = str(leg["count"])
            stage = {
                "name": label(p, i),
                "start": src["start"],
                "loop": src["loop"],
                "cycles": leg["count"],
                "charge_C": leg["charge"],
                "discharge_C": leg["discharge"],
                "charge_mA": current(mass, p["basis"], leg["charge"]),
                "discharge_mA": current(mass, p["basis"], leg["discharge"]),
                "rounded_charge_mA": float(c["limit"]["Curr"]),
                "rounded_discharge_mA": float(d["limit"]["Curr"]),
            }
            if c["type"] == 7:
                stage["cutoff_C"] = float(c["limit"]["Stop_Rate"])
                stage["cutoff_mA"] = current(mass, p["basis"], float(c["limit"]["Stop_Rate"]))
            stages.append(stage)
        for step in steps:
            if step["type"] in (7, 19):
                if step["type"] == 19:
                    step["limit"]["Curr"] = _jsnum(amp(float(step["limit"]["Rate"])))
                step["limit"]["Stop_Curr"] = _jsnum(amp(float(step["limit"]["Stop_Rate"])))
                _check(float(step["limit"]["Stop_Curr"]) < float(step["limit"]["Curr"]),
                       f"样品 {sample_id} 的截止电流不小于工作电流，请核对倍率和质量。")
        out_samples.append({
            "id": sample_id,
            "mass_mg": mass,
            "channel_note": channel,
            "one_C_mA": current(mass, p["basis"], 1),
            "stages": stages,
            "steps": steps,
        })
    return {
        "status": "DRY_RUN_ONLY",
        "dispatch_allowed": False,
        "version": "0.2",
        "source_id": p["id"],
        "source": p["name"],
        "source_version": p["version"],
        "material": p["material"],
        "template_id": p["family"],
        "initial_rest_s": p["initial"],
        "reference_mAh_g": p["basis"],
        "precision_mA_decimals": p["precision"],
        "lower_V": p["lower"],
        "upper_V": p["upper"],
        "first": "discharge" if p["firstDis"] else "charge",
        "charge_mode": "CCCV" if p["cccv"] else "CC",
        "changes": changes,
        "global_settings": p["global_settings"],
        "warnings": warnings,
        "samples": out_samples,
    }


def xml_for(profile: dict, result: dict) -> str:
    _check(bool(profile) and profile.get("has_xml") and profile.get("editable") and profile.get("version") == "18"
           and len(result["steps"]) == len(profile["steps"]), "当前工步仅支持预览和数据导出。")
    xml = _xml_text(profile["id"])
    scq = int(math.floor(result["mass_mg"] * 1000 + 0.5))

    def replace(body: str, key: str, value) -> str:
        _check(bool(re.fullmatch(r"[\d.eE+\-]+", str(value))), "字段值有误。")
        count = 0

        def sub(m):
            nonlocal count
            count += 1
            return m.group(1) + str(value) + m.group(2)

        out = re.sub(r"(<" + key + r' Value=")[^"]*(")', sub, body)
        _check(count == 1, f"找不到唯一的 {key} 字段。")
        return out

    xml = replace(xml, "SCQ", scq)
    xml = replace(xml, "SCQ_F", _js_exp(scq * 1e-8))
    for step in result["steps"]:
        if step["type"] == 5:
            keys = ["Cycle_Count"]
        elif step["type"] in (1, 2):
            keys = ["Curr", "Rate"]
        elif step["type"] == 7:
            keys = ["Curr", "Rate", "Stop_Curr"]
        elif step["type"] == 19:
            keys = ["Curr", "Stop_Curr"]
        else:
            keys = []
        if not keys:
            continue
        pattern = re.compile(r"(<Step" + str(step["id"]) + r"\b[^>]*>)([\s\S]*?)(</Step" + str(step["id"]) + r">)")
        _check(pattern.search(xml) is not None, "工步序号不匹配。")

        def sub_step(m):
            body = m.group(2)
            for key in keys:
                body = replace(body, key, step["limit"][key])
            return m.group(1) + body + m.group(3)

        xml = pattern.sub(sub_step, xml, count=1)
    new_id = str(uuid.uuid4())
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    xml = re.sub(r'Guid="[^"]*"', f'Guid="{new_id}"', xml, count=1)
    xml = re.sub(r'date="[^"]*"', f'date="{stamp}"', xml, count=1)
    xml = xml.replace("<root>", "<!-- OFFLINE REVIEW ONLY. NOT VALIDATED FOR TEST EQUIPMENT. -->\n<root>", 1)
    return re.sub(r"\r?\n", "\r\n", xml)


def csv_for(batch: dict) -> str:
    header = ["样品编号", "活性质量(mg)", "通道备注", "材料", "比容量基准(mAh/g)", "下限(V)", "上限(V)", "阶段",
              "充电(C)", "放电(C)", "圈数", "充电计算值(mA)", "放电计算值(mA)", "充电取整值(mA)", "放电取整值(mA)",
              "充电恒压截止(C)", "来源", "状态"]
    rows = []
    for sample in batch["samples"]:
        for stage in sample["stages"]:
            rows.append([
                sample["id"], sample["mass_mg"], sample["channel_note"], batch["material"], batch["reference_mAh_g"],
                batch["lower_V"], batch["upper_V"], stage["name"], stage["charge_C"], stage["discharge_C"],
                stage["cycles"], stage["charge_mA"], stage["discharge_mA"], stage["rounded_charge_mA"],
                stage["rounded_discharge_mA"], stage.get("cutoff_C"), batch["source_id"], "仅供离线核对",
            ])
    lines = []
    for row in [header] + rows:
        lines.append(",".join('"' + _jsval(v).replace('"', '""') + '"' for v in row))
    return "\ufeff" + "\r\n".join(lines)


def public_profile(profile: dict) -> dict:
    return copy.deepcopy(profile)


def catalog_payload() -> dict:
    catalog = load_catalog()
    return {
        "families": catalog["family_list"],
        "profiles": [public_profile(p) for p in catalog["profiles"]],
        "counts": catalog["counts"],
    }


def plan_payload(result: dict) -> dict:
    out = dict(result)
    if "source" in out:
        out["source"] = public_profile(out["source"])
    if "options" in out:
        out["options"] = [public_profile(p) for p in out["options"]]
    return out
