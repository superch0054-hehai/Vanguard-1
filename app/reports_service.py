"""报告域：产物目录/归档/启动/取消/状态与日志跟读。

2026-12-05 从 console.py 原样抽出（字面量/逻辑未改）。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from dataset_info import human_ts, page, short_channels
import data_contract
import report_datasets

# 批次 7：通道名统一格式（拒绝空白、`/`、`\`、`..`、`&`、引号、控制字符等）。
CHANNEL_RE = re.compile(r"[0-9A-Za-z][0-9A-Za-z-]*")


def _valid_channel(value) -> bool:
    return bool(CHANNEL_RE.fullmatch(str(value if value is not None else "")))


def _channel_format_error() -> str:
    return "通道格式不合法：只允许字母、数字和连字符，并以字母或数字开头。"


def _dataset_format_error() -> str:
    return "报告必须选择具体数据集（dataset_id），不能只给通道名；例如 neware_bts_188:27-188-10-1:263。"


def _selection_segment(value) -> str:
    """数据集 id → 产物名片段；旧通道名原样保留（历史兼容）。"""
    text = str(value or "").strip()
    if data_contract.parse_dataset_id(text):
        return report_datasets.dataset_tag(text)
    return text if _valid_channel(text) else ""

# 报告产物的两个落点（进行中那份 / 正式数据集那份）。
# ★ 唯一出处：报告页列文件、console.find_report() 与归档逻辑都按它找。
REPORT_DIRS = ("报告任务", "报告任务-正式数据集")


REPORT_LOG_NAME = "报告生成.log"

REPORT_STATE_NAME = "报告生成.json"

REPORT_STALL_S = int(os.environ.get("REPORT_STALL_S", "300"))

REPORT_STAGES = [
    # ★ 2026-10-11：标签说"人话"（演示用），标记串必须与流水线实际打印的一致
    #   （改动任何一边都要同步另一边 —— selftest_console ⑧ 有断言钉着步数与首步）。
    ("✓ 报告工程已同步", "环境自检 · 数据同步"),
    ("── ① 重建任务包", "重建分析任务包"),
    ("── ① 程序段按最新数据重填", "按最新数据重填程序段"),
    ("── ② AI 撰写判断类章节", "AI 撰写判断正文"),
    ("── ③④ 校验", "自动校验 · 不合格回灌"),
    ("── ⑤ 渲染", "渲染报告"),
    ("── ③ 验收闸门", "验收闸门"),
]

def report_paths(data_dir: Path) -> tuple[Path, Path]:
    logs = data_dir.parent / "logs"
    return logs / REPORT_LOG_NAME, logs / REPORT_STATE_NAME

REPORT_TASK_DIR = "报告任务"                 # 任务包目录名（report_build 的产物都在这儿）

AI_LIVE_REL = (REPORT_TASK_DIR, "段落", "_正在写.txt")

LIVE_MAX_CHARS = 300          # 只给页面看尾巴，别把整篇正文搬进每一秒的轮询

LIVE_FRESH_SECONDS = 5.0      # 超过这么久没更新就当"没有正在写的"（避免显示陈旧文本）

def live_text(share_dir: Path | None) -> str:
    """AI 那一步"正在写"的正文尾巴（给进度页显示用）。

    ★ 只读**尾部**、限长；文件不存在、或超过 5 秒没更新 → 返回空串。
    ★ 按**字节**读尾部再解码：中文一个字 3 字节，切在半个字上时用 replace 兜住，
      再把开头那个替换符去掉（否则页面会先蹦一个问号方块）。
    """
    if not share_dir:
        return ""
    p = Path(share_dir).joinpath(*AI_LIVE_REL)
    try:
        stt = p.stat()
    except OSError:
        return ""
    if time.time() - stt.st_mtime > LIVE_FRESH_SECONDS:
        return ""
    try:
        with open(p, "rb") as fh:
            if stt.st_size > LIVE_MAX_CHARS * 4:
                fh.seek(-LIVE_MAX_CHARS * 4, os.SEEK_END)
            raw = fh.read(LIVE_MAX_CHARS * 4 + 8)
    except OSError:
        return ""
    txt = raw.decode("utf-8", "replace")[-LIVE_MAX_CHARS:]
    return txt.lstrip("\ufffd")

def report_dirs(share_dir: Path) -> list[Path]:
    """产物可能落在这两个目录里（进行中那份 / 正式数据集那份）。

    ★ 目录名只有一份出处 = REPORT_DIRS（报告页也按它列文件）。
    """
    return [share_dir / d for d in REPORT_DIRS]

def find_report(share_dir: Path | None, a: str, b: str, c: str = "", d: str = "") -> Path | None:
    """按通道拼名字找产物；找不到才退**最新一份**（两处调用必须共用它）。

    ★ 只搜一个目录是不够的：正式数据集那份落在 `报告任务-正式数据集/`，
      进行中那份落在 `报告任务/` —— 只搜前者会 404、只搜后者会打开错的报告。
    ★ 正式数据集那份的文件名带 `-正式数据集` 后缀，光拼裸名找不到 —— 必须**也认带后缀的**，
      否则会掉进"退最新一份"，而最新那份很可能是**另一份**报告（等于又打开错的）。
    ★ a / b 必需（调用方给的名字至少要两颗通道），否则返回 None。
    """
    if not share_dir or not a or not b:
        return None
    if not all(_valid_channel(x) for x in (a, b, c, d) if x):
        return None
    nm = "_vs_".join([x for x in (a, b, c, d) if x])
    dirs = report_dirs(share_dir)
    for dr in dirs:
        for cand in (dr / f"SOH分析报告_{nm}.html",
                     dr / f"SOH分析报告_{nm}-正式数据集.html"):
            if cand.exists():
                return cand
    cands = sorted((p for dr in dirs for p in dr.glob("SOH分析报告*.html")),
                   key=lambda x: x.stat().st_mtime, reverse=True)
    return cands[0] if cands else None

ARCHIVE_TS_FMT = "%Y%m%d_%H%M%S"

def _archive_dest_dir(share_dir: Path) -> Path:
    """归档落到哪个报告目录：**不是**会被报告生成器整目录重建的那一个。

    ★ 报告流水线只有一条（`换通道出报告.sh`），它重建的固定是 `报告任务/`；
      `报告任务-正式数据集/` 里的东西不会被动。
    ★ 万一报告目录只剩一个（配置被改过），退回它 —— 归档仍然写出，只是下次生成会清掉。
    """
    dirs = report_dirs(share_dir)
    for d in dirs:
        if d.name != REPORT_TASK_DIR:
            return d
    return dirs[0] if dirs else share_dir

def archive_existing_reports(share_dir: Path | None, ch_a: str, ch_b: str,
                             ch_c: str = "", ch_d: str = "") -> list[Path]:
    """把这两个/四个通道**当前的 canonical 报告**复制成带时间戳的历史归档。

    返回这次真正写出的归档路径（没有可归档的就返回空列表）。

    ★ **只复制、不删除也不改写 canonical**：新任务跑完会自己写一份新的，
      旧的那份已经在这里留下来了。
    ★ 归档名 = `SOH分析报告_<通道串>_<YYYYmmdd_HHMMSS>[-正式数据集].html`
      （时间戳插在 `.html` 前、`-正式数据集` 仍在最后 —— 与 canonical 同一套命名骨架，
      报告库的 `SOH分析报告*.html` glob 扫得到，ui_ai._report_link 也认得出它该直开）。
    ★ 同一秒内重复调用（理论上不会：一次只准一个任务）→ 追加 `~2`、`~3`…
      **绝不覆盖**已有归档：归档的意义就是不可变。
    ★ 用 copy2 保留原报告的 mtime：报告页那列"生成时间"说的是"这份报告什么时候出的"，
      而文件名里的时间戳说的是"什么时候被归档的"，两者本来就不一定是同一秒。
    ★ 任何一步失败只打警告并跳过 —— 历史是增强，不该挡住出报告。
    """
    vals = [ch_a, ch_b, ch_c, ch_d]
    if not share_dir or not ch_a or not ch_b:
        return []
    segs = [_selection_segment(x) for x in vals if x]
    if len(segs) != len([x for x in vals if x]) or not all(segs):
        return []
    share = Path(share_dir)
    nm = "_vs_".join(segs)
    stamp = datetime.now().strftime(ARCHIVE_TS_FMT)
    dest = _archive_dest_dir(share)
    made: list[Path] = []
    for src_dir in report_dirs(share):
        for tail in ("", "-正式数据集"):
            src = src_dir / f"SOH分析报告_{nm}{tail}.html"
            if not src.is_file():
                continue
            dst = None
            for i in range(1, 1000):
                sfx = "" if i == 1 else "~" + str(i)
                cand = dest / f"SOH分析报告_{nm}_{stamp}{sfx}{tail}.html"
                if not cand.exists():
                    dst = cand
                    break
            if dst is None:
                print(f"[WARN] 历史报告归档跳过（同名归档已达上限）：{src.name}",
                      file=sys.stderr)
                continue
            try:
                dest.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
            except OSError as exc:
                print(f"[WARN] 历史报告归档失败（不影响本次生成）：{src} → {dst}：{exc}",
                      file=sys.stderr)
                continue
            made.append(dst)
    return made

CANCEL_MARK = "[CANCELLED]"

def _pid_is_report_task(pid: int, share_dir: Path | None, _proc: str = "/proc",
                        _pgid=None) -> bool:
    """这个 pid 到底是不是我们的报告任务？

    ★ 为什么不能用 `pkill -f`：那会连执行它的 ssh 会话一起杀掉（项目里踩过两次）。
    ★ 为什么不能只看 pidfile：pid 会被复用，可能杀到别人的进程。
    ★ 核对两件事（都比"子串命中"强）：
      ① cmdline 里**有一个参数**恰好指向本次那个入口脚本（`share_dir/换通道出报告.sh`）；
      ② 该 pid 是**自己的进程组组长**（`getpgid(pid) == pid`）—— report_start 用
         start_new_session=True 起的，所以成立；这条保证 killpg 打不到别人的组。
    ★ 读不到 /proc（非 Linux）一律 False —— 宁可拒绝取消，也不误杀。
    _proc/_pgid 只为测试注入（造假 /proc、模拟"它是自己进程组组长"）。
    """
    if pid <= 1:
        return False
    try:
        raw = Path(_proc, str(int(pid)), "cmdline").read_bytes()
        argv = [a for a in raw.split(b"\x00") if a]
    except (OSError, ValueError):
        return False
    want = str(Path(share_dir) / "换通道出报告.sh") if share_dir else ""
    if not want or not any(a.decode("utf-8", "replace") == want for a in argv):
        return False
    try:
        return (_pgid or os.getpgid)(pid) == pid   # 非 POSIX 没有 getpgid → 直接判否
    except (AttributeError, OSError):
        return False

def _kill_group(pid: int) -> None:
    """整组杀掉（report_start 用 start_new_session=True 起的，pgid == pid）。

    ★ 非 POSIX 平台**不做兜底**：Windows 上 os.kill 是无条件强杀（TerminateProcess），
      拿它当"退回单进程 kill"会把一个带身份校验的动作变成硬杀 —— 宁可不支持。
      生产是 Linux（Debian 12），这条路走不到。
    """
    if not hasattr(os, "killpg"):
        raise RuntimeError("取消任务需要 POSIX 的 killpg（本机不是 POSIX，已拒绝）")
    os.killpg(pid, signal.SIGTERM)

def report_cancel(data_dir: Path, share_dir: Path | None, _pid=None,
                  _verify=None, _kill=None) -> tuple[bool, str]:
    """取消正在跑的报告任务。_pid/_verify/_kill 只为测试注入，生产走默认。"""
    log_p, _state_p = report_paths(data_dir)
    st = report_state(data_dir)
    if st.get("state") != "running":
        return False, "现在没有任务在跑。"
    try:
        pid = int(_pid if _pid is not None else (st.get("pid") or 0))
    except (TypeError, ValueError, OverflowError):
        # 状态文件里的 pid 是脏值（"abc"/超大浮点/…）：明确拒绝，别让 int() 抛成 HTTP 500。
        return False, "状态文件里的任务 pid 读不出来，为安全起见不杀。"
    if pid <= 1:
        return False, "任务 pid 看着不对，为安全起见不杀。"
    # ★ 注入的 _verify 只吃 pid（"这个 pid 是不是我们的任务？"）；真实的
    #   _pid_is_report_task 还要 share_dir 去比对入口脚本路径，所以两者分开调。
    verified = _verify(pid) if _verify is not None else _pid_is_report_task(pid, share_dir)
    if not verified:
        return False, "这个 pid 不是本次报告任务（可能已经结束或被复用），为安全起见不杀。"
    try:
        (_kill or _kill_group)(pid)
    except (OSError, RuntimeError) as exc:
        return False, f"发信号失败：{exc}"
    # ★ 必须自己写收尾标记：进程被杀后可能变僵尸，而 kill(pid,0) 对僵尸**返回成功**
    #   ⇒ 只看"进程还在不在"会让状态永远卡在 running。日志标记是既有机制里最可靠的那条。
    try:
        with open(log_p, "a", encoding="utf-8") as fh:
            fh.write(f"\n{CANCEL_MARK} 已取消（pid {pid}）\n[DONE] rc=143\n")
    except OSError as exc:
        return False, f"已发取消信号，但写收尾标记失败：{exc}（状态可能仍显示进行中）"
    return True, "已取消本次分析。"

def _pid_alive(pid: int) -> bool:
    """某个 pid 现在还活着吗？（只做探测，**不许有副作用**）

    ★★ 为什么 Windows 要单独一条路：`os.kill(pid, 0)` 在那边**不是**"问内核它还活着吗"，
      它问的是"这个 pid 我还能不能开一个句柄"。父进程没回收的**已结束**进程，句柄照样能开 ——
      于是"已经死了的任务"被报成**活着**，`report_state` 就永远卡在 running
      （界面显示"进行中"、也不让再点第二次）。
      实测（2026-10-16，本地自检）：用旧写法对**已退出**的进程探测，返回 True（用例见
      `selftest_console.py ⑨`）。换成 GetExitCodeProcess 真问内核之后，同一条用例才绿。
      ⚠ 顺带纠正一个**我一开始猜错的机制**：`os.kill(pid, 0)` **并不会**把进程杀掉
        （拿 bash 子进程做心跳实测，kill 之后心跳照跳）—— 问题只在"死没死"报错，
        不在"会不会误杀"。所以别照着"它会误杀"去改别处。
      ⚠ 盒子是 Debian，`os.kill(pid, 0)` 在那边是纯探测、语义正确 —— **不动 Linux 分支**。
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError, OverflowError):
        return False                  # 脏 pid：不是"服务出错"，是"不是活着的任务进程"
    if os.name == "nt":
        return _pid_alive_win(pid)
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError, OverflowError, TypeError, ValueError):
        return False

