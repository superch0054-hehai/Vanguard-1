"""报告页 /reports 与产物链接（从 ui_ai.py 原样抽出）。"""
from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import quote

from .css import REPORTS_CSS
from .shell import _esc, shell



# 报告产物的两个落点（进行中那份 / 正式数据集那份）。
# ★ 唯一出处：报告页列文件（render_reports）与 console.find_report() 都按它找。
REPORT_DIRS = ("报告任务", "报告任务-正式数据集")


# 历史归档名：SOH分析报告_<通道串>_<YYYYmmdd_HHMMSS>[~N][-正式数据集].html
#   ★ `~N` 是"同一秒又归档了一次"的防覆盖后缀（见 console.archive_existing_reports）。
#   ★ 时间戳必须是 `8位日期_6位时间`：这是个足够强的形状，canonical 名（`_vs_` 分成
#     2~4 段）不会撞上它，也就不会把"当前那份"误判成归档。
_ARCHIVE_RE = re.compile(r"^SOH分析报告_(?P<sel>.+?)_(?P<ts>\d{8}_\d{6})(?:~\d+)?"
                         r"(?P<formal>-正式数据集)?\.html$")


def _is_report_archive(name: str) -> bool:
    """这个名字是不是**带时间戳的历史归档**？

    ★ 必须在拼链接之前分开判断：归档名里多出 `_20261029_143000` 两段，按 `_vs_`
      拆就变成"4 个通道"，服务端 find_report 找不到这个精确名 → 会**退最新一份**
      ⇒ 点历史那份却打开最新那份（正是这个功能要修的毛病）。所以归档只能按文件名直开。
    ★ 顺手挡掉路径分隔符：名字来自共享目录的文件名，但接口也只该接受 basename
      （`a/b_2026…html` 这种不该被生成"可打开"的链接）。
    """
    if not name or name != Path(name).name or "/" in name or "\\" in name:
        return False
    return bool(_ARCHIVE_RE.match(name))


def _report_link(name: str) -> str:
    """从产物文件名还原通道，拼出「打开」链接。

    文件名形如 SOH分析报告_10-1_vs_10-2[_vs_10-3_vs_10-4][-正式数据集].html；
    历史归档多一段 `_YYYYmmdd_HHMMSS`（见 console.archive_existing_reports）。

    ★ 正式数据集那份通常是**两通道**的，所以 2 段也要拼参数（服务端 a/b 必需）。
    ★ **归档走 `/report/raw?name=…` 直开**：时间戳没法当通道用，按通道拼只会打开错的报告。
    ★ 只有解析不出通道的**非归档名**才退回裸链 —— 那条路服务端会回落到"最新一份"，
      属于兜底而非正常路径（别把它当正常用法）。
    """
    if _is_report_archive(name):
        # quote(safe="") 把 `/ % & ? #` 全编码掉：链接里只剩安全字符，
        # 再经 _esc 落进 HTML 属性也不会提前闭合引号。
        return "/report/raw?name=" + _esc(quote(name, safe=""))
    stem = name[len("SOH分析报告_"):-len(".html")] if name.startswith("SOH分析报告_") else ""
    stem = stem.replace("-正式数据集", "")
    parts = [x for x in stem.split("_vs_") if x] if stem else []
    if not (2 <= len(parts) <= 4):
        return "/report/file"
    return "/report/file?" + "&amp;".join(f"{k}={_esc(v)}" for k, v in zip("abcd", parts))


def _mtime(p: Path) -> str:
    from datetime import datetime
    return datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
# ---------------------------------------------------------------------------
# 报告页 /reports：列出共享目录里已有的产物，给「打开 / 下载」。
#   ★ 只读：把共享目录里**已有**的报告列出来 + 给链接，不生成任何东西。
#   ★ 两个产物目录（REPORT_DIRS）**合起来按 mtime 全局排序** —— 别按目录各排各的，
#     否则"最近的排在前面"就不是事实（两目录之间会乱序）。
#   ★ 列文件名/时间/链接的小件（_report_link / _mtime）在 ⑤。
# ---------------------------------------------------------------------------
def render_reports(root: Path, share_dir) -> bytes:
    """报告页：列出共享目录里最近的产物，给「打开 / 下载」。

    ★ "共 N 份"的 N 是**总数**，列表最多只显示 10 条 —— 否则 12 份会被写成"共 10 份"
      （先切片再计数就是把总数说成了显示条数）。
    """
    items = []
    if share_dir:
        for d in REPORT_DIRS:
            items.extend((Path(share_dir) / d).glob("SOH分析报告*.html"))
        items.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    total = len(items)
    items = items[:10]
    if not items:
        body = ("<h1>历史报告</h1>"
                "<p class='muted'>还没有生成过报告 —— 回首页点「生成 SOH 分析报告」跑一次。</p>")
    else:
        rows = "".join(
            f"<tr><td>{_esc(p.name)}</td><td>{_esc(_mtime(p))}</td>"
            f"<td><a href='{_report_link(p.name)}' target='_blank'>▶ 打开</a>　"
            f"<a href='{_report_link(p.name)}&amp;dl=1'>⬇ 下载</a></td></tr>"
            for p in items)
        if total > 10:
            _cnt = f"共 {total} 份（只列出最近 10 份；最近的排在前面）"
        else:
            _cnt = f"共 {total} 份（最近的排在前面）"
        body = (f"<h1>历史报告</h1><div class='airunsum'>{_cnt}</div>"
                "<table><tr><th>文件</th><th>生成时间</th><th></th></tr>"
                + rows + "</table>")
    return shell(root, "历史报告", "/neware/reports", body, extra_css=REPORTS_CSS)

