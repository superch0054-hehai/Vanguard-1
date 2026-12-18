#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""console.py 的离线测试。

重点不是"页面能打开"，而是三件事：
  ① 界面上必须明确写清"这是只读的、不会操作测试机"
  ② 数据能正确渲染出来（指标、条码、完整性）
  ③ 脏数据不会把界面搞崩，也不会被当成 HTML 执行

    python selftest_console.py
"""

import csv
import json
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from _bootstrap import (ROOT, TEST_DIR, TMP, APP_DIR, SCRIPTS_DIR,
                        SCAFFOLD_DIR, MODEL_OPS_DIR, ASSETS_DIR, DONGHUA_DIR)  # noqa: E402

import os                # ⑨ 段要拿本进程的 pid 当"活着的进程"用

# ★ 批次 7：写接口认证用独立临时 token（必须在 import console 之前定型）。
_WRITE_TOKEN_DIR = Path(tempfile.mkdtemp(prefix="console_write_token_", dir=TMP))
WRITE_TOKEN_PATH = _WRITE_TOKEN_DIR / ".console_write_token"
WRITE_TOKEN = "console-test-token-0123456789"
WRITE_TOKEN_PATH.write_text(WRITE_TOKEN + "\n", encoding="utf-8")
os.environ["WRITE_TOKEN_FILE"] = str(WRITE_TOKEN_PATH)

import console
import ui_ai      # 只为拿 BRAND：数据页已套新外壳，标题/页头用的是新品牌名

DATA = TMP / "console_data"
SHARE = TMP / "console_share"      # 假装是共享目录（里面放一份"已生成的报告"）
BAR = "=" * 66


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_fake_data() -> None:
    if DATA.exists():
        shutil.rmtree(DATA)
    DATA.mkdir(parents=True)

    recs = [
        {
            "key": "27-188-10-1|247", "channel": "27-188-10-1", "devtype": 27,
            "devtype_name": "BTS85", "devid": 188, "subdevid": 10, "chlid": 1,
            "testid": "247", "barcode": "D:测试数据黄坤1",
            "collected_at": "2026-09-25T13:52:55", "upload_complete": True,
            "step_count": 3, "detail_count": 1241, "dir": "channel=27-188-10-1/testid=247",
            "parser_version": "collector 1.0",
            "soh": {"available": True, "cycle_count": 55, "cycle_range": [1, 55],
                    "capacity_retention_pct": 57.06,
                    "coulomb_efficiency_last_pct": 98.7,
                    "energy_efficiency_last_pct": 88.1,
                    "dcir_growth_pct": 173.55},
        },
        {
            # 条码里塞 HTML —— 用来验证界面做了转义，不会被当标签执行
            "key": "27-188-10-2|244", "channel": "27-188-10-2", "devtype": 27,
            "devtype_name": "BTS85", "devid": 188, "subdevid": 10, "chlid": 2,
            "testid": "244", "barcode": "<script>alert(1)</script>",
            "collected_at": "2026-09-25T13:53:01", "upload_complete": False,
            "step_count": 9, "detail_count": 59253, "dir": "channel=27-188-10-2/testid=244",
            "parser_version": "collector 1.0",
            # retention_curve 故意做成"第 1 圈是化成循环"的形状（首圈是后续的 10 倍）
            # —— 用来验证界面上会出警告，而不是把这个偏低的保持率直白地摆出来。
            "soh": {"available": True, "cycle_count": 185, "cycle_range": [1, 185],
                    "capacity_retention_pct": 17.24,
                    "retention_curve": [
                        {"cycle": i, "dis_cap": 1.0 if i == 1 else 0.1, "retention_pct": 100.0}
                        for i in range(1, 13)]},
        },
    ]
    # ★ 2026-10-16 补两条：一份报告要**四颗**通道（长循环 a/b + 倍率 c/d），
    #   夹具只有 10-1/10-2 就测不了那条路（真机上 10-3/10-4 本来就在用）。
    recs += [
        {"key": "27-188-10-3|265", "channel": "27-188-10-3", "devtype": 27,
         "devtype_name": "BTS85", "devid": 188, "subdevid": 10, "chlid": 3,
         "testid": "265", "barcode": "D:倍率实验样",
         "collected_at": "2026-09-25T13:54:00", "upload_complete": True,
         "step_count": 3, "detail_count": 900, "dir": "channel=27-188-10-3/testid=265",
         "parser_version": "collector 1.0",
         "soh": {"available": True, "cycle_count": 78, "cycle_range": [1, 78],
                 "capacity_retention_pct": 85.49}},
        {"key": "27-188-10-4|266", "channel": "27-188-10-4", "devtype": 27,
         "devtype_name": "BTS85", "devid": 188, "subdevid": 10, "chlid": 4,
         "testid": "266", "barcode": "D:倍率对比样",
         "collected_at": "2026-09-25T13:55:00", "upload_complete": True,
         "step_count": 3, "detail_count": 900, "dir": "channel=27-188-10-4/testid=266",
         "parser_version": "collector 1.0",
         "soh": {"available": True, "cycle_count": 78, "cycle_range": [1, 78],
                 "capacity_retention_pct": 90.81}},
    ]
    lines = [json.dumps(r, ensure_ascii=False) for r in recs]
    lines.append("{ 这不是合法 JSON —— 坏行应该被跳过，而不是让界面崩掉")
    lines.append("")
    (DATA / "manifest.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    d = DATA / "channel=27-188-10-1" / "testid=247"
    d.mkdir(parents=True)
    (d / "steps.csv").write_text(
        "startseqid,endseqid,stepid,cycleid,steptype,cap,eng,dcir\n"
        "1,781,1,1,cc,0.00166,0.00234,0\n"
        "799,1241,3,1,dc,0.000947,0.00112,169166.9\n", encoding="utf-8")
    (d / "detail.csv").write_text("seqid,volt,curr\n1,0.4932,0.000284\n", encoding="utf-8")

    (DATA / "status.json").write_text(json.dumps({
        "updated_at": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
        "service": "collector 1.0", "uptime_seconds": 15.0,
        "watched_channels": 2, "collected_datasets": 2, "working_now": 0,
        "statuses": {"27-188-10-1": "finish"},
    }, ensure_ascii=False), encoding="utf-8")

    # live 区：一个正常的水位文件 + 一个损坏的（坏文件不能拖垮页面）
    live = DATA / "live" / "channel=27-188-10-2" / "testid=263"
    live.mkdir(parents=True, exist_ok=True)
    (live / "progress.json").write_text(json.dumps({
        "testid": "263", "rows_collected": 4921, "total_on_device": 4921,
        "updated_at": "2026-09-30T02:00:00",
    }, ensure_ascii=False), encoding="utf-8")
    (live / "detail.csv").write_text("seqid,volt,curr\n1,0.4932,0.000284\n",
                                     encoding="utf-8")
    bad = DATA / "live" / "channel=27-188-10-3" / "testid=265"
    bad.mkdir(parents=True, exist_ok=True)
    (bad / "progress.json").write_text("{ 这不是 JSON", encoding="utf-8")


def make_fake_share() -> None:
    """造一个假的共享目录，里面放一份"已经生成好的"四通道报告。"""
    if SHARE.exists():
        shutil.rmtree(SHARE)
    task = SHARE / "报告任务"
    task.mkdir(parents=True)
    (task / "SOH分析报告_10-1_vs_10-2_vs_10-3_vs_10-4.html").write_text(
        "<!doctype html><html><head><style>:root{--paper:#fff}</style></head>"
        "<body><h1>报告内容标记</h1></body></html>", encoding="utf-8")


def get(url: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def get_full(url: str) -> tuple[int, dict, str]:
    """连响应头一起拿 —— 判断「下载」靠的就是 Content-Disposition。"""
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            return r.status, dict(r.headers), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode("utf-8", "replace")


# ---------------------------------------------------------------------------
# ⑩ 语音输入（/ai/asr）用的夹具
#    ★ 这一段**不碰** `_console_test_data`：它自带临时目录与自己的控制台进程 ——
#      识别脚本/解释器/超时都是**进程级环境变量**，一个进程没法同时扮演
#      "正常的" 和 "没安装的" 两种身份。
# ---------------------------------------------------------------------------

def wav_bytes(seconds: float = 0.2, rate: int = 16000, ch: int = 1,
              width: int = 2) -> bytes:
    """程序生成一段静音 WAV（不依赖任何素材文件）。"""
    import io
    import wave
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(ch)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds) * ch)
    return buf.getvalue()


def wav_frames(seconds: float = 0.2, rate: int = 16000) -> int:
    return int(rate * seconds)


def post_json(url: str, body: bytes, ctype: str = "audio/wav",
              timeout: float = 30) -> tuple[int, dict]:
    """POST 一段字节 → (状态码, JSON)。

    ★ 连不上 / 对端直接断开也回 `(0, …)`：让断言变红，而不是把整个套件崩掉
      —— 「服务端抛裸异常、连接被断开」也是一种失败，必须被记成失败。
    """
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": ctype,
                                          "X-Lab-Write-Token": WRITE_TOKEN})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            return r.status, json.loads(raw)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except json.JSONDecodeError:
            return e.code, {"raw": raw}
    except Exception as exc:
        return 0, {"raw": f"{type(exc).__name__}: {exc}"}


def post_header_only(port: int, declared: int = 0, ctype: str = "audio/wav") -> int:
    """只发请求头，正文一个字节都不发 → 返回状态码。

    ★ 两处用法（都靠"服务端在读 body 之前就判断"）：
      ⑤ 声明一个超大 Content-Length → 必须立刻 413（否则这里会一直等）；
      ② 声明 0 字节 + 错误的 Content-Type → 必须 415（没有正文，也就没有
         "服务端没读完 body 就关连接"带来的 RST 干扰，结果稳定）。
    """
    with socket.create_connection(("127.0.0.1", port), timeout=20) as s:
        s.sendall((f"POST /ai/asr HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                   f"X-Lab-Write-Token: {WRITE_TOKEN}\r\n"
                   f"Content-Type: {ctype}\r\nContent-Length: {declared}\r\n"
                   "Connection: close\r\n\r\n").encode("ascii"))
        data = b""
        while True:
            chunk = s.recv(4096)
            if not chunk:
                break
            data += chunk
    m = re.match(rb"HTTP/1\.[01] (\d{3})", data)
    return int(m.group(1)) if m else 0


def start_console(port: int, data: Path, share: Path,
                  env_extra: dict) -> subprocess.Popen:
    """起一个带指定环境变量的控制台（⑩ 段要切换"正常/没安装/会超时"）。"""
    env = dict(os.environ)
    env.setdefault("WRITE_TOKEN_FILE", str(WRITE_TOKEN_PATH))
    env.update({k: str(v) for k, v in env_extra.items()})
    return subprocess.Popen(
        [sys.executable, str(APP_DIR / "console.py"), "--data-dir", str(data),
         "--share-dir", str(share), "--port", str(port)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)


def wait_up(base: str, proc: subprocess.Popen) -> bool:
    for _ in range(80):
        if proc.poll() is not None:
            return False
        try:
            if get(base + "/health")[0] == 200:
                return True
        except Exception:
            pass
        time.sleep(0.15)
    return False


class Checker:
    def __init__(self) -> None:
        self.passed, self.failed = 0, []

    def ok(self, cond, label, extra=""):
        if cond:
            self.passed += 1
            print("  PASS  " + label)
        else:
            self.failed.append(label)
            print("  FAIL  " + label + (f"   <- {extra}" if extra else ""))

    def report(self) -> int:
        print(f"\n通过 {self.passed} 项，失败 {len(self.failed)} 项")
        for f in self.failed:
            print("  -", f)
        return 1 if self.failed else 0


def test_asr_route(c: Checker) -> None:
    """⑩ `POST /ai/asr`：WAV 校验 / 串行 / 超时 / 临时文件清理。

    覆盖计划里的 ①~⑨。每条断言都有"删掉对应校验就红"的反证做过
    （415 与 503 两条在 Task 2 交付时逐条实跑过，见交付说明）。
    """
    import tempfile
    root = Path(tempfile.mkdtemp(prefix="asr_selftest_"))
    # 把控制台进程的临时目录指到我们看得见的地方（TMPDIR/TEMP/TMP 三个都设，
    # 各平台先读哪个都落在这里）—— 这样"临时 WAV 有没有清掉"才验得了。
    tmpfiles = root / "tmpfiles"
    tmpfiles.mkdir()
    data, share, model = root / "data", root / "share", root / "model"
    for d in (data, share, model):
        d.mkdir()
    marker = root / "child_frames.txt"

    # 假识别脚本：读 --wav、把帧数写进 marker、打印一行 JSON（契约 = stdout 最后一行）
    ok_script = root / "fake_asr_ok.py"
    ok_script.write_text(
        "import json, sys, wave\n"
        "a = sys.argv[1:]\n"
        "wav = a[a.index('--wav') + 1]\n"
        "with wave.open(wav, 'rb') as w:\n"
        "    frames = w.getnframes()\n"
        f"open({str(marker)!r}, 'w', encoding='utf-8').write(str(frames))\n"
        "print(json.dumps({'text': '你好', 'elapsed_s': 0.01}, ensure_ascii=False))\n",
        encoding="utf-8")
    fail_script = root / "fake_asr_fail.py"
    fail_script.write_text(
        "import sys\n"
        "sys.stderr.write('模拟识别进程失败\\n')\n"
        "sys.exit(2)\n", encoding="utf-8")
    slow_script = root / "fake_asr_slow.py"
    slow_script.write_text(
        "import json, time\n"
        "time.sleep(3)\n"
        "print(json.dumps({'text': '慢'}, ensure_ascii=False))\n", encoding="utf-8")

    base_env = {
        "ASR_PYTHON": sys.executable,
        "ASR_SCRIPT": str(ok_script),
        "ASR_MODEL": str(model),
        "TMPDIR": str(tmpfiles), "TEMP": str(tmpfiles), "TMP": str(tmpfiles),
    }
    procs: list[subprocess.Popen] = []
    try:
        # ---- 正常的那一个：① ② ③ ④ ⑤ ⑧ ----
        port = free_port()
        base = f"http://127.0.0.1:{port}"
        p = start_console(port, data, share, base_env)
        procs.append(p)
        up = wait_up(base, p)
        c.ok(up, "⑩ 带语音识别配置的控制台起来了", base)
        if not up:
            return

        wav = wav_bytes()
        c.ok(not list(tmpfiles.glob("*.wav")), "⑧a 请求前：临时目录里没有 WAV")
        code, j = post_json(base + "/ai/asr", wav)
        c.ok(code == 200, "① 合法 WAV → 200", str(j))
        c.ok(j.get("text") == "你好", "① 文字原样带回来（读的是脚本 stdout 最后一行）", str(j))
        got = marker.read_text(encoding="utf-8") if marker.exists() else "（没写）"
        c.ok(got == str(wav_frames()),
             "① ★ 子进程收到的就是请求体本身（0.2 秒 × 16000 = 3200 帧）", got)
        c.ok(not list(tmpfiles.glob("*.wav")),
             "⑧b ★ 成功之后临时 WAV 已删",
             str([x.name for x in tmpfiles.glob("*.wav")]))

        # ② 类型：只发头（不送正文）—— 服务端必须在读 body 之前就拒绝
        c.ok(post_header_only(port, 0, "text/plain") == 415,
             "② Content-Type: text/plain → 415")
        code, j = post_json(base + "/ai/asr", wav, ctype="text/plain; charset=utf-8")
        c.ok(code == 415 and "audio/wav" in str(j.get("error") or ""),
             "② 带参数的 Content-Type 也认，并说清只收 audio/wav", str(j))

        code, j = post_json(base + "/ai/asr", wav_bytes(rate=44100))
        c.ok(code == 422, "③ 44.1 kHz → 422", str(j))
        c.ok("16000" in str(j.get("error") or ""), "③ 原因指向采样率", str(j))

        code, j = post_json(base + "/ai/asr", wav_bytes(ch=2))
        c.ok(code == 422, "④ 立体声 → 422", str(j))
        c.ok("单声道" in str(j.get("error") or ""), "④ 原因指向声道", str(j))

        code, j = post_json(base + "/ai/asr", b"not a wav at all")
        c.ok(code == 422 and "WAV" in str(j.get("error") or ""),
             "④b 根本不是 WAV → 422（用 wave 真解析，不猜魔数）", str(j))

        st = post_header_only(port, console.ASR_MAX_BYTES + 1)
        c.ok(st == 413, "⑤ 声明 4,000,001 字节 → 413（没读 body 就拒绝）", str(st))

        # ---- ⑥ 识别进程失败 → 502（另起一个进程：脚本换掉） ----
        port2 = free_port()
        base2 = f"http://127.0.0.1:{port2}"
        p2 = start_console(port2, data, share, dict(base_env, ASR_SCRIPT=str(fail_script)))
        procs.append(p2)
        c.ok(wait_up(base2, p2), "⑥ 第二个控制台（识别脚本必失败）起来了", base2)
        code, j = post_json(base2 + "/ai/asr", wav)
        c.ok(code == 502, "⑥ 识别进程退出码非 0 → 502", str(j))
        c.ok("模拟识别进程失败" in str(j.get("error") or ""),
             "⑥ 把 stderr 最后一行带给用户（不是裸 traceback）", str(j))

        # ---- ⑦ 解释器不存在 → 503（"还没安装好"） ----
        port3 = free_port()
        base3 = f"http://127.0.0.1:{port3}"
        p3 = start_console(port3, data, share,
                           dict(base_env, ASR_PYTHON=str(root / "nope_python")))
        procs.append(p3)
        c.ok(wait_up(base3, p3), "⑦ 第三个控制台（解释器不存在）起来了", base3)
        code, j = post_json(base3 + "/ai/asr", wav)
        c.ok(code == 503, "⑦ ASR_PYTHON 不存在 → 503", str(j))
        c.ok("还没安装" in str(j.get("error") or ""), "⑦ 说的是「还没安装好」", str(j))

        # ---- ⑨ 超时 → 504（脚本睡 3 秒、ASR_TIMEOUT=1） ----
        port4 = free_port()
        base4 = f"http://127.0.0.1:{port4}"
        p4 = start_console(port4, data, share,
                           dict(base_env, ASR_SCRIPT=str(slow_script), ASR_TIMEOUT="1"))
        procs.append(p4)
        c.ok(wait_up(base4, p4), "⑨ 第四个控制台（识别必超时）起来了", base4)
        code, j = post_json(base4 + "/ai/asr", wav, timeout=60)
        c.ok(code == 504, "⑨ 识别超过 ASR_TIMEOUT → 504", str(j))
        c.ok("超时" in str(j.get("error") or ""), "⑨ 原因说的是超时", str(j))

        # ---- ⑧ 兜底：失败/超时那几条路也不许把临时文件留下 ----
        left = [x.name for x in tmpfiles.glob("*.wav")]
        c.ok(not left, "⑧c ★ 失败/超时之后也没有残留的临时 WAV（finally 删）", str(left))
    finally:
        for p in procs:
            p.terminate()
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
        shutil.rmtree(root, ignore_errors=True)


def test_export_csv_retention(c: Checker, base: str) -> None:
    """⑪ 导出 CSV 的保持率必须与 cycle_series 同口径（基准第 4 圈）。"""
    cycle_base = console.RETENTION_BASELINE_CYCLE
    expected_header = [
        "循环号", "充电容量(mAh)", "放电容量(mAh)",
        "充电比容量(mAh/g)", "放电比容量(mAh/g)",
        "库仑效率(%)", "能量效率(%)", "DCIR(mΩ)",
        f"容量保持率(% 基准=第{cycle_base}圈)",
    ]

    def add_fixture(channel: str, testid: str, dis_mah: list[float],
                    finished: bool) -> None:
        d = DATA / f"channel={channel}" / f"testid={testid}"
        d.mkdir(parents=True, exist_ok=True)
        lines = ["startseqid,endseqid,stepid,cycleid,steptype,cap,eng,dcir"]
        seq = 0
        for i, dis_m in enumerate(dis_mah, 1):
            seq += 1
            lines.append(
                f"{seq},{seq},1,{i},cc,{0.55 / 1000:.8f},0.0006,0")
            seq += 1
            lines.append(
                f"{seq},{seq},2,{i},dc,{dis_m / 1000:.8f},0.00055,100")
        (d / "steps.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
        (d / "progress.json").write_text(
            json.dumps({"finished": finished}), encoding="utf-8")
        rec = {
            "key": f"{channel}|{testid}", "channel": channel,
            "devtype": 27, "devtype_name": "BTS85",
            "devid": 199, "subdevid": 11, "chlid": 1,
            "testid": str(testid), "barcode": f"D:export-{testid}",
            "collected_at": "2026-12-16T00:00:00",
            "upload_complete": True, "step_count": len(dis_mah) * 2,
            "detail_count": 0, "dir": f"channel={channel}/testid={testid}",
            "parser_version": "collector 1.0",
            "soh": {"available": False},
        }
        with (DATA / "manifest.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def export_csv(channel: str, testid: str):
        code, text = get(base + f"/export?channel={channel}&testid={testid}&what=csv")
        raw = text.lstrip("\ufeff")
        comments = [ln for ln in raw.splitlines() if ln.startswith("#")]
        data_lines = [ln for ln in raw.splitlines()
                      if ln.strip() and not ln.startswith("#")]
        return code, text, comments, list(csv.reader(data_lines))

    # ① 6 圈完成态：保持率基准第 4 圈，.4g
    ch, tid = "27-199-11-1", "911"
    add_fixture(ch, tid, [0.54, 0.53, 0.52, 0.51, 0.50, 0.49], True)
    code, text, comments, table = export_csv(ch, tid)
    c.ok(code == 200, "6 圈完成态导出 200", str(code))
    c.ok(text.startswith("\ufeff"), "导出 CSV 仍带 BOM")
    c.ok(any(f"第 {cycle_base} 圈放电容量" in ln for ln in comments)
         and not any("第 1 圈放电容量" in ln for ln in comments),
         "表头注释写第 4 圈基准（不再写第 1 圈）", " | ".join(comments[:5]))
    header = table[0] if table else []
    rows = table[1:] if table else []
    c.ok(header == expected_header, "CSV 表头 9 列顺序不变且第 9 列基准=第4圈",
         str(header))
    c.ok([r[0] for r in rows] == ["1", "2", "3", "4", "5", "6"],
         "6 圈完成态圈号为 1..6", str([r[0] for r in rows]))
    c.ok(all(len(r) == 9 for r in rows),
         "每行仍是 9 列", str([len(r) for r in rows]))
    got = [r[8] for r in rows]
    c.ok(got == ["105.9", "103.9", "102", "100", "98.04", "96.08"],
         "6 圈保持率按第 4 圈基准且 .4g 输出", f"得到 {got}")

    # ② 进行中 5 圈：第 4 圈=100，第 5 圈（进行中末圈）留空
    ch, tid = "27-199-11-2", "912"
    add_fixture(ch, tid, [0.52, 0.51, 0.50, 0.48, 0.10], False)
    code, _text, _comments, table = export_csv(ch, tid)
    c.ok(code == 200, "进行中 5 圈导出 200", str(code))
    rows = table[1:] if table else []
    c.ok([r[0] for r in rows] == ["1", "2", "3", "4", "5"],
         "进行中 5 圈圈号为 1..5", str([r[0] for r in rows]))
    by_cycle = {r[0]: r[8] for r in rows if len(r) >= 9}
    c.ok(by_cycle.get("4") == "100", "进行中第 4 圈保持率=100",
         str(by_cycle))
    c.ok(by_cycle.get("5") == "", "进行中第 5 圈保持率留空", str(by_cycle))

    # ③ 物理第 2 圈零放电：该行留空、圈号不压缩、第 4 圈=100
    ch, tid = "27-199-11-3", "913"
    add_fixture(ch, tid, [0.54, 0.0, 0.52, 0.51, 0.50], True)
    code, _text, _comments, table = export_csv(ch, tid)
    c.ok(code == 200, "物理第 2 圈零放电导出 200", str(code))
    rows = table[1:] if table else []
    c.ok([r[0] for r in rows] == ["1", "2", "3", "4", "5"],
         "零放电圈不压缩物理圈号", str([r[0] for r in rows]))
    by_cycle = {r[0]: r[8] for r in rows if len(r) >= 9}
    c.ok(by_cycle.get("2") == "", "零放电的物理第 2 圈保持率留空",
         str(by_cycle))
    c.ok(by_cycle.get("4") == "100", "物理第 4 圈保持率=100", str(by_cycle))

    # ④ 不足 4 圈：保持率全空
    ch, tid = "27-199-11-4", "914"
    add_fixture(ch, tid, [0.54, 0.53, 0.52], True)
    code, _text, _comments, table = export_csv(ch, tid)
    c.ok(code == 200, "不足 4 圈导出 200", str(code))
    rows = table[1:] if table else []
    c.ok([r[0] for r in rows] == ["1", "2", "3"],
         "不足 4 圈圈号仍为 1..3", str([r[0] for r in rows]))
    c.ok(all(len(r) >= 9 and r[8] == "" for r in rows),
         "不足 4 圈保持率全空", str([r[8] for r in rows if len(r) >= 9]))


def main() -> int:
    make_fake_data()
    make_fake_share()
    port = free_port()
    base = f"http://127.0.0.1:{port}"

    proc = subprocess.Popen(
        [sys.executable, str(APP_DIR / "console.py"), "--data-dir", str(DATA),
         "--share-dir", str(SHARE), "--port", str(port)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        env=dict(os.environ, WRITE_TOKEN_FILE=str(WRITE_TOKEN_PATH)))
    try:
        # 等它起来
        up = False
        for _ in range(50):
            try:
                if get(base + "/health")[0] == 200:
                    up = True
                    break
            except Exception:
                pass
            time.sleep(0.2)

        c = Checker()
        print(BAR)
        print("① 服务能起来吗")
        print(BAR)
        c.ok(up, "控制台起来了（/health 返回 200）")
        if not up:
            return c.report()

        code, home = get(base + "/neware/data")

        print()
        print(BAR)
        print("② ★ 界面上必须写清「这是只读的」")
        print(BAR)
        c.ok(code == 200, "首页返回 200")
        c.ok("只读界面" in home, "首页明确写着「这是只读界面」")
        c.ok("不会对测试机发任何命令" in home, "首页说明不会向测试机发命令")
        c.ok("同步最新数据" in home, "提供了同步最新数据的入口（原「刷新共享数据」）")

        print()
        print(BAR)
        print("③ 数据渲染对不对")
        print(BAR)
        c.ok(f"<title>数据 · {ui_ai.BRAND}</title>" in home,
             "★ 标题是新外壳的（数据 · 平台名），不再有旧页头")
        c.ok("27-188-10-1" in home and "27-188-10-2" in home, "两个通道都列出来了")
        c.ok("D:测试数据黄坤1" in home, "条码显示出来了")
        # ★ 关键：页面必须显示"现算"的指标，不是 manifest 里采集时缓存的旧值。
        #   夹具里数据集 1 的 manifest 故意写着 55 圈 / 57.06%（旧缓存），
        #   但它有 steps.csv（只有 1 圈）→ 页面应该显示现算的 1 圈 / 100%。
        c.ok("57.06" not in home,
             "★ 不显示 manifest 里的过期缓存值（57.06%）")
        # ★ 基准圈是第 4 圈（2026-10-16 用户拍板）：这份夹具只跑到 1 圈，**算不出**保持率 ——
        #   页面必须写「未到基准圈」，而不是照抄 manifest 里缓存的 57.06（那就证明它是现算的）。
        c.ok("未到基准圈" in home and "57.06" not in home,
             "★ 没跑到基准圈的数据不给保持率（现算，不照抄 manifest 缓存）")
        c.ok("<td>1</td>" in home or ">1<" in home,
             "★ 循环数也是现算的（1 圈，不是缓存里的 55）")
        # 数据集 2 没有 steps.csv → 退回读 manifest 缓存（回退路径也要工作）
        c.ok("17.24" in home, "★ 没有 steps.csv 时退回读缓存值（17.24%）")
        c.ok("17.24" in home, "第二个数据集的保持率也在")
        c.ok("未传完" in home, "未传完的数据集有警示")
        c.ok("服务状态" in home, "显示服务状态（原「心跳」）")

        print()
        print(BAR)
        print("③b ★ 正在跑的测试（原「进行中的测试（每日增量）」，live 区）")
        print(BAR)
        c.ok("正在跑的测试" in home, "首页有「正在跑的测试」栏目")
        c.ok("27-188-10-2" in home and "263" in home,
             "显示了 live 里的通道和测试号")
        c.ok("4,921" in home or "4921" in home, "显示了已拉行数")
        c.ok("与正式数据集相互独立" in home,
             "★ 说明了 live 和正式数据集的关系（口径不掺水）")
        # 坏的水位文件不能拖垮页面，也不能把坏数据当进度显示
        c.ok(home.count("正在跑的测试") >= 1, "页面正常渲染（坏文件没拖垮它）")
        import re as _re
        live_rows = _re.findall(r"<tr><td>(27-188-10-\d)</td><td>(\d+)</td>", home)
        # ★ 2026-10-16：夹具里 10-3/265 现在是**正式数据集**（补倍率那对用的），
        #   所以不能再用"它不该出现在进行中列表"判坏水位 —— 改成断言**坏那份的进度没被显示**
        #   （坏文件里是 "{ 这不是 JSON"，跳过了就不会有它的行数/总数）。
        c.ok("这不是 JSON" not in home and home.count("正在跑的测试") <= 1,
             "★ 损坏的水位条目被跳过（没把坏数据当进度显示）", str(live_rows[:2]))
        c.ok(("27-188-10-2", "263") in live_rows, "正常条目显示了")

        print()
        print(BAR)
        print("④ ★ 脏数据与安全")
        print(BAR)
        c.ok("<script>alert(1)</script>" not in home,
             "条码里的 <script> 被转义了（没有当标签输出）")
        c.ok("&lt;script&gt;" in home, "转义成了 HTML 实体")
        c.ok(home.count("27-188-10-1") >= 1, "坏 manifest 行没让页面崩掉")

        print()
        print(BAR)
        print("④b ★ 首圈是化成循环时，保持率旁边必须有警告")
        print(BAR)
        # 这种错**从数字上看不出来**：17.24% 看着像电池快废了，其实曲线是平的。
        # 所以必须显式标出来，而不是把数字直白地摆在那里。
        # ② 基准改成第 4 圈之后，"首圈化成"不再影响保持率 → 那个 ⚠️ 撤掉（别留着误导）
        c.ok("17.24 %" in home and "⚠️ 17.24" not in home,
             "★ 保持率的 ⚠️ 已撤（基准是第 4 圈，首圈化成不再影响它）")
        c.ok("第 4 圈" in home, "★ 页面上写明了基准圈")
        # 列表下面的脚注：现在统计的是"还没到基准圈、所以不给数"的那几份（不是"带问号"）
        c.ok("未到基准圈" in home and "第 4 圈" in home, "★ 列表下面解释了为什么留空")
        c.ok("1</b> 份数据标着" in home, "★ 统计了有几份数据没到基准圈")
        code2, det2 = get(base + "/dataset?channel=27-188-10-2&testid=244")
        c.ok(code2 == 200, "带警告的数据集详情页返回 200")
        # 详情页的说明：第 1 圈是化成 → 影响首圈容量/内阻的解读，但**不影响保持率**
        c.ok("第 1 圈是化成（预充）循环" in det2, "★ 详情页说明了第 1 圈的性质")
        c.ok("10.0 倍" in det2, "★ 说明了首圈是后续圈的几倍")
        c.ok("容量保持率<b>不受影响</b>" in det2 and "第 4 圈" in det2,
             "★ 说清了保持率的基准是第 4 圈（不再说「基准未定」）")
        c.ok("尚未与电池协会确认" not in det2, "★ 旧的「基准还没定」已撤（用户 2026-10-16 定了）")
        code3, det3 = get(base + "/dataset?channel=27-188-10-1&testid=247")
        c.ok("第 1 圈是化成（预充）循环" not in det3,
             "★ 正常曲线（无化成）**不该**被误报")

        print()
        print(BAR)
        print("④c ★ 比容量超出物理量级时必须报警（质量假设被套到别的样品上了）")
        print(BAR)
        # 夹具里 27-188-10-1 的放电容量 0.947 mAh ÷ 1.184 mg = 800 mAh/g，
        # 远超常见锂电正极（≤300）。真实数据里 27-188-10-1 正是这样（799 mAh/g），
        # 因为它的电流是 0.284 mA —— 不是那个 1.184 mg 样品。
        c.ok("比容量」不可用" in det3, "★ 详情页标明纵轴的比容量不可用")
        c.ok("不是本测试的" in det3, "★ 说清了质量不是这个测试的")
        c.ok("需要从测试记录里补" in det3, "★ 指出了正确的补救方向")
        code5, csv5 = get(base + "/export?channel=27-188-10-1&testid=247&what=csv")
        c.ok(code5 == 200 and "不要引用" in csv5, "★ 导出的 CSV 里也标了")
        c.ok("1402" in csv5,
             "★ CSV 里报出了超标的数值（充电列的 1402 mAh/g，两列取最大）")
        # 反过来：没有超标问题的数据集不该出现这段话
        # （det2 = 27-188-10-2 的详情页，在 ④b 里取过）
        c.ok("比容量」不可用" not in det2,
             "★ 正常数据集不该被误报（27-188-10-2 的图不该带这条警告）")

        print()
        print(BAR)
        print("④d ★ 网页图表的 X 轴必须是整数圈号")
        print(BAR)
        # 只有 1 圈时 ECharts 的 value 轴会按浮点分刻度，轴上出现
        # 0.2 / 0.4 / 0.6 圈 —— 圈号没有小数，"0.4 圈"是没有意义的标签。
        # minInterval=1 强制整数步长。实测就是这么显示错的。
        # （用 det3：夹具里只有 27-188-10-1 有 steps.csv，才出得出图。）
        c.ok(det3.count("minInterval") >= 2,
             f"★ 两张图的 X 轴都设了 minInterval（实为 {det3.count('minInterval')} 处）")

        print()
        print(BAR)
        print("⑤ 数据集详情页")
        print(BAR)
        code, det = get(base + "/dataset?channel=27-188-10-1&testid=247")
        c.ok(code == 200, "详情页返回 200")
        # ★ 2026-10-15 详情页套新外壳：旧页头（brand() 那句"数据集详情"）搬进了正文，
        #   所以这里改成钉住正文里那个 h1 —— 字样还是那句话，断言精确到元素。
        c.ok("<h1>数据集详情</h1>" in det, "到了详情页（正文里的 h1 就是本页名字）")
        c.ok("单颗电芯的指标、曲线与明细" in det, "页头那句说明也搬进了正文")
        c.ok("容量保持率" in det, "有关键指标")
        c.ok("DCIR 增长率" in det, "有 DCIR 增长率")
        c.ok("这个测试做了什么" in det, "有工步预览小节")
        c.ok("dd" in det and "cc" in det, "工步内容渲染出来了")
        c.ok("不要用别的口径重算" in det, "提醒了口径问题")

        print()
        print(BAR)
        print("⑥ 出错路径")
        print(BAR)
        c.ok(get(base + "/dataset?channel=x&testid=y")[0] == 404, "不存在的数据集 → 404")
        c.ok(get(base + "/nope")[0] == 404, "乱路径 → 404")
        code, js = get(base + "/api/overview")
        c.ok(code == 200, "/api/overview 返回 200")
        try:
            obj = json.loads(js)
            # ★ 夹具 2026-10-16 补了倍率那对（10-3/265、10-4/266）→ 4 份
            c.ok(isinstance(obj.get("datasets"), list) and len(obj["datasets"]) == 4,
                 "API 里正好 4 个数据集（坏行被跳过；含倍率那对）")
        except json.JSONDecodeError:
            c.ok(False, "API 返回的是合法 JSON")

        print()
        print(BAR)
        print("⑦ 报告投递：「打开报告」与「下载报告」拿到同一份")
        print(BAR)
        _rep = "/report/file?a=10-1&b=10-2&c=10-3&d=10-4"
        code, hdrs, body = get_full(base + _rep)
        c.ok(code == 200, "四个通道的链接返回 200", str(code))
        c.ok("报告内容标记" in body, "发出来的确实是报告本体")
        # ★ 路由必须把 c/d 一起转发：早先只转 a/b，服务端拼出的文件名少两段 → 404，
        #   而这条链路此前**一个测试都没有**，所以坏了没人知道。
        c.ok(code == 200 and "报告内容标记" in body,
             "★ 路由把四个通道都转发给报告投递（只传两个就会 404）")
        c.ok("attachment" not in (hdrs.get("Content-Disposition") or ""),
             "★「打开报告」是直接看，不带 attachment 头")
        code3, h3, body3 = get_full(base + _rep + "&dl=1")
        cd = h3.get("Content-Disposition") or ""
        c.ok(code3 == 200 and "attachment" in cd,
             "★「下载报告」带 attachment 头（浏览器存文件，不是打开）", cd)
        c.ok("SOH" in urllib.parse.unquote(cd),
             "下载的文件名是报告名，而不是 file?...", cd)
        c.ok(body3 == body, "下载与打开是同一份内容（同一个出处）")
        code2, _h2, body2 = get_full(base + "/report/file?a=10-1&b=10-2")
        c.ok(code2 == 200 and "报告内容标记" in body2,
             "★ 参数不全时兜底发最新那份（不因少一个参数就 404）")
        c.ok("还没有报告" in get(base + "/report/file?a=&b=")[1],
             "一个参数都不给 → 明确说「还没有报告」")
        # ★ 数据页的「打开 / 下载」两个按钮随旧报告卡片一起移除（报告职责交给 /ai）；
        #   这两个入口现在由**报告页 /reports**给（等价断言见 selftest_ui_ai ㉑）。
        #   这里只取一次数据页 HTML，给下面 ⑧ 的"新外壳"断言用。
        _c4, _h4, home2 = get_full(base + "/")

        print()
        print(BAR)
        print("⑧ 新外壳：品牌标记 / 页脚（旧报告卡片已移除）")
        print(BAR)
        # ★ 旧的「生成报告」卡片（四个下拉 + 黑底日志面板 + 进度条 + 逐字吐字）整块移除：
        #   同一件事不该有两套入口/两套进度显示，它的职责已由 /ai → /ai/run 接管。
        #   那些元素（rlog/rbar/rpct/rPush/rTyping/rSetBar/rPoll）的等价断言已经
        #   在 selftest_ui_ai 里对 /ai/run 重建（⑪ 进度页 / ㉑ 数据页）。
        c.ok('class="ui-mark"' in home2 and ">电<" in home2,
             "新外壳品牌标记在（电）", "ui-mark")
        c.ok('class="ui-topbar"' in home2 and 'class="ui-foot"' in home2,
             "新外壳顶栏与页脚在")
        c.ok("河海大学" in home2, "页头/页脚署了学校名")

        print()
        print(BAR)
        print("⑨ _pid_alive：只探测，绝不改那个进程的状态")
        print(BAR)
        # ★★ 这一组是给一个**真事故**立的：旧实现是 `os.kill(pid, 0)` —— 在 Windows 上那不是
        #   "它还活着吗"，而是"这个 pid 还能不能开句柄"：父进程没回收的**已结束**进程照样报"活着"
        #   → `report_state` 永远卡在 running（界面"进行中"、还不让再点第二次）。
        #   （2026-10-16 定位；就是那条查了两次没找到根因的"⑨ 起任务偶发"。）
        # ⚠ 别照抄"它会误杀进程"那个说法 —— 实测**不会**（见下面第三条）。问题只在"死没死"报错。
        c.ok(console._pid_alive(os.getpid()) is True, "自己这个进程 → 活着")
        _dead = subprocess.Popen([sys.executable, "-c", "pass"])
        _dead.wait(timeout=30)
        c.ok(console._pid_alive(_dead.pid) is False,
             "★ 已经退出的进程 → 不在了（否则状态永远卡在「进行中」）", str(_dead.pid))
        _live = subprocess.Popen([sys.executable, "-c",
                                  "import time; time.sleep(30)"])
        try:
            for _ in range(100):                      # 等它真跑起来再探
                if _live.poll() is None:
                    break
                time.sleep(0.05)
            c.ok(console._pid_alive(_live.pid) is True, "★ 正在跑的进程 → 活着", str(_live.pid))
            c.ok(_live.poll() is None,
                 "★★ 探测**不许有副作用**：探完它还在跑（留这条是为了挡住将来「顺手杀一下」式实现）",
                 f"poll={_live.poll()}")
        finally:
            _live.terminate()
            try:
                _live.wait(timeout=10)
            except subprocess.TimeoutExpired:
                _live.kill()

        print()
        print(BAR)
        print("⑩ 语音输入：POST /ai/asr（WAV 校验 / 超时 / 临时文件清理）")
        print(BAR)
        test_asr_route(c)

        print()
        print(BAR)
        print("⑪ ★ 导出 CSV 的保持率：与 cycle_series 同口径（基准第 4 圈）")
        print(BAR)
        test_export_csv_retention(c, base)

        print()
        print(BAR)
        print("验证：")
        print(BAR)
        return c.report()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