def _pid_alive_win(pid: int) -> bool:
    """Windows 版探活：OpenProcess + GetExitCodeProcess（**只读，不动那个进程**）。

    STILL_ACTIVE(259) = 还在跑；打不开句柄（进程没了 / 没权限）= 不在了。
    """
    import ctypes
    from ctypes import wintypes
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _STILL_ACTIVE = 259
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.GetExitCodeProcess.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    h = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return False
    try:
        code = wintypes.DWORD()
        if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
            return False
        return code.value == _STILL_ACTIVE
    finally:
        k32.CloseHandle(h)

def report_state(data_dir: Path) -> dict:
    """读任务状态。进程已经没了、状态还写着 running → 判为已结束。"""
    _, state_p = report_paths(data_dir)
    if not state_p.exists():
        return {"state": "idle"}
    try:
        st = json.loads(state_p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {"state": "idle"}
    if st.get("state") == "running":
        # ★ 优先看日志里的收尾标记（不依赖 pid —— pid 可能是僵尸，永远"活着"）
        _lp, _ = report_paths(data_dir)
        _tail = ""
        if _lp.exists():
            try:
                _tail = "".join(_lp.read_text(encoding="utf-8", errors="replace").splitlines(True)[-20:])
            except OSError:
                _tail = ""
        # ★ 「停滞」提示：进程还在、日志却很久没动，多半是在等模型排队。
        #   它只加字段，**不动 state 判定** —— 长步骤（比如一次性写完 21 段）也可能静默几分钟，
        #   把"安静"当成"失败"会误杀正常任务；让页面如实说"等了多久"比替用户做决定更稳。
        _stalled, _stalled_for = False, 0
        if _lp.exists():
            try:
                _age = time.time() - _lp.stat().st_mtime
            except OSError:
                _age = 0.0
            if _age >= REPORT_STALL_S:
                _stalled, _stalled_for = True, int(_age)
        if CANCEL_MARK in _tail:
            st["state"] = "cancelled"
            st["finished"] = True
            return st
        if "[DONE] rc=" in _tail:
            _rc = _tail.rsplit("[DONE] rc=", 1)[1].strip().split()[0]
            st["state"] = "done" if _rc == "0" else "failed"
            st["finished"] = True
            st["rc"] = _rc
        else:
            # ★ pid 可能是脏值（状态文件被写坏）：`int()` 会抛 ValueError/OverflowError。
            #   那**不能**把整个接口打崩（HTTP 500）—— 读不出来就"不据此判死"（保持 running），
            #   让 report_cancel 走它那条"pid 读不出来 → 明确拒绝"的路（绝不误杀）。
            try:
                _alive = _pid_alive(int(st.get("pid") or 0))
            except (TypeError, ValueError, OverflowError):
                _alive = True
            if not _alive:
                st["state"] = "done"      # 进程没了 → 就当结束（兜底，不看 rc）
                st["finished"] = True
        # ★ 只有**最终仍是 running** 才带停滞字段：日志里已经写了收尾标记 / 进程已经没了时，
        #   旧日志的年龄说明不了任何事（那是上一轮留下的），套上去就是假提示。
        if st.get("state") == "running":
            st["stalled"] = _stalled
            st["stalled_for_s"] = _stalled_for
            if _stalled:
                _minutes = max(1, _stalled_for // 60)
                st["stall_hint"] = (f"报告进程还在，但日志已 {_minutes} 分钟没更新；"
                                    "可能在等模型排队")
        return st
    # ⚠ 此处**不可达**（上面 `state == "running"` 的分支已经 return 过）。保留只是为了
    #   语义兜底，别当它是活的判断 —— 免得下一个人误以为还有第二条 running 收尾路径。
    if st.get("state") == "running" and not _pid_alive(int(st.get("pid") or 0)):
        st["state"] = "done"
        st["finished"] = True
    return st

REPORT_SOURCES = ("live", "official", "auto")

def validate_report_choice(data_dir: Path, ds_a: str, ds_b: str,
                           ds_c: str = "", ds_d: str = "",
                           require_four: bool = False,
                           allow_unfinished: bool = False) -> tuple[bool, str]:
    """校验四份具体数据集：按钮入口与对话确认共用这一处。"""
    raw_vals = [str(x or "") for x in (ds_a, ds_b, ds_c, ds_d)]
    vals = [x.strip() for x in raw_vals]
    for x in vals:
        if x and not data_contract.is_valid_dataset_id(x):
            return False, _dataset_format_error()
    if not vals[0] or not vals[1]:
        return False, "长循环那一对的两份数据集都要选。"
    if bool(vals[2]) != bool(vals[3]):
        return False, "倍率那一对的两份数据集要么都选、要么都不选。"
    if require_four and not (vals[2] and vals[3]):
        return False, ("报告要四份数据集：长循环那对（实验样 / 对比样）"
                       "＋ 倍率那对（实验样 / 对比样）。")
    given = [x for x in vals if x]
    dup = sorted({x for x in given if given.count(x) > 1})
    if dup:
        return False, f"四份数据集不能重复：{'、'.join(dup)} 重复了。"
    unfinished: list[str] = []
    for did in given:
        item = report_datasets.find(Path(data_dir), did)
        if item is None or not item.get("dir_exists"):
            return False, f"数据集不存在或已不可用：{did}"
        cycles = item.get("cycles")
        if isinstance(cycles, int) and cycles == 0:
            return False, f"数据集还没有跑出任何一圈，不能出报告：{item.get('name') or did}"
        if item.get("unfinished"):
            unfinished.append(str(item.get("name") or did))
    if unfinished and not allow_unfinished:
        return False, ("所选数据集中有未完成的数据集（"
                       + "、".join(unfinished)
                       + "）。数据仍在增长，请确认后再生成。")
    return True, ""

def report_start(data_dir: Path, share_dir: Path | None, ds_a: str, ds_b: str,
                 source: str = "auto", ds_c: str = "", ds_d: str = "",
                 requested_by: str = "", allow_unfinished: bool = False
                 ) -> tuple[bool, str]:
    """按四份具体数据集起一次「生成报告」；同一时刻只准一个任务。"""
    if source not in REPORT_SOURCES:
        return False, f"内部错误：来源只能是 {'/'.join(REPORT_SOURCES)}，收到 {source!r}。"
    ok, why = validate_report_choice(
        Path(data_dir), ds_a, ds_b, ds_c, ds_d, allow_unfinished=allow_unfinished)
    if not ok:
        return False, why
    if not share_dir:
        return False, "没有配置共享目录（--share-dir），生成报告需要它。"
    script = Path(share_dir) / "换通道出报告.sh"
    if not script.exists():
        return False, f"找不到 {script}"
    parsed = [data_contract.parse_dataset_id(x) for x in (ds_a, ds_b, ds_c, ds_d) if x]
    ch = [report_datasets._short_channel(p["channel"]) for p in parsed]
    ch_a, ch_b = ch[0], ch[1]
    ch_c, ch_d = (ch[2], ch[3]) if len(ch) >= 4 else ("", "")
    st = report_state(data_dir)
    if st.get("state") == "running":
        return False, (f"已经有一个报告任务在跑（{st.get('ch_a')} vs {st.get('ch_b')}，"
                       f"开始于 {human_ts(st.get('started_at'))}）—— 等它跑完再点。")
    log_p, state_p = report_paths(data_dir)
    log_p.parent.mkdir(parents=True, exist_ok=True)
    try:
        archive_existing_reports(share_dir, ds_a, ds_b, ds_c, ds_d)
    except Exception as exc:   # noqa: BLE001
        print(f"[WARN] 历史报告归档异常（不影响本次生成）：{exc}", file=sys.stderr)
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    if ds_c:
        env["CH_C"] = ds_c
    if ds_d:
        env["CH_D"] = ds_d
    env["DATASET_A"] = ds_a
    env["DATASET_B"] = ds_b
    if ds_c:
        env["DATASET_C"] = ds_c
    if ds_d:
        env["DATASET_D"] = ds_d
    env.setdefault("LABEL_A", "长循环实验样")
    env.setdefault("LABEL_B", "长循环对比样")
    env.setdefault("LABEL_C", "倍率实验样")
    env.setdefault("LABEL_D", "倍率对比样")
    with open(log_p, "w", encoding="utf-8") as fh:
        try:
            cmd = '"$1" "$2" "$3" "$4" ; rc=$? ; printf "\n[DONE] rc=%s\n" "$rc" >> "$5"'
            _bash = shutil.which("bash") or "bash"
            proc = subprocess.Popen([_bash, "-c", cmd, "run", str(script),
                                    ds_a, ds_b, source, str(log_p)],
                                    cwd=str(share_dir), stdout=fh,
                                    stderr=subprocess.STDOUT, env=env,
                                    start_new_session=True)
        except OSError as exc:
            return False, f"起不来：{exc}"
    state_p.write_text(json.dumps({
        "state": "running", "pid": proc.pid,
        "ch_a": ch_a, "ch_b": ch_b, "ch_c": ch_c, "ch_d": ch_d,
        "ds_a": ds_a, "ds_b": ds_b, "ds_c": ds_c, "ds_d": ds_d,
        "dataset_ids": [x for x in (ds_a, ds_b, ds_c, ds_d) if x],
        "allow_unfinished": bool(allow_unfinished),
        "source": source,
        "requested_by": requested_by,
        "started_at": datetime.now().isoformat(timespec="seconds"),
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    return True, f"已开始：{ch_a} / {parsed[0]['testid']} vs {ch_b} / {parsed[1]['testid']}"

def report_status(data_dir: Path, share_dir: Path | None, since: int = 0) -> dict:
    """状态 + 当前阶段 + 日志**新增**的行（网页每秒拉一次，不重复传旧行）。"""
    st = report_state(data_dir)
    lines: list[str] = []
    stage = -1
    task = None
    if True:
        log_p, _ = report_paths(data_dir)
        if log_p.exists():
            try:
                all_lines = log_p.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                all_lines = []
            lines = all_lines[max(0, int(since)):]
            text = chr(10).join(all_lines)
            for i, (marker, _lab) in enumerate(REPORT_STAGES):
                if marker in text:
                    stage = i
    st["stage"] = stage
    st["lines"] = lines
    st["n"] = int(since) + len(lines)
    st["live"] = live_text(share_dir)
    # 任务用时（秒）：跑着就"到现在"，结束了就拿**日志最后一次写入**当收尾时刻
    # （写下 [DONE] 的那一刻）。页面显示"总用时 N 秒"用它 —— 由服务端算，
    # 刷新页面不会从头计、也不受浏览器与盒子时钟差影响。
    _t0 = st.get("started_at")
    if _t0:
        try:
            _s = datetime.fromisoformat(str(_t0))
            _p, _ = report_paths(data_dir)
            _end = datetime.now() if st.get("state") == "running" else datetime.fromtimestamp(_p.stat().st_mtime)
            st["elapsed_s"] = round((_end - _s).total_seconds(), 1)
        except (ValueError, OSError):
            pass
    # ★ 只有 done（真跑完、rc=0）才算"有报告"。原来是 done **或 failed** —— failed 时那次
    #   根本没产出（或产出是半成品），却会让前端亮出"打开报告"，点开是**上一轮**那份同名旧报告
    #   （演示时会被当成刚生成的）。
    if share_dir and st.get("state") == "done":
        _seg = []
        for _role in ("a", "b", "c", "d"):
            _ds = str(st.get("ds_" + _role) or "").strip()
            _seg.append(report_datasets.dataset_tag(_ds) if _ds else str(st.get("ch_" + _role) or ""))
        st["selection_segments"] = [x for x in _seg if x]
        _p = find_report(share_dir, *_seg)
        st["report"] = _p is not None
    elif st.get("state") != "idle":
        _seg = []
        for _role in ("a", "b", "c", "d"):
            _ds = str(st.get("ds_" + _role) or "").strip()
            _seg.append(report_datasets.dataset_tag(_ds) if _ds else str(st.get("ch_" + _role) or ""))
        st["selection_segments"] = [x for x in _seg if x]
    return st


def serve_report(h, a: str, b: str, c: str = "", d: str = "",
                  dl: bool = False):
    """把生成好的报告 HTML 发给浏览器。

    dl=False → 直接在浏览器里看（「打开报告」）；dl=True → 存成文件（「下载报告」）。
    """
    if not h.share_dir or not a or not b:
        h._send(page("没找到", "<h1>还没有报告</h1>"), 404)
        return
    # ★ 找文件的规则与 report_status() **共用同一份**（find_report）——
    #   两边各写一套就会出现"报告出好了、按钮却不出来"（实测踩过）。
    f = find_report(h.share_dir, a, b, c, d)
    if f is None:
        h._send(page("没找到", "<h1>还没有生成过报告</h1>"), 404)
        return
    try:
        data = f.read_bytes()
    except OSError as exc:
        h._send(page("读不了", f"<h1>{exc}</h1>"), 500)
        return
    if dl:
        h._download(data, f.name, "text/html; charset=utf-8")
    else:
        h._send(data, 200, "text/html; charset=utf-8")



def serve_report_raw(h, name: str, dl: bool = False):  # noqa: D401
    """按**文件名**发一份报告（历史归档用；`GET /report/raw?name=…`）。

    ★ 为什么不走 find_report：归档名里带时间戳，通道还原不回去；而 find_report
      找不到精确名会**退最新一份** —— 点历史那份却打开最新的，正是这个功能要修的毛病。
    ★ 安全（`name` 来自查询串，等于用户输入）：
      ① 只认 basename —— 挡住 `../x`、`a/b`、`a\\b`，否则就是一个任意路径参数；
      ② 只认报告名 `SOH分析报告*.html` —— 那片目录里还躺着模板、CSV、日志；
      ③ 只找**报告目录顶层**，且 resolve() 后父目录必须就是其中一个报告目录
         （共享目录可写，一个指到外面的符号链接也不该被发出去）。
    """
    if not h.share_dir:
        h._send(page("没找到", "<h1>还没有报告</h1>"), 404)
        return
    name = (name or "").strip()
    bad = (not name or name != Path(name).name
           or "/" in name or "\\" in name or ".." in name
           or not (name.startswith("SOH分析报告") and name.endswith(".html")))
    if bad:
        # ★ 400 而不是 404：这是"参数不合法"，不是"文件不在这里"。
        h._send(page("打不开", "<h1>文件名不对</h1>"), 400)
        return
    share = Path(h.share_dir)
    bases = {d.resolve() for d in report_dirs(share)}
    f = None
    for dr in report_dirs(share):
        cand = dr / name
        try:
            if cand.is_file():
                f = cand.resolve()
                break
        except OSError:
            continue
    if f is None or f.parent not in bases:
        h._send(page("没找到", "<h1>没有这份报告</h1>"), 404)
        return
    try:
        data = f.read_bytes()
    except OSError as exc:
        h._send(page("读不了", f"<h1>{exc}</h1>"), 500)
        return
    if dl:
        h._download(data, f.name, "text/html; charset=utf-8")
    else:
        h._send(data, 200, "text/html; charset=utf-8")

